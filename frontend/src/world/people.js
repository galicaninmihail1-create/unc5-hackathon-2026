import * as T from 'three';
import {person} from './wayfarer.js';

export function makeParticipants(k,scene,stage,walk) {
  // The atlas belongs to the signed-in member. The team overview has no
  // decorative actors and never substitutes another person's work.
  const actor=person(k,0),cast=[actor];actor.mesh.visible=false;scene.add(actor.mesh);
  actor.mesh.position.copy(stage.activePath[0]);actor.mesh.rotation.y=.6;
  const length=walk.length, p=new T.Vector3(), tangent=new T.Vector3(),next=new T.Vector3();
  let at=0,to=0,key=null,memberId=null,running=false,prevTime=null,pace=0,legs=[];
  function neutral(){for(const o of [...actor.legs,...actor.arms])o.rotation.x=0;actor.body.rotation.z=0;actor.body.position.y=0;actor.body.rotation.y=0;actor.body.scale.y=1;}
  function snap(value){at=to=value;walk.sample(at,actor.mesh.position);running=false;legs=[];prevTime=null;neutral();}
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
    to=dest;legs=walk.journey(at,to);running=legs.length>0&&Math.abs(to-at)*length>.055;
    if(!running){snap(to);return;}at=legs[0][0];prevTime=t;
  }
  function animate(t,reduced,speed=1){
    if(!running){
      if(reduced){neutral();return false;}
      // Idle breathing and a small look-around. Feet and their parent stay
      // still even for long waits for a review. No idle walk cycle.
      actor.body.scale.y=1+.009*Math.sin(t*1.65);actor.body.position.y=.007*Math.sin(t*1.65);
      actor.body.rotation.y=.055*Math.sin(t*.43)*Math.sin(t*.31);
      actor.body.rotation.z=.010*Math.sin(t*.63);
      actor.arms.forEach((v,i)=>v.rotation.x=(i?1:-1)*.025*Math.sin(t*.9));
      return false;
    }
    if(reduced){snap(to);return false;}
    const dt=Math.max(0,Math.min(.11,t-(prevTime??t)));prevTime=t;
    let distance=dt*3.2*speed;while(legs.length){
      const [a,b]=legs[0],dir=Math.sign(b-a),gap=Math.abs(b-at)*length;
      if(distance<gap){at+=dir*distance/length;pace+=distance;break;}
      distance-=gap;pace+=gap;legs.shift();at=legs.length?legs[0][0]:to;
    }
    if(!legs.length){snap(to);return false;}
    const [a,b]=legs[0],sign=Math.sign(b-a);walk.sample(at,p);actor.mesh.position.copy(p);
    walk.sample(Math.max(Math.min(a,b),Math.min(Math.max(a,b),at+sign*.16/length)),next);
    tangent.subVectors(next,p);
    if(Math.hypot(tangent.x,tangent.z)>.002){const angle=Math.atan2(tangent.x,tangent.z);
     const turn=Math.atan2(Math.sin(angle-actor.mesh.rotation.y),Math.cos(angle-actor.mesh.rotation.y));
     actor.mesh.rotation.y+=turn*(1-Math.exp(-dt*15));}
    actor.body.scale.y=1;actor.body.rotation.y=0;
    const stride=Math.sin(pace*6.2);actor.body.position.y=.018*Math.abs(stride);actor.body.rotation.z=.021*stride;actor.legs.forEach((v,i)=>v.rotation.x=(i?-1:1)*.39*stride);
    actor.arms.forEach((v,i)=>v.rotation.x=(i?1:-1)*.27*stride);return true;}
  return {actor:actor.mesh,cast,focus,assign,animate,pause:t=>{prevTime=t;return false},state:()=>({at,to,legs})};
}
