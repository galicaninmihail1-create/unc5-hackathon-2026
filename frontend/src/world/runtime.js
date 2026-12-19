import * as T from 'three';
import {modeling,vec} from './model.js';
import {worlds,climates} from './places.js';
import {weather} from './weather.js';
import {walkway,crystalField,dottedTrail} from './wayfinding.js';
import {makeParticipants} from './people.js';

const clamp=(v,lo,hi)=>Math.min(hi,Math.max(lo,v));
const zoomLevels=[.70,.82,1,1.22,1.48,1.78,2.14,2.52];

export function startWorld(container,mapId,callbacks,model) {
  const view=container.querySelector('.world-viewport');
  const scene=new T.Scene();
  const climate=climates[mapId];
  const kit=modeling(scene);
  const sculpture=worlds[mapId](kit);
  const walk=walkway(sculpture.activePath,sculpture.berths);
  const people=makeParticipants(kit,scene,sculpture,walk);
  kit.finish();
  const obstacles=kit.staticWorld.children.filter(o=>o.castShadow || o.userData.taskId);
  const crystals=crystalField(scene,walk,obstacles),trail=dottedTrail(scene,walk);
  const effects=weather(scene,mapId,climate,sculpture);
  const sun=new T.DirectionalLight(climate.sun,climate.sunPower);
  const natural=mapId==='observatory'?[-15,31,20]:mapId==='garden'?[-12,41,14]:[-15,25,12];
  sun.position.copy(vec(...natural));sun.target.position.set(sculpture.target[0],sculpture.target[1]-.5,sculpture.target[2]);scene.add(sun,sun.target);
  sun.castShadow=true;
  const phone=matchMedia('(max-width: 860px)').matches;
  const shadowSize=phone?1024:1536;
  sun.shadow.mapSize.set(shadowSize,shadowSize);
  Object.assign(sun.shadow.camera,{left:-23,right:23,top:23,bottom:-22,near:.5,far:65});
  sun.shadow.bias=-.00015;sun.shadow.normalBias=.024;sun.shadow.radius=3;
  const ambient=new T.HemisphereLight(climate.sky,climate.earth,climate.skyPower);
  scene.add(ambient);
  const renderer=new T.WebGLRenderer({antialias:true,alpha:false,powerPreference:'high-performance'});
  renderer.setPixelRatio(Math.min(window.devicePixelRatio,phone?1.50:1.55));
  renderer.shadowMap.enabled=true;
  renderer.shadowMap.type=T.PCFShadowMap;
  renderer.shadowMap.autoUpdate=false;
  renderer.shadowMap.needsUpdate=true;
  renderer.outputColorSpace=T.SRGBColorSpace;
  renderer.toneMapping=T.ACESFilmicToneMapping;
  renderer.toneMappingExposure=mapId==='observatory'?.94:1.05;
  renderer.domElement.setAttribute('aria-hidden','true');
  renderer.domElement.dataset.render='webgl';
  view.appendChild(renderer.domElement);
  container.dataset.webgl='ready';
  container.dataset.participantMoving='false';

  const camera=new T.OrthographicCamera(-1,1,1,-1,.1,180);
  const offset=vec(...sculpture.angle);
  const rest=vec(...sculpture.target);
  const goal={mode:'fit',zoom:1,center:rest.clone()};
  const look=rest.clone(), right=vec(1,0,0), vertical=vec(0,1,0);
  camera.position.copy(rest).add(offset);
  camera.lookAt(rest);
  let frustum=11.2, liveZoom=1, needs=true, shadowNeeds=true, width=0, height=0;
  let playing=false, disposed=false, contextLost=false, returnView=null;
  let lastTime=performance.now(), prev=lastTime, raf=0, reportTimer=0, elapsed=0;
  const reduced=matchMedia('(prefers-reduced-motion: reduce)');
  const raycaster=new T.Raycaster(), point=new T.Vector2(), anchor=new T.Vector3();
  const buttons=()=>[...container.querySelectorAll('[data-map-task]')];
  let choices=[], hot=null, lastDrag=false;
  let slotKey='', markerRevision=1,markerTime=-1;
  function updateTargets() {
    const slots=model.current.slots||{}, sig=JSON.stringify(Object.entries(slots).map(([id,t])=>[id,t.id,t.station]));
    if(sig!==slotKey){slotKey=sig;crystals.sync(slots);choices=crystals.meshes();markerRevision++;markerTime=-1;}
    people.assign(model.current.members||[]);container.dataset.visibleParticipants=String(people.actor.visible?1:0);shadowNeeds=true;needs=true;
  }
  function resize() {
    width=container.clientWidth;
    height=Math.max(container.clientHeight,1);
    const aspect=width/height;
    // Keep the architecture and task targets inside the viewport on phones, where
    // the horizontal limit is the controlling dimension of an orthographic frame.
    const [across,up]=sculpture.fit;
    const clearance=height<420?1.12:1;
    frustum=Math.max(up*clearance,across/Math.max(.15,aspect));
    camera.left=-frustum*aspect;camera.right=frustum*aspect;
    camera.top=frustum;camera.bottom=-frustum;
    camera.updateProjectionMatrix();renderer.setSize(width,height,false);
    needs=true;if(reduced.matches)draw(performance.now());
  }
  function capCenter(p){
    const l=sculpture.limits;
    p.x=clamp(p.x,rest.x-l[0],rest.x+l[0]);
    p.y=clamp(p.y,rest.y-l[1],rest.y+l[1]);
    p.z=clamp(p.z,rest.z-l[2],rest.z+l[2]);
  }
  function publish() {
    container.dataset.camera=goal.mode;
    container.dataset.zoom=goal.zoom;
    callbacks.current.onCamera({zoom:goal.zoom,mode:goal.mode,canReturn:!!returnView});
  }
  function zoom(delta) {
    const i=zoomLevels.reduce((index,x,j)=>Math.abs(x-goal.zoom)<Math.abs(zoomLevels[index]-goal.zoom)?j:index,0);
    goal.zoom=zoomLevels[clamp(i+delta,0,zoomLevels.length-1)];
    needs=true;publish();if(reduced.matches)draw(performance.now());
  }
  function fit() {
    returnView=null;goal.mode='fit';goal.center.copy(rest);goal.zoom=1;needs=true;publish();if(reduced.matches)draw(performance.now());
  }
  function follow(){
    if(returnView){
      const saved=returnView;returnView=null;goal.mode=saved.mode;
      goal.center.copy(saved.center);goal.zoom=saved.zoom;
    }else{
      // Remember the frame on screen, even during a wheel ease/quick repeat.
      // During a just-issued wheel event use the actual camera, not the next target.
      returnView={mode:goal.mode,center:look.clone(),zoom:liveZoom};
      goal.mode='hero';goal.zoom=Math.max(liveZoom,width<600?2.14:1.78);
    }
    needs=true;publish();if(reduced.matches)draw(performance.now());
  }
  function wheel(e){
    if(e.ctrlKey||e.metaKey||!e.cancelable||!Number.isFinite(e.deltaY)||e.deltaY===0||Math.abs(e.deltaX)>Math.abs(e.deltaY))return;
    if(e.target!==view && !view.contains(e.target) && !e.target.closest?.('[data-map-task]'))return;
    const px=e.deltaY*(e.deltaMode===1?16:e.deltaMode===2?height:1);
    // 100px (roughly one mouse notch) changes zoom by just ~7%. Precision
    // touchpad deltas accumulate in log space and obey the same limits.
    const z=clamp(goal.zoom*Math.exp(-clamp(px,-280,280)*.00072),zoomLevels[0],zoomLevels.at(-1));
    e.preventDefault();if(Math.abs(z-goal.zoom)<1e-8)return;
    goal.zoom=z;needs=true;publish();if(reduced.matches)draw(performance.now());
  }
  function pan(dx,dy,immediate=true){
    if(goal.mode!=='free'){goal.center.copy(look);goal.mode='free';publish();}
    right.setFromMatrixColumn(camera.matrixWorld,0);
    vertical.setFromMatrixColumn(camera.matrixWorld,1);
    const factor=2*frustum/(height*liveZoom);
    goal.center.addScaledVector(right,-dx*factor).addScaledVector(vertical,dy*factor);
    capCenter(goal.center);
    if(immediate)look.copy(goal.center);
    needs=true;if(reduced.matches||immediate)draw(performance.now());
  }
  let projSignature='',visibility=new Map();
  function mountMarkers(now,check) {
    // Don't raycast the environment every frame. Recheck when framing settles;
    // a fractional bob must never turn a wall into a clickable HTML plaque.
    const signature=[markerRevision,width,height,liveZoom.toFixed(2),look.x.toFixed(1),look.y.toFixed(1),look.z.toFixed(1)].join('/');
    const recalc=signature!==projSignature&&(check||now-markerTime>220);
    if(recalc){projSignature=signature;markerTime=now;visibility.clear();}
    for(const button of buttons()){
      const id=button.dataset.mapTask;if(!crystals.point(id,anchor)){button.hidden=true;continue;}
      if(!visibility.has(id))visibility.set(id,crystals.visible(id,camera));
      anchor.project(camera);const x=(anchor.x+1)*width*.5,y=(1-anchor.y)*height*.5;
      button.hidden=!(visibility.get(id)&&x>10&&x<width-10&&y>10&&y<height-10&&Math.abs(anchor.z)<=1);
      if(!button.hidden)button.style.transform='translate3d('+x.toFixed(1)+'px,'+y.toFixed(1)+'px,0) translate(-50%,-50%)';
    }
  }
  function draw(now) {
    if(disposed||contextLost||!width||!height)return;
    const frameGap=clamp(now-lastTime,0,140);
    const dt=Math.min(frameGap,85);
    elapsed+=frameGap*.001;lastTime=now;
    const still=reduced.matches;
    const justMoved=model.current.panelOpen?people.pause(elapsed):people.animate(elapsed,still,model.current.previewSpeed||1);
    if(playing!==justMoved||(justMoved&&Math.floor(elapsed*21)!==Math.floor((elapsed-dt*.001)*21)))shadowNeeds=true;
    if (playing!==justMoved){container.dataset.participantMoving=String(justMoved);callbacks.current.onMotion?.(justMoved)}
    if(needs||playing||justMoved) container.dataset.participantElevation=people.actor.position.y.toFixed(2);
    playing=justMoved;
    const {at,to,legs}=people.state();const dots=trail.draw(at,to,playing,legs);
    container.dataset.routeDots=String(dots);container.dataset.routeAt=at.toFixed(4);
    container.dataset.routeTarget=to.toFixed(4);
    if(goal.mode==='hero'){
      goal.center.copy(people.actor.position);
      
      goal.center.y+=1.38;

      if(model.current.panelOpen&&width>850){
        right.setFromMatrixColumn(camera.matrixWorld,0);
        goal.center.addScaledVector(right,2.6);
      }
    }
    const a=still||hot?.active?1:1-Math.exp(-dt*.015);
    look.lerp(goal.center,a);
    liveZoom+=(goal.zoom-liveZoom)*a;
    const easing=look.distanceToSquared(goal.center)>.000007||Math.abs(liveZoom-goal.zoom)>.002;
    if(!easing){look.copy(goal.center);liveZoom=goal.zoom;}
    const moving=needs||easing||playing;
    if(moving||!still) {
      container.dataset.cameraCenter=look.toArray().map(n=>n.toFixed(5)).join(',');container.dataset.cameraZoom=String(liveZoom);
      camera.zoom=liveZoom;camera.updateProjectionMatrix();
      camera.position.copy(look).add(offset);
      camera.lookAt(look);camera.updateMatrixWorld();
      effects.animate(elapsed,still);crystals.tick(elapsed,still);
      if(shadowNeeds){renderer.shadowMap.needsUpdate=true;shadowNeeds=false;}
      renderer.render(scene,camera);
      // No DOM layouts when only rain or water is moving.
      mountMarkers(now,!easing&&!hot?.active);
      if(now>reportTimer){
        container.dataset.drawCalls=String(renderer.info.render.calls);
        container.dataset.triangles=String(renderer.info.render.triangles);
        reportTimer=now+1200;
      }
    }
    needs=easing;
  }
  function loop(now) {
    if(disposed||contextLost)return;
    raf=requestAnimationFrame(loop);
    if(document.hidden){lastTime=now;return;}
    if(now-prev<12)return;
    prev=now;draw(now);
  }
  function motionChange() {
    needs=true;shadowNeeds=true;
    if(reduced.matches){cancelAnimationFrame(raf);raf=0;draw(performance.now());}
    else if(!raf)raf=requestAnimationFrame(loop);
  }
  function down(e) {
    if(hot||!e.isPrimary||(e.pointerType==='mouse'&&e.button!==0))return;
    lastDrag=false;
    hot={id:e.pointerId,x:e.clientX,y:e.clientY,lastX:e.clientX,lastY:e.clientY,active:false};
  }
  function move(e) {
    if(!hot||hot.id!==e.pointerId)return;
    if(e.pointerType==='mouse'&&!(e.buttons&1)){up(e);return;}
    if(!hot.active){
      if(Math.hypot(e.clientX-hot.x,e.clientY-hot.y)<5)return;
      hot.active=true;
      container.dataset.dragging='true';
      renderer.domElement.setPointerCapture(e.pointerId);
    }
    pan(e.clientX-hot.lastX,e.clientY-hot.lastY);
    hot.lastX=e.clientX;hot.lastY=e.clientY;
  }
  function up(e) {
    if(!hot||hot.id!==e.pointerId)return;
    const old=hot;hot=null;
    lastDrag=old.active;container.dataset.dragging='false';
    if(renderer.domElement.hasPointerCapture(e.pointerId))renderer.domElement.releasePointerCapture(e.pointerId);
  }
  function click(e) {
    if(lastDrag){lastDrag=false;return;}
    const r=renderer.domElement.getBoundingClientRect();
    point.set((e.clientX-r.left)/r.width*2-1,-((e.clientY-r.top)/r.height)*2+1);
    raycaster.setFromCamera(point,camera);
    const touch=raycaster.intersectObjects(choices,false)[0];
    if(!touch)return;
    const obstacle=raycaster.intersectObjects(kit.staticWorld.children.filter(o=>o.castShadow || o.userData.taskId),false)[0];
    if(obstacle && obstacle.distance+.03<touch.distance && obstacle.object!==touch.object)return;
    callbacks.current.onTaskSelect(touch.object.userData.taskId);
  }
  function keyboard(e) {
    if(e.target!==view)return;
    const d={ArrowLeft:[35,0],ArrowRight:[-35,0],ArrowUp:[0,35],ArrowDown:[0,-35]}[e.key];
    if(d){e.preventDefault();pan(...d,false);}
    else if(e.key==='Home'){e.preventDefault();fit();}
    else if(e.key==='+'||e.key==='='){e.preventDefault();zoom(1);}
    else if(e.key==='-'){e.preventDefault();zoom(-1);}
  }
  const listeners={pointerdown:down,pointermove:move,pointerup:up,pointercancel:up,lostpointercapture:up,pointerleave:(e)=>{if(hot&&!hot.active)up(e);},click};
  for(const [name,fn] of Object.entries(listeners))renderer.domElement.addEventListener(name,fn);
  container.addEventListener('wheel',wheel,{passive:false});
  view.addEventListener('keydown',keyboard);
  const loss=e=>{
    e.preventDefault();contextLost=true;cancelAnimationFrame(raf);raf=0;
    container.dataset.webgl='lost';callbacks.current.onProblem('Графический контекст потерян. Откройте вкладку заново или продолжите через «Задачи».');
  };
  renderer.domElement.addEventListener('webglcontextlost',loss,false);
  reduced.addEventListener('change',motionChange);
  const observer=new ResizeObserver(resize);observer.observe(container);
  function update() {
    updateTargets();needs=true;
    const m=model.current.motion;
    if(!model.current.panelOpen && m)people.focus({...m,at:walk.resolve(m.at),from:m.from==null?undefined:walk.resolve(m.from)},reduced.matches,elapsed);
    if(reduced.matches)draw(performance.now());
  }
  resize();update();publish();motionChange();
  return {
    actions:{zoom,fit,follow},update,
    dispose(){
      disposed=true;cancelAnimationFrame(raf);observer.disconnect();
      reduced.removeEventListener('change',motionChange);
      container.removeEventListener('wheel',wheel);
      view.removeEventListener('keydown',keyboard);
      for(const [name,fn] of Object.entries(listeners))renderer.domElement.removeEventListener(name,fn);
      renderer.domElement.removeEventListener('webglcontextlost',loss,false);
      if(hot?.id!=null&&renderer.domElement.hasPointerCapture(hot.id))renderer.domElement.releasePointerCapture(hot.id);
      crystals.dispose();trail.dispose();effects.dispose();kit.dispose();sculpture.dispose?.();sun.shadow.dispose();renderer.dispose();renderer.forceContextLoss();renderer.domElement.remove();
      delete container.dataset.webgl;delete container.dataset.dragging;
    },
  };
}
