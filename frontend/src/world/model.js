import * as T from 'three';
export const vec=(x,y,z)=>new T.Vector3(x,y,z);

export function modeling(scene) {
  const staticWorld=new T.Group();
  scene.add(staticWorld);
  const resources={geometry:new Map(), material:new Map(), extra:new Set()};
  const groups=new Map();
  const staticMaterial=new T.MeshStandardMaterial({color:0xffffff,roughness:.84});
  const taskMeshes=new Map();
  const sample=new T.Object3D();
  const color=(key,rough=.84)=>{
    const id=key+'|'+rough;
    if(!resources.material.has(id)) resources.material.set(id,new T.MeshStandardMaterial({color:key,roughness:rough}));
    return resources.material.get(id);
  };
  const geometry=(kind,id,make)=>{
    const key=kind+'|'+id;
    if(!resources.geometry.has(key)) resources.geometry.set(key,make());
    return resources.geometry.get(key);
  };
  const cube=geometry('box','unit',()=>new T.BoxGeometry(1,1,1));
  const egg=geometry('ico',1,()=>new T.IcosahedronGeometry(1,1));
  const sphere=geometry('sphere',16,()=>new T.SphereGeometry(1,16,10));
  const cyl=geometry('cylinder',12,()=>new T.CylinderGeometry(1,1,1,12));
  function put(geo,mat,xyz,scale=[1,1,1],rot=[0,0,0],{cast=true,task,group=staticWorld}={}) {
    sample.position.set(...xyz);
    sample.scale.set(...scale);
    sample.rotation.set(...rot);
    sample.updateMatrix();
    if(task||group!==staticWorld){
      const o=new T.Mesh(geo,mat); o.position.copy(sample.position); o.scale.copy(sample.scale);o.rotation.copy(sample.rotation);
      o.castShadow=cast;o.receiveShadow=true;group.add(o);
      if(task){if(!taskMeshes.has(task))taskMeshes.set(task,[]);taskMeshes.get(task).push(o);o.userData.taskId=task}
      return o;
    }
    const useInstanceColor=mat.isMeshStandardMaterial&&mat.emissive.getHex()===0&&mat.roughness===.84;
    const batchMaterial=useInstanceColor?staticMaterial:mat;
    const key=geo.uuid+batchMaterial.uuid+cast;
    if(!groups.has(key))groups.set(key,{geo,mat:batchMaterial,cast,matrices:[],colors:[]});
    groups.get(key).matrices.push(sample.matrix.clone());
    if(useInstanceColor)groups.get(key).colors.push(mat.color);
  }
  const box=(x,y,z,w,h,d,c,rot=0,opts)=>put(cube,color(c),[x,y,z],[w,h,d],[0,rot,0],opts);
  const bead=(x,y,z,w,h,d,c,opts)=>put(sphere,color(c),[x,y,z],[w,h,d],[0,0,0],opts);
  const rock=(x,y,z,w,h,d,c,a=0,opts)=>put(egg,color(c),[x,y,z],[w,h,d],[0,a,0],opts);
  const column=(x,y,z,r,h,c,opts)=>put(cyl,color(c),[x,y,z],[r,h,r],[0,0,0],opts);
  function polygon(poly,depth,bevel=.045){
    const sh=new T.Shape();
    sh.moveTo(...poly[0]); for(const point of poly.slice(1))sh.lineTo(...point);sh.closePath();
    return new T.ExtrudeGeometry(sh,{depth,bevelEnabled:bevel>0,bevelSize:bevel,bevelThickness:bevel,bevelSegments:1,curveSegments:12});
  }
  function slab(x,z,bottom,top,w,d,palette,trim=true) {
    // All work surfaces are at exactly the called-out height.
    box(x,(bottom+top)/2-.085,z,w,top-bottom-.17,d,palette[0]);
    box(x,top-.085,z,w+.045,.17,d+.045,palette[1]);
    if(trim)box(x,top-.28,z,w+.03,.075,d+.03,palette[2]??palette[1],0,{cast:false});
  }
  function octagon(x,z,bottom,top,w,d,palette,cut=.15) {
    const b=[[.5-cut,-.5],[-.5+cut,-.5],[-.5,-.5+cut],[-.5,.5-cut],[-.5+cut,.5],[.5-cut,.5],[.5,.5-cut],[.5,-.5+cut]];
    const geo=geometry('oct',cut,()=>polygon(b,1,0));
    put(geo,color(palette[0]),[x,bottom,z],[w,d,top-bottom-.19],[-Math.PI/2,0,0]);
    put(geo,color(palette[1]),[x,top-.19,z],[w+.03,d+.03,.19],[-Math.PI/2,0,0]);
  }
  function beam(a,b,w,c,opts) {
    const u=vec(...a),v=vec(...b),mid=u.clone().lerp(v,.5), dif=v.clone().sub(u);
    const q=new T.Quaternion().setFromUnitVectors(vec(0,1,0),dif.clone().normalize());
    const e=new T.Euler().setFromQuaternion(q);
    put(cube,color(c),mid.toArray(),[w,dif.length(),w],e.toArray().slice(0,3),opts);
  }
  function railing(a,b,c,spacing=1.1) {
    const u=vec(...a),v=vec(...b);
    const n=Math.max(1,Math.ceil(u.distanceTo(v)/spacing));
    for(let i=0;i<=n;i++){
      const p=u.clone().lerp(v,i/n);
      box(p.x,p.y+.25,p.z,.12,.58,.12,c);
      box(p.x,p.y+.54,p.z,.17,.07,.17,c);
    }
    beam([a[0],a[1]+.45,a[2]],[b[0],b[1]+.45,b[2]],.10,c);
  }
  function stairs(a,b,w,palette,n) {
    const dx=b[0]-a[0], dz=b[2]-a[2], dy=b[1]-a[1], dist=Math.hypot(dx,dz);
    const run=dist/n, yaw=Math.atan2(dx,dz);
    const points=[vec(...a)];
    for(let i=0;i<n;i++){
      const f=(i+.5)/n, y=a[1]+dy*(dy>=0?i+1:i)/n;
      const x=a[0]+dx*f,z=a[2]+dz*f;
      // Identical widths and no overhang at the endpoints: the adjoining
      // walking surface uses the same port height and exactly the same edge.
      box(x,y-.23,z,w,.30,run+.004,palette[0],yaw);
      box(x,y-.04,z,w,.08,run+.004,palette[1],yaw);
      points.push(vec(a[0]+dx*i/n,y,a[2]+dz*i/n));
      points.push(vec(a[0]+dx*(i+1)/n,y,a[2]+dz*(i+1)/n));
    }
    // Raked structural stringers below the stepping surface, rather than
    // a floating wall along the low side of the flight.
    if(Math.abs(dy)>.12)for(const s of [-1,1]){
      const x=s*dz*w*.30/dist,z=-s*dx*w*.30/dist;
      beam([a[0]+x,a[1]-.32,a[2]+z],[b[0]+x,b[1]-.32,b[2]+z],.20,palette[0]);
    }
    return [...points,vec(...b)];
  }
  function bridge(a,b,width,palette,{wood=false,rails=true}={}) {
    const dx=b[0]-a[0],dz=b[2]-a[2], len=Math.hypot(dx,dz);
    if(!(len>.001)||Math.abs(a[1]-b[1])>.000001) throw new Error('Bridge must join level ports');
    const f=Math.atan2(dx,dz), y=a[1];
    const surface=wood?.072:0;
    put(cube,color(palette[0]),[(a[0]+b[0])/2,y-.19-surface,(a[2]+b[2])/2],[width,.38,len],[0,f,0]);
    if(wood)for(let k=0;k<Math.ceil(len/.34);k++){
      const n=Math.ceil(len/.34);
      const first=k*len/n+(k===0?0:.006), last=(k+1)*len/n-(k===n-1?0:.006);
      const t=(first+last)*.5/len;
      box(a[0]+dx*t,y-.036,a[2]+dz*t,width,.072,last-first,k%3===0?palette[1]:palette[2],f);
    }
    if(rails&&len>.48)for(const d of [-1,1]){
      const edge=width/2-.072, x=d*dz*edge/len,z=-d*dx*edge/len;
      const wx=dx*.12/len,wz=dz*.12/len;
      railing([a[0]+x+wx,y,a[2]+z+wz],[b[0]+x-wx,y,b[2]+z-wz],palette[2]??palette[1]);
    }
  }
  function arch(x,y,z,w,h,d,c,trim,rot=0,opts={}) {
    const build=(w,h,d)=>{
      const r=w*.30, top=h-.21, spring=h*.50;
      const sh=new T.Shape();
      sh.moveTo(-w/2,0);sh.lineTo(-r,0);sh.lineTo(-r,spring);
      sh.absarc(0,spring,r,Math.PI,0,true);sh.lineTo(r,0);sh.lineTo(w/2,0);
      sh.lineTo(w/2,top);sh.lineTo(-w/2,top);sh.closePath();
      const g=new T.ExtrudeGeometry(sh,{depth:d,steps:1,bevelEnabled:true,bevelSize:.038,bevelThickness:.038,bevelSegments:1,curveSegments:14});
      g.translate(0,0,-d/2);return g;
    };
    put(geometry('arch',[w,h,d].join('/'),()=>build(w,h,d)),color(c),[x,y,z],[1,1,1],[0,rot,0],opts);
    box(x,y+h-.12,z,w+.28,.23,d+.25,trim,rot,opts);
    for(const dir of [-1,1]){
      const a=dir*w*.405;
      box(x+a*Math.cos(rot),y+.09,z-a*Math.sin(rot),w*.26,.18,d+.18,trim,rot,opts);
    }
  }
  function grille(x,y,z,w,h,trim,surface,rot=0) {
    box(x,y,z,w+.15,h+.12,.09,trim,rot);
    const dx=Math.sin(rot)*.051,dz=Math.cos(rot)*.051;
    box(x+dx,y,z+dz,w,h,.025,surface,rot,{cast:false});
    box(x+dx*1.35,y,z+dz*1.35,.043,h,.045,trim,rot,{cast:false});
    box(x+dx*1.35,y,z+dz*1.35,w,.041,.045,trim,rot,{cast:false});
  }
  function olive(x,y,z,s,c) {
    column(x,y+s*.42,z,s*.064,s*.9,0x80695a);
    rock(x-s*.2,y+s*.99,z,s*.47,s*.38,s*.43,c,.38);
    rock(x+s*.18,y+s*1.02,z-s*.08,s*.42,s*.46,s*.43,c,1.96);
    rock(x+s*.05,y+s*1.25,z+s*.04,s*.33,s*.32,s*.32,c,1.23);
  }
  function cypress(x,y,z,s,c) {
    column(x,y+s*.26,z,.065*s,.54*s,0x866653);
    rock(x,y+s*.98,z,s*.24,s*.77,s*.23,c,.35);
  }
  function planter(x,y,z,w,c,kind=0) {
    box(x,y+.09,z,w,.18,.45,kind?0xc47870:0xc4916e);
    box(x,y+.18,z,w+.05,.08,.51,0xefbf98,0,{cast:false});
    for(let n=0;n<Math.ceil(w*3);n++){
      const f=(n+.5)/Math.ceil(w*3)-.5;
      rock(x+w*f,y+.29,z,.18,.115,.21,c,n,{cast:false});
      if(n%2===0)bead(x+w*f-.034,y+.37,z+.018,.062,.047,.063,kind?0xffbe6e:0xf5c1a8,{cast:false});
    }
  }
  function lantern(x,y,z,h=1.17) {
    box(x,y+.07,z,.22,.14,.22,0x6d7160);
    column(x,y+h*.47,z,.032,h*.92,0x5d6656);
    box(x,y+h,z,.24,.31,.24,0xf6d598);
    box(x,y+h-.16,z,.29,.07,.28,0x596257);
    const cap=geometry('cone',4,()=>new T.ConeGeometry(1,1,4));
    put(cap,color(0x596257),[x,y+h+.22,z],[.23,.17,.23],[0,Math.PI/4,0]);
  }
  function cottage(x,y,z,w,h,d,{wall=0xf5dbb2,roof=0x5f8475,trim=0xffe6bc,task,awn=false,loft=false,roofType='gable'}={}) {
    const opts=task?{task}:undefined;
    box(x,y+h/2,z,w,h,d,wall,0,opts);
    box(x,y+.085,z,w+.09,.17,d+.09,trim,0,opts);
    const r=roofType==='terrace'?.21:roofType==='mono'?.45:.60;
    const plan=roofType==='mono'?[[-.5,0],[.5,0],[.5,1],[-.5,.33]]:[[-.5,0],[.5,0],[.5,.12],[0,1],[-.5,.12]];
    put(geometry('roof',roofType,()=>{const g=polygon(plan,1);g.translate(0,0,-.5);return g;}),color(roof),[x,y+h-.05,z],[w+.20,r,d+.18],[0,0,0],opts);
    const zw=z+d/2+.065, doorW=Math.max(.31,Math.min(w*.22,.44));
    const door=geometry('door',1,()=>{
      const s=new T.Shape();s.moveTo(-.5,0);s.lineTo(.5,0);s.lineTo(.5,.71);s.absarc(0,.71,.5,0,Math.PI,false);s.lineTo(-.5,0);
      return new T.ShapeGeometry(s,12);
    });
    put(door,color(trim),[x-w*.1,y+.018,zw],[doorW+ .13,.89,1],[0,0,0],{...opts,cast:false});
    put(door,color(0x4e6f67),[x-w*.1,y+.028,zw+.016],[doorW,.81,1],[0,0,0],{...opts,cast:false});
    box(x-w*.1+doorW*.27,y+.28,zw+.042,.029,.035,.025,0xecc775,0,{cast:false});
    grille(x+w*.29,y+.56,zw,w*.145,.29,trim,0x436a63);
    for(const s of [-1,1]){
      const zOffset=s*d*.24;
      grille(x+w/2+.056,y+.56,z+zOffset,.27,.32,trim,0x50736a,Math.PI/2);
    }
    if(loft)for(const off of [-.29,0,.29])grille(x+w*off,y+h-.34,zw,.23,.27,trim,0x597c73);
    if(awn){
      for(let i=0;i<8;i++){
        const wSeg=w/8;
        put(cube,color(i%2?0xffe5b7:roof),[x-w/2+wSeg*(i+.5),y+1.06,zw+.32],[wSeg+.004,.067,.78],[.22,0,0],opts);
        box(x-w/2+wSeg*(i+.5),y+.947,zw+.702,wSeg+.004,.13,.063,i%2?0xffe5b7:roof,0,opts);
      }
    }
  }
  function bench(x,y,z,w=1.1) {
    for(const s of [-1,1])box(x+s*(w*.36),y+.17,z,.11,.34,.31,0x737260);
    box(x,y+.36,z,w,.085,.38,0xc58a5d);
    box(x,y+.51,z-.16,w,.19,.075,0xb67c53);
  }
  function barrel(x,y,z,s=.42) {
    const g=geometry('barrel',1,()=>new T.LatheGeometry([[0,-.5],[.38,-.5],[.47,-.29],[.51,0],[.47,.29],[.38,.50],[0,.50]].map(v=>new T.Vector2(...v)),10));
    put(g,color(0xb78a60),[x,y+s*.55,z],[s,s*1.10,s],[0,0,0]);
    for(const a of [-1,1])column(x,y+s*(.55+a*.26),z,s*.486,s*.10,0x727c70);
  }
  function crate(x,y,z,s=.48) {
    box(x,y+s/2,z,s,s,s,0xc59365);
    for(const a of [-1,1]){
      box(x+a*s*.39,y+s*.5,z+s*.505,s*.14,s,.04,0xebc291);
      box(x,y+s*.5,z+a*s*.39,.04,s,s*.14,0xa47956);
    }
    beam([x-s*.37,y+.04,z+s*.53],[x+s*.37,y+s*.92,z+s*.53],s*.095,0xf1c694);
  }
  function boat(x,y,z,rot,wall,canvas,hasSail=true) {
    const g=new T.Group();
    g.position.set(x,y,z);g.rotation.y=rot;scene.add(g);
    const prism=geometry('hull',1,()=>polygon([[-.40,-1.02],[.40,-1.02],[.54,-.58],[.45,.64],[0,1.38],[-.45,.64],[-.54,-.58]],1,.075));
    put(prism,color(wall),[0,0,0],[.94,1,.25],[-Math.PI/2,0,0],{group:g});
    put(prism,color(0xe4c196),[0,.25,0],[.90,.98,.061],[-Math.PI/2,0,0],{group:g});
    put(prism,color(0x846953),[0,.319,0],[.72,.80,.028],[-Math.PI/2,0,0],{group:g});
    for(const p of [-.62,.02,.56])box(0,.36,p,.90,.075,.14,0xcda776,0,{group:g});
    if(hasSail){
      column(.06,1.31,-.02,.038,1.99,0x806b57,{group:g});
      const gSail=geometry('sail',1,()=>polygon([[0,0],[.79,.02],[.06,1.62]],.035,.02));
      put(gSail,color(canvas),[.11,.61,-.04],[1,1,1],[0,-Math.PI/2,0],{group:g});
      const back=geometry('jib',1,()=>polygon([[0,0],[-.76,-.04],[-.06,1.38]],.04,.02));
      put(back,color(0xffeccc),[.11,.65,-.04],[1,1,1],[0,-Math.PI/2,0],{group:g});
    }
    return g;
  }
  function finish() {
    for(const {geo,mat,cast,matrices,colors} of groups.values()){
      const batch=new T.InstancedMesh(geo,mat,matrices.length);
      matrices.forEach((v,i)=>batch.setMatrixAt(i,v));batch.instanceMatrix.needsUpdate=true;
      if(colors.length){colors.forEach((c,i)=>batch.setColorAt(i,c));batch.instanceColor.needsUpdate=true;}
      batch.castShadow=cast;batch.receiveShadow=true;
      staticWorld.add(batch);
    }
    groups.clear();
  }
  function dispose() {
    staticMaterial.dispose();
    for(const g of resources.geometry.values())g.dispose();
    for(const m of resources.material.values())m.dispose();
    for(const g of resources.extra)g.dispose();
  }
  return {put, box, bead, rock, column, beam, railing, slab, octagon, stairs, bridge, arch, grille, olive, cypress, planter, lantern, cottage, bench, barrel, crate, boat, finish, dispose, taskMeshes, staticWorld, geometry, material:color};
}
