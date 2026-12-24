"""Small native Fedora interface; background worker keeps the form responsive."""
import datetime as dt
import json
import queue
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk, filedialog, messagebox
from .index import time_zone, timestamp, search
from .cli import opened, writer, sync, extract


def launch(dbpath):
    root=tk.Tk(); root.title('Google Recorder · Intervalli'); root.geometry('1000x660')
    pane=ttk.Frame(root,padding=14); pane.pack(fill='both',expand=True)
    with writer(dbpath), opened(dbpath) as db:
        zone = time_zone(db)
    current=dt.datetime.now(zone)
    start=tk.StringVar(value=(current-dt.timedelta(hours=1)).isoformat(timespec='seconds')); end=tk.StringVar(value=current.isoformat(timespec='seconds')); track=tk.IntVar(value=0)
    for row,(label,var) in enumerate((('Inizio A',start),('Fine B',end))):
        ttk.Label(pane,text=label).grid(row=row,column=0,sticky='w'); ttk.Entry(pane,textvariable=var,width=38).grid(row=row,column=1,sticky='w',pady=4)
    ttk.Label(pane,text=f'{zone.key} · ISO 8601, offset in caso di ora ambigua').grid(row=2,column=0,columnspan=3,sticky='w')
    status=tk.StringVar(value='Pronto'); ttk.Label(pane,textvariable=status,wraplength=950).grid(row=4,column=0,columnspan=4,sticky='w',pady=6)
    table=ttk.Treeview(pane,columns=('title','start','end','state'),show='headings',height=12)
    for key,label,width in [('title','Registrazione',280),('start','Inizio UTC',220),('end','Fine stimata UTC',220),('state','Affidabilità',170)]: table.heading(key,text=label); table.column(key,width=width)
    table.grid(row=5,column=0,columnspan=4,sticky='nsew'); pane.rowconfigure(5,weight=1); pane.columnconfigure(3,weight=1)
    details=tk.Text(pane,height=8,wrap='word'); details.grid(row=6,column=0,columnspan=4,sticky='nsew')
    rows={}; outputs=[]; results=queue.Queue(); busy=False
    chosen=tk.StringVar(); selector=ttk.Combobox(pane,textvariable=chosen,state='readonly'); selector.grid(row=7,column=0,columnspan=3,sticky='ew',pady=3)
    def show(result):
        rows.clear(); table.delete(*table.get_children())
        for r in result['recordings']:
            rows[r['recording_id']]=r
            states={'compatible':'Compatibile','possible_discontinuity':'Possibile pausa','unverifiable':'Non verificabile'}
            state=states[r['temporal_status']]
            if r.get('delta_ns') is not None: state+=f" ({r['delta_ns']/1e9:+.2f}s)"
            table.insert('', 'end', iid=r['recording_id'],values=(r['title'],r['started_at_utc'],r['ended_at_estimated_utc'],state))
        details.delete('1.0','end'); details.insert('end',result['note']+'\nIntervalli scoperti stimati: '+json.dumps(result['estimated_gaps'])+'\nSovrapposizioni stimate: '+json.dumps(result['estimated_overlaps']))
    def do(action):
        nonlocal busy
        if busy:return
        try:
            a,b=timestamp(start.get(),zone),timestamp(end.get(),zone)
            if a>=b:raise ValueError('La fine deve seguire l’inizio')
            selected_track=track.get()
        except ValueError as exc: messagebox.showerror('Recorder',str(exc));return
        destination=None
        if action=='extract':
            folder=filedialog.askdirectory(title='Cartella di destinazione');
            if not folder:return
            destination=Path(folder)/('Recorder-'+dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
        busy=True; status.set('Operazione in corso…')
        def worker():
            try:
                with writer(dbpath),opened(dbpath) as db:
                    if action=='sync': sync(db); result=search(db,a,b)
                    elif action=='extract': result=extract(db,a,b,destination,selected_track)
                    else: result=search(db,a,b)
                results.put((result,destination,None))
            except Exception as exc:results.put((None,None,str(exc)))
        threading.Thread(target=worker,daemon=True).start()
    def poll():
        nonlocal busy
        try: result,destination,error=results.get_nowait()
        except queue.Empty: pass
        else:
            busy=False
            if error: status.set(error)
            else:
                show(result); status.set(f"{len(result['recordings'])} registrazioni compatibili con la ricerca stimata")
                if destination:
                    outputs.clear(); outputs.extend(destination/p['audio'] for p in result['exports'] if 'audio'in p)
                    selector['values']=[p.name for p in outputs]
                    chosen.set(outputs[0].name if outputs else '')
                    details.insert('end','\nEsportazione: '+str(destination)+'\n'+json.dumps(result['exports'],ensure_ascii=False,indent=2))
        root.after(200,poll)
    def original():
        selected=table.selection()
        if selected: subprocess.Popen(['xdg-open',rows[selected[0]]['url']])
    def selected_audio():
        return next((p for p in outputs if p.name==chosen.get()),None)
    def listen():
        audio=selected_audio()
        if audio: subprocess.Popen(['xdg-open',str(audio)])
    def read_transcript():
        audio=selected_audio()
        if not audio: return
        text=audio.with_suffix('.txt')
        if not text.exists(): messagebox.showinfo('Trascrizione','Trascrizione non disponibile');return
        details.delete('1.0','end'); details.insert('end',text.read_text() or 'Nessun testo temporizzato nell’intervallo')
    def open_export():
        if outputs: subprocess.Popen(['xdg-open',str(outputs[0].parent)])
    buttons=ttk.Frame(pane); buttons.grid(row=3,column=0,columnspan=4,sticky='w',pady=8)
    for label,callback in [('Cerca',lambda:do('search')),('Sincronizza',lambda:do('sync')),('Estrai',lambda:do('extract')),('Apri originale',original),('Ascolta',listen),('Trascrizione',read_transcript),('Apri esportazione',open_export)]: ttk.Button(buttons,text=label,command=callback).pack(side='left',padx=3)
    ttk.Label(buttons,text='Traccia (indice)').pack(side='left',padx=4); ttk.Spinbox(buttons,from_=0,to=9,textvariable=track,width=3).pack(side='left')
    root.after(200,poll); root.mainloop()
