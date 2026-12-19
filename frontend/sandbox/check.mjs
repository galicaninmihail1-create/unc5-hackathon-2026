import assert from 'node:assert/strict';import {Scene,Vector3} from 'three';import {modeling} from '../src/world/model.js';import {worlds} from '../src/world/places.js';import {walkway} from '../src/world/wayfinding.js';import {makeParticipants} from '../src/world/people.js';
let pairs=0;for(const [id,build] of Object.entries(worlds)){const sc=new Scene(),k=modeling(sc),stage=build(k),walk=walkway(stage.activePath,stage.berths),p=makeParticipants(k,sc,stage,walk);
 p.assign([{membership_id:'owner',display_name:'Один'},{membership_id:'other',display_name:'Другой'}]);assert.equal(p.cast.filter(x=>x.mesh.visible).length,1);let tick=0,key=0;
 const send=(i,which)=>p.focus({key:++key,at:walk.resolve(i),walk:which},false,tick);
 const finish=(target)=>{let frames=0;for(;frames<4000;frames++){const prev=p.actor.position.clone();tick+=1/60;const moving=p.animate(tick,false);assert.ok(Math.hypot(p.actor.position.x-prev.x,p.actor.position.z-prev.z)<.061,id+' horizontal teleport');if(!moving)break;}assert.ok(frames<4000);assert.ok(p.actor.position.distanceTo(walk.sample(walk.resolve(target),new Vector3()))<.001);};
 for(let a=1;a<=4;a++)for(let b=1;b<=4;b++)if(a!==b){send(a,false);send(b,true);finish(b);pairs++;}
 for(let dest=1;dest<=4;dest++){send(1,false);send(4,true);for(let i=0;i<120;i++){tick+=1/60;p.animate(tick,false)}send(dest,true);finish(dest);}
 const fixed=p.actor.position.clone();for(let i=0;i<200;i++){tick+=.02;p.animate(tick,false);assert.ok(fixed.distanceTo(p.actor.position)<1e-8);}
 p.focus({key:++key,at:walk.resolve(1),walk:true},true,tick);assert.ok(p.actor.position.distanceTo(walk.stations[0].feet)<.001);p.animate(tick,true);assert.equal(p.actor.children[0].rotation.z,0);
 console.log(id+' · 12 directed paths, 4 mid-route retargets, current member only, no idle drift, reduced motion OK');
}console.log(pairs+' directed routes');
