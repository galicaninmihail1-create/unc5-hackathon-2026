import {castleLandings} from './landings.js';
import * as T from 'three';
import {vec} from './model.js';
import {pillar,lane,crenels} from './masonry.js';

const ash=[0x789695,0xb5c6ba,0xa3b7aa];
const shale=[0x4f7476,0x8ba8a2,0x708e8c];
const linen=[0x94aca1,0xd1d4b8,0xbbc6b0];
const slate=0x729590;

export function observatory(k) {
  const {box,slab,octagon,arch,railing,cypress,planter,lantern,rock}=k;
  const joins={};
  const segment=(kind,id,a,b,w,mat,options)=>lane(k,joins,kind,id,a,b,w,mat,options);
  const bastions=[
    [-10.32,3.64,3.48,3.44,10.0,0x829f98],[9.35,3.64,4.02,3.57,11.08,0x82a39c],
    [-10.30,-5.85,3.12,3.62,11.18,0x6b9591],[9.56,-5.85,3.43,3.93,12.98,0x7e9b97],
  ];
  // Interlocking square ledges give the castle its broad, ground-connected
  // silhouette. Each ledge has a wider cut rock base, not an isolated peg.
  const foundation=[
    [-8.6,1.74,-1.8,3.66,7.4,8.5,0x648a88],[-4.2,-2.86,-2.08,4.03,9.4,8.2,0x6a918d],
    [5.3,.65,-1.96,4.42,9.9,10.4,0x789b94],[9.64,-3.87,-1.84,4.84,5.2,6.16,0x6d908e],
  ];
  for(let i=0;i<foundation.length;i++){
    const [x,z,b,y,w,d,c]=foundation[i];pillar(k,x,z,b,y,w,d,c,{style:i%2,angle:(i-1)*.071,foot:true});
  }
  for(const [x,z,b,t,w,d,c] of [[-13.1,3.93,-.55,2.86,1.61,2.19,0x8aa59b],[-11.53,7.35,-.67,1.61,2.64,1.6,0x8aa99e],[12.15,4.20,-.81,2.97,2.31,2.48,0x668b88],[13.0,-1.48,-.93,4.9,1.51,1.65,0x779b92],[12.6,-5.2,-1.7,5.82,2.14,2.51,0x6a938c],[-13.12,-5.25,-1.89,5.2,2.47,1.67,0x7e9d99]])
    pillar(k,x,z,b,t,w,d,c,{style:1,angle:.089});
  octagon(-.46,-1.05,1.25,4.45,22.75,15.75,ash,.105);
  // Square door sill and the outside moat walk. The drawbridge has a single
  // level port: there is no circular landing, skewed truss, or exposed stub.
  slab(-4.72,7.6675,1.2,4.45,2.58,1.685,ash,false);
  octagon(-4.72,11.61,-.71,2.42,4.21,2.24,shale,.105);
  slab(-4.72,10.68,1.85,2.42,2.02,.55,linen,false);
  const moat=segment('stairs','moat-stair',[-4.72,2.42,10.405],[-4.72,4.45,8.51],1.91,linen,{steps:10});
  // The outer spur is a raised causeway with a flat viewing platform.
  const buttress=[[-6.14,8.55],[-3.32,8.55],[-9.44,5.66],[8.68,5.65]];
  for(const [x,z] of buttress)pillar(k,x,z,-1.55,4.44,1.69,1.95,0x789990,{style:0,angle:.04});
  slab(-4.72,11.14,1.80,2.42,3.16,1.28,shale,false);

  function curtain(x1,x2,z,base=4.45,top=7.19){
    const w=x2-x1,x=(x1+x2)/2;
    slab(x,z,base,top,w,1.22,shale);
    box(x,top+.11,z,w+.12,.22,1.42,0xa9bfb0);
    crenels(k,'x',x1,x2,z+.47,top+.22,.38,0xb8c8b5);
  }
  function curtainSide(z1,z2,x,base=4.45,top=7.54){
    const d=z2-z1,z=(z1+z2)/2;
    slab(x,z,base,top,1.16,d,shale);
    box(x,top+.10,z,1.38,.20,d+.08,0xa9bfb0);
    crenels(k,'z',z1,z2,x+.40,top+.20,.39,0xb8c8b5);
  }
  curtain(-10.1,-6.46,5.36);
  curtain(-2.98,9.66,5.36);
  curtain(-10.00,9.47,-6.65,4.45,8.08);
  curtainSide(-6.39,5.28,-10.2);
  curtainSide(-6.2,5.24,9.41);
  arch(-4.72,4.45,5.36,3.66,4.21,1.57,0xa1b9a9,0xc8cfb6);
  slab(-4.72,5.36,8.44,8.86,3.91,1.81,linen,false);
  crenels(k,'x',-6.58,-2.86,5.94,8.86,.36,0xc9d0b8,1);
  // Gate jambs, lower masonry seams and warm alcoves are placed at facets,
  // not at arbitrary depth in front of or beneath an adjacent face.
  for(const x of [-6.43,-3.02]) {
    pillar(k,x,5.84,1.27,7.39,.94,1.11,0x8aa59a,{style:0,foot:false});
    box(x,6.88,6.31,.96,.23,1.06,0xa8c0ae);
  }
  function flank(x,z,w,d,top,c,near){
    slab(x,z,4.45,top-.64,w,d,[c,0xa8bcb1,0x8ba79f]);
    slab(x,z,top-.64,top-.42,w+.30,d+.30,linen,false);
    slab(x,z,top-.42,top-.18,w+.18,d+.18,ash,false);
    crenels(k,'x',x-w*.47,x+w*.47,z+d*.45,top-.18,.43,0xb9c9b6,near?1:0);
    crenels(k,'x',x-w*.43,x+w*.43,z-d*.45,top-.18,.39,0xb9c9b6);
    crenels(k,'z',z-d*.31,z+d*.31,x+w*.45,top-.18,.38,0xb9c9b6);
    crenels(k,'z',z-d*.31,z+d*.31,x-w*.45,top-.18,.38,0xb9c9b6);
    for(const j of [-1,1]){
      box(x+j*w*.41,(4.45+top-.64)/2,z+d*.5+.061,.36,top-.64-4.45,.19,0x95afa5);
      box(x+j*w*.40,top-1.14,z+d*.5+.107,.43,.16,.22,0xb3c7b6);
    }
  }
  bastions.forEach(([x,z,w,d,y,c],i)=>flank(x,z,w,d,y,c,i<2));

  // Lower gatecourt: enough open room for the character to turn and pass the
  // actual opening. A separate flight has a wide, square landing in the ward.
  box(-4.72,4.445,4.67,1.81,.021,4.11,linen[1],0,{cast:false});
  slab(-1.24,-.38,4.45,6.82,14.05,5.19,ash);
  slab(-.54,-4.14,4.45,9.72,13.88,3.05,ash);
  const entry=[-4.72,4.45,4.3],top=[-4.72,6.82,2.215],stop=[-4.72,6.82,1.70];
  const walk=segment('stairs','ward-stair',entry,top,1.75,linen,{steps:11});
  const keepFlight=segment('stairs','keep-east-stair',[4.48,6.82,-.425],[4.48,9.72,-2.615],1.42,ash,{steps:13});
  const westFlight=segment('stairs','keep-west-stair',[-6.61,6.82,-.425],[-6.61,9.72,-2.615],1.30,ash,{steps:13});
  for(const [x,z,w] of [[-6.55,1.94,1.73],[-.68,1.94,1.45],[2.48,1.94,1.36]])planter(x,6.82,z,w,0x82a28a);
  for(const [x,y,z] of [[-6.62,4.45,6.13],[-3.38,4.45,6.78],[-5.87,4.45,4.68],[-6.90,6.82,1.15],[1.43,6.82,1.58],[4.8,9.72,-3.36],[-7.66,9.72,-3.39],[7.94,4.45,.92]])
    lantern(x,y,z,1.01);
  for(const [x,y,z,h] of [[-8.41,4.45,5.6,1.05],[-7.53,6.82,-.43,1.18],[.02,6.82,1.3,1.15],[4.91,6.82,.94,1.14],[5.76,9.72,-4.22,.84],[7.82,4.45,1.53,1.18]])cypress(x,y,z,h,0x719386);

  // The task windows are selectable real geometry, not another free-standing
  // cottage. An optional optical room retains the old Observatory identity.
  const tag=(task)=>({task});
  arch(-4.72,6.82,.92,2.56,3.20,.79,0xa4bcb0,0xd0d3b7,0,tag('HK-128'));
  box(-4.72,7.93,.46,2.18,2.22,.69,0x82a39d,0,tag('HK-128'));
  slab(-4.72,.52,9.70,10.19,2.86,1.88,linen,false);
  arch(4.23,9.72,-4.17,2.12,2.88,1.09,0x8eafa5,0xc7cdb2,0,tag('HK-141'));
  slab(4.23,-4.49,12.37,12.74,2.46,1.59,ash);
  arch(8.22,4.45,2.07,2.17,2.63,1.17,0x85a69d,0xbbc8b1,Math.PI/2,tag('HK-134'));

  const keepX=-.77,keepZ=-4.63;
  // Broad tiered keep, uneven roofline and parapets, no exposed high bridge.
  slab(keepX,keepZ,9.72,11.19,7.94,4.78,linen);
  slab(keepX,keepZ,11.19,16.27,6.91,4.43,[slate,0xb2c4b2,0x8ca9a0]);
  slab(keepX,keepZ,16.27,16.73,7.25,4.64,linen);
  slab(keepX+.34,keepZ-.18,16.73,17.93,4.31,3.23,shale,false);
  slab(keepX+.34,keepZ-.18,17.93,18.24,4.77,3.60,linen,false);
  crenels(k,'x',keepX-3.51,keepX+3.51,keepZ+2.22,16.73,.44,0xc6d1b8);
  crenels(k,'x',keepX-3.56,keepX+3.52,keepZ-2.20,16.73,.49,0xb3c7b4);
  crenels(k,'z',keepZ-1.90,keepZ+1.87,keepX+3.52,16.73,.46,0xb7c9b6);
  crenels(k,'x',keepX-1.89,keepX+2.58,keepZ+1.48,18.24,.42,0xc7d1b8,1);
  crenels(k,'z',keepZ-1.50,keepZ+1.33,keepX+2.59,18.24,.45,0xbdceb7,1);
  slab(keepX-2.47,keepZ-.80,11.22,18.82,1.67,1.78,shale);
  slab(keepX-2.47,keepZ-.80,18.82,19.15,1.96,2.04,linen,false);
  for(const x of [-3.94,-2.57])for(const z of [-6.15,-4.71])box(x,19.43,z,.39,.56,.39,0xb4c9b4);
  const lens=k.geometry('inset-lens',1,()=>new T.TorusGeometry(1,.13,6,20));
  const dark=k.geometry('lens-glass',1,()=>new T.CylinderGeometry(1,1,.12,16,1));
  // A squared housing leaves the lens as the only deliberate circle.
  const fx=keepX+.69, fz=keepZ+2.26;
  box(fx,14.59,fz,.04+2.0,2.24,.24,0x86a69b);
  box(fx,14.59,fz+.16,1.69,1.82,.13,0x598582);
  k.put(lens,k.material(0xc7b38b),[fx,14.65,fz+.26],[.61,.61,.61],[0,0,0]);
  k.put(dark,k.material(0x385960),[fx,14.65,fz+.26],[.54,.93,.54],[Math.PI/2,0,0]);
  box(fx-.15,14.84,fz+.35,.234,.083,.025,0x96bfb9,.04,{cast:false});
  // Distributed warm light stays on the building face and has a stone border.
  const glow=new T.MeshStandardMaterial({color:0xf3cd85,emissive:0xd9a365,emissiveIntensity:.38,roughness:.75});
  const pane=k.geometry('keep-window',1,()=>new T.BoxGeometry(1,1,1));
  function windowAt(x,y,z,w,h,rotation=0,mat=0xbacbb5){
    k.grille(x,y,z,w,h,mat,0x5b8280,rotation);
    const sn=Math.sin(rotation),cs=Math.cos(rotation);
    k.put(pane,glow,[x+sn*.061,y,z+cs*.061],[w*.76,h*.77,.022],[0,rotation,0],{cast:false});
    box(x+sn*.074,y,z+cs*.074,.035,h*.80,.028,0x719792,rotation,{cast:false});
  }
  for(const [x,y,z,w,h] of [[-10.62,8.21,5.394,.34,.72],[-9.95,8.21,5.394,.34,.72],[8.88,8.94,5.47,.40,.86],[9.76,8.94,5.47,.40,.86],[-4.72,8.14,.81,.52,.63],[4.21,11.18,-3.58,.49,.71],[-2.27,13.21,-2.398,.54,.87],[-2.27,15.69,-2.397,.51,.59],[1.74,13.18,-2.397,.53,.87],[1.74,15.69,-2.397,.53,.61],[-3.16,17.41,-4.528,.34,.69],[9.56,10.06,-3.86,.43,.81]])
    windowAt(x,y,z,w,h);
  for(const [x,y,z] of [[11.37,8.93,3.51],[11.37,8.93,4.39],[11.30,10.52,-5.69],[2.710,13.1,-4.65],[2.710,13.1,-3.44]])windowAt(x,y,z,.42,.84,Math.PI/2);
  // Single geometric pendants mark access to the optical wing.
  for(const [x,y,z] of [[-5.90,7.59,6.165],[-3.54,7.59,6.165],[7.71,9.27,5.465]]){
    box(x,y,z,.12,.72,.028,0xd0bd8f);
    box(x,y-.12,z+.013,.29,.49,.045,0x537977);
    box(x,y-.12,z+.039,.10,.20,.014,0xb6b082,0,{cast:false});
  }
  // Readable darker quoins and shallow joints on the front curtain.
  for(const x of [-8.86,-7.58,-1.92,.04,1.93,3.85,5.51,7.38,8.36]){
    box(x,4.82,6.006,1.25,.16,.071,0x789f94,0,{cast:false});
    if(Math.abs(x)>1.6)box(x+.33,6.51,5.99,.68,.095,.06,0x8db0a3,0,{cast:false});
  }
  for(const [x,z,s] of [[-13.35,5.28,1.0],[-12.6,6.95,.77],[13.5,2.43,1.09],[12.4,-7.57,.94],[10.7,-8.50,1.04],[-11.84,-7.58,.87]])rock(x,-.12,z,s,s*.57,s*.77,0x789d93,x*.28);
  return {
    ...castleLandings(k,moat,walk,keepFlight,westFlight),
    taskPlatform:stop, markers:{'HK-128':[-4.72,8.61,1.43],'HK-134':[8.42,6.05,2.73],'HK-141':[4.23,11.47,-3.47]},
    otherPeople:[[-5.94,2.42,11.88],[-2.84,6.82,-.53]],lead:[5.70,9.72,-3.41],
    target:[-.72,9.86,.30], angle:[20,17.4,39], fit:[15.9,12.92], limits:[18,14,15], boats:[], joins,
    waterspots:[[-13.15,5.88],[11.96,5.53],[4.41,-7.74],[-10.37,8.02]],
    mist:[[-4,2.1,-9.00,.10],[-1,2.60,-5.5,.12],[-2,2.75,3.08,.06],[-3,3.20,8.79,.02],[-4,2.8,12.31,.03]],
    inspections:{gate:[-4.72,5.44,6.11],ward:[-4.72,6.20,3.28]},
    dispose:()=>glow.dispose(),
  };
}
