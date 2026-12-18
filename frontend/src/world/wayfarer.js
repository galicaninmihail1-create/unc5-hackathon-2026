import * as T from 'three';

// "Scribes": paper-fold mantles, a pale unmarked porcelain mask and a
// wind-fold hood. These original meshes are constructed from closed rings;
// no sprites, scaled intersecting hats or separate floating boot pair.
const styles=[
 {coat:0xb65a49,hood:0xa94e42,hem:0xebbb86,pin:0xe9bc77,boots:0x493f47,tip:-.08},
 {coat:0x538488,hood:0x426e77,hem:0xc2d1af,pin:0xe8c27f,boots:0x354552,tip:.13},
 {coat:0x85749d,hood:0x70618d,hem:0xd9bfbd,pin:0xe2be83,boots:0x403f54,tip:-.16},
 {coat:0xb3824b,hood:0x936741,hem:0xe5ca9d,pin:0xcee1d6,boots:0x544943,tip:.04}
];
// Ring order is bottom to top, face direction +Z. One shared vertex per
// corner; a hard crease is an intentional cloth fold, not an open seam.
function shell(rings,n,phase=0){
 const pts=[],ix=[];
 for(const [y,rx,rz,x,z,tilt=0] of rings){
  for(let i=0;i<n;i++){const a=i*2*Math.PI/n+phase;
   pts.push(x+rx*Math.sin(a),y+tilt*Math.cos(a+.46),z+rz*Math.cos(a));}
 }
 for(let r=1;r<rings.length;r++)for(let i=0;i<n;i++){
  const a=(r-1)*n+i,b=(r-1)*n+(i+1)%n,c=b+n,d=a+n;ix.push(a,b,d,b,c,d);
 }
 const top=(rings.length-1)*n;
 for(let i=1;i<n-1;i++){ix.push(0,i+1,i);ix.push(top,top+i,top+i+1);}
 const g=new T.BufferGeometry();g.setAttribute('position',new T.Float32BufferAttribute(pts,3));g.setIndex(ix);g.computeVertexNormals();return g;
}
export function person(k,index){
 const s=styles[index],g=new T.Group(),body=new T.Group();g.add(body);
 g.name='Участник';g.userData.kind='participant';
 g.scale.setScalar([.98,1,.985,1.015][index]);const opts={group:body};
 function piece(id,rings,n,c){const geo=k.geometry('scribe-'+id,id==='hood'?index:0,()=>shell(rings,n,Math.PI/n));
   return k.put(geo,k.material(c),[0,0,0],[1,1,1],[0,0,0],opts);}
 // Bell mantle sweeps backwards, exposing two separate grounded shins.
 piece('mantle',[[.435,.347,.265,0,-.015,.034],[.538,.326,.237,0,-.014,.018],[.88,.213,.171,0,-.018],[1.00,.139,.118,0,-.015]],10,s.coat);
 piece('woven-hem',[[.441,.348,.267,0,-.015,.034],[.471,.345,.264,0,-.015,.032]],10,s.hem);
 // A drawn-up scarf continues into the hood; its tail curls off-centre
 // in profile, leaving one powerful asymmetric outline at field scale.
 piece('hood',[[.932,.145,.145,0,-.012],[1.012,.195,.176,0,.002],[1.165,.212,.181,0,0],[1.276,.179,.159,s.tip*.12,-.043],[1.377,.119,.105,s.tip*.45,-.124],[1.442,.052,.050,s.tip*.84,-.235],[1.457,.006,.008,s.tip,-.303]],12,s.hood);
 k.bead(0,1.133,.128,.145,.170,.066,0x4c494d,opts);
 k.bead(0,1.134,.150,.128,.152,.059,0xf3e7d0,opts);
 k.bead(-.077,.947,.129,.036,.035,.024,s.pin,opts);
 // A small fold on the back reads when the walker turns away.
 const seam=k.geometry('scribe-back-seam',0,()=>new T.CapsuleGeometry(.010,.245,2,5));
 k.put(seam,k.material(s.hem),[.002,.689,-.197],[1,1,1],[-.18,0,0],opts);
 const legs=[-.111,.111].map(x=>{
   const hip=new T.Group();hip.position.set(x,.465,0);g.add(hip);
   const sh=k.geometry('scribe-shin',1,()=>new T.CylinderGeometry(.040,.034,.370,7));
   k.put(sh,k.material(s.boots),[0,-.217,0],[1,1,1],[0,0,0],{group:hip});
   k.bead(0,-.407,.026,.043,.058,.081,s.boots,{group:hip});return hip;
 });
 const arms=[-1,1].map(side=>{const shoulder=new T.Group();shoulder.position.set(side*.168,.899,.018);g.add(shoulder);
   shoulder.rotation.z=side*.16;
   // Hands stay at the mantle edge; no spherical floating joints.
   const sleeve=k.geometry('scribe-sleeve',1,()=>new T.CapsuleGeometry(.043,.16,2,7));
   k.put(sleeve,k.material(s.coat),[side*.009,-.107,.023],[1,1,1],[-.13,0,0],{group:shoulder});
   k.bead(side*.011,-.223,.049,.036,.047,.034,0xe5d6be,{group:shoulder});return shoulder;
 });
 return {mesh:g,body,legs,arms};
}
