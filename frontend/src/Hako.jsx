import React from 'react';
import Icon from './Icon.jsx';
export const moods={grabbed:'Испугался',idle:'Рядом',work:'В работе',walk:'В пути',success:'Этап принят',blocked:'Нужна помощь',thinking:'Проверяю состояние'};
export default function Hako({mood='idle',large=false}){return <span className={'pet-stage '+(large?'large':'')} role="img" aria-label={'Hako: '+(moods[mood]||moods.idle)} data-mood={mood}><span className="pet-shadow"/><span className="pet-body"><i className="pet-glaze"/><span className="pet-face"><i/><i/></span><b className="pet-mouth"/><i className="pet-mark"/></span><span className="pet-spark"><Icon name="spark" size={11}/></span></span>}
