// Inspect only the bounded initial MP4 range, never the entire media body.
await network.start({urlFilter:'GetRecordingInfo',maxDurationMs:30000});
await page.goto(address);
await page.waitForTimeout(2500);
const capture=await network.stop();
const info=capture.exchanges.filter(e=>e.request.url.split('?')[0].endsWith('/GetRecordingInfo') && e.response?.status===200);
if (info.length!==1) return {error:'Registrazione o autenticazione non verificata'};
const p=JSON.parse(info[0].response.body.text);
if (!Array.isArray(p[0]) || p[0][0]!==wanted) return {error:'Identità registrazione non corrispondente'};
const audio=new URL(p[3]);
if (audio.protocol!=='https:' || audio.hostname!=='usercontent.recorder.google.com' || !audio.pathname.startsWith('/download/playback/')) return {error:'Origine audio inattesa'};
return await page.evaluate(async url=>{
  const r=await fetch(url,{headers:{Range:'bytes=0-4095'},credentials:'include'});
  if (r.status!==206) {await r.body?.cancel(); return {available:false,status:r.status};}
  // Read only 4 KiB even if the response misbehaves.
  const reader=r.body.getReader(), data=new Uint8Array(4096);
  let received=0;
  try {
    while (received<data.length) {
      const {done,value}=await reader.read();
      if(done) break;
      const n=Math.min(value.length,data.length-received);
      data.set(value.subarray(0,n),received);received+=n;
    }
  } finally {await reader.cancel();}
  const v=new DataView(data.buffer,0,received);
  const type=i=>String.fromCharCode(...data.slice(i+4,i+8));
  for(let i=0;i+8<=received;) {
    let n=v.getUint32(i);
    if (n<8) break;
    if (type(i)==='moov') {
      let j=i+8;
      if (j+40>received || type(j)!=='mvhd') break;
      const version=v.getUint8(j+8);
      if (version!==0 && version!==1) break;
      const creation=version===0?v.getUint32(j+12):Number(v.getBigUint64(j+12));
      const scale=version===0?v.getUint32(j+20):v.getUint32(j+28);
      const duration=version===0?v.getUint32(j+24):Number(v.getBigUint64(j+32));
      if(!Number.isSafeInteger(creation)||!Number.isSafeInteger(duration)||creation<2082844800||!scale||duration===4294967295) break;
      return {available:true,creation,scale,duration,bytes:received};
    }
    i+=n;
  }
  return {available:false,status:206};
},audio.href);
