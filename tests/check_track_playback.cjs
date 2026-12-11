const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const html=fs.readFileSync(path.join(__dirname,'..','timeline.html'),'utf8');
const a=html.indexOf('  /* ---------- 连播 / 轨道播放 ---------- */');
const b=html.indexOf('  /* ---------- 控件 ---------- */',a);
assert(a>=0&&b>a);
function engine(src='video',compact=false,playOrder=[]){
  let now=0,id=0,head=0,renders=0;const timers=new Map(),frames=new Map(),listeners=new Map();
  const audio={paused:true,pause(){this.paused=true;},currentTime:0};
  const video={src,paused:true,seeking:false,readyState:4,error:null,ended:false,playbackRate:1,currentTime:0,
    getAttribute(){return this.src;},
    addEventListener(name,fn){if(!listeners.has(name))listeners.set(name,new Set());listeners.get(name).add(fn);},
    removeEventListener(name,fn){listeners.get(name)?.delete(fn);},
    play(){this.paused=false;emit('playing');return Promise.resolve();},
    pause(){const was=this.paused;this.paused=true;if(!was)emit('pause');}};
  function emit(name){for(const fn of [...(listeners.get(name)||[])])fn();}
  const segments=[{start:1,end:3},{start:6,end:8}];
  if(playOrder.length)segments.forEach((segment,i)=>Object.assign(segment,{src:String(i),track:'scenes'}));
  const mappingStart=html.indexOf('function orderPreviewScenes('),mappingEnd=html.indexOf('/* ============ 渲染主体',mappingStart);
  const mapping=html.slice(mappingStart,mappingEnd);
  const build=new Function(mapping+';return buildCompactTimeline;')();
  const compactMap=build(segments.map(segment=>({...segment,track:'scenes'})),playOrder);
  const playheadCode=html.slice(html.indexOf('  function gotoTime('),html.indexOf('  function refreshVideoMsg('));
  const laneSeekCode=html.slice(html.indexOf('  function seekPreviewLane('),html.indexOf('  function segEl('));
  const scroll={clientWidth:100,scrollLeft:0},inner={clientWidth:compact?80:240},playhead={style:{}};
  let selected=[];
  const get=new Function('video','$','window','performance','setTimeout','clearTimeout','requestAnimationFrame',
    'cancelAnimationFrame','render','msg','laneNameOf','fmt','selectedOf','segsForKey','seekPlayback',
    'updateDialogCursor','compactPreview','compactTimeline','playOrder','scroll','inner',
    'let my=1,GEN=1,curT=0,playbackAnchored=false;'+
    'const previewTracks=[{key:"pv1",play_order:playOrder}],DUR=20,pps=10,LABELW=40;'+
    'const compactPreviewKey="pv1",displayTime=t=>compactPreview?compactTimeline.toDisplay(t):t,sourceTime=t=>compactPreview?compactTimeline.toSource(t):t;'+
    'let trackPlay={active:false,paused:false,k:null,idx:0,segs:[],mode:null,position:0};'+
    'let simTimer=null,playbackRaf=null,playbackEndTimer=null,playRun=0,pendingPlayMetadata=null,metadataTimer=null,playbackWatchdog=null;'+
    'const previewPlaybackClips=clips=>clips;function refreshVideoMsg(){}'+
    mapping+playheadCode+laneSeekCode+html.slice(a,b)+
    ';return {startPlay,playLane,pauseTrackPlay,resumeTrackPlay,stopTrackPlay,gotoTime,seekPreviewLane,state:()=>trackPlay};');
  const api=get(video,id=>id==='audioAlt'?audio:id==='playhead'?playhead:{style:{},innerHTML:''},{},
    {now:()=>now},(fn,ms)=>{const n=++id;timers.set(n,{fn,at:now+ms});return n;},n=>timers.delete(n),
    fn=>{const n=++id;frames.set(n,fn);return n;},n=>frames.delete(n),()=>renders++,()=>{},x=>x,String,
    ()=>selected,()=>segments,t=>{video.currentTime=t;audio.currentTime=t;},t=>head=t,compact,compactMap,playOrder,scroll,inner);
  function advance(ms){const end=now+ms;let count=0;
    while(true){const next=[...timers].filter(([n,t])=>t.at<=end).sort((a,b)=>a[1].at-b[1].at)[0];
      if(!next)break;assert(++count<1000);now=next[1].at;timers.delete(next[0]);next[1].fn();}
    now=end;
  }
  function frame(){const next=frames.entries().next().value;if(next){frames.delete(next[0]);next[1]();}}
  return {api,video,audio,emit,advance,frame,segments,scroll,playhead,select:clips=>{selected=clips;},head:()=>head,renders:()=>renders};
}
{
  const e=engine();
  e.api.gotoTime(6);assert.equal(e.scroll.scrollLeft,0,'manual seeking does not auto-scroll');
  e.video.play();
  e.video.currentTime=5;e.emit('timeupdate');assert.equal(e.scroll.scrollLeft,0);
  e.video.currentTime=6;e.emit('timeupdate');assert.equal(e.scroll.scrollLeft,30);
  assert.equal(parseFloat(e.playhead.style.left)-e.scroll.scrollLeft,70,'center excludes the sticky labels');
  e.video.currentTime=7;e.emit('timeupdate');assert.equal(e.scroll.scrollLeft,30);
  e.video.currentTime=19;e.emit('timeupdate');assert.equal(e.scroll.scrollLeft,140,'scroll is capped at the end');
}
{
  const e=engine('video',true);e.scroll.clientWidth=60;
  e.api.playLane('pv1');assert.equal(e.scroll.scrollLeft,0);
  e.video.currentTime=3;e.emit('timeupdate');
  assert.equal(e.video.currentTime,6);assert.equal(e.scroll.scrollLeft,10,'compact playback uses the projected position');
}
{
  const e=engine('');e.api.startPlay('one',[{start:5,end:7}]);
  assert.equal(e.scroll.scrollLeft,0);
  e.advance(800);assert.equal(e.scroll.scrollLeft,28,'simulated playback follows when the line touches the edge');
  assert.equal(parseFloat(e.playhead.style.left)-e.scroll.scrollLeft,70);
}
{
  const e=engine();e.api.playLane('pv1');assert.equal(e.video.currentTime,1);assert(!e.video.paused);
  e.video.currentTime=2;e.emit('timeupdate');e.api.playLane('pv1');
  assert(e.api.state().active&&e.api.state().paused);assert(e.video.paused&&e.audio.paused);
  e.advance(2000);assert(e.api.state().paused);assert.equal(e.api.state().mode,'video');
  e.api.playLane('pv1');assert.equal(e.video.currentTime,2);assert(!e.api.state().paused);
  e.video.currentTime=3;e.emit('timeupdate');assert.equal(e.video.currentTime,6);assert.equal(e.api.state().idx,1);
  e.video.currentTime=8;e.frame();assert(!e.api.state().active);assert(e.video.paused&&e.audio.paused);
  assert.equal(e.head(),8);
  e.api.gotoTime(0);e.api.playLane('pv1');assert.equal(e.video.currentTime,1);
  e.api.stopTrackPlay(true);assert(!e.api.state().active);assert(e.video.paused);
}
{
  const e=engine();e.api.gotoTime(6.5);e.api.playLane('pv1');
  assert.equal(e.video.currentTime,6.5);assert.equal(e.api.state().idx,1);
  e.api.pauseTrackPlay();e.video.currentTime=2;e.emit('seeked');
  e.api.playLane('pv1');assert.equal(e.video.currentTime,2);assert.equal(e.api.state().idx,0);
  e.video.currentTime=3;e.emit('timeupdate');assert.equal(e.video.currentTime,6);
}
{
  const e=engine();e.api.playLane('pv1');e.video.currentTime=2;e.api.pauseTrackPlay();
  e.video.currentTime=4;e.emit('seeked');e.video.play();
  assert.equal(e.video.currentTime,4);assert(!e.video.paused);assert(!e.api.state().active);
}
{
  const e=engine();e.api.playLane('pv1');e.video.currentTime=2;e.api.pauseTrackPlay();
  e.video.currentTime=4;e.emit('seeked');e.api.playLane('pv1');
  assert.equal(e.video.currentTime,6);assert.equal(e.api.state().idx,1);
}
{
  const e=engine();e.api.playLane('pv1');e.video.currentTime=2;e.api.pauseTrackPlay();
  e.video.currentTime=9;e.emit('seeked');e.api.playLane('pv1');
  assert(e.api.state().paused);assert.equal(e.video.currentTime,9);
}
{
  const e=engine();e.api.startPlay('one',[{start:10,end:11}]);
  e.video.currentTime=10.5;e.video.pause();assert(e.api.state().paused);
  e.video.play();assert(!e.api.state().paused);assert.equal(e.video.currentTime,10.5);
  e.video.currentTime=11;e.emit('timeupdate');assert(e.video.paused);assert(!e.api.state().active);
}
{
  const e=engine();e.video.play();e.video.currentTime=4;e.video.pause();
  e.api.playLane('pv1');assert.equal(e.video.currentTime,6);
  e.video.currentTime=6.5;e.video.pause();e.api.playLane('pv1');
  assert.equal(e.video.currentTime,6.5);assert(!e.api.state().paused);
  e.video.currentTime=6.7;e.video.paused=true;
  e.api.playLane('pv1');e.emit('pause');
  assert.equal(e.video.currentTime,6.7);assert(!e.api.state().paused);
  e.api.stopTrackPlay(true);e.video.currentTime=4;e.emit('seeked');
  e.api.playLane('pv1');assert.equal(e.video.currentTime,6);
}
{
  const e=engine();e.select([e.segments[0]]);e.api.playLane('pv1');
  e.video.currentTime=2;e.api.playLane('pv1');e.select([]);e.api.playLane('pv1');
  assert.equal(e.video.currentTime,2);assert.deepEqual(e.api.state().segs,e.segments);
  e.video.currentTime=3;e.emit('timeupdate');assert.equal(e.video.currentTime,6);
}
for(const compact of [false,true]){
  const e=engine('video',compact);e.api.gotoTime(6.5);e.api.playLane('pv1');
  e.api.playLane('pv1');e.select([e.segments[0]]);e.api.playLane('pv1');
  assert.equal(e.video.currentTime,1);assert(!e.api.state().paused);
  assert.equal(e.api.state().segs.length,1);
  e.video.currentTime=2;e.video.pause();e.api.playLane('pv1');
  assert.equal(e.video.currentTime,2);
  e.video.pause();e.select([e.segments[1]]);e.api.playLane('pv1');
  assert.equal(e.video.currentTime,6);
}
for(const compact of [false,true]){
  const e=engine('video',compact),body={getBoundingClientRect:()=>({left:100})};
  e.api.playLane('pv1');e.api.playLane('pv1');
  e.api.seekPreviewLane(body,compact?125:165);
  assert.equal(e.head(),6.5);e.api.playLane('pv1');assert.equal(e.video.currentTime,6.5);
  e.video.pause();e.api.seekPreviewLane(body,compact?120:140);
  e.api.playLane('pv1');assert.equal(e.video.currentTime,6);
}
{
  const e=engine('video',false,['1','0']);
  e.api.gotoTime(4);e.select(e.segments);e.api.playLane('pv1');
  assert.equal(e.video.currentTime,6);
}
{
  const e=engine('video',false,['1','0']);
  e.api.playLane('pv1');assert.equal(e.video.currentTime,6);
  e.video.currentTime=8;e.emit('timeupdate');assert.equal(e.video.currentTime,1);
  e.api.stopTrackPlay(true);e.api.gotoTime(4);e.api.playLane('pv1');
  assert.equal(e.video.currentTime,6);
}
{
  const e=engine('video',true,['1','0']);
  e.video.play();assert.equal(e.video.currentTime,6);
  const body={getBoundingClientRect:()=>({left:100})};
  e.api.seekPreviewLane(body,120);
  assert.equal(e.video.currentTime,1);
  assert.equal(e.api.state().idx,1);
  e.video.currentTime=3;e.emit('timeupdate');
  assert(!e.api.state().active);
}
{
  const e=engine('video',true,['1','0']);
  e.api.startPlay('pv1:voice',[{start:1.5,end:2},{start:7,end:7.5}],7.8);
  assert.equal(e.video.currentTime,1.5);
}
{
  const e=engine('');e.api.startPlay('sim',[{start:0,end:2}]);e.advance(500);
  assert(Math.abs(e.head()-.5)<.01);e.api.pauseTrackPlay();e.advance(3000);
  assert(Math.abs(e.head()-.5)<.01);e.api.resumeTrackPlay();e.advance(1500);
  assert(!e.api.state().active);assert.equal(e.head(),2);
}
{
  const e=engine();e.video.readyState=0;e.api.startPlay('old',[{start:1,end:3}]);
  e.api.startPlay('new',[{start:12,end:14}]);e.video.readyState=4;e.emit('loadedmetadata');
  assert.equal(e.api.state().k,'new');assert.equal(e.video.currentTime,12);
  e.api.pauseTrackPlay();e.advance(5000);assert(e.api.state().paused);assert.equal(e.video.currentTime,12);
}
{
  const e=engine();e.api.playLane('pv1');
  e.video.currentTime=2.2;e.api.pauseTrackPlay();assert.equal(e.api.state().position,2.2);
  e.api.playLane('pv1');assert.equal(e.video.currentTime,2.2);assert(!e.api.state().paused);
  // Native media events are queued in browsers; an old pause can arrive after play.
  e.emit('pause');assert(!e.api.state().paused);assert(!e.video.paused);
  e.video.currentTime=3;e.emit('timeupdate');assert.equal(e.video.currentTime,6);
  e.video.currentTime=6.8;e.emit('timeupdate');e.api.pauseTrackPlay();e.api.stopTrackPlay(true);
  assert(!e.api.state().active);assert.equal(e.video.currentTime,6.8);assert.equal(e.head(),6.8);
  assert(e.video.paused&&e.audio.paused);e.advance(5000);assert.equal(e.head(),6.8);
  e.emit('seeked');e.emit('timeupdate');e.api.playLane('pv1');assert.equal(e.video.currentTime,1);
  e.api.stopTrackPlay(true);e.api.gotoTime(2.4);
  e.api.playLane('pv1');assert.equal(e.video.currentTime,2.4);assert(!e.api.state().paused);
}
{
  const e=engine('');e.api.playLane('pv1');e.advance(700);e.api.pauseTrackPlay();
  const stoppedAt=e.head();assert(stoppedAt>1);
  e.api.stopTrackPlay(true);assert.equal(e.head(),stoppedAt);
  e.api.playLane('pv1');assert.equal(e.head(),1);
  e.api.stopTrackPlay(true);e.api.gotoTime(6.5);
  e.api.playLane('pv1');assert.equal(e.head(),6.5);assert(!e.api.state().paused);
}
{
  const e=engine('video',true);e.video.play();
  assert(e.api.state().active);assert.equal(e.video.currentTime,1);
  e.video.currentTime=3;e.emit('timeupdate');assert.equal(e.video.currentTime,6);
  e.video.currentTime=8;e.emit('timeupdate');assert(e.video.paused);
  e.video.play();assert.equal(e.video.currentTime,1);
  e.video.currentTime=2;e.api.pauseTrackPlay();e.video.currentTime=4;e.emit('seeked');e.video.play();
  assert.equal(e.video.currentTime,6);assert(e.api.state().active);
  e.api.stopTrackPlay(true);e.api.playLane('pv1');assert.equal(e.video.currentTime,1);
}
{
  const e=engine('video',true);e.api.startPlay('voice',[{start:2,end:7}]);
  assert.deepEqual(e.api.state().segs,[{start:2,end:3},{start:6,end:7}]);
}
{
  const e=engine('video',true);e.api.startPlay('overlap',[{start:1,end:2},{start:1.5,end:3}]);
  assert.deepEqual(e.api.state().segs,[{start:1,end:3}]);
}
{
  const e=engine('video',true);e.api.startPlay('__audio-drop__',[{start:3.2,end:4.2}],3.2,[],true);
  assert.equal(e.video.currentTime,3.2);
  e.video.currentTime=4.2;e.emit('timeupdate');assert(e.video.paused);
}
{
  const video={currentTime:0,paused:true,playbackRate:2,volume:.5,readyState:4,muted:false};
  const audio={currentTime:0,paused:true,duration:7,readyState:4,pause(){this.paused=true;}};
  const ranges=html.slice(html.indexOf('let audioSyncRanges='),html.indexOf('function audioStatus('));
  const playback=html.slice(html.indexOf('function applySelectedAudio('),html.indexOf('function seekPlayback('));
  const api=new Function('$','playAltAudio','requestAnimationFrame',`
    let selectedAudioChoice='stream:1';
    ${ranges}${playback}
    altAudioReady=true;
    return {syncAlt, setAudioSync, audioOffsetAt, validateAudioSyncPoints, validateAudioSyncRanges,
      replaceAudioSyncRanges,waveformPieces,detectAudioDrops,projectAudioDrops};
  `)(id=>id==='video'?video:audio,()=>{audio.paused=false;},()=>1);
  const sync=api.validateAudioSyncRanges([{start:0,end:2,offset_ms:250},{start:4,end:7,offset_ms:-500}]);
  api.setAudioSync(sync,[],7);
  assert.throws(()=>api.validateAudioSyncRanges([...sync,sync[0]]));
  assert.deepEqual(api.replaceAudioSyncRanges(sync,1,5,0),[
    {start:0,end:1,offset_ms:250},{start:5,end:7,offset_ms:-500},
  ]);
  assert.deepEqual(api.waveformPieces(1,8,sync),[
    {start:1,end:2,shift:.25},{start:2,end:4,shift:0},
    {start:4,end:7,shift:-.5},{start:7,end:8,shift:0},
  ]);
  const steady=Array(10).fill(-18);
  const drops=api.detectAudioDrops([...steady,-74,-76,-75,-76,...steady]);
  assert.deepEqual(drops,[{start:1,end:1.4,downDb:57,atEnd:false}]);
  assert.deepEqual(api.detectAudioDrops([...steady,-74,...steady]),[]);
  assert.deepEqual(api.detectAudioDrops(Array(40).fill(-75)),[]);
  const projected=api.projectAudioDrops(drops,[{start:0,end:5}],sync,2.4);
  assert.deepEqual(projected.map(d=>[d.start,d.end,!!d.gap]),[[0,.25,true],[4,5,true],[1.25,1.65,false]]);
  video.paused=false;
  api.syncAlt();assert(audio.paused);assert(video.muted);
  video.currentTime=1;
  api.syncAlt(true);assert.equal(audio.currentTime,.75);
  api.syncAlt();assert(!audio.paused);assert.equal(audio.playbackRate,2);assert.equal(audio.volume,.5);
  video.currentTime=2;
  api.syncAlt();assert.equal(audio.currentTime,2);
  video.currentTime=5;
  api.syncAlt(true);assert.equal(audio.currentTime,5.5);
  api.syncAlt();assert(!audio.paused);
  video.currentTime=6.75;
  api.syncAlt();assert(audio.paused);
  const points=api.validateAudioSyncPoints([{time_ms:1000,delta_ms:301},{time_ms:3000,delta_ms:-501}]);
  api.setAudioSync(sync,points,8);
  assert.equal(api.audioOffsetAt(1),.551);
  assert.equal(api.audioOffsetAt(2),.301);
  assert.equal(api.audioOffsetAt(3),-.2);
  assert.equal(api.audioOffsetAt(7.999),-.2);
  assert.equal(api.audioOffsetAt(8),0);
  assert.throws(()=>api.validateAudioSyncPoints([points[0],points[0]]));
}
console.log('PASS: video/audio endpoints, pause/resume, compact playback and per-range audio synchronization');
