const fs=require('node:fs'),assert=require('node:assert/strict');
const html=fs.readFileSync('timeline.html','utf8');
const start=html.indexOf('function orderPreviewScenes('),end=html.indexOf('/* ============ 渲染主体',start);
assert(start>=0&&end>start);
new Function(html.match(/<script>([\s\S]*?)<\/script>/)[1]);
const build=new Function(html.slice(start,end)+';return buildCompactTimeline;')();
const clips=[{track:'scenes',start:40,end:45},{track:'scenes',start:10,end:16},
  {track:'scenes',start:15,end:20},{track:'scenes',start:45,end:48},
  {track:'voice',start:0,end:100},{track:'scenes',start:50,end:50}];
const before=JSON.stringify(clips),map=build(clips);
assert.equal(JSON.stringify(clips),before);
assert.equal(map.duration,18);
assert.deepEqual(map.ranges,[{start:10,end:20,offset:0},{start:40,end:48,offset:10}]);
assert.equal(map.toDisplay(10),0);assert.equal(map.toDisplay(15),5);
assert.equal(map.toDisplay(30),10);assert.equal(map.toDisplay(48),18);
assert.equal(map.toSource(0),10);assert.equal(map.toSource(10),40);
assert.equal(map.toSource(10,'left'),20);assert.equal(map.toSource(18),48);
for(const time of [10,12,19.99,40,42,47.99])assert(Math.abs(map.toSource(map.toDisplay(time))-time)<1e-8);
assert(!map.intersects({start:20,end:40}));
assert(map.intersects({start:18,end:42}));
const voice={track:'voice',src:'sp0',start:18,end:42,label:'跨越被裁掉区间的对白'};
assert.deepEqual(map.clip(voice),[{...voice,end:20},{...voice,start:40}]);
assert.equal(voice.end,42);
assert.equal(build([]).duration,0);assert.equal(build([]).toSource(100),0);
assert.deepEqual(build([{track:'scenes',start:5,end:6,virtual_scene:true}]).ranges,
  [{start:5,end:6,offset:0}]);
const ordered=build([{track:'scenes',src:'sc1',start:10,end:16},
  {track:'scenes',src:'sc2',start:30,end:34},{track:'scenes',src:'sc3',start:50,end:53}],['sc1','sc3','sc2']);
assert.deepEqual(ordered.ranges,[{start:10,end:16,offset:0},{start:50,end:53,offset:6},{start:30,end:34,offset:9}]);
assert.equal(ordered.toSource(6),50);
assert.equal(ordered.toSource(9),30);
assert.equal(ordered.toDisplay(31),10);
const splitMap=build([
  {track:'scenes',src:'sc1',start:2341.7,end:3191.3686940186737},
  {track:'scenes',src:'preview-split:1',start:16215,end:16230},
  {track:'scenes',src:'preview-split:2',start:16313,end:16325.033333}
],['sc1','preview-split:1','preview-split:2']);
for(const [index,sourceStart] of [[1,16215],[2,16313]]){
  const cut=splitMap.ranges[index].offset;
  assert.equal(splitMap.toDisplay(sourceStart),cut);
  assert.equal(splitMap.toSource(cut),sourceStart);
  assert.equal(splitMap.toSource(cut-Number.EPSILON*cut),sourceStart);
  assert.equal(splitMap.toSource(cut+Number.EPSILON*cut,'left'),splitMap.ranges[index-1].end);
  assert.equal(splitMap.toSource(splitMap.toDisplay(splitMap.toSource(cut))),sourceStart);
}
// Verify filtering keeps only the chosen preview's rows intersecting retained scenes.
const rowStart=html.indexOf('  function currentDialogRows(){'),rowEnd=html.indexOf('  function addDialogueToPreview(',rowStart);
const rows=[{previewKey:'pv1',start:11,end:12},{previewKey:'pv1',start:25,end:30},
  {previewKey:'pv2',start:11,end:12}];
const currentRows=new Function('dialogTab','previewDialogues','dialogues','compactPreview','compactPreviewKey','compactTimeline',
  html.slice(rowStart,rowEnd)+';return currentDialogRows;')('preview',()=>rows,[],true,'pv1',map);
assert.deepEqual(currentRows(),[rows[0]]);

const categoryStart=html.indexOf('  function focusedTrackClips('),categoryEnd=html.indexOf('  function resetTrackViewPosition(',categoryStart);
const applyCategories=new Function('trackViewCategories',html.slice(categoryStart,categoryEnd)+';return focusedTrackClips;');
const categoryItems=[{sub:'gameplay'},{sub:'cutscene'},{sub:'black'},{sub:'gameplay'}];
const categoryView={meta:{},items:categoryItems};
assert.deepEqual(applyCategories(new Set(['gameplay','black']))(categoryView),
  [categoryItems[0],categoryItems[2],categoryItems[3]]);
assert.deepEqual(applyCategories(new Set())(categoryView),[]);
assert.equal(applyCategories(null)(categoryView),categoryItems);
assert.equal(applyCategories(new Set(['black']))({items:categoryItems}),categoryItems);
assert.deepEqual(applyCategories(new Set(['cutscene']))(categoryView,new Set(['black'])),[categoryItems[2]]);
const sourceStart=html.indexOf('  function sourceTrackView(');
const getSources=new Function('TRACKS','SEGS','sourcesCollapsed','compactPreview','sourceViewTypes','compactTimeline',
  html.slice(sourceStart,categoryStart)+';return visibleSourceTrack();');
const sourceSpecs=[{key:'scenes',name:'场景'},{key:'voice',name:'语音'}];
const sourceClips=[{track:'scenes',sub:'gameplay',start:18,end:42},
  {track:'voice',sub:'player',start:25,end:28}];
assert.deepEqual(getSources(sourceSpecs,sourceClips,false,false,new Set(['voice']),map).items,[sourceClips[1]]);
assert.deepEqual(getSources(sourceSpecs,sourceClips,false,false,null,map).items,sourceClips);
assert.equal(getSources(sourceSpecs,sourceClips,true,false,null,map),null);
assert.deepEqual(getSources(sourceSpecs,sourceClips,false,true,null,map).items,[sourceClips[0]]);
assert.deepEqual(map.project(sourceClips[0]),[{start:18,left:8,right:10},{start:40,left:10,right:12}]);
assert.deepEqual(ordered.project({start:15,end:52}),[
  {start:15,left:5,right:6},{start:50,left:6,right:8},{start:30,left:9,right:13}]);

const custom={pv1:clips.map(clip=>({...clip,sub:clip.track==='scenes'?'gameplay':'player'})),
  pv2:[{track:'scenes',start:11,end:14}]};
const choiceStart=html.indexOf('  function hasPreviewScenes('),choiceEnd=html.indexOf('  scroll.oncontextmenu=event=>',choiceStart);
const toggle=new Function('custom','video','$',`
  let compactPreview=false,compactPreviewKey='',trackViewKey='',trackViewTypes=null,trackViewCategories=null,autoFit,rulerSelection,fitPoint;
  const compactTimeline={toSource:t=>t,toDisplay:t=>t},curT=0,trackPlay={active:false};
  const cancelSplit=()=>{},renderDialogues=()=>{},gotoTime=()=>{},msg=()=>{};
  ${html.slice(choiceStart,choiceEnd)}
  return (enabled,key)=>{trackViewKey=key;setCompactPreview(enabled);return compactPreviewKey;};
`)(custom,
  {pause(){}},()=>({pause(){}}));
assert.equal(toggle(true,''),'');
assert.equal(toggle(true,'pv2'),'pv2');
assert.equal(toggle(true,'pv1'),'pv1');
assert.equal(toggle(false,'pv1'),'');
assert.match(html,/<input id="compactPreview" type="checkbox">紧凑模式/);
assert.doesNotMatch(html,/id="(?:timelineMenu|trackView)"/);
const contextEnd=html.indexOf('  /* ---------- 按"轨道"取片段',choiceEnd);
const menuCalls=[],offsetCalls=[],previewScroll={};
new Function('scroll','selectedPreviewClips','displayTime','pps','openPreviewMenu','openAudioOffset','sourceTime',
  html.slice(choiceEnd,contextEnd))(previewScroll,()=>[{start:2,end:4}],t=>t,10,
    (item,key)=>menuCalls.push([item,key]),(_event,time)=>offsetCalls.push(time),t=>t+20);
const blank={dataset:{custom:'pv1'},parentElement:{id:''},
  closest(selector){return selector==='.lane > .body'?this:null;},getBoundingClientRect:()=>({left:100})};
previewScroll.oncontextmenu({target:blank,clientX:160});
assert.deepEqual(menuCalls,[]);
assert.deepEqual(offsetCalls,[26000]);
previewScroll.oncontextmenu({target:blank,clientX:130});
assert.deepEqual(menuCalls,[[null,'pv1']]);

const dragStart=html.indexOf('  function startTimelineDrag('),dragEnd=html.indexOf("  window.addEventListener('pointercancel'",dragStart);
const handlers={},classes=new Set(),capture=[];
const panScroll={scrollLeft:120,scrollTop:80,classList:{add:name=>classes.add(name),remove:name=>classes.delete(name)},
  setPointerCapture:id=>capture.push(id)};
const dragApi=new Function('scroll','window',`
  let selectionDrag=null,suppressSelectionClick=false,fitPoint=null,rulerSelection=null;
  const splitTarget=null,previewDrag=false,timelineEvents={};
  const syncFitPopup=()=>{},node={hidden:false},$=()=>node;
  const pps=10,displayDuration=()=>100,el=()=>({remove(){}});
  const clip={},selected=new Set(),previewTracks=[];
  const selectableClips=new Map([[clip,{uid:'pv-clip'}]]);
  const clipPositions=new Map([[clip,{left:7,right:9}]]);
  const sidOf=item=>item.uid,beginPreviewEdit=()=>()=>{},paintTimeRange=()=>{},render=()=>{};
  ${html.slice(dragStart,dragEnd)}
  return {startTimelineDrag,state:()=>selectionDrag,blocked:()=>suppressSelectionClick,clip,selected};
`)(panScroll,{addEventListener:(name,handler)=>handlers[name]=handler});
const panBody={isConnected:true,parentElement:{id:''},getBoundingClientRect:()=>({left:0}),
  children:[dragApi.clip],appendChild(){}};
panBody.closest=selector=>selector==='.lane .body'?panBody:null;
const pointer={target:panBody,pointerId:1,clientX:100,clientY:100,preventDefault(){}};
dragApi.startTimelineDrag(pointer);
handlers.pointermove({...pointer,clientX:102,clientY:103});
assert.deepEqual([panScroll.scrollLeft,panScroll.scrollTop],[120,80]);
handlers.pointerup(pointer);
assert.equal(dragApi.blocked(),false);
dragApi.startTimelineDrag(pointer);
assert(!dragApi.state().pan);
handlers.pointermove({...pointer,clientX:60,clientY:100});
handlers.pointerup({...pointer,clientX:60,clientY:100});
assert.deepEqual([...dragApi.selected],['pv-clip']);
assert.deepEqual([panScroll.scrollLeft,panScroll.scrollTop],[120,80]);
dragApi.startTimelineDrag({...pointer,altKey:true});
handlers.pointermove({...pointer,clientX:60,clientY:75});
assert.deepEqual([panScroll.scrollLeft,panScroll.scrollTop],[160,105]);
assert(classes.has('panning'));
assert.deepEqual(capture,[1]);
handlers.pointerup(pointer);
assert(!classes.has('panning'));
assert.equal(dragApi.blocked(),true);
dragApi.startTimelineDrag({...pointer,shiftKey:true});
assert(!dragApi.state().pan);
handlers.pointerup(pointer);
panBody.parentElement.id='ruler';
dragApi.startTimelineDrag(pointer);
assert.equal(dragApi.state().ruler,true);
handlers.pointerup(pointer);

const switchStart=html.indexOf('  async function switchPreview('),switchEnd=html.indexOf('  function newPreviewFromDialogue(',switchStart);
const switchTrack=new Function(`
  const previewTracks=[{key:'pv1'}],scroll={},trackPlay={active:false},my=1,GEN=1;
  let compactPreview=true,switchingPreview=false,previewDrag=false,savingPreview=false,allowClose=false;
  let trackViewKey='pv1',trackViewTypes,trackViewCategories,rulerSelection,fitPoint;
  const closePreview=async()=>{if(allowClose)previewTracks.pop();return allowClose;};
  const hasPreviewScenes=()=>true,cancelSplit=()=>{},renderDialogues=()=>{},setCompactPreview=()=>{};
  ${html.slice(switchStart,switchEnd)}
  return async ()=>{
    const open=()=>{previewTracks.push({key:'pv2'});return 'pv2';};
    const cancelled=await switchPreview(open);
    const before=previewTracks.map(track=>track.key);
    allowClose=true;
    const switched=await switchPreview(open);
    return {cancelled,before,switched,after:previewTracks.map(track=>track.key)};
  };
`)();
switchTrack().then(result=>{
  assert.deepEqual(result,{cancelled:false,before:['pv1'],switched:true,after:['pv2']});
  console.log('PASS: compact projection, original track filtering, one open preview, and blank-area selection and panning');
}).catch(error=>{console.error(error);process.exitCode=1;});
