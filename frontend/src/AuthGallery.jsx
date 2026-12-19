import React,{useEffect,useState} from 'react';
const frames=[['harbor','Тихая гавань'],['garden','Сад сигналов','?v=r11.1'],['observatory','Белая обсерватория']];
export default function AuthGallery(){
 const [active,set]=useState(0),[paused,pause]=useState(false);
 useEffect(()=>{const motion=matchMedia('(prefers-reduced-motion: reduce)');let timer;
 const sync=()=>{clearInterval(timer);if(!document.hidden&&!motion.matches&&!paused)timer=setInterval(()=>set(i=>(i+1)%3),7200);};
 sync();document.addEventListener('visibilitychange',sync);motion.addEventListener('change',sync);return()=>{clearInterval(timer);document.removeEventListener('visibilitychange',sync);motion.removeEventListener('change',sync)}},[paused]);
 return <><div className="auth-gallery" aria-hidden="true" data-world={frames[active][0]}>{frames.map(([id,,cacheKey=''],i)=><img key={id} src={'/atlas/'+id+'.webp'+cacheKey} className={i===active?'active':''} alt="" draggable="false" fetchPriority={i===0?'high':'auto'}/>)}</div><div className="atlas-caption" aria-hidden="true"><span>R11.1 · АТЛАС / 0{active+1}</span> {frames[active][1]}</div><button type="button" className="gallery-pause" aria-label={paused?'Продолжить слайд-шоу':'Приостановить слайд-шоу'} aria-pressed={paused} onClick={()=>pause(!paused)}>{paused?<svg viewBox="0 0 24 24"><path d="m8 5 11 7-11 7z"/></svg>:<svg viewBox="0 0 24 24"><path d="M8 5v14m8-14v14"/></svg>}</button></>;
}
