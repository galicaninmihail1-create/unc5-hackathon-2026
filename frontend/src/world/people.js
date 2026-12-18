import * as T from 'three';
import {person} from './wayfarer.js';

export function makeParticipants(k,scene,stage,walk) {
  // At most four figures fit the approved scene. No figure is visible without a real membership.
  const cast=[0,1,2,3].map(i=>{const p=person(k,i);p.mesh.visible=false;scene.add(p.mesh);return p;});
  const actor=cast[0], path=stage.activePath, rest=[path[0],...stage.otherPeople.map(v=>new T.Vector3(...v)),new T.Vector3(...stage.lead)];
  cast.forEach(({mesh},i)=>{mesh.position.copy(rest[i]);mesh.rotation.y=.6});
  const length=walk.length, p=new T.Vector3(), tangent=new T.Vector3(),next=new T.Vector3();
  let at=0,to=0,key=null,memberId=null,running=false,prevTime=null,pace=0;
  function neutral(){for(const o of [...actor.legs,...actor.arms])o.rotation.x=0;actor.body.rotation.z=0;actor.body.position.y=0;}
  function snap(value){at=to=value;walk.sample(at,actor.mesh.position);running=false;prevTime=null;neutral();}
  function assign(members){cast.forEach(({mesh},i)=>{const m=members[i];mesh.visible=!!m;mesh.name=m?.display_name||'';});
    if(memberId!==members[0]?.membership_id){memberId=members[0]?.membership_id;key=null;snap(0);}}
  function focus(m,reduced,t){if(!m||!actor.mesh.visible)return;
    const dest=Math.min(1,Math.max(0,Number(m.at)||0));
    if(key===m.key){
      if(Math.abs(to-dest)<.00001)return;
      // Adding unrelated cards may renumber station coordinates. That's not
      // participant work: do not start a spurious journey on a snapshot poll.
      if(!running){snap(dest);return;}
    }
    const first=key===null;key=m.key;
    if(reduced||!m.walk||(first&&m.from==null)){snap(dest);return;}
    if(first)snap(Math.max(0,Math.min(1,m.from)));
    to=dest;running=Math.abs(to-at)*length>.055;
    if(!running){snap(to);return;}prevTime=t;
  }
  function animate(t,reduced){
    if(!running)return false;if(reduced){snap(to);return false;}
    const dt=Math.max(0,Math.min(.11,t-(prevTime??t)));prevTime=t;
    const sign=Math.sign(to-at),delta=Math.min(Math.abs(to-at),(dt*3.2)/length);
    if(!sign){snap(to);return false;}at+=sign*delta;pace+=delta*length;
    walk.sample(at,p);actor.mesh.position.copy(p);
    walk.sample(Math.max(0,Math.min(1,at+sign*.16/length)),next);
    tangent.subVectors(next,p);
    if(Math.hypot(tangent.x,tangent.z)>.002){const angle=Math.atan2(tangent.x,tangent.z);
     const turn=Math.atan2(Math.sin(angle-actor.mesh.rotation.y),Math.cos(angle-actor.mesh.rotation.y));
     actor.mesh.rotation.y+=turn*(1-Math.exp(-dt*15));}
    if(Math.abs(to-at)*length<.009){snap(to);return false;}
    const stride=Math.sin(pace*6.2);actor.body.position.y=.018*Math.abs(stride);actor.body.rotation.z=.021*stride;actor.legs.forEach((v,i)=>v.rotation.x=(i?-1:1)*.39*stride);
    actor.arms.forEach((v,i)=>v.rotation.x=(i?1:-1)*.27*stride);return true;}
  return {actor:actor.mesh,cast,focus,assign,animate,pause:t=>{prevTime=t;return false},state:()=>({at,to})};
}
