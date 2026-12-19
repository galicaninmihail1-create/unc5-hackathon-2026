import fs from 'node:fs';import * as T from 'three';import {worlds} from './src/world/places.js';import {modeling,vec} from './src/world/model.js';import {walkway} from './src/world/wayfinding.js';
const out={};for(const [id,build] of Object.entries(worlds)){const sc=new T.Scene(),k=modeling(sc),st=build(k);k.finish();sc.updateMatrixWorld(true);
const walk=walkway([...st.activePath],st.berths),n=Math.ceil(walk.length/.009),probe=vec(),p=vec(),a=vec(),b=vec(),m=new T.Matrix4(),ray=new T.Raycaster(),down=vec(0,-1,0),meshes=[];
for(const o of k.staticWorld.children){for(let i=0;i<(o.isInstancedMesh?o.count:1);i++){const ob=new T.Mesh(o.geometry,o.material);if(o.isInstancedMesh){o.getMatrixAt(i,m);ob.matrixWorld.multiplyMatrices(o.matrixWorld,m)}else ob.matrixWorld.copy(o.matrixWorld);ob.geometry.computeBoundingBox();ob.userData.box=ob.geometry.boundingBox.clone().applyMatrix4(ob.matrixWorld);meshes.push(ob);}}
const samples=[];for(let i=0;i<=n;i++){const f=i/n;walk.sample(f,p);walk.sample(Math.max(0,f-.52/walk.length),a);walk.sample(Math.min(1,f+.52/walk.length),b);let y=p.y;
if(Math.abs(a.y-b.y)>.03){probe.copy(p);probe.y+=.46;ray.set(probe,down);ray.far=.92;let hit=[];for(const ob of meshes)if(ray.ray.intersectsBox(ob.userData.box))ob.raycast(ray,hit);hit=hit.filter(r=>r.face.normal.clone().transformDirection(r.object.matrixWorld).y>.86).sort((a,b)=>a.distance-b.distance);if(hit[0])y=hit[0].point.y;}
samples.push(y);}
 // Center a short linear transition on the *actual* tread edge. Samples to
 // both sides stop the sole from jumping ahead of a stair when a frame lands
 // just before its riser. Keep flat platform elevations exact.
 const entries=[];const radius=Math.ceil(.080*n/walk.length);
 for(let i=0;i<samples.length;i++){
    let total=0;for(let j=-radius;j<=radius;j++)total+=samples[Math.max(0,Math.min(n,i+j))];
    const y=total/(radius*2+1),v=[+(i/n).toFixed(7),+y.toFixed(4)];
    if(entries.length>1&&entries.at(-1)[1]===v[1]&&entries.at(-2)[1]===v[1])entries.pop();
    entries.push(v);
 }
out[id]=entries;}
fs.writeFileSync('src/world/sole-profile.js','// Baked from authored floors and stairs, normalized horizontal distance / elevation.\nexport const soles='+JSON.stringify(out)+';\n');
