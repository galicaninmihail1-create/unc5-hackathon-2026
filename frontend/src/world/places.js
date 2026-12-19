import {harborLandings,gardenLandings} from './landings.js';
import * as T from 'three';
import { vec } from './model.js';
import { pillar,lane } from './masonry.js';
import { observatory } from './citadel.js';

export const climates={
  harbor:{label:'Штиль · тёплый морской свет',clear:0xd8e8db,high:0xc9d8bd,floor:0x90d6cc,deep:0x33858e,crest:0xdbf8e9,summer:1,depth:0x6faba0,fogNear:30,fogFar:75,sun:0xffe6b9,sunPower:2.55,sky:0xffefd4,skyPower:1.75,earth:0x718677},
  garden:{label:'Солнце · пыльца над садами',clear:0xf4dcc0,high:0xffe8c4,floor:0xead8b4,deep:0xd3a98c,crest:0xffecc4,summer:0,depth:0xcc9b83,fogNear:34,fogFar:91,sun:0xffddb4,sunPower:2.45,sky:0xffeed9,skyPower:1.95,earth:0x967f9f},
  observatory:{label:'Туман · тихий дождь',clear:0x8caaa1,high:0x698b89,floor:0x7ea598,deep:0x36575c,crest:0xbbd8c6,summer:1,depth:0x4f777a,fogNear:27,fogFar:72,sun:0xffe7ba,sunPower:1.17,sky:0xd4eae6,skyPower:2.15,earth:0x557178},
};

const cream=[0xc9ae8e,0xf2deb3,0xeccd9e];
const limestone=[0xb68c74,0xe2c098,0xe8cda4];
const moss=[0x658778,0xa9bea1,0x93aa94];
const coral=[0xbf775f,0xe6a285,0xebbf9f];
const timber=[0x87674e,0xdfb57b,0xc7996b];
const peach=[0xd39374,0xf3cb98,0xe2a684];
const petal=[0xac7184,0xe9afa4,0xf9cfb4];
const lilac=[0x94819e,0xdac6c8,0xc5acbb];
const honey=[0xd19c60,0xf5d088,0xf6d9a8];

function spindle(k,x,z,base,top,bottomR,topR,sides,paint,turn=0) {
  // Scale the square cross section close to the old circumradius. Variants
  // share broad planar sides but show a different split at their feet.
  const w=bottomR*1.68,d=bottomR*(sides===5?1.47:1.56);
  pillar(k,x,z,base,top,w,d,paint,{style:sides%2,angle:turn*.41,foot:top-base>2.1});
}
function tileLane(k,path,width,color) {
  for(let i=1;i<path.length;i++){
    const [xa,y,za]=path[i-1],[xb,,zb]=path[i];
    const d=Math.hypot(xb-xa,zb-za);
    if(d<.01)continue;
    k.box((xa+xb)/2,y+.007,(za+zb)/2,width,.014,d,color,Math.atan2(xb-xa,zb-za),{cast:false});
  }
}
function pedestal(k,x,z,base,top,w,d,palette,cap=.23) {
  k.slab(x,z,base,top,w,d,palette,true);
  k.box(x,top-cap-.12,z,w+.20,.16,d+.20,palette[2]??palette[1],0,{cast:false});
}

// A: ribbon archipelago. A low harbor alongside a distant lighthouse on a
// separate rock, with open sea between the west quay, middle breakwater and east reef.
export function harbor(k) {
  const {octagon,slab,arch,cottage,grille,lantern,railing,olive,cypress,planter,bench,crate,barrel,rock,boat,bridge,stairs,beam,column,box}=k;
  octagon(-10.2,2.7,-1.25,1.08,11.0,7.44,moss,.125);
  octagon(-10.2,2.48,.37,1.24,10.64,7.79,cream,.09);
  octagon(-1.0,-2.14,-1.13,1.61,6.21,6.24,limestone,.10);
  octagon(-1.0,-1.91,1.18,1.79,5.75,6.10,cream,.044);
  octagon(12.56,-3.82,-.87,.54,6.49,6.58,moss,.125);
  octagon(13.13,-4.43,.21,2.26,4.35,4.23,coral,.135);
  octagon(13.12,-4.4,1.92,2.47,4.11,4.60,cream,.125);
  octagon(6.7,4.49,-.82,.74,6.55,3.8,moss,.10);
  octagon(6.7,4.49,.47,.91,6.2,3.54,limestone,.105);
  // A separate ruin at the end of the breakwater is not a second residential block.
  spindle(k,11.45,-8.25,-.53,1.73,1.57,1.09,6,0xb37f68,.24);
  spindle(k,12.67,-7.90,-.88,1.91,1.34,.88,6,0xbce0bf,.4);
  spindle(k,-14.5,-1.17,-.70,1.51,1.37,.91,6,0xaab99b,.28);
  spindle(k,3.6,.0,-.8,1.36,1.17,.77,5,0xc4a890,.59);
  // Three ports chosen once, with continuous equal-width profiles from deck
  // to stone, landing to steps, and long causeway to the lighthouse stair.
  const joins={};
  const connect=(kind,id,a,b,w,mat,options)=>lane(k,joins,kind,id,a,b,w,mat,options);
  // West timber apron, then a straight limestone flight.
  slab(-4.665,.10,.61,1.163,.43,1.46,cream,false);
  slab(-3.9575,.10,1.04,1.79,.165,1.46,cream,false);
  connect('bridge','west-planks',[-4.88,1.24,.10],[-4.45,1.24,.10],1.46,timber,{wood:true});
  const westFlight=connect('stairs','west-stair',[-4.45,1.24,.10],[-4.04,1.79,.10],1.46,cream,{steps:4});

  // The waterside spur has a positive-size square turning landing. Side rails
  // are oriented along the outgoing leg and stop before the other profile.
  const frontFlight=connect('stairs','front-stair',[-.61,1.79,1.14],[-.61,.91,2.58],1.59,cream,{steps:7});
  slab(-.61,3.39,.35,.91,1.68,1.62,limestone,false);
  railing([-1.38,.91,2.74],[-1.38,.91,4.12],0xe6c093);
  railing([-1.30,.91,4.13],[.084,.91,4.13],0xe6c093);
  slab(3.485,3.39,.32,.91,.23,1.59,limestone,false);
  connect('bridge','front-span',[.23,.91,3.39],[3.37,.91,3.39],1.59,timber,{wood:true});

  // The bridge bypasses the tree and bench, meeting a squared stone abutment
  // before the visible island edge rather than disappearing through the rock.
  slab(2.0425,-3.43,1.15,1.79,.335,1.39,cream,false);
  connect('bridge','beacon-span',[2.21,1.79,-3.43],[10.14,1.79,-3.43],1.39,[0xbe9275,0xe8c6a1,0xe5b68f]);
  slab(10.9025,-3.43,1.53,2.47,.325,1.39,cream,false);
  const beaconFlight=connect('stairs','beacon-stair',[10.14,1.79,-3.43],[10.74,2.47,-3.43],1.39,cream,{steps:4});
  for(const x of [5.56,8.33])spindle(k,x,-3.43,-.75,1.41,.66,.40,7,0xa68774,.08);
  stairs([-12.0,1.24,5.54],[-12.0,.43,6.89],1.90,cream,6);
  bridge([-12,.43,6.89],[-12,.43,10.20],1.90,timber,{wood:true,rails:false});
  const pierFlight=stairs([7.03,.91,5.92],[7.03,.38,7.06],1.36,cream,5);
  bridge([7.03,.38,7.06],[7.03,.38,8.85],1.48,timber,{wood:true,rails:false});
  for(const [x,z] of [[-12.86,7.29],[-11.14,7.29],[-12.86,9.95],[-11.14,9.95],[6.38,7.29],[7.68,7.29],[6.38,8.73],[7.68,8.73]])
    column(x,.02,z,.14,1.24,0x826b57);

  // The working quarter is a low procession of connected rooflines rather than
  // a vertical city; the only tall landmark is the beacon across the channel.
  cottage(-10.4,1.24,.39,3.72,1.80,1.79,{wall:0xf4d5a5,roof:0x5f8673,trim:0xffe6bc,task:'HK-128',awn:true,roofType:'mono'});
  cottage(-13.29,1.24,2.42,1.78,1.64,2.34,{wall:0xe9b38e,roof:0xbe795f,trim:0xffe3b1,loft:true,roofType:'mono'});
  cottage(-7.23,1.24,1.30,1.92,1.58,2.08,{wall:0xddddb7,roof:0xa87864,loft:false,roofType:'terrace'});
  cottage(7.51,.91,4.11,2.67,1.73,1.52,{wall:0xeccb9f,roof:0xc07b63,trim:0xffe4ad,task:'HK-134',roofType:'mono'});
  cottage(-1.01,1.79,-3.08,2.51,2.09,1.91,{wall:0xdfb898,roof:0x628877,trim:0xffe4bc,roofType:'terrace'});
  arch(-2.39,1.79,-.67,2.47,2.62,.45,0xe2b28a,0xffddb5);
  const designStop=[-10.43,1.24,2.07];
  tileLane(k,[[-12.30,1.24,4.72],[-10.39,1.24,4.72],[-10.43,1.24,2.07]],1.37,0xf8e3b9);
  railing([-14.50,1.24,3.19],[-14.5,1.24,4.39],0xe9b785);
  railing([-14.17,1.24,5.66],[-13.06,1.24,5.66],0xe8bd90);
  railing([-10.6,1.24,5.9],[-6.43,1.24,5.9],0xf3d5a7);
  railing([-3.10,1.79,-4.66],[.82,1.79,-4.66],0xf1cfa1);
  railing([4.75,.91,5.76],[6.1,.91,5.76],0xefe1ba);
  for(const [x,y,z] of [[-13.90,1.24,5.18],[-8.23,1.24,4.37],[-5.48,1.24,2.15],[-1.40,1.79,-.44],[1.21,1.79,-1.52],[5.00,.91,4.79],[8.80,.91,5.25],[11.98,2.47,-3.21]])lantern(x,y,z,1.0);
  for(const [x,y,z,s] of [[-14.52,1.24,3.79,.97],[-7.6,1.24,5.09,.92],[-8.24,1.24,.32,.72],[-2.63,1.79,-3.86,.98],[.98,1.79,-3.88,.83],[5.82,.91,3.99,.92],[14.5,2.47,-3.51,.89]])
    olive(x,y,z,s,0x739366);
  cypress(-.27,1.79,-.12,.84,0x5f8876);cypress(13.95,2.47,-5.64,.87,0x557c70);
  for(const [x,y,z,w] of [[-9.17,1.24,2.36,1.21],[-7.2,1.24,4.71,1.3],[-13.61,1.24,4.72,.79],[-1.24,1.79,-1.08,1.1],[7.9,.91,5.01,.99],[12.35,2.47,-3.22,.81]])planter(x,y,z,w,0x819d72);
  for(const a of [[-13.36,1.24,4.6],[-8.54,1.24,5.27],[.78,1.79,-1.69]])bench(...a,.97);
  crate(-11.49,.46,9.77);crate(-12.52,.46,9.55,.36);barrel(-12.57,.46,8.27);
  barrel(7.59,.38,8.36,.34);crate(7.56,.38,8.66,.25);crate(8.65,.91,4.58,.52);
  // Polygonal red rock shore and square masonry beacon as a contrast to the roofs.
  pedestal(k,13.07,-4.41,2.47,3.37,2.64,2.47,cream);
  slab(13.08,-4.43,3.37,6.63,1.92,1.95,coral);
  arch(13.08,2.47,-3.28,1.53,2.58,.24,0xf1c39b,0xffe0b0,0,{task:'HK-141'});
  box(13.08,3.11,-3.43,.45,1.21,.053,0x64776b,0,{task:'HK-141',cast:false});
  grille(13.08,5.44,-3.418,.52,.71,0xffd9a6,0x577a6e);
  slab(13.08,-4.43,6.63,6.98,2.29,2.28,cream);
  for(const a of [-1,1])for(const b of [-1,1])box(13.08+a*.66,7.61,-4.43+b*.60,.14,1.27,.14,0x996149);
  column(13.08,7.57,-4.43,.42,1.09,0xefbf74);
  const roof=k.geometry('beacon',1,()=>new T.ConeGeometry(1,1,4));
  k.put(roof,k.material(0xb66e56),[13.08,8.51,-4.43],[1.62,.88,1.62],[0,Math.PI/4,0]);
  column(13.08,9.12,-4.43,.024,.52,0xa26751);
  for(const [x,z,r] of [[-15.67,3.43,.77],[-15.72,2.4,.51],[-7.7,6.6,.54],[-6.31,6.04,.71],[3.57,5.76,.66],[9.90,4.08,.88],[10.38,3.93,.62],[14.9,-1.18,1.06],[16.4,-3.62,.79],[10.74,-6.61,.71]])rock(x,-.03,z,r,r*.44,r*.75,0x9dae90,x);
  const boats=[boat(-13.58,-.02,9.10,.33,0xa9755f,0xf2d098,false),boat(8.35,-.04,7.39,-.23,0x4c8271,0xffe9bd),boat(-3.85,-.03,4.35,1.30,0x598677,0xe9c895)];
  beam([-12.86,.46,8.80],[-13.35,.20,9.15],.033,0xb89571,{cast:false});
  beam([7.68,.43,7.38],[8.17,.18,7.47],.030,0xb89571,{cast:false});
  return {
    ...harborLandings(k,westFlight,frontFlight,pierFlight,beaconFlight), taskPlatform:designStop,
    markers:{'HK-128':[-10.42,2.90,2.2],'HK-134':[7.48,2.69,5.15],'HK-141':[13.08,4.81,-3.16]},
    otherPeople:[[-11.72,1.24,3.04],[4.48,.91,4.47]],lead:[-8.91,1.24,4.18],
    target:[-.5,2.3,.80], angle:[16.5,18.2,36], fit:[18.9,8.45], limits:[18,7,13], boats, joins, inspections:{
      west:[-4.68,1.55,.10], front:[-.38,1.22,2.60], beacon:[1.74,2.04,-3.43],
    },
    waterspots:[[-12.12,8.15],[7.77,8.49],[-3.65,4.5],[14.93,-1.42],[2.65,-4.74]],
  };
}

// B: a slender, freestanding stair sculpture. Separate high supports carry
// three gardens; there is no shared ground platform or low quay.
export function garden(k) {
  const {slab,octagon,arch,grille,lantern,railing,olive,cypress,planter,bench,rock,stairs,column,beam,box}=k;
  spindle(k,-4.77,2.39,-1.15,8.19,1.82,1.35,7,0xd0a288,.13);
  spindle(k,-4.66,2.47,1.5,8.35,1.25,1.17,6,0xe7b28d,.03);
  spindle(k,-6.81,4.83,-1.4,5.01,.84,.64,5,0xe5aa91,-.28);
  spindle(k,1.22,-1.68,-1.57,18.55,2.14,1.45,7,0xb88794,.36);
  spindle(k,1.71,-1.12,-1.77,14.18,1.41,.84,5,0xcf9ba1,.28);
  spindle(k,3.93,-3.46,-1.13,12.48,1.12,.73,6,0xb693a6,.29);
  spindle(k,4.34,1.93,-1.53,12.67,1.70,1.01,6,0xcba38d,.36);
  spindle(k,6.57,2.33,-1.54,11.20,.95,.56,6,0xd0a097,.49);
  spindle(k,-1.32,-5.26,-1.54,15.2,.88,.57,6,0xd9ad91,.13);

  octagon(-6.87,4.02,4.93,5.68,4.69,4.37,lilac,.125);
  pedestal(k,-4.77,1.93,7.93,8.84,4.12,4.08,peach);
  pedestal(k,-4.84,1.23,8.84,9.02,3.60,2.4,cream);
  octagon(.51,-3.65,14.12,15.27,6.09,4.85,petal,.13);
  slab(4.44,2.0,12.15,13.40,4.68,3.55,lilac);
  octagon(4.44,2.0,13.18,13.62,4.54,3.75,honey,.125);
  octagon(1.0,-1.43,17.90,19.01,5.94,4.89,peach,.125);
  octagon(1.02,-1.46,18.77,19.24,5.68,4.66,cream,.135);
  slab(1.02,-1.87,19.24,19.48,3.8,3.31,honey);
  // Slender, intentionally offset ramps between decks, with side support only.
  const approach=[-8.55,5.68,3.92];
  const turn=[-8.55,7.12,2.29];
  slab(-8.58,2.23,6.84,7.12,1.20,1.23,lilac,false);
  const riseA=stairs(approach,turn,1.22,cream,7);
  const riseB=stairs(turn,[-6.83,8.84,2.29],1.22,cream,8);
  const stop=[-4.9,8.84,2.64];
  const riseC=stairs([-2.73,8.84,1.97],[-.77,11.38,.21],1.24,peach,10);
  slab(-.39,.23,11.05,11.38,.88,1.10,lilac,false);
  const riseD=stairs([-.08,11.38,.14],[2.25,13.62,1.29],1.19,honey,10);
  const riseE=stairs([3.72,13.62,.20],[2.72,15.27,-1.53],1.22,cream,8);
  const riseF=stairs([-1.83,15.27,-2.19],[-.96,17.05,-.97],1.11,petal,8);
  slab(-.96,-.99,16.75,17.05,1.18,1.34,lilac,false);
  const riseG=stairs([-.48,17.05,-.98],[.18,19.24,-.05],1.11,cream,10);
  // The original inner stairs disappear beneath the pavilion's solid core.
  // An external folded stair rises along the east face, like a garden loggia.
  slab(3.23,-2.75,14.95,15.27,.40,1.02,petal,false);
  const ascent1=stairs([3.43,15.27,-2.75],[5.15,17.13,-2.75],1.02,petal,9);
  slab(5.66,-2.75,16.79,17.13,1.02,1.02,lilac,false);
  const ascent2=stairs([5.65,17.13,-2.24],[5.65,19.24,-.535],1.02,honey,10);
  slab(4.60,-.04,18.86,19.24,3.10,.99,cream,false);
  // The return landing is cantilevered; the two flights and its walkable slab stay intact.
  for(const [x,y,z] of [[-8.55,7.12,2.29],[-.73,11.38,.23],[2.72,15.27,-1.53],[-.96,17.05,-.99]]){
    // Slender ceramic brackets visually bear the stair corners.
    spindle(k,x,z,y-1.42,y-.14,.29,.43,6,0xcea097,.10);
  }
  const task=(id)=>({task:id});
  // No gabled homes in this scene: rectangular wall slots, freestanding arches,
  // lantern-shaped classrooms, slender weather vanes and an open double pavilion.
  arch(-4.76,9.02,.76,2.91,3.55,.65,0xe2a18c,0xfee2ab,0,task('HK-128'));
  arch(-4.76,9.02,.67,2.33,2.93,.55,0xeaad96,0xf4c593,0,task('HK-128'));
  box(-4.76,9.77,-.27,1.92,1.48,.29,0xcf939f,0,task('HK-128'));
  spindle(k,5.18,1.52,13.62,15.46,.86,.75,8,0xd498a7,.12);
  spindle(k,5.18,1.52,15.46,16.17,.97,.18,8,0x9d799c,.12);
  arch(5.18,13.62,2.20,1.29,2.0,.27,0xd994a1,0xffd9a4,0,task('HK-134'));
  grille(5.18,14.49,2.41,.43,.54,0xffddaa,0x87718b);
  arch(-.49,15.27,-4.19,1.99,2.79,1.22,0xc186a1,0xf4ceaa,0,task('HK-141'));
  grille(.30,16.78,-3.50,.27,.54,0xffdfa9,0x8d6e8d);
  arch(1.09,19.48,-1.9,3.24,4.04,.78,0xeab38c,0xffdea1);
  arch(1.09,19.48,-1.9,3.17,3.96,.79,0xd79c87,0xffd896,Math.PI/2);
  // Two extra planted ledges behind the stairs enlarge the garden without
  // connecting its feet to a single plinth.
  pillar(k,-2.93,-5.11,-1.33,14.95,1.49,1.24,0xcda494,{style:0,angle:.05});
  slab(-2.21,-4.96,14.94,15.27,2.07,2.36,lilac,false);
  planter(-2.39,15.27,-4.29,1.58,0xa1a878,1);
  spindle(k,3.40,-2.79,17.31,19.05,.66,.48,6,0xd9a789,.09);
  slab(3.17,-2.76,19.03,19.24,1.13,1.74,peach,false);
  // A square lantern over the open pavilion extends the skyline.
  k.box(1.09,23.57,-1.90,2.81,.31,2.10,0xf4ce9e);
  for(const [x,z] of [[.07,-2.55],[2.11,-2.55],[.07,-1.25],[2.11,-1.25]])
    k.box(x,24.15,z,.21,.87,.21,0xc08e84);
  k.box(1.09,24.68,-1.90,2.53,.25,1.75,0xe3ad93);
  const orb=k.geometry('garden-obelisk',1,()=>new T.OctahedronGeometry(1,0));
  k.put(orb,k.material(0xc49399),[1.09,25.11,-1.90],[.53,.45,.53],[0,.32,0]);
  railing([-8.78,5.68,4.01],[-8.78,5.68,5.17],0xffd0a6);
  railing([-8.11,5.68,5.93],[-5.51,5.68,5.93],0xffcc9e);
  railing([-6.51,8.84,3.62],[-3.07,8.84,3.62],0xf4c8a9);
  railing([2.57,13.62,3.5],[5.98,13.62,3.5],0xf3c3a5);
  railing([-.67,19.24,.10],[2.69,19.24,.10],0xffdda4);
  railing([-1.73,15.27,-4.59],[-1.73,15.27,-2.65],0xf9c4a8);
  for(const [x,y,z] of [[-8.18,5.68,4.9],[-6.33,8.84,3.54],[6.15,13.62,2.99],[.24,15.27,-5.24],[2.89,19.24,-1.21]])lantern(x,y,z,1.10);
  for(const [x,y,z,s] of [[-7.98,5.68,3.05,.72],[-3.23,8.84,.77,.94],[5.99,13.62,.90,.78],[1.60,15.27,-4.69,.99],[-.76,19.24,-2.63,.88]])
    olive(x,y,z,s,0xa4a872);
  cypress(-3.06,8.84,1.12,.83,0x7d977b);cypress(2.83,19.24,-2.43,.82,0x899f73);
  for(const [x,y,z,w] of [[-7.65,5.68,5.58,1.20],[-5.68,9.02,1.9,1.1],[-3.87,9.02,1.72,.70],[5.37,13.62,3.24,1.36],[.9,15.27,-2.88,1.59],[2.28,19.24,-.03,1.29],[-.37,19.24,-.66,1.02]])planter(x,y,z,w,0x9ca776,1);
  // Cascading foliage hangs independently of the walkable paths.
  for(const [x,y,z,n] of [[-2.85,8.84,2.78,5],[5.53,13.62,3.90,6],[-1.42,15.27,-4.82,7],[1.99,19.24,.33,6]]){
    for(let i=0;i<n;i++)rock(x+Math.sin(i*.88)*.17,y-.26-i*.32,z+.025,.35-i*.014,.36,.19,i%2?0xa9a96f:0x879a68,i*.24,{cast:false});
  }
  bench(-7.88,5.68,5.43,.89);
  const start=[-7.62,5.68,5.22];
  return {
    ...gardenLandings(k,riseA,riseB,riseC,riseD,riseE,ascent1,ascent2),taskPlatform:stop,
    markers:{'HK-128':[-4.78,10.54,2.03],'HK-134':[5.2,15.14,2.70],'HK-141':[-.50,17.03,-3.12]},
    otherPeople:[[-6.50,5.68,3.34],[-5.85,8.84,2.85]],lead:[3.92,13.62,3.05],
    target:[-.1,13.0,-.13], angle:[19.5,11.5,37],fit:[11.15,13.76],limits:[12,11,11], boats:[],waterspots:[],
    mist:[[-5,1.0,-6,.12],[-.2,2.1,1.6,.12],[-2.4,4.5,6.3,.13]],
  };
}

export const worlds={harbor,garden,observatory};
