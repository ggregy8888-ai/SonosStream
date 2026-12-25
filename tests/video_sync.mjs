{
const fs=await import("node:fs/promises"),vm=await import("node:vm"),assert=(await import("node:assert/strict")).default;
const dir=new URL("../chrome-extension/", import.meta.url);
const [bg,content,popup]=await Promise.all(["background.js","content.js","popup.js"].map(p=>fs.readFile(new URL(p,dir),"utf8")));
const elements={}, handlers={}, nodes=new Set();
let send, tick, frame, draw, now=0, fetches=0, stop=false, closeCount=0;
const st={app:"SonosStreamFixed160",version:"1.6.2",room:"Living",format:"wav",session:"a",generation:1,can_calibrate:true,loopback:true,playing:true,video_delay_enabled:true,video_delay_ms:1290,base_ms:1240,offset_ms:50,calibration:{status:"done"}};
const runtime={getManifest:()=>({version:"1.6.2"}),getURL:p=>"ext/"+p,onMessage:{addListener:fn=>send=fn}};
const msg=(m,sender)=>new Promise(resolve=>send(m,sender,resolve));
const flush=()=>new Promise(resolve=>setImmediate(resolve));
vm.runInNewContext(bg,{chrome:{runtime},AbortSignal,fetch:async(url,opts)=>{fetches++; if(stop)throw Error();return {ok:true,json:async()=>({...st})}}});
const v={readyState:4,isConnected:true,offsetLeft:0,offsetTop:0,videoWidth:1920,videoHeight:1080,offsetWidth:640,offsetHeight:360,getBoundingClientRect:()=>({width:640,height:360}),addEventListener:(k,fn)=>handlers[k]=fn,removeEventListener:k=>delete handlers[k],insertAdjacentElement:(a,b)=>nodes.add(b),requestVideoFrameCallback:fn=>{frame=fn;return 1},cancelVideoFrameCallback:()=>frame=null};
const document={hidden:false,querySelector:()=>v,querySelectorAll:()=>[v],addEventListener:(k,fn)=>handlers[k]=fn,createElement:()=>({style:{},dataset:{},getContext:()=>({drawImage(){}}),insertAdjacentElement:(a,b)=>nodes.add(b),remove(){nodes.delete(this)}})};
vm.runInNewContext(content,{window:{},document,chrome:{runtime:{sendMessage:m=>msg(m,{tab:{id:5},frameId:0})}},getComputedStyle:()=>({zIndex:"auto"}),requestAnimationFrame:fn=>{draw=fn;return 1},cancelAnimationFrame:()=>draw=null,setInterval:fn=>tick=fn,setTimeout:()=>1,clearTimeout(){},performance:{now:()=>now},createImageBitmap:async(v,o)=>({width:o.resizeWidth,height:o.resizeHeight,close:()=>closeCount++})});
await flush();assert.equal(nodes.size,2);
frame(10,{expectedDisplayTime:10});await flush();now=1300;draw(now);assert.equal(closeCount,1);tick();await flush();
const html = await fs.readFile(new URL("popup.html", dir), "utf8");
assert.doesNotMatch(html, /<button|<input|Measure delay/i);
assert.doesNotMatch(bg + popup, /sonos-calibrate|api\/calibrate/);
let refresh;
vm.runInNewContext(popup, {
  document: {getElementById: id => elements[id] ??= {}},
  chrome: {tabs: {query: async () => [{id: 5}]}, runtime: {...runtime, sendMessage: m => msg(m, {url:"ext/popup.html"})}},
  setTimeout(fn) { refresh = fn; }
});
await flush();
assert.equal(elements.version.textContent, "v1.6.2");
assert.equal(elements.status.textContent, "Connected");
assert.equal(elements.room.textContent, "Living");
assert.equal(elements.format.textContent, "WAV");
assert.equal(elements.delay.textContent, "1290 ms");
assert.equal(elements.draw.textContent, "1290 ms");
assert.match(elements.video.textContent, /^Active/);
// Positive changes must retain the drawing surface and buffered frames.
const surface = [...nodes][0];
frame(1310, {expectedDisplayTime:1310});
await flush();
st.video_delay_ms = 3850;
tick(); await flush();
assert.equal([...nodes][0], surface);
assert.equal(closeCount, 1);
await refresh();
assert.equal(elements.video.textContent, "Buffering");
now = 2200;
draw(now);
assert.equal(closeCount, 1);
st.video_delay_ms = 850;
tick(); await flush(); draw(now);
assert.equal(closeCount, 2);
assert.equal([...nodes][0], surface);
tick(); await flush(); await refresh();
assert.equal(elements.delay.textContent, "850 ms");
st.playing = false;
await refresh();
assert.equal(elements.video.textContent, "Off");
assert.equal(elements.delay.textContent, "—");
st.playing = true;
v.seeking=true;handlers.seeking();await flush();assert.equal(nodes.size,0);v.seeking=false;tick();await flush();assert.equal(nodes.size,2);
st.video_delay_ms=0;tick();await flush();assert.equal(nodes.size,0);
st.video_delay_ms=1240;tick();await flush();assert.equal(nodes.size,2);
stop=true;tick();await flush();assert.equal(nodes.size,0);assert.equal(frame,null);assert.equal(draw,null);
await refresh();
assert.equal(elements.status.textContent, "Disconnected");
assert.equal(elements.room.textContent, "—");
console.log("Read-only popup, overlay, seek, zero delay and disconnect passed.");
}

// Focused low-FPS/VFR and overlay-freshness regressions for Fixed 1.6.2.
{
  const fs = await import("node:fs/promises");
  const vm = await import("node:vm");
  const assert = (await import("node:assert/strict")).default;
  const content = await fs.readFile(new URL("../chrome-extension/content.js", import.meta.url), "utf8");
  const handlers = {}, nodes = new Set(), reports = [], captures = [], timers = new Map();
  let drawnAt = null, now = 0, frame = null, draw = null, tick = null, timerId = 0, closeCount = 0;
  const state = {playing: true, video_delay_enabled: true, video_delay_ms: 1000,
    session: "fixed", generation: 1, selected: true};
  const v = {
    readyState: 4, isConnected: true, paused: false, ended: false, seeking: false,
    offsetLeft: 0, offsetTop: 0, videoWidth: 1920, videoHeight: 1080,
    offsetWidth: 640, offsetHeight: 360,
    getBoundingClientRect: () => ({width: 640, height: 360}),
    addEventListener: (key, fn) => handlers[key] = fn,
    removeEventListener: key => delete handlers[key],
    insertAdjacentElement: (where, node) => nodes.add(node),
    requestVideoFrameCallback: fn => { frame = fn; return 1; },
    cancelVideoFrameCallback: () => { frame = null; },
  };
  const document = {
    hidden: false,
    querySelector: () => v,
    querySelectorAll: () => [v],
    addEventListener: (key, fn) => handlers[key] = fn,
    createElement: () => ({
      style: {}, dataset: {}, isConnected: true,
      getContext: () => ({drawImage(bmp) { drawnAt = bmp.capturedAt; }}),
      insertAdjacentElement(where, node) { nodes.add(node); node.isConnected = true; },
      remove() { nodes.delete(this); this.isConnected = false; },
    }),
  };
  const flush = () => new Promise(resolve => setImmediate(resolve));
  const setTimer = (fn, delay) => {
    const id = ++timerId;
    timers.set(id, {fn, at: now + Number(delay || 0)});
    return id;
  };
  const clearTimer = id => timers.delete(id);
  const runDueTimers = () => {
    const due = [...timers.entries()].filter(([, timer]) => timer.at <= now)
      .sort((a, b) => a[1].at - b[1].at);
    for (const [id, timer] of due) {
      timers.delete(id);
      timer.fn();
    }
  };
  vm.runInNewContext(content, {
    window: {innerWidth: 640, innerHeight: 360}, document,
    chrome: {runtime: {sendMessage: async message => { reports.push(message); return {...state}; }}},
    getComputedStyle: () => ({zIndex: "auto", visibility: "visible", opacity: "1"}),
    requestAnimationFrame: fn => { draw = fn; return 1; },
    cancelAnimationFrame: () => { draw = null; },
    setInterval: fn => { tick = fn; return 1; },
    setTimeout: setTimer, clearTimeout: clearTimer,
    performance: {now: () => now},
    createImageBitmap: async (video, options) => {
      const width = options.resizeWidth || video.videoWidth;
      const height = options.resizeHeight || video.videoHeight;
      captures.push({width, height, options});
      return {width, height, capturedAt: now, close: () => closeCount++};
    },
  });
  await flush(); await flush();
  assert.equal(nodes.size, 2);

  async function captureAt(t) {
    now = t;
    const count = captures.length;
    assert.equal(typeof frame, "function");
    frame(t, {expectedDisplayTime: t});
    await flush();
    assert(captures.length > count);
    return captures[captures.length - 1].width;
  }

  async function reset() {
    v.seeking = true;
    handlers.seeking();
    await flush();
    v.seeking = false;
    tick();
    await flush(); await flush();
    captures.length = 0;
    reports.length = 0;
  }

  const initial1Fps = await captureAt(0);
  await captureAt(1000);
  const adapted1Fps = await captureAt(2000);
  draw(2600);
  assert.equal(drawnAt, 1000, "at 1 fps the third frame is not due until 3000 ms");
  draw(2999);
  assert.equal(drawnAt, 1000);
  draw(3000);
  assert.equal(drawnAt, 2000);
  assert(adapted1Fps > initial1Fps, "1 fps must quickly increase the capture resolution");

  await reset();
  const initial5Fps = await captureAt(4000);
  await captureAt(4200);
  const adapted5Fps = await captureAt(4400);
  draw(5350);
  assert.equal(drawnAt, 4200, "5 fps must not lead by half a frame");
  draw(5400);
  assert.equal(drawnAt, 4400);
  assert(adapted5Fps > initial5Fps, "5 fps must quickly increase the capture resolution");

  await reset();
  await captureAt(5000);
  await captureAt(5033);
  await captureAt(5066);
  const normalVfr = await captureAt(5099);
  const outlierVfr = await captureAt(6099);
  assert.equal(outlierVfr, normalVfr, "one VFR outlier must not change the interval estimate");
  assert.equal(await captureAt(6132), normalVfr);

  await reset();
  await captureAt(7000);
  await captureAt(7033);
  await captureAt(8050);
  draw(8050);
  const surface = [...nodes][0];
  assert.equal(surface.style.visibility, "visible");
  tick(); await flush(); await flush();
  assert.equal(reports[reports.length - 1].mode, "rendering");

  const beforePauseRelease = closeCount;
  v.paused = true;
  handlers.pause();
  assert.equal(surface.style.visibility, "visible", "pause release must retain the remaining delay");
  now = 8500;
  runDueTimers();
  draw(now);
  assert.equal(surface.style.visibility, "visible");
  now = 9600;
  runDueTimers();
  draw(now);
  assert.equal(surface.style.visibility, "hidden");
  assert(closeCount > beforePauseRelease, "release must close buffered bitmaps");
  tick(); await flush(); await flush();
  assert.equal(reports[reports.length - 1].mode, "idle");

  v.paused = false;
  handlers.playing();
  tick(); await flush(); await flush();
  await captureAt(10000);
  now = 11100;
  draw(now);
  assert.equal(surface.style.visibility, "visible");
  tick(); await flush(); await flush();
  v.ended = true;
  handlers.ended();
  now = 12300;
  runDueTimers();
  draw(now);
  assert.equal(surface.style.visibility, "hidden");
  tick(); await flush(); await flush();
  assert.equal(reports[reports.length - 1].mode, "idle");
  assert.equal(handlers.stalled, handlers.pause, "stall uses the same timed release path");
  console.log("Fixed low-FPS, VFR, pause/ended release and freshness reporting passed.");
}