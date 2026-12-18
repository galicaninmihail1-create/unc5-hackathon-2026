import * as T from 'three';

// The long edges are intentionally straight; the short bevels and offsets make
// them read as dressed strata of square rock, rather than columns of plaster.
const section=[
  [-.50,-.33],[-.37,-.50],[.35,-.50],[.50,-.38],
  [.50,.36],[.34,.50],[-.42,.50],[-.50,.36],
];
const strata=[
  [0,1.12,-.065,.05],[.115,1.045,-.044,.032],[.33,.98,-.025,.016],
  [.45,.88,.029,-.025],[.67,.90,.011,-.020],[.87,.81,-.038,.027],[1,.76,-.025,.025],
];
function shapeRock(variation){
  const report=[];
  const point=(i,j)=>{
    const [u,v]=section[j],[y,s,dx,dz]=strata[i];
    const t=variation===1?-1:1, jolt=((j===1||j===4)&&i>0&&i<6)?Math.sin(i*1.36+t)*.042:0;
    return [s*u+t*dx+jolt,y,s*v+t*dz-jolt*.32];
  };
  const tri=(a,b,c)=>report.push(...a,...b,...c);
  for(let i=0;i<strata.length-1;i++)for(let j=0;j<8;j++){
    const q=(j+1)%8;
    const a=point(i,j),b=point(i,q),c=point(i+1,q),d=point(i+1,j);
    tri(a,d,b);tri(b,d,c);
  }
  for(let j=1;j<7;j++){
    tri(point(0,0),point(0,j),point(0,j+1));
    tri(point(6,0),point(6,j+1),point(6,j));
  }
  const geo=new T.BufferGeometry();
  geo.setAttribute('position',new T.Float32BufferAttribute(report,3));
  geo.computeVertexNormals();
  return geo;
}
export function pillar(k,x,z,base,top,w,d,stone,{style=0,angle=0,foot=true}={}){
  const geo=k.geometry('stratified-square',style,()=>shapeRock(style));
  k.put(geo,k.material(stone),[x,base,z],[w,top-base,d],[0,angle,0]);
  if(foot){
    // Flakes are separate fixed wedge-faced masses, not a blend-noise material.
    k.put(geo,k.material(stone),[x-w*.38,base-.15,z+d*.15],[w*.38,(top-base)*.29,d*.55],[0,angle-.06,0]);
    if(style===1)k.put(geo,k.material(stone),[x+w*.40,base-.20,z+d*.31],[w*.35,(top-base)*.19,d*.46],[0,angle+.08,0]);
  }
}

/** An orthogonal span which takes its endpoints from the lane, not from decorative props.
    Both the browser QA view and physical checks use these same authored coordinates. */
export function lane(k,ledger,kind,id,from,to,width,palette,options={}){
  const [x,y,z]=from,[xx,yy,zz]=to;
  if(!([x,y,z,xx,yy,zz,width].every(Number.isFinite))||width<.80)throw new Error('Invalid corridor '+id);
  if(Math.abs(x-xx)>1e-6&&Math.abs(z-zz)>1e-6)throw new Error('Lane must be square '+id);
  ledger[id]={kind,from:[...from],to:[...to],width,wood:Boolean(options.wood),steps:kind==='stairs'?(options.steps??7):0};
  if(kind==='stairs')return k.stairs(from,to,width,palette,options.steps??7);
  return k.bridge(from,to,width,palette,options);
}

export function crenels(k,axis,start,end,along,y,thickness,c,shift=0){
  const n=Math.max(2,Math.round((end-start)/1.23));
  const step=(end-start)/n, top= .51+shift*.09;
  for(let i=0;i<n;i++){
    const p=start+(i+.5)*step;
    if(axis==='x'){
      k.box(p,y+top*.50,along,step*.59,top,thickness,c);
      k.box(p,y+top,along,step*.64,.13,thickness+.065,c);
    } else {
      k.box(along,y+top*.50,p,thickness,top,step*.59,c);
      k.box(along,y+top,p,thickness+.065,.13,step*.64,c);
    }
  }
}
