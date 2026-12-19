import React,{useEffect,useRef,useState} from 'react';
import {api} from './api.js';
import {Dialog,Notice} from './UI.jsx';
import CaseUpload from './CaseUpload.jsx';
import Icon from './Icon.jsx';
export default function ProjectDetails({project,pick,close}){
 const p='/projects/'+project.id,[c,C]=useState(null),[canEdit,Edit]=useState(false),[busy,B]=useState(true),[upload,U]=useState(false),[err,E]=useState('');const seq=useRef(0);
 async function load(){const n=++seq.current;B(true);E('');try{const snap=await api(p+'/snapshot');if(seq.current!==n)return;Edit(snap.access.can_manage_project);if(snap.work.basis.case_version_id){const file=await api(p+'/case');if(seq.current===n)C(file)}else C(null)}catch(x){if(seq.current===n)E(x.message)}finally{if(seq.current===n)B(false)}}
 useEffect(()=>{load();return()=>{seq.current++}},[p]);
 if(upload)return <CaseUpload p={p} refresh={load} onClose={()=>{U(false);load()}}/>;
 return <Dialog wide title={project.name} onClose={close}><div className="atlas-detail"><span className="eyebrow"><i/> Паспорт мастерской</span><h3>Описание</h3><p>{project.description||'Описание пока не добавлено.'}</p><h3>Файл кейса</h3><Notice error={err}/>{busy?<p>Читаем материалы…</p>:c?<><strong>{c.filename||'Кейс введён вручную'}</strong><p>{c.extraction_status==='ready'?'Текст доступен команде.':'Файл принят, но текст не распознан.'} Версия {c.version}.</p>{c.text&&<details><summary>Посмотреть текст</summary><p className="case-preview">{c.text}</p></details>}</>:!err&&<p>В проекте пока нет кейса.</p>}{canEdit&&!busy&&<button className="quiet-button" onClick={()=>U(true)}>{c?'Загрузить новую версию':'Прикрепить файл кейса'}</button>}</div><div className="atlas-detail-foot"><button className="primary-action" onClick={()=>pick(project)}>Открыть мир <Icon name="next" size={16}/></button></div></Dialog>
}
