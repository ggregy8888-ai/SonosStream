{
const fs=await import("node:fs/promises"),vm=await import("node:vm"),assert=(await import("node:assert/strict")).default;
const dir=new URL("../chrome-extension/", import.meta.url);
const [bg,content,popup]=await Promise.all(["background.js","content.js","popup.js"].map(p=>fs.readFile(new URL(p,dir),"utf8")));
const elements={}, handlers={}, nodes=new Set();
let send, tick, frame, draw, now=0, fetches=0, stop=false, closeCount=0;
const st={app:"SonosStream",version:"1.5",room:"Living",format:"wav",session:"a",generation:1,can_calibrate:true,loopback:true,playing:true,video_delay_enabled:true,video_delay_ms:1290,base_ms:1240,offset_ms:50,calibration:{status:"done"}};
const runtime={getManifest:()=>({version:"1.5"}),getURL:p=>"ext/"+p,onMessage:{addListener:fn=>send=fn}};
const msg=(m,sender)=>new Promise(resolve=>send(m,sender,resolve));
const flush=()=>new Promise(resolve=>setImmediate(resolve));
vm.runInNewContext(bg,{chrome:{runtime},AbortSignal,fetch:async(url,opts)=>{fetches++; if(stop)throw Error();return {ok:true,json:async()=>({...st})}}});
const v={readyState:4,isConnected:true,offsetLeft:0,offsetTop:0,videoWidth:1920,videoHeight:1080,offsetWidth:640,offsetHeight:360,getBoundingClientRect:()=>({width:640,height:360}),addEventListener:(k,fn)=>handlers[k]=fn,removeEventListener:k=>delete handlers[k],insertAdjacentElement:(a,b)=>nodes.add(b),requestVideoFrameCallback:fn=>{frame=fn;return 1},cancelVideoFrameCallback:()=>frame=null};
const document={hidden:false,querySelector:()=>v,querySelectorAll:()=>[v],addEventListener:(k,fn)=>handlers[k]=fn,createElement:()=>({style:{},dataset:{},getContext:()=>({drawImage(){}}),insertAdjacentElement:(a,b)=>nodes.add(b),remove(){nodes.delete(this)}})};
vm.runInNewContext(content,{window:{},document,chrome:{runtime:{sendMessage:m=>msg(m,{tab:{id:5},frameId:0})}},getComputedStyle:()=>({zIndex:"auto"}),requestAnimationFrame:fn=>{draw=fn;return 1},cancelAnimationFrame:()=>draw=null,setInterval:fn=>tick=fn,setTimeout:()=>1,clearTimeout(){},performance:{now:()=>now},createImageBitmap:async(v,o)=>({width:o.resizeWidth,height:o.resizeHeight,close:()=>closeCount++})});
await flush();assert.equal(nodes.size,2);
frame(10,{expectedDisplayTime:10});await flush();now=1300;draw(now);assert.equal(closeCount,1);tick();await flush();
vm.runInNewContext(popup,{document:{getElementById:id=>elements[id]??={addEventListener(){}}},chrome:{tabs:{query:async()=>[{id:5}]},runtime:{...runtime,sendMessage:m=>msg(m,{url:"ext/popup.html"})}},setTimeout(){}});
await flush();assert.match(elements.video.textContent,/1290/);assert.match(elements.status.textContent,/1240/);
v.seeking=true;handlers.seeking();await flush();assert.equal(nodes.size,0);v.seeking=false;tick();await flush();assert.equal(nodes.size,2);
st.video_delay_ms=0;tick();await flush();assert.equal(nodes.size,0);
st.video_delay_ms=1240;tick();await flush();assert.equal(nodes.size,2);
stop=true;tick();await flush();assert.equal(nodes.size,0);assert.equal(frame,null);assert.equal(draw,null);
console.log("Chrome scripts: overlay, draw, measurement + adjustment, seek, zero delay and disconnect passed.");
}