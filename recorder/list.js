// Observe the web app's own list requests while using its visible pagination.
await network.start({urlFilter: 'GetRecordingList', maxDurationMs: 180000});
await page.goto('https://recorder.google.com/');
await page.waitForTimeout(2500);
let idle = 0;
for (let n=0; n<250; n++) {
  const status = await network.status();
  if (state.headPages && status.responseCount >= state.headPages && !status.pendingCount) break;
  const before = status.responseCount;
  const found = await page.evaluate(() => {
    const containers = [];
    function walk(root) {
      for (const e of root.querySelectorAll('*')) {
        if (e.tagName === 'DIV' && e.className === 'container' && e.scrollHeight > e.clientHeight+30 && ['auto','scroll'].includes(getComputedStyle(e).overflowY)) containers.push(e);
        if (e.shadowRoot) walk(e.shadowRoot);
      }
    }
    walk(document);
    if (containers.length === 1) containers[0].scrollTop=containers[0].scrollHeight;
    return containers.length;
  });
  await page.waitForTimeout(1000);
  const button = page.getByRole('button',{name:'Load more',exact:true});
  if ((await network.status()).responseCount===before && await button.count() === 1 && await button.isVisible()) {
    try { await button.click(); } catch (_) { /* A scroll can cover or remove the button; inspect progress below. */ }
  }
  for (let j=0;j<12;j++) {
    const current=await network.status();
    if (current.responseCount>before && !current.pendingCount) break;
    await page.waitForTimeout(250);
  }
  const current=await network.status();
  idle = current.responseCount===before && !current.pendingCount ? idle+1 : 0;
  if (idle>=2 || found>1) break;
}
const capture=await network.stop();
if (capture.failureCount || capture.truncatedBodyCount || capture.droppedEntryCount || !capture.exchanges.length) return {error:'Sessione o acquisizione elenco non disponibile'};
const pages=[];
for (const exchange of capture.exchanges) {
  if (exchange.response?.status!==200 || exchange.request?.method!=='POST') return {error:'Risposta elenco non valida'};
  const q=JSON.parse(exchange.request.body.text), p=JSON.parse(exchange.response.body.text);
  if (!Array.isArray(p[0]) || q[2]) return {error:'Formato elenco non riconosciuto'};
  pages.push({cursor:q[0],size:q[1],more:p[1],items:p[0].map(m=>[m[0],m[1],m[2],m[3],m[13]||m[0]])});
}
return {pages};
