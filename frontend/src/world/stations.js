// The four physical berths are reused page by page. Keep each card at its
// home berth when possible, and never stack two visible tasks after filtering.
export function allocateStations(cards,milestones,visible){
 const index=new Map(),claimed=new Set();
 cards.forEach((card,i)=>index.set(card.id,i%4+1));
 milestones.forEach((m,i)=>index.set(m.id,i%4+1));
 const deferred=[];
 for(const t of visible){const n=index.get(t.id);if(claimed.has(n))deferred.push(t);else claimed.add(n);}
 for(const t of deferred){const n=[1,2,3,4].find(k=>!claimed.has(k));index.set(t.id,n);claimed.add(n);}
 return index;
}
