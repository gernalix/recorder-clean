import subprocess
import tempfile
from zoneinfo import ZoneInfo
import unittest
from pathlib import Path
from unittest.mock import patch
from recorder.index import NS, connect, migrate, stamp, timestamp, validate_pages, upsert, search
from recorder.cli import sync
from recorder.media import evidence, header_evidence, transcript_tokens, select_tokens, cut

A='11111111-1111-1111-1111-111111111111'; B='22222222-2222-2222-2222-222222222222'; C='33333333-3333-3333-3333-333333333333'

def item(ident,start,duration):return [ident,'Test',[str(start),0],[str(duration),0],ident]
def page(items,cursor,size=2,more=1):return {'items':items,'cursor':[cursor,0],'size':size,'more':more}

class RecorderTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.db=connect(Path(self.temp.name)/'test.sqlite');migrate(self.db)
    def tearDown(self): self.db.close();self.temp.cleanup()
    def test_migration_idempotence_and_integrity(self):
        upsert(self.db,validate_pages([page([item(A,100,10)],200)],True));migrate(self.db)
        self.assertEqual(self.db.execute('select count(*) from recording_index').fetchone()[0],1)
        self.assertEqual(self.db.execute('pragma integrity_check').fetchone()[0],'ok')
        self.assertEqual(self.db.execute('pragma foreign_key_check').fetchall(),[])
    def test_nanoseconds(self):
        value='2026-12-17T22:22:11.533000001Z';self.assertEqual(stamp(timestamp(value)),value)
    @patch('recorder.index.time_zone', return_value=ZoneInfo('Europe/Berlin'))
    def test_dst(self, _zone):
        with self.assertRaises(ValueError):timestamp('2026-10-25T02:30:00')
        with self.assertRaises(ValueError):timestamp('2026-03-29T02:30:00')
        self.assertEqual(timestamp('2026-10-25T02:30:00+01:00')-timestamp('2026-10-25T02:30:00+02:00'),3600*NS)
        self.assertEqual(timestamp('2026-03-29T03:30:00')-timestamp('2026-03-29T01:30:00'),3600*NS)
    def test_pagination_duplicates(self):
        p=[page([item(A,120,10),item(B,110,15)],200),page([item(B,110,15),item(C,100,5)],110,3)]
        rows=validate_pages(p,True);self.assertEqual(len(rows),3);upsert(self.db,rows);upsert(self.db,rows)
        self.assertEqual(self.db.execute('select count(*) from recordings').fetchone()[0],3)
        with self.assertRaises(ValueError):validate_pages([p[0],page([item(C,100,5)],109)],True)
        with self.assertRaises(ValueError):validate_pages([p[0]],True)
    def test_search_multi_gap_and_overlap(self):
        upsert(self.db,validate_pages([page([item(A,120,10),item(B,110,15),item(C,100,5)],200,4)],True))
        result=search(self.db,100*NS,130*NS)
        self.assertEqual(len(result['recordings']),3);self.assertEqual(result['estimated_gaps'],[[stamp(105*NS),stamp(110*NS)]])
        self.assertEqual(result['estimated_overlaps'],[[stamp(120*NS),stamp(125*NS)]])
        self.assertEqual(len(search(self.db,130*NS,140*NS)['recordings']),0)
    def test_failure_is_atomic_and_resume(self):
        data=[page([item(A,120,10)],200)]
        with patch('recorder.cli.fetch_pages',return_value=data):self.assertEqual(sync(self.db,'full')['total'],1)
        with patch('recorder.cli.fetch_pages',side_effect=RuntimeError('offline')):
            with self.assertRaises(RuntimeError):sync(self.db,'full')
        self.db.execute("insert into sync_runs(started_at_utc,mode,status) values('old','full','running')");self.db.commit()
        with patch('recorder.cli.fetch_pages',return_value=data):self.assertEqual(sync(self.db,'auto')['total'],1)
        self.assertEqual(self.db.execute("select count(*) from sync_runs where status='interrupted'").fetchone()[0],1)
    def test_incremental_new_rows_and_account_guard(self):
        with patch('recorder.cli.fetch_pages',return_value=[page([item(A,100,5)],200)]): sync(self.db,'full')
        with patch('recorder.cli.fetch_header',return_value={'available':False,'status':200}), patch('recorder.cli.fetch_pages',return_value=[page([item(B,120,5),item(A,100,5)],200),page([],100,2,0)]): self.assertEqual(sync(self.db,'auto')['total'],2)
        with patch('recorder.cli.fetch_pages',return_value=[page([item(C,130,5)],200)]):
            with self.assertRaises(ValueError):sync(self.db,'full')
    def test_evidence_pauses_and_revisions(self):
        rows=validate_pages([page([item(A,100,10)],200)],True);upsert(self.db,rows)
        row=dict(self.db.execute('select * from recordings').fetchone())
        def media(creation):return {'format':{'duration':'10','tags':{'creation_time':stamp(creation*NS)}},'streams':[{'index':0,'codec_type':'audio'}]}
        with patch('recorder.media.probe',return_value=media(170)):
            self.assertEqual(evidence(self.db,row,'x')[0],'possible_discontinuity')
        self.assertEqual(len(search(self.db,160*NS,165*NS)['recordings']),1)
        with patch('recorder.media.probe',return_value=media(111)):
            self.assertEqual(evidence(self.db,row,'x')[0],'compatible')
        upsert(self.db,validate_pages([page([item(A,100,20)],200)],True));self.assertEqual(self.db.execute('select temporal_status from recording_index').fetchone()[0],'unverifiable')
    def test_ffmpeg_cuts(self):
        source=Path(self.temp.name)/'synthetic.m4a'
        subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','sine=frequency=440:duration=2','-c:a','aac',str(source)],check=True,capture_output=True)
        for exact in (False,True):
            actual=cut(source,Path(self.temp.name)/f'cut-{exact}.m4a',250_000_000,1_250_000_000,0,exact)
            self.assertLessEqual(abs(actual-NS),100_000_000 if exact else 150_000_000)
    def test_header_evidence(self):
        upsert(self.db,validate_pages([page([item(A,100,10)],200)],True))
        row=self.db.execute('select * from recordings').fetchone()
        self.assertEqual(header_evidence(self.db,row,{'available':True,'creation':2082844970,'scale':1000,'duration':10000,'bytes':4096}),'possible_discontinuity')
        self.assertEqual(self.db.execute('select delta_ns,method from recording_index').fetchone()[0],60*NS)
    def test_transcript_boundaries(self):
        tokens=transcript_tokens([[[[['hello','Hello',100,500],['bye',None,None,None],['there',None,500,700]]]]],10*NS)
        selection=select_tokens(tokens,500_000_000,800_000_000)
        self.assertEqual([x['text'] for x in selection],['there'])
        self.assertEqual(transcript_tokens([[[]]],NS),[])

if __name__=='__main__':unittest.main()
