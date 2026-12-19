import * as T from 'three';
const clamp=n=>Math.max(0,Math.min(1,n));
// Parametrize by horizontal distance. A riser has no run of its own: climb
// across the tread instead of spending several frames marching vertically.
export function walkway(raw,berths){
 const path=[];
 for(const point of raw){
  const prev=path.at(-1),v=point.clone();
  if(prev&&Math.hypot(v.x-prev.x,v.z-prev.z)<.001){prev.y=Math.max(v.y,prev.y);continue;}
  path.push(v);
 }
 const cumulative=[0];
 for(let i=1;i<path.length;i++)cumulative.push(cumulative[i-1]+Math.hypot(path[i].x-path[i-1].x,path[i].z-path[i-1].z));
 const length=cumulative.at(-1)||1;
 function sample(f,out){
  const z=clamp(f)*length;let i=1;
  while(i<path.length-1&&cumulative[i]<z)i++;
  out.lerpVectors(path[i-1],path[i],(z-cumulative[i-1])/(cumulative[i]-cumulative[i-1]||1));
  const sole=raw.sole;if(sole){
   // Compact elevation profile, derived offline from this route’s floor meshes.
   // Short linear ramps keep the soles on actual treads without vertical pacing.
   const u=clamp(f);let lo=0,hi=sole.length-1;
   while(hi-lo>1){let mid=(lo+hi)>>1;if(sole[mid][0]<=u)lo=mid;else hi=mid;}
   const l=sole[lo],r=sole[hi];out.y=l[1]+(r[1]-l[1])*(u-l[0])/(r[0]-l[0]||1);
  }return out;
 }
 // A real path knot is shared with the stand position; no nearest-percentile
 // interpolation can place a waiting actor on a stair, wall, roof or rail.
 const stations=berths.map(({feet,gem})=>{
  const i=path.findIndex(v=>Math.hypot(v.x-feet.x,v.z-feet.z)<.001 && Math.abs(v.y-feet.y)<.03);
  if(i<0)throw new Error('Station needs a flat route knot');return {feet,gem,at:cumulative[i]/length};
 });
 // The authored polyline visits both sides of a fork for floor baking. Equal
 // 3-D knots are real junctions, not extra miles to walk. Split the current
 // edge as well so a retarget mid-flight starts precisely under the walker.
 const fractions=cumulative.map(x=>x/length),junctions=new Map();
 path.forEach((v,i)=>{const k=[v.x,v.y,v.z].map(x=>Math.round(x*1000)).join('/');if(!junctions.has(k))junctions.set(k,[]);junctions.get(k).push(fractions[i]);});
 function journey(from,to){
   if(Math.abs(from-to)<1e-8)return [];
   const f=[...new Set([...fractions,from,to])].sort((a,b)=>a-b),index=new Map(f.map((v,i)=>[v,i])),edges=f.map(()=>[]);
   const link=(i,j,c,jump=false)=>{edges[i].push([j,c,jump]);edges[j].push([i,c,jump]);};
   for(let i=1;i<f.length;i++)link(i-1,i,f[i]-f[i-1]);
   for(const a of junctions.values())for(let j=1;j<a.length;j++)link(index.get(a[0]),index.get(a[j]),0,true);
   const costs=f.map(()=>Infinity),prev=[],done=new Set(),end=index.get(to);costs[index.get(from)]=0;
   while(true){let i=-1;for(let j=0;j<f.length;j++)if(!done.has(j)&&(i<0||costs[j]<costs[i]))i=j;
     if(i<0||i===end)break;done.add(i);
     for(const [j,c,jump] of edges[i])if(costs[i]+c<costs[j]-1e-12){costs[j]=costs[i]+c;prev[j]=[i,jump];}
   }
   const steps=[];for(let j=end;prev[j];){const [i,jump]=prev[j];if(!jump)steps.push([f[i],f[j]]);j=i;}
   const legs=[];for(const [a,b] of steps.reverse()){const last=legs.at(-1);if(last&&Math.abs(last[1]-a)<1e-8&&Math.sign(last[1]-last[0])===Math.sign(b-a))last[1]=b;else legs.push([a,b]);}
   return legs;
 }
 return {path,length,sample,stations,journey,resolve:id=>stations[id-1]?.at??0};
}
function glowTexture(){
 const c=document.createElement('canvas');c.width=c.height=64;const ctx=c.getContext('2d'),g=ctx.createRadialGradient(32,32,1,32,32,32);g.addColorStop(0,'rgba(118,235,255,.72)');g.addColorStop(.28,'rgba(94,219,255,.28)');g.addColorStop(.65,'rgba(72,200,248,.09)');g.addColorStop(1,'rgba(72,200,248,0)');ctx.fillStyle=g;ctx.fillRect(0,0,64,64);const tex=new T.CanvasTexture(c);tex.colorSpace=T.SRGBColorSpace;return tex;
}
export function crystalField(scene,walk,staticMeshes){
 const geo=new T.OctahedronGeometry(1,0),faceColors=['#78ebff','#45c4ee','#2586be','#bff8ff','#2fa4d1','#217ba8','#49b3d9','#81e0f6'];
 const pal=[],v=new T.Color();for(let i=0;i<8;i++){v.set(faceColors[i]);for(let j=0;j<3;j++)pal.push(v.r,v.g,v.b);}
 geo.setAttribute('color',new T.Float32BufferAttribute(pal,3));
 const mat=new T.MeshStandardMaterial({vertexColors:true,flatShading:true,roughness:.27,metalness:.16,emissive:0x26b6e4,emissiveIntensity:.31});
 const tex=glowTexture(),glowMat=new T.SpriteMaterial({map:tex,color:0xbbf6ff,depthTest:true,depthWrite:false,transparent:true,opacity:.65});
 const beams=new Map(),tmp=new T.Vector3(),ray=new T.Raycaster(),direction=new T.Vector3(),camPos=new T.Vector3();
 function sync(slots){
  for(const [key,r] of beams)if(!slots[key]){scene.remove(r.group);beams.delete(key);}
  Object.entries(slots).forEach(([key,s],i)=>{
   let r=beams.get(key);
   if(!r){const group=new T.Group(),gem=new T.Mesh(geo,mat),glow=new T.Sprite(glowMat);gem.scale.set(.36,.64,.36);gem.rotation.y=.56;gem.userData.taskId=key;glow.scale.set(1.7,1.7,1);
    // Unshadowed, short falloff: nearby steps catch a cyan glint without
    // lighting the entire stage or paying for extra shadow maps.
    const light=new T.PointLight(0x66e4ff,1.35,1.9,2);light.position.y=-.32;
    group.add(glow,gem,light);group.name='Кристалл задачи';scene.add(group);r={group,gem,phase:i*2.09,base:new T.Vector3()};beams.set(key,r);}
   const berth=walk.stations[s.station-1];if(!berth)return;r.base.copy(berth.gem);r.base.y+=1.02; r.group.position.copy(r.base);
  });
 }
 function tick(t,still){for(const r of beams.values()){r.group.position.y=r.base.y+(still?0:.105*Math.sin(t*1.65+r.phase));r.gem.rotation.y=.56+(still?0:(t*.29+r.phase)%(2*Math.PI));}}
 // Orthographic rays are parallel (the eye is not the common origin).
 function visible(key,camera){const r=beams.get(key);if(!r)return false;camera.getWorldDirection(direction);camPos.copy(r.group.position).addScaledVector(direction,-95);ray.set(camPos,direction);ray.far=94.78;return !ray.intersectObjects(staticMeshes,false).length;}
 return {sync,tick,visible,point:(key,out)=>beams.has(key)?out.copy(beams.get(key).base):null,meshes:()=>[...beams.values()].map(x=>x.gem),dispose(){for(const r of beams.values())scene.remove(r.group);geo.dispose();mat.dispose();glowMat.dispose();tex.dispose();}};
}
export function dottedTrail(scene,route){
 const geometry=new T.SphereGeometry(.072,8,5),material=new T.MeshBasicMaterial({color:0x30bccf,depthTest:true,depthWrite:true});
 const max=Math.ceil(route.length/.30)+2,mesh=new T.InstancedMesh(geometry,material,max),p=new T.Vector3(),matrix=new T.Matrix4();mesh.name='Маршрут участника';mesh.count=0;mesh.visible=false;mesh.frustumCulled=false;scene.add(mesh);
 let lastKey='';
 function draw(from,to,moving,legs=[[from,to]]){
  if(!moving){mesh.visible=false;mesh.count=0;lastKey='';return 0;}
  const spans=legs.map(([a,b],i)=>[i===0?from:a,b]);
  const key=spans.map(([a,b])=>Math.floor(a*route.length/.16)+':'+b).join('/');if(key===lastKey)return mesh.count;lastKey=key;let n=0;
  for(const [from,to] of spans){
    const dir=Math.sign(to-from),a=from*route.length,b=to*route.length,spacing=.34;
    if(!dir)continue;
    let d=dir>0?Math.ceil((a+.14)/spacing)*spacing:Math.floor((a-.14)/spacing)*spacing;
    while(n<max&&(dir>0?d<=b:d>=b)){route.sample(d/route.length,p);matrix.makeScale(1,.75,1);matrix.setPosition(p.x,p.y+.075,p.z);mesh.setMatrixAt(n++,matrix);d+=dir*spacing;}
  }
  mesh.count=n;mesh.visible=n>0;mesh.instanceMatrix.needsUpdate=true;return n;
 }
 return {draw,dispose(){scene.remove(mesh);mesh.dispose();geometry.dispose();material.dispose();}};
}
