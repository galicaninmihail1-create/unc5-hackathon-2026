import {startWorld} from '../src/world/runtime.js';

const worlds={harbor:{name:'Тихая гавань',locations:['Рыночная площадь','Двор у арки','Маяк','Южный причал']},garden:{name:'Сад сигналов',locations:['Нижний сад','Терраса арок','Розовая галерея','Верхний павильон']},observatory:{name:'Белая обсерватория',locations:['Входная площадка','Западный балкон','Центральный двор','Восточный балкон']}};
const $=s=>document.querySelector(s),stage=$('#stage'),hud=$('#notice'),nav=$('#locations'),stops=$('#stops');
let engine,world='harbor',target=1,arrived=1,sequence=0,model,ready=false;
const reduce=matchMedia('(prefers-reduced-motion: reduce)'),name=i=>worlds[world].locations[i-1];
function refreshButtons(){for(const b of stops.children){const i=+b.dataset.stop;b.setAttribute('aria-pressed',String(i===target));b.classList.toggle('here',i===arrived);}}
function arrivedNow(){arrived=target;stage.dataset.arrived=String(arrived);hud.textContent='У кристалла: '+name(arrived);refreshButtons();}
function travel(i){if(!ready||i===target)return;const from=arrived;target=i;stage.dataset.target=String(i);hud.textContent='Идёт к кристаллу: '+name(i);refreshButtons();model.current.motion={key:'move-'+(++sequence),from,at:i,walk:true};engine.update();if(reduce.matches)arrivedNow();}
function control(label,cb,attrs={}){const b=document.createElement('button');b.type='button';b.textContent=label;Object.entries(attrs).forEach(([k,v])=>b.setAttribute(k,v));b.onclick=cb;return b;}
function openWorld(id){ready=false;if(engine){engine.dispose();engine=null;}stage.dataset.world=id;world=id;target=arrived=1;stage.dataset.target='1';stage.dataset.arrived='1';$('#title').textContent=worlds[id].name;$('#chapter').textContent='Локация 0'+(Object.keys(worlds).indexOf(id)+1)+' / 03';for(const b of nav.children)b.setAttribute('aria-pressed',String(b.dataset.map===id));stops.replaceChildren();stage.querySelectorAll('[data-map-task]').forEach(x=>x.remove());const slots={};
  worlds[id].locations.forEach((s,j)=>{let i=j+1,key='c'+i;slots[key]={id:key,station:i};const b=control(i+' · '+s,()=>travel(i),{'data-stop':i});stops.append(b);const marker=control('',()=>travel(i),{'data-map-task':key,'aria-label':'Пройти к кристаллу: '+s,title:s});marker.className='hit';marker.hidden=true;stage.append(marker);});
  model={current:{slots,members:[{membership_id:'route-preview',display_name:'Путник'}],panelOpen:false,motion:{key:'initial',at:1,walk:false},previewSpeed:+$('#speed').value}};
  try{engine=startWorld(stage,id,{current:{onCamera:({zoom,canReturn})=>{$('#zoom').textContent=Math.round(zoom*100)+'%';$('#hero').textContent=canReturn?'Вернуться':'К герою';$('#hero').setAttribute('aria-pressed',String(canReturn));},onMotion:m=>{if(!m)arrivedNow();},onTaskSelect:key=>travel(Number(key.slice(1))),onProblem:text=>{hud.textContent=text;ready=false;}}},model);ready=true;arrivedNow();}
  catch(e){hud.textContent='Карта не открылась. Нужен браузер с WebGL 2 и включённым аппаратным ускорением.';console.error(e);}
}
for(const [id,m] of Object.entries(worlds))nav.append(control(m.name,()=>{if(world!==id)openWorld(id);},{'data-map':id}));
$('#speed').onchange=e=>{if(model)model.current.previewSpeed=Number(e.target.value)};
$('#minus').onclick=()=>engine?.actions.zoom(-1);$('#plus').onclick=()=>engine?.actions.zoom(1);$('#home').onclick=()=>engine?.actions.fit();$('#hero').onclick=()=>engine?.actions.follow();
openWorld('harbor');window.addEventListener('pagehide',()=>engine?.dispose(),{once:true});
