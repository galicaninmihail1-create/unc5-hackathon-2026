import React,{useEffect,useLayoutEffect,useRef,useState} from 'react';
import Hako from './Hako.jsx';
const clip=(v,l,h)=>Math.max(l,Math.min(v,Math.max(l,h)));
// A captured touch can produce pointerup without a compatibility click after
// a drag. Activate a real short tap here; if a delayed click does arrive,
// discard only that event, never a new pointer gesture or keyboard action.
function consumeCompatibilityClick(x,y){
 let timer;
 const stop=()=>{clearTimeout(timer);document.removeEventListener('click',click,true);document.removeEventListener('pointerdown',stop,true)};
 const click=e=>{if(e.detail>0&&Math.hypot(e.clientX-x,e.clientY-y)<22){e.preventDefault();e.stopImmediatePropagation();stop();}};
 document.addEventListener('click',click,true);document.addEventListener('pointerdown',stop,true);timer=setTimeout(stop,650);
}
export default function DraggableHako({mood,open}){
 const ref=useRef(null),state=useRef({pos:null,drag:null,skip:false,angle:0,velocity:0,target:0,frame:0}),[grab,G]=useState(false);
 const box=()=>{const el=ref.current,area=el.parentElement;return {r:area.getBoundingClientRect(),mx:area.clientWidth-el.offsetWidth-7,my:area.clientHeight-el.offsetHeight-9}};
 const place=(x,y)=>{const s=state.current,{mx,my}=box();s.pos={x:clip(x,7,mx),y:clip(y,13,my)};const el=ref.current;el.style.left=s.pos.x+'px';el.style.top=s.pos.y+'px';};
 // Keep controls usable after a drop (the header is outside this entire area).
 const settle=()=>{const el=ref.current,s=state.current,{r,mx,my}=box(),w=el.offsetWidth,h=el.offsetHeight;
  const blocks=[...el.parentElement.querySelectorAll('.camera-tools,.scope-note,.world-title')].map(b=>b.getBoundingClientRect()).filter(b=>b.width&&b.height).map(b=>({l:b.left-r.left-5,r:b.right-r.left+5,t:b.top-r.top-5,b:b.bottom-r.top+5}));
  const fits=(x,y)=>!blocks.some(b=>x<b.r&&x+w>b.l&&y<b.b&&y+h>b.t);
  if(fits(s.pos.x,s.pos.y))return;
  const xs=[s.pos.x,7,mx,...blocks.flatMap(b=>[b.l-w,b.r])],ys=[s.pos.y,13,my,...blocks.flatMap(b=>[b.t-h,b.b])];
  let best=null,dist=Infinity;for(let x of xs)for(let y of ys){x=clip(x,7,mx);y=clip(y,13,my);const d=(x-s.pos.x)**2+(y-s.pos.y)**2;if(d<dist&&fits(x,y)){best=[x,y];dist=d;}}if(best)place(...best);
 };
 const spring=()=>{const s=state.current;if(s.frame||matchMedia('(prefers-reduced-motion: reduce)').matches)return;
  let before=performance.now();const tick=now=>{const dt=Math.min(.04,(now-before)/1000);before=now;s.velocity+=((s.target-s.angle)*210-s.velocity*22)*dt;s.angle+=s.velocity*dt;s.target*=Math.exp(-dt*7);ref.current?.style.setProperty('--tilt',s.angle.toFixed(2)+'deg');if(Math.abs(s.angle)+Math.abs(s.velocity)+Math.abs(s.target)>.06)s.frame=requestAnimationFrame(tick);else{s.frame=0;s.angle=s.velocity=s.target=0;ref.current?.style.setProperty('--tilt','0deg');}};s.frame=requestAnimationFrame(tick);};
 useLayoutEffect(()=>{const el=ref.current,s=state.current;const sync=()=>{const {mx,my}=box(),small=el.parentElement.clientWidth<600;if(!s.pos)place(mx*(small?.80:.77),my*(small?.68:.67));else place(s.pos.x,s.pos.y);settle();};sync();const ro=new ResizeObserver(sync);ro.observe(el.parentElement);return()=>{ro.disconnect();cancelAnimationFrame(s.frame)}},[]);
 function down(e){if(!e.isPrimary||e.button!==0)return;e.stopPropagation();G(true);const s=state.current;s.skip=false;const {r}=box();s.drag={id:e.pointerId,x:e.clientX,y:e.clientY,last:e.clientX,time:e.timeStamp,dx:e.clientX-r.left-s.pos.x,dy:e.clientY-r.top-s.pos.y,moved:false};e.currentTarget.setPointerCapture(e.pointerId);}
 function move(e){const s=state.current,d=s.drag;if(!d||d.id!==e.pointerId)return;if(!d.moved&&Math.hypot(e.clientX-d.x,e.clientY-d.y)<5)return;
  e.stopPropagation();if(!d.moved){d.moved=true;G(true);}const {r}=box();place(e.clientX-r.left-d.dx,e.clientY-r.top-d.dy);
  s.target=clip(-(e.clientX-d.last)*15/Math.max(8,e.timeStamp-d.time),-19,19);d.last=e.clientX;d.time=e.timeStamp;spring();}
 function up(e){const s=state.current,d=s.drag;if(!d||d.id!==e.pointerId)return;e.stopPropagation();s.drag=null;s.skip=d.moved||e.type==='pointercancel';G(false);s.target=0;spring();if(d.moved)settle();if(e.currentTarget.hasPointerCapture(e.pointerId))e.currentTarget.releasePointerCapture(e.pointerId);
  if(e.type==='pointerup'&&e.pointerType==='touch'&&!d.moved){e.preventDefault();s.skip=true;consumeCompatibilityClick(e.clientX,e.clientY);open();}}
 function key(e){const delta={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}[e.key];if(!delta)return;e.preventDefault();e.stopPropagation();const s=state.current,step=e.shiftKey?40:14;place(s.pos.x+delta[0]*step,s.pos.y+delta[1]*step);s.target=-delta[0]*10;spring();settle();}
 return <button type="button" ref={ref} className="hako-companion companion-live draggable-hako" data-grabbed={grab} aria-label="Открыть Hako" title="Открыть Hako · перетащите или двигайте стрелками" aria-description="Перетащите по карте или переместите стрелками. Enter открывает журнал."
 onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up} onLostPointerCapture={up} onKeyDown={key} onClick={e=>{if(e.detail!==0&&state.current.skip){state.current.skip=false;e.preventDefault();return;}open();}}><span className="hako-swing"><span className="hako-hop"><Hako mood={grab?'grabbed':mood}/></span></span></button>;
}
