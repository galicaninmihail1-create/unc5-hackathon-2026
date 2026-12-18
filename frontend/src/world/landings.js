import {soles} from './sole-profile.js';
import {vec} from './model.js';

// Crystals are attached to a place, never to an arbitrary percentile on a path.
// A berth has a walking knot (the visitor's feet) and its own clear display pad.
// Coordinates are authored in map space; all connector heights come from real decks.
function assembly(){
 const path=[],berths=[];
 const add=(...knots)=>{for(const t of knots)path.push(t.isVector3?t:vec(...t));};
 const berth=(feet,gem)=>{add(feet);berths.push({feet:vec(...feet),gem:vec(...gem)});};
 return {add,berth,result:id=>({activePath:Object.assign(path,{sole:soles[id]}),berths})};
}
export function harborLandings(k,west,front,pier){
 const {add,berth,result}=assembly();
 // The harbormaster's plaza sits between the houses and the waterfront,
 // not on the roofs. Follow the front of the neighbourhood then its east side.
 add([-12.0,1.24,4.90],[-11.50,1.24,4.02]);
 berth([-10.35,1.24,3.98],[-10.99,1.24,4.79]);
 add([-9.7,1.24,3.60],[-5.66,1.24,3.60],[-5.08,1.24,2.52],[-5.08,1.24,.10],...west,[-2.90,1.79,.10],[-2.90,1.79,.52]);
 berth([-2.65,1.79,.77],[-3.51,1.79,.56]);
 add([-2.11,1.79,.55],[-.61,1.79,.52],...front,[-.61,.91,3.39],[1.50,.91,3.39]);
 // The first two stations are on the west and middle stone surfaces.
 // The last two use a promenade and its timber pier, not roofs or sea.
 add([2.31,.91,3.39],[3.69,.91,3.39],[4.13,.91,3.39]);
 berth([4.75,.91,3.47],[4.15,.91,4.55]);
 add([5.00,.91,2.99],[6.68,.91,2.99],[9.36,.91,2.99],[9.36,.91,4.18]);
 add([9.34,.91,4.40]);
 add([9.34,.91,5.72],[7.38,.91,5.69],[7.03,.91,5.92],...pier,[7.24,.38,7.27]);
 berth([7.16,.38,7.33],[6.79,.38,8.37]);
 return result('harbor');
}
export function gardenLandings(k,riseA,riseB,riseC,riseD,riseE){
 const {add,berth,result}=assembly();
 add([-7.14,5.68,5.16]);berth([-6.50,5.68,5.00],[-5.58,5.68,4.59]);
 add([-6.47,5.68,4.35],[-7.35,5.68,4.23],[-8.55,5.68,4.09],...riseA.map((v,i)=>vec(v.x-.28*i/(riseA.length-1),v.y,v.z)),...riseB,[-6.09,8.84,2.71]);
 berth([-5.34,8.84,2.96],[-4.62,9.02,2.05]);
 add([-3.76,8.84,2.85],[-2.91,8.84,2.52],[-2.73,8.84,1.97],...riseC,[-.08,11.38,.14],...riseD,[2.67,13.62,1.81],[2.99,13.62,2.38]);
 berth([2.97,13.62,2.79],[4.12,13.62,2.86]);
 add([3.31,13.62,2.07],[3.68,13.62,1.28],[3.72,13.62,.20],...riseE.map((v,i)=>{const a=i/(riseE.length-1);return vec(v.x+.36*a,v.y,v.z-.17*a)}),[3.11,15.27,-1.87]);
 berth([3.11,15.27,-2.14],[3.10,15.27,-3.86]);
 return result('garden');
}
export function castleLandings(k,moat,ward,keep){
 const {add,berth,result}=assembly();
 add([-5.72,2.42,11.30]);berth([-4.87,2.42,11.56],[-3.96,2.42,11.91]);
 add([-4.72,2.42,10.64],...moat,[-4.72,4.45,7.56]);
 berth([-4.68,4.45,7.44],[-5.37,4.45,7.93]);
 add([-4.72,4.45,6.3],[-4.72,4.45,4.30],...ward,[-4.72,6.82,2.00],[-3.13,6.82,2.00],[-2.87,6.82,1.15],[-2.87,6.82,.59]);
 berth([-2.65,6.82,.51],[-1.60,6.82,.94]);
 add([-2.28,6.82,-.10],[.45,6.82,.09],[3.72,6.82,.09],[4.48,6.82,-.425],...keep,[4.64,9.72,-2.86]);
 berth([4.62,9.72,-2.98],[3.75,9.72,-3.17]);
 return result('observatory');
}
