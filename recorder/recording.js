await network.start({urlFilter:'GetRecording',maxDurationMs:30000});
await page.goto(address);
await page.waitForTimeout(2500);
const capture=await network.stop();
const info=capture.exchanges.filter(e=>e.request.url.split('?')[0].endsWith('/GetRecordingInfo') && e.response?.status===200);
if (info.length!==1) return {error:'Registrazione o autenticazione non verificata'};
const p=JSON.parse(info[0].response.body.text);
if (!Array.isArray(p[0]) || p[0][0]!==wanted) return {error:'Identità registrazione non corrispondente'};
if (filename) {
  const audio=new URL(p[3]);
  if (audio.protocol!=='https:' || audio.hostname!=='usercontent.recorder.google.com' || !audio.pathname.startsWith('/download/playback/')) return {error:'Origine audio inattesa'};
  const result=await page.evaluate(async ({url,filename})=>{
    const response=await fetch(url,{credentials:'include'});
    if (!response.ok || !response.headers.get('content-type')?.startsWith('audio/')) return false;
    const blob=await response.blob();
    const anchor=document.createElement('a');
    const object=URL.createObjectURL(blob);
    anchor.href=object; anchor.download=filename;
    document.body.appendChild(anchor); anchor.click(); anchor.remove();
    setTimeout(()=>URL.revokeObjectURL(object),60000);
    return true;
  },{url:audio.href,filename});
  if (!result) return {error:'Download audio non riuscito'};
}
await network.start({urlFilter:'GetTranscription',maxDurationMs:30000});
await page.reload();
await page.waitForTimeout(2500);
const text=await network.stop();
const records=text.exchanges.filter(e=>e.response?.status===200 && e.request.url.split('?')[0].endsWith('/GetTranscription'));
if (records.length!==1 || text.truncatedBodyCount || text.failureCount || text.droppedEntryCount) return {transcript:null};
const request=JSON.parse(records[0].request.body.text);
if (!Array.isArray(request) || ![wanted,address.split('/').at(-1)].includes(request[0])) return {transcript:null};
const raw=JSON.parse(records[0].response.body.text);
return {transcript:raw};
