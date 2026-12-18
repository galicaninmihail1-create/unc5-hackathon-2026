import {useEffect,useRef,useState} from 'react';
import {climates} from './world/places.js';
import {startWorld} from './world/runtime.js';
import {say} from './api.js';
export default function WorldScene({mapId,onTaskSelect,onCamera,cameraRef,panelOpen,slots={},members=[],motion,muted=false,onUnavailable,onMotion}) {
 const container=useRef(null),engine=useRef(null),callbacks=useRef({}),model=useRef({});const [problem,setProblem]=useState('');
 callbacks.current={onMotion,onTaskSelect:key=>{const t=model.current.slots[key];if(t)onTaskSelect(t.id);},onCamera,onProblem:m=>{setProblem(m);onUnavailable?.(!!m)}};
 model.current={panelOpen,slots,members,motion};
 useEffect(()=>{try{setProblem('');onUnavailable?.(false);engine.current=startWorld(container.current,mapId,callbacks,model);cameraRef.current=engine.current.actions;return()=>{cameraRef.current=null;engine.current?.dispose();engine.current=null}}catch{setProblem('3D недоступно на этом устройстве. Все задачи и прогресс доступны во вкладках ниже.');onUnavailable?.(true)}},[mapId,cameraRef]);
 useEffect(()=>{engine.current?.update()},[slots,members,motion,panelOpen]);
 return <div ref={container} className={'world-scene world-scene--'+mapId} data-participant-moving="false"><div className="world-viewport" tabIndex={muted?-1:0} role="region" aria-label="Интерактивная карта: перетаскивание, стрелки, плюс, минус и Home"/>{!muted&&!problem&&Object.entries(slots).map(([key,t])=><button type="button" className={'world-task-dot world-task-dot--'+t.status} hidden key={key} data-map-task={key} aria-label={'На карте: '+t.title+' · '+say(t.status)} onClick={()=>onTaskSelect(t.id)}><span className="crystal-tooltip">{t.title}</span></button>)}{problem&&!muted&&<div className="world-fallback" role="status">{problem}</div>}<div className="scene-caption"><span className="scene-caption__mark"/>{climates[mapId].label}</div></div>
}
