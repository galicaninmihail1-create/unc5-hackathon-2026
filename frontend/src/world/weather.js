import * as T from 'three';

export function weather(scene, id, climate, world) {
  const handles=[];
  const elapsed={value:0};
  const bg=new T.Color(climate.clear);
  scene.background=bg;
  scene.fog=new T.Fog(bg,climate.fogNear,climate.fogFar);
  const water=Boolean(climate.summer);
  const rainy=id==='observatory';
  const base=new T.MeshStandardMaterial({color:climate.deep,roughness:.97,metalness:0});
  base.onBeforeCompile=(program)=>{
    Object.assign(program.uniforms,{
      surfaceTime:elapsed, surfaceIsWater:{value:water?1:0}, rainy:{value:rainy?1:0}, surfaceLight:{value:new T.Color(climate.floor)}, surfaceCrest:{value:new T.Color(climate.crest)}
    });
    program.vertexShader='varying vec3 groundPos;\n'+program.vertexShader.replace('#include <begin_vertex>','#include <begin_vertex>\n groundPos=(modelMatrix*vec4(position,1.0)).xyz;');
    program.fragmentShader=`
      varying vec3 groundPos;
      uniform float surfaceTime, surfaceIsWater, rainy;
      uniform vec3 surfaceLight, surfaceCrest;
      float rnd(vec2 p){return fract(sin(dot(p,vec2(114.9,37.18)))*49481.78);}
      float n2(vec2 p){
        vec2 i=floor(p),f=fract(p); f=f*f*(3.-2.*f);
        return mix(mix(rnd(i),rnd(i+vec2(1.,0.)),f.x),mix(rnd(i+vec2(0.,1.)),rnd(i+1.),f.x),f.y);
      }
    `+program.fragmentShader.replace('#include <color_fragment>',`#include <color_fragment>
      vec2 p=groundPos.xz;
      float spread=smoothstep(-40.,16.,p.y*.98+p.x*.18);
      float detail=n2(p*.16+surfaceTime*.08)*.42+n2(vec2(p.x*.44,p.y*.16)-surfaceTime*.056)*.29;
      vec3 sea=mix(diffuseColor.rgb,surfaceLight,clamp(.39+detail*.39-spread*.48,0.,1.));
      if(surfaceIsWater>0.5){
        float strip=sin(p.y*2.35+p.x*.58+n2(p*.23)*2.65+surfaceTime*.77);
        float tiny=sin(p.y*5.1-p.x*.30+n2(p*.36)*2.8+surfaceTime*.70);
        float shine=smoothstep(.88,.996,strip)*smoothstep(.49,.76,n2(vec2(p.x*.56,p.y*.46)+vec2(surfaceTime*.05,-surfaceTime*.09)));
        float scatter=smoothstep(.94,.997,tiny)*smoothstep(.33,.79,n2(p*.36+vec2(7.5,2.1)));
        float facet=step(.51,n2(floor(p*1.50)*.29))*0.027;
        sea=mix(sea,surfaceCrest,shine*(.25-.15*rainy)+scatter*.12+facet);
      }else{
        float facets=(step(.57,n2(p*.18))*.024+step(.61,n2(p*.45))*.030);
        sea=mix(sea,surfaceCrest,.22+facets);
      }
      diffuseColor.rgb=sea;
    `);
  };
  base.customProgramCacheKey=()=> 'hakai-weather-ground';
  const plane=new T.Mesh(new T.PlaneGeometry(800,800),base);
  plane.rotation.x=-Math.PI/2;plane.position.y=water?-.22:-1.55;plane.receiveShadow=true;scene.add(plane);
  handles.push(plane.geometry,base);
  let rain=null,pollen=null;
  if(world.mist?.length){
    const haze=new T.ShaderMaterial({
      uniforms:{elapsed,ink:{value:new T.Color(rainy?0xe2e1cd:0xffe6c6)},density:{value:rainy?.34:.27}},
      vertexShader:`
        varying vec2 uv0;
        void main(){ uv0=uv; gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.); }
      `,
      fragmentShader:`
        uniform float elapsed,density;uniform vec3 ink;varying vec2 uv0;
        void main(){
          float veil=(smoothstep(0.,.26,uv0.y)-smoothstep(.31,1.,uv0.y))*sin(3.14159*uv0.x);
          float drift=sin(uv0.x*33.+elapsed*.12)*.15+sin(uv0.x*18.-uv0.y*7.+elapsed*.08)*.25+.60;
          gl_FragColor=vec4(ink,veil*drift*density);
          #include <tonemapping_fragment>
          #include <colorspace_fragment>
        }
      `,transparent:true,depthWrite:false,side:T.DoubleSide,
    });
    const layers=new T.PlaneGeometry(57,rainy?9.5:6.5,1,1);
    for(const [x,y,z,yr] of world.mist){
      const curtain=new T.Mesh(layers,haze);curtain.position.set(x,y,z);curtain.rotation.y=yr;scene.add(curtain);
    }
    handles.push(layers,haze);
  }
  if(rainy){
    const rainPositions=[], dropOrigin=[];
    for(let i=0;i<240;i++){
      const n=(seed)=>((Math.sin((i+1)*seed)*43758.5453)%1+1)%1;
      const x=(n(45.937)-.5)*53,y=n(14.295)*28,z=(n(12.681)-.5)*36;
      const l=.34+n(23.4)*.31;
      rainPositions.push(0,0,0,-.118,l,.032);
      dropOrigin.push(x,y,z,x,y,z);
    }
    const drops=new T.BufferGeometry();
    drops.setAttribute('position',new T.Float32BufferAttribute(rainPositions,3));
    drops.setAttribute('dropOrigin',new T.Float32BufferAttribute(dropOrigin,3));
    const dropMat=new T.ShaderMaterial({
      uniforms:{elapsed,ink:{value:new T.Color(0xe4f0de)}},
      vertexShader:`
        uniform float elapsed; attribute vec3 dropOrigin; varying float opacity;
        void main(){
          float t=elapsed*8.;
          vec3 q=dropOrigin;
          q.y=mod(q.y-t,28.)-.85; q.x=mod(q.x+elapsed*.95+27.,54.)-27.;
          q+=position;
          opacity=smoothstep(.05,1.8,q.y)*(1.-smoothstep(26.,28.,q.y));
          gl_Position=projectionMatrix*modelViewMatrix*vec4(q,1.);
        }
      `,
      fragmentShader:`
        uniform vec3 ink; varying float opacity;
        void main(){
          gl_FragColor=vec4(ink,opacity*.19);
          #include <colorspace_fragment>
        }
      `,
      transparent:true,depthWrite:false,
    });
    rain=new T.LineSegments(drops,dropMat);rain.frustumCulled=false;scene.add(rain);
    handles.push(drops,dropMat);
  }
  if(id==='garden'){
    const dots=new T.BufferGeometry();
    const positions=[];
    for (let i=0;i<45;i++){
      const n=(seed)=>((Math.sin((i+1)*seed)*43758.5453)%1+1)%1;
      positions.push((n(31.3)-.5)*29,.55+n(13.2)*12,(n(42.4)-.5)*22);
    }
    dots.setAttribute('position',new T.Float32BufferAttribute(positions,3));
    const mote=new T.ShaderMaterial({
      uniforms:{elapsed},
      vertexShader:`
        uniform float elapsed;varying float shine;
        void main(){
          vec3 q=position;
          q.x=mod(q.x+14.5+elapsed*.18,29.)-14.5;
          q.y+=sin(q.z+elapsed*.45)*.38;
          shine=.23+.17*sin(q.x*.62+elapsed*.53+q.z);
          gl_Position=projectionMatrix*modelViewMatrix*vec4(q,1.);
          gl_PointSize=3.0+sin(q.z*2.7)*1.3;
        }
      `,
      fragmentShader:`
        varying float shine;
        void main(){gl_FragColor=vec4(1.,.91,.68,shine*(1.-smoothstep(.07,.5,length(gl_PointCoord-.5))));}
      `,
      transparent:true,depthWrite:false,
    });
    pollen=new T.Points(dots,mote);scene.add(pollen);handles.push(dots,mote);
  }
  const rings=[];
  if(water){
    const ring=new T.RingGeometry(.92,1,40);
    ring.rotateX(-Math.PI/2);
    handles.push(ring);
    world.waterspots.forEach(([x,z],i)=>{
      for(let j=0;j<2;j++){
        const mat=new T.MeshBasicMaterial({color:climate.crest,transparent:true,opacity:.22,depthWrite:false});
        const o=new T.Mesh(ring,mat);o.position.set(x,-.213+i*.0001+j*.0003,z);
        scene.add(o);handles.push(mat);rings.push(o);
      }
    });
  }
  const floats=world.boats.map((b)=>({b,y:b.position.y}));
  return {
    animate(t,still) {
      elapsed.value=still?0:t;
      if(rain)rain.visible=!still;
      if(pollen)pollen.visible=!still;
      rings.forEach((g,i)=>{
        const pace=rainy?2.45:5.7;
        const f=still?i%2*.34:((t+i*.38)%pace)/pace;
        g.scale.setScalar(.32+f*(rainy?1.32:1.04));
        g.material.opacity=(1-f)*.20;
      });
      floats.forEach(({b,y},i)=>{
        b.position.y=y+(still?0:Math.sin(t*1.23+i*2.15)*.058);
        b.rotation.z=still?0:Math.sin(t*1.15+i*1.43)*.047;
        b.rotation.x=still?0:Math.sin(t*.92+.55*i)*.033;
      });
    },
    dispose(){handles.forEach(item=>item.dispose());},
  };
}
