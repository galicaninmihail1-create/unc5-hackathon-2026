const PREFIX='/api/v1';
export class ApiError extends Error{constructor(status,code,message){super(message);this.status=status;this.code=code;}}
export async function api(path,{method='GET',body,signal,key,allow401=false}={}){
 const writing=method!=='GET'; const headers={Accept:'application/json'};
 if(writing){headers['X-Hakai-CSRF']='1';headers['Idempotency-Key']=key||crypto.randomUUID();}
 const multipart=typeof FormData!=='undefined'&&body instanceof FormData;if(body!==undefined&&!multipart)headers['Content-Type']='application/json';
 let r;try{r=await fetch(PREFIX+path,{method,signal:signal||AbortSignal.timeout(20000),headers,credentials:'same-origin',cache:'no-store',body:body===undefined?undefined:multipart?body:JSON.stringify(body)});}
 catch(e){if(signal?.aborted)throw e;throw new ApiError(0,'offline','Нет связи с сервером. Проверьте подключение и повторите.');}
 if(r.status===204)return null;
 let payload=null;try{payload=await r.json();}catch{}
 if(!r.ok||!payload){if(r.status===401&&!allow401)window.dispatchEvent(new Event('hakai:session-ended'));
 let error=payload?.error;const details=Array.isArray(error?.details)?error.details.slice(0,2).map(d=>[d.location?.filter(k=>k!=='body')?.join('.'),d.message].filter(Boolean).join(': ')).join('; '):'';if(details)error={...error,message:error.message+' '+details};throw new ApiError(r.status,error?.code||'http_error',error?.message||('Сервер не ответил в ожидаемом формате ('+r.status+').'));}
 return payload;
}
export const PHASE={team_assembly:'Сбор команды',research:'Исследование',concept:'Концепция',planning:'Планирование',development:'Разработка',testing:'Проверка',defense:'Защита',closure:'Завершение'};
export const LABEL={todo:'К выполнению',in_progress:'В работе',blocked:'Заблокировано',review:'На проверке',done:'Принято',deferred:'Отложено',canceled:'Отменено',unavailable:'Недоступно',available:'Доступно',waiting_review:'Ожидает проверки',completed:'Пройдено',needs_review:'Нужно сверить',not_applicable:'Не применяется',teamlead:'Тимлид',member:'Участник',mentor:'Ментор',critical:'Критичный',high:'Высокий',medium:'Средний',low:'Низкий',waiting:'Ожидает',confirmed:'Подтверждено',ready_for_review:'Готово к проверке',queued:'В очереди',running:'Выполняется',succeeded:'Готово',failed:'Ошибка',stale:'Устарело',draft:'Черновик',submitted:'На проверке',closed:'Закрыто',private:'Личный',team:'Командный',lobby:'В лобби',active_task:'У задачи',active_tasks:'Есть активные задачи',milestone:'У контрольной точки'};
export const say=x=>LABEL[x]||PHASE[x]||x||'—';
export const MAPKEYS=['HK-128','HK-134','HK-141','HK-154']; // geometry anchor names, never domain IDs
