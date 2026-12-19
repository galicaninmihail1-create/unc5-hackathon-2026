import Icon from './Icon.jsx';
import React,{useEffect,useRef} from 'react';
export function Dialog({title,onClose,children,wide=false}){const box=useRef(),close=useRef(onClose);close.current=onClose;useEffect(()=>{const el=box.current,previous=document.activeElement;el.showModal();return()=>{el.close();previous?.focus?.()}},[]);return <dialog ref={box} className={'sheet '+(wide?'wide':'')} onCancel={e=>{e.preventDefault();close.current()}}><div className="sheet-head"><span className="eyebrow"><i/> HAKAI</span><button aria-label="Закрыть" className="icon-button" onClick={onClose}><Icon name="close"/></button></div><h2>{title}</h2>{children}</dialog>}
export function Notice({error,msg}){return <>{error&&<div role="alert" className="warn">{error}</div>}{msg&&<div role="status" className="note">{msg}</div>}</>}
export function Empty({children}){return <p className="empty">{children}</p>}
export function Progress({metric,label='Задачи'}){const val=metric?.percent;return <div className="score"><div><span>{label}</span><b>{val==null?'Нет базы':Math.round(val)+'%'}</b></div><div className="track"><i style={{width:Math.max(0,Math.min(100,val||0))+'%'}}/></div>{metric&&<small>{metric.numerator} из {metric.denominator}</small>}</div>}

