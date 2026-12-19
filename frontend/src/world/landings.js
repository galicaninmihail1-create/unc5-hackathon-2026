import {soles} from './sole-profile.js';
import {vec} from './model.js';

// Crystals are attached to a place, never to an arbitrary percentile on a path.
// A berth has a walking knot (the visitor's feet) and its own clear display pad.
// Coordinates are authored in map space; all connector heights come from real decks.
function assembly(){
 const path=[],berths=[];
 const add=(...knots)=>{for(const t of knots)path.push(t.isVector3?t:vec(...t));};
 const berth=(feet,gem,n=berths.length+1)=>{add(feet);berths[n-1]={feet:vec(...feet),gem:vec(...gem)};};
 return {add,berth,result:id=>({activePath:Object.assign(path,{sole:soles[id]}),berths})};
}
export function harborLandings(k,west,front,pier,beacon){
 const {add,berth,result}=assembly();
 // The harbormaster's plaza sits between the houses and the waterfront,
 // not on the roofs. Follow the front of the neighbourhood then its east side.
 add([-12.0,1.24,4.90],[-11.50,1.24,4.02]);
 berth([-10.35,1.24,3.98],[-10.84,1.24,3.06]);
 add([-9.7,1.24,3.60],[-5.66,1.24,3.60],[-5.08,1.24,2.52],[-5.08,1.24,.10],...west,[-2.90,1.79,.10],[-2.90,1.79,.52]);
 berth([-2.65,1.79,.77],[-2.39,1.79,-.12]);
 // The lighthouse and southern jetty fork from the central courtyard. The
 // shared knot is a junction: routing never tours a branch it doesn't need.
 const fork=[-.61,1.79,.52];
 add([-2.11,1.79,.55],fork);
 const outward=[[.61,1.79,.50],[1.61,1.79,.33],[1.66,1.79,-1.30],[1.68,1.79,-3.43],[2.21,1.79,-3.43],...beacon,[11.36,2.47,-3.43],[11.52,2.47,-2.62],[12.10,2.47,-2.59]];
 add(...outward);berth([12.57,2.47,-2.56],[13.07,2.47,-2.66],3);
 add(...outward.slice().reverse(),fork,...front,[-.61,.91,3.39],[1.50,.91,3.39],[2.31,.91,3.39],[3.69,.91,3.39],[4.13,.91,3.39]);
 // Turn toward the waterfront immediately after the timber bridge. Pass
 // between the west lantern and the rail, then the open (door-facing)
 // side of the cottage; no part of the trip loops round its rear wall.
 add([4.32,.91,3.69],[4.42,.91,4.35],[4.47,.91,4.89],[4.73,.91,5.19],
     [5.26,.91,5.30],[6.15,.91,5.32],[6.76,.91,5.34],[7.03,.91,5.50],
     [7.03,.91,5.92],...pier,[7.24,.38,7.27]);
 berth([7.16,.38,7.33],[6.86,.38,8.07]);
 return result('harbor');
}
export function gardenLandings(k,riseA,riseB,riseC,riseD,riseE,riseF,riseG){
 const {add,berth,result}=assembly();
 add([-7.14,5.68,5.16]);berth([-6.50,5.68,5.00],[-5.58,5.68,4.59]);
 add([-6.47,5.68,4.35],[-7.35,5.68,4.23],[-8.55,5.68,4.09],...riseA.map((v,i)=>vec(v.x-.28*i/(riseA.length-1),v.y,v.z)),...riseB,[-6.09,8.84,2.71]);
 berth([-5.34,8.84,2.96],[-4.62,9.02,2.05]);
 add([-3.76,8.84,2.85],[-2.91,8.84,2.52],[-2.73,8.84,1.97],...riseC,[-.08,11.38,.14],...riseD,[2.67,13.62,1.81],[2.99,13.62,2.38]);
 berth([2.97,13.62,2.79],[4.12,13.62,2.86]);
 add([3.31,13.62,2.07],[3.68,13.62,1.28],[3.72,13.62,.20],...riseE.map((v,i)=>{const a=i/(riseE.length-1);return vec(v.x+.36*a,v.y,v.z-.17*a)}),[3.19,15.27,-1.86],[3.19,15.27,-2.65],[3.43,15.27,-2.75],...riseF,[5.62,17.13,-2.75],[5.65,17.13,-2.24],...riseG,[5.65,19.24,-.12],[3.68,19.24,-.12],[3.40,19.24,-.19]);
 // Stop on the upper pavilion's entrance apron, before its raised dais.
 // The crystal stays in the original place; the walker waits in front and
 // to its screen-right, with clearance from the planter, lamp and rail.
 berth([3.27,19.24,-.42],[1.87,19.48,-1.23]);
 return result('garden');
}
export function castleLandings(k,moat,ward,keep,westKeep){
 const {add,berth,result}=assembly();
 add([-5.72,2.42,11.30]);berth([-4.87,2.42,11.56],[-3.96,2.42,11.91]);
 add([-4.72,2.42,10.64],...moat,[-4.72,4.45,7.56]);
 add([-4.68,4.45,7.44]);
 add([-4.72,4.45,6.3],[-4.72,4.45,4.30],...ward,[-4.72,6.82,2.00],[-3.13,6.82,2.00],[-2.87,6.82,1.15],[-2.87,6.82,.59]);
 berth([-2.65,6.82,.51],[-1.60,6.82,.94],3);
 const crossing=[-2.28,6.82,-.10];
 add(crossing); const west=[[-3.08,6.82,-.33],[-6.61,6.82,-.33],...westKeep,[-6.60,9.72,-2.90]];
 add(...west);berth([-6.51,9.72,-3.18],[-6.76,9.72,-3.73],2);
 add(...west.slice().reverse(),crossing,[.45,6.82,.09],[3.72,6.82,.09],[4.48,6.82,-.425],...keep,[4.64,9.72,-2.86]);
 berth([4.62,9.72,-2.98],[4.02,9.72,-3.37],4);
 return result('observatory');
}
