import React from 'react';
import paths from './atlas-icons.json';
export default function Icon({name,size=20}){return <svg className="atlas-icon" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" focusable="false" aria-hidden="true">{(paths[name]||[]).map((d,i)=><path key={i} d={d}/>)}</svg>;}
