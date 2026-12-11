const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const html=fs.readFileSync(path.join(__dirname,'..','timeline.html'),'utf8');
function between(a,b){const start=html.indexOf(a),end=html.indexOf(b,start);assert(start>=0&&end>start);return html.slice(start,end);}
const segments=between('  function sceneSegment(', '  (DATA.scenes||[])');
const editing=between('  function updateSceneStats(', '  function openSceneMenu(');
const splitting=between('  function allocateSceneIndex(', '  function fillSceneSubtypes(');
const adding=between('  function previewItemMatchesSource(', '  function delTrack(');
const adjacent=between('  function adjacentScenes(', '  function associateAdjacentScenes(');
const dropping=between('  inner.ondragover=', '  if(DATA.meta){');
function setup(alreadySplit=false){
  const left={idx:73,start:741.433,end:alreadySplit?821.279:832,category:'gameplay',frames:['left.jpg'],frame_times:[741.433]};
  const tail={idx:136,start:832,end:900,category:'black'};
  const rows=alreadySplit?[left,{idx:137,start:821.279,end:832,category:'gameplay',manual_split:{scene_idx:73,time:821.279}},tail]:[left,tail];
  const data={scenes:rows,speech:[],zones:[]},doc={scenes:rows,stats:{}};
  const custom={pv:[{uid:'p-old',src:'sc137',track:'scenes',sub:'gameplay',start:657.5,end:663.3,label:'旧137'},
                    {uid:'p-left',src:'sc73',track:'scenes',sub:'gameplay',start:746.5,end:754.5,label:'原场景'}]};
  const saved=[{id:'pv-closed',clips:[{src:'sc137',track:'scenes'}]}];
  const selected=new Set(),hidden=new Set(),map={},segs=[],messages=[],hints=[],inner={};
  const api=new Function('DATA','sceneDocument','custom','savedPreviews','selected','hidden','segMap','SEGS','msg','inner','markExistingClip',
    'let nextSceneIdx='+ (alreadySplit?138:137) +',sceneDirty=false,sceneHistory=[],rulerSelection=null,puid=10;'+
    'const nodes={};const $=id=>nodes[id]||=( {textContent:"",disabled:false,classList:{toggle(){}}} );'+
    'const trackPlay={active:false},beginPreviewEdit=()=>()=>{},savingScene=false,savedSceneContent=sceneContentSnapshot();'+
    'const cloneSceneData=x=>JSON.parse(JSON.stringify(x)),fmt=String,CZH={},CAT={};'+
    'const dialogueHash="hash",notifyDrop=msg;const previewTracks=[{key:"pv",name:"预览 3"}];const allItems=()=>Object.values(custom).flat(),sidOf=s=>s.uid||s.id;'+
    'function stopTrackPlay(){}function cancelSplit(){}function render(){}function renderDialogues(){}'+
    segments+editing+splitting+adding+adjacent+dropping+
    ';DATA.scenes.forEach(s=>{const seg=sceneSegment(s);SEGS.push(seg);segMap[seg.id]=seg;});'+
    'return {split:commitSceneSplit,push:pushItem,existing:existingPreviewItem,adjacent:adjacentScenes,refresh:refreshSceneEdits,next:()=>nextSceneIdx};')(
      data,doc,custom,saved,selected,hidden,map,segs,x=>messages.push(x),inner,(item,text)=>hints.push([item.uid,text]));
  const body={dataset:{custom:'pv'},classList:{remove(){}}};
  function drop(id){inner.ondrop({target:{closest(){return body;}},preventDefault(){},dataTransfer:{getData(){return id;}}});}
  return {api,data,doc,custom,saved,selected,map,segs,hints,messages,drop};
}
{
  const e=setup();e.selected.add('sc73');e.selected.add('sp0');e.api.split(e.map.sc73,821.279);
  assert.equal(e.data.scenes.length,3);assert(e.map.sc138);assert(!e.map.sc137);
  assert.equal(e.map.sc138.start,821.279);assert.equal(e.map.sc73.end,821.279);
  assert.equal(e.doc.next_scene_idx,139);
  assert(!e.selected.has('sc73'));assert(!e.selected.has('sc138'));assert(e.selected.has('sp0'));
  assert.equal(e.api.adjacent(e.custom.pv[1],'pv','right',1)[0].id,'sc138');
  e.drop('sc138');assert.equal(e.custom.pv.length,3);
  const fresh=e.custom.pv[2];assert.equal(fresh.src,'sc138');assert.equal(fresh.start,821.279);
  assert(e.selected.has(fresh.uid));e.drop('sc138');assert.equal(e.custom.pv.length,3);assert.equal(e.hints[0][0],fresh.uid);
  assert.equal(e.custom.pv[0].start,657.5);assert.equal(e.custom.pv[0].label,'旧137');
}
{
  const e=setup(true);assert.equal(e.api.existing('pv','sc137'),e.custom.pv[0]);
  e.api.refresh();assert.equal(e.custom.pv[0].label,'#137 gameplay');
  assert.equal(e.api.adjacent(e.custom.pv[1],'pv','right',1)[0].id,'sc137');
  e.drop('sc137');assert.equal(e.custom.pv.length,2);
  assert.match(e.messages.at(-1),/预览 3.*sc|预览 3.*#137/);assert.match(e.messages.at(-1),/已定位/);
  assert.equal(e.custom.pv[0].start,657.5);assert.equal(e.custom.pv[0].end,663.3);
  assert.equal(e.api.existing('pv','sc137'),e.custom.pv[0]);
  e.drop('sc137');assert.equal(e.custom.pv.length,2);
}
{
  const resize=between('  function startResize(', '  /* ---------- 定位');
  const listeners={},doc={addEventListener(name,fn){listeners[name]=fn;},removeEventListener(){}};
  const item={src:'sc137',start:823,end:830},source={start:821.279,end:832};
  const run=new Function('segMap','DUR','pps','$','document','let previewDrag=false;const beginPreviewEdit=()=>()=>{},window={addEventListener(){},removeEventListener(){}};const compactPreview=false,sidOf=s=>s.src,displayTime=t=>t,sourceTime=t=>t;'+resize+';return startResize;')(
    {sc137:source},900,10,()=>null,doc);
  const event={clientX:0,stopPropagation(){},preventDefault(){}};
  run(item,'l','pv',event);listeners.mousemove({clientX:-10000});assert.equal(item.start,source.start);
  run(item,'r','pv',event);listeners.mousemove({clientX:10000});assert.equal(item.end,source.end);
}
{
  const resize=between('  function startResize(', '  /* ---------- 定位');
  const listeners={},doc={
    addEventListener(name,fn){listeners[name]=fn;},
    removeEventListener(name){delete listeners[name];}
  };
  const item={src:'sc106',start:3704.769856,end:3724,sceneAlignment:{original_start:3705,original_end:3724}};
  const chip={style:{}};
  let edits=0;
  const run=new Function('segMap','$','document','commitEdit',`
    const DUR=21349.421,pps=4,compactPreview=true;
    let previewDrag=false;
    const beginPreviewEdit=()=>commitEdit,sidOf=s=>s.src,trackPlay={active:false};
    const window={addEventListener(){},removeEventListener(){}},renderDialogues=()=>{};
    const displayTime=t=>t-3500;
    const sourceTime=()=>{throw new Error('A scene resize cannot seek across a compact cut');};
    ${resize}
    return startResize;`)({sc106:{start:3653.6,end:3767.2}},()=>chip,doc,()=>edits++);
  const event={clientX:100,stopPropagation(){},preventDefault(){}};
  run(item,'l','pv',event);
  listeners.mousemove({clientX:96});
  assert.equal(item.start,3703.769856);
  assert.equal(item.end,3724);
  assert.equal(item.sceneAlignment,undefined);
  assert.equal(parseFloat(chip.style.width),(item.end-item.start)*4);
  listeners.mousemove({clientX:100});
  assert.equal(item.start,3704.769856);
  assert.deepEqual(item.sceneAlignment,{original_start:3705,original_end:3724});
  listeners.mouseup();
  run(item,'r','pv',event);
  listeners.mousemove({clientX:108});
  assert.equal(item.start,3704.769856);
  assert.equal(item.end,3726);
  listeners.mouseup();
  assert.equal(edits,2);
}
{
  const scene={uid:'p1',src:'sc1',track:'scenes',sub:'gameplay',start:10,end:20,
    sceneAlignment:{original_start:11,original_end:19}};
  const later={...scene,uid:'p2',src:'sc2',start:30,end:35,sceneAlignment:null};
  const other={...scene,uid:'p3'};
  const track={key:'pv',name:'预览',play_order:['sc2','sc1']};
  const custom={pv:[scene,later],pvOther:[other]},selected=new Set(['p1','p3']);
  const listeners={};
  const doc={addEventListener(name,fn){listeners[name]=fn;},removeEventListener(name){delete listeners[name];}};
  const api=new Function('previewTracks','custom','selected','crypto','document',`
    let puid=10;
    const previewHistory=new Map(),previewHistoryLimit=20,associationHints=new Map(),hidden=new Set();
    let previewDrag=false;
    const savingPreview=false,compactPreview=true,trackPlay={active:false},dialogueHash='',EMOTIONS={};
    const DUR=40,pps=10,segMap={sc1:{start:8,end:32}},displayTime=t=>t,sidOf=clip=>clip.uid,$=()=>null;
    const window={addEventListener(){},removeEventListener(){}};
    const cloneSceneData=structuredClone,validPlayerColor=()=>'',renderDialogues=()=>{},cancelSplit=()=>{},msg=()=>{};
    ${between('function orderPreviewScenes(', 'function buildCompactTimeline(')}
    ${between('  function commitPreviewSceneSplit(', '  function allocateSceneIndex(')}
    ${between('  function previewSnapshot(', '  function previewDocument(')}
    ${between('  function restorePreview(', '  function copyPreview(')}
    ${between('  function startResize(', '  /* ---------- 定位')}
    return {commitPreviewSceneSplit,undoPreview,previewSnapshot,validatePreviewDocument,restorePreview,orderPreviewScenes,startResize,
      count:()=>previewHistory.get('pv')?.length||0};
  `)([track],custom,selected,require('node:crypto'),doc);
  const original=api.previewSnapshot(track);
  api.commitPreviewSceneSplit('pv',scene,10);
  assert.equal(api.count(),0);
  api.commitPreviewSceneSplit('pv',scene,15);
  const [left,right]=custom.pv;
  assert.equal(api.count(),1);
  assert.deepEqual([left.start,left.end,right.start,right.end],[10,15,15,20]);
  assert.equal(new Set([scene.src,left.src,right.src]).size,3);
  assert(left.src.startsWith('preview-split:')&&right.src.startsWith('preview-split:'));
  assert.equal(custom.pvOther[0],other);
  assert.deepEqual(scene.sceneAlignment,{original_start:11,original_end:19});
  assert.deepEqual(left.sceneAlignment,{original_start:11,original_end:15});
  assert.deepEqual(right.sceneAlignment,{original_start:15,original_end:19});
  assert.deepEqual(track.play_order,['sc2',left.src,right.src]);
  assert.deepEqual(api.orderPreviewScenes(custom.pv,track.play_order),[later,left,right]);
  assert.deepEqual([...selected],['p3',left.uid,right.uid]);
  const snapshot=api.previewSnapshot(track);
  const document={schema_version:1,tracks:[snapshot]};
  const validated=api.validatePreviewDocument(document);
  api.restorePreview({...validated[0],id:'pvRestored'});
  assert.deepEqual(custom.pvRestored[0].scene_split,{source:'sc1',start:10,end:15});
  assert.deepEqual(custom.pvRestored[1].sceneAlignment,right.sceneAlignment);
  const result=require('node:child_process').spawnSync(process.env.PYTHON||'python',['-c',
    'import json,sys; from pipeline.preview import validate_preview_tracks; validate_preview_tracks(json.load(sys.stdin))'],
    {cwd:path.join(__dirname,'..'),input:JSON.stringify(document),encoding:'utf8'});
  assert.equal(result.status,0,result.stderr);
  api.commitPreviewSceneSplit('pv',right,18);
  assert.deepEqual(custom.pv[2].scene_split,{source:'sc1',start:18,end:20});
  api.undoPreview('pv');
  assert.deepEqual(api.previewSnapshot(track),snapshot);
  api.undoPreview('pv');
  assert.equal(api.count(),0);
  assert.deepEqual(api.previewSnapshot(track),original);
  assert(!selected.has(left.uid)&&!selected.has(right.uid)&&selected.has('p3'));
  api.commitPreviewSceneSplit('pv',custom.pv[0],15);
  const [first,second]=custom.pv;
  function drag(clip,edge,seconds){
    api.startResize(clip,edge,'pv',{clientX:0,stopPropagation(){},preventDefault(){}});
    listeners.mousemove({clientX:seconds*10});
    listeners.mouseup();
  }
  drag(first,'r',2);
  assert.equal(first.end,15);
  drag(second,'l',2);
  drag(first,'r',3);
  drag(first,'l',-5);
  drag(second,'r',15);
  assert.deepEqual([first.start,first.end,second.start,second.end],[8,17,17,30]);
  const resized={schema_version:1,tracks:[api.previewSnapshot(track)]};
  const [resizedTrack]=api.validatePreviewDocument(resized);
  assert.deepEqual(resizedTrack.clips[0].scene_split,{source:'sc1',start:8,end:17});
  assert.deepEqual(resizedTrack.clips[1].scene_split,{source:'sc1',start:15,end:30});
  const resizedResult=require('node:child_process').spawnSync(process.env.PYTHON||'python',['-c',
    'import json,sys; from pipeline.preview import validate_preview_tracks; validate_preview_tracks(json.load(sys.stdin))'],
    {cwd:path.join(__dirname,'..'),input:JSON.stringify(resized),encoding:'utf8'});
  assert.equal(resizedResult.status,0,resizedResult.stderr);
  api.undoPreview('pv');
  assert.equal(custom.pv[1].end,20);
}
{
  const scene={uid:'p1',src:'sc1',track:'scenes',start:1,end:15};
  const gapOnly={uid:'p2',src:'sc2',track:'scenes',start:10,end:11};
  const voice=(uid,src,start,end)=>({uid,src,track:'voice',start,end});
  const first=voice('p3','sp0',2,5),middle=voice('p4','sp1',6,8),last=voice('p5','sp2',12,14);
  const virtual={uid:'p6',src:'virtual-scene:1',track:'scenes',start:2,end:5,
    virtual_scene:true,virtual_voice_src:'sp0'};
  const track={key:'pv',name:'预览',play_order:['sc2','sc1',virtual.src]};
  const other={...scene,uid:'p7'};
  const custom={pv:[scene,gapOnly,first,middle,last,virtual],pvOther:[other]};
  const selected=new Set([first.uid,last.uid,other.uid]),nodes={};
  const api=new Function('previewTracks','custom','selected','nodes','crypto',`
    let puid=10,associationTarget=null;
    const previewHistory=new Map(),previewHistoryLimit=20,associationHints=new Map(),hidden=new Set();
    const previewDrag=false,savingPreview=false,trackPlay={active:false},previewMenu={},sceneMenu={},dialogMenu={},timelineMenu={};
    const $=id=>nodes[id]??=( {} ),sidOf=clip=>clip.uid;
    const cloneSceneData=structuredClone,renderDialogues=()=>{},cancelSplit=()=>{},msg=()=>{};
    const hideSceneThumb=()=>{},positionNear=()=>{},unresolvedTiming=clip=>!!clip.pending;
    const associationCount=()=>0,previewNeedsTimingReview=()=>false;
    ${between('  function closePreviewContextMenus(', "  $('removePreviewClip').onclick=")}
    ${between('  function replacePreviewScene(', '  function allocateSceneIndex(')}
    ${between('  function capturePreviewEdit(', '  function previewDirty(')}
    ${between('  function removeItem(', '  function previewItemMatchesSource(')}
    return {openPreviewMenu,undoPreview,count:()=>previewHistory.get('pv')?.length||0};
  `)([track],custom,selected,nodes,require('node:crypto'));
  const event={clientX:100,clientY:100,preventDefault(){},stopPropagation(){}};
  api.openPreviewMenu(first,'pv',event);
  assert.equal(nodes.cutPreviewVoiceGaps.hidden,false);
  first.pending=true;nodes.cutPreviewVoiceGaps.onclick();delete first.pending;
  assert.equal(api.count(),0);
  api.openPreviewMenu(first,'pv',event);nodes.cutPreviewVoiceGaps.onclick();
  assert.equal(api.count(),1);
  const pieces=custom.pv.filter(c=>c.scene_split?.source==='sc1');
  assert.deepEqual(pieces.map(c=>[c.start,c.end]),[[1,5],[6,8],[12,15]]);
  assert.equal(new Set(pieces.map(c=>c.src)).size,3);
  assert.deepEqual(custom.pv.filter(c=>c.track==='voice'),[first,middle,last]);
  assert.deepEqual(track.play_order,[...pieces.map(c=>c.src),virtual.src]);
  assert.equal(custom.pvOther[0],other);
  api.undoPreview('pv');
  assert.deepEqual(track.play_order,['sc2','sc1',virtual.src]);
  assert.deepEqual(custom.pv.map(c=>c.uid),['p1','p2','p3','p4','p5','p6']);
  api.openPreviewMenu(null,'pv',event);
  assert.equal(nodes.previewClipOptions.hidden,true);
  assert.match(nodes.removeSelectedPreviewClips.textContent,/2/);
  nodes.removeSelectedPreviewClips.onclick();
  assert.equal(api.count(),1);
  assert.deepEqual(custom.pv.map(c=>c.uid),['p1','p2','p4']);
  assert.deepEqual(track.play_order,['sc2','sc1']);
  assert.deepEqual([...selected],['p7']);
  api.undoPreview('pv');
  assert.deepEqual(custom.pv.map(c=>c.uid),['p1','p2','p3','p4','p5','p6']);
  assert.deepEqual(track.play_order,['sc2','sc1',virtual.src]);
  assert.deepEqual(new Set(selected),new Set(['p7','p3','p5']));
}
async function checkLinkedRemoval(){
  const scene={uid:'p1',src:'sc1',track:'scenes',start:1,end:5};
  const voice={uid:'p2',src:'sp1',track:'voice',start:2,end:4};
  const virtual={uid:'p3',src:'virtual-scene:1',track:'scenes',start:8,end:9,
    virtual_scene:true,virtual_voice_src:voice.src};
  const unrelated={uid:'p4',src:'sc2',track:'scenes',start:12,end:14};
  const copy={...scene,uid:'p5'};
  const sound={uid:'p6',src:'zn0',track:'zones',start:2.5,end:6};
  const tracks=[{key:'pvA',name:'预览 A',play_order:[scene.src,virtual.src,unrelated.src]},
    {key:'pvB',name:'预览 B',play_order:[copy.src]}];
  const custom={pvA:[scene,voice,virtual,unrelated],pvB:[copy,sound]};
  const selected=new Set([scene.uid,virtual.uid,unrelated.uid]);
  const hints=new Map([[virtual.uid,'关联已存在']]);
  const dialog={showModal(){},addEventListener(_event,close){this.finish=close;},
    close(value){this.returnValue=value;this.finish();}};
  const nodes={deleteAssociationDialog:dialog};
  const api=new Function('previewTracks','custom','selected','associationHints','nodes',`
    const previewHistory=new Map(),previewHistoryLimit=20,hidden=new Set();
    const previewDrag=false,savingPreview=false,trackPlay={active:false};
    const sceneMenu={},dialogMenu={},document={getElementById:()=>null};
    const $=id=>nodes[id]??={},sidOf=item=>item.uid,cloneSceneData=structuredClone;
    const renderDialogues=()=>{},msg=()=>{},closePreviewContextMenus=()=>{},positionNear=()=>{},anchorRect=x=>x;
    let associationTarget=null;
    ${between("  $('removePreviewClip').onclick=", "  $('splitPreviewScene').onclick=")}
    ${between('  function capturePreviewEdit(', '  function previewDirty(')}
    ${between('  function removeItem(', '  function unresolvedTiming(')}
    return {removeItem,undoPreview,associatedPreviewItems,target:(key,item)=>associationTarget={key,item}};
  `)(tracks,custom,selected,hints,nodes);
  assert.notEqual(nodes.removePreviewClip.onclick,nodes.deletePreviewAssociations.onclick);
  assert.equal(api.removeItem('pvA',voice),true);
  assert.deepEqual(custom.pvA,[scene,virtual,unrelated]);
  assert.deepEqual(custom.pvB,[copy,sound]);
  api.undoPreview('pvA');
  api.target('pvA',custom.pvA.find(item=>item.uid===scene.uid));
  nodes.removePreviewClip.onclick();
  assert.deepEqual(custom.pvA,[voice,virtual,unrelated]);
  assert.deepEqual(tracks[0].play_order,[virtual.src,unrelated.src]);
  assert.deepEqual(custom.pvB,[copy,sound]);
  api.undoPreview('pvA');
  assert.deepEqual(api.associatedPreviewItems(virtual.src).map(({item})=>item.uid),[virtual.uid,voice.uid]);
  assert.equal(api.associatedPreviewItems(scene.src).length,5);
  api.target('pvA',custom.pvA.find(item=>item.uid===scene.uid));
  nodes.deletePreviewAssociations.onclick({currentTarget:{}});
  assert.match(nodes.deleteAssociationMessage.textContent,/预览 A、预览 B.*5/);
  dialog.close('cancel');
  await Promise.resolve();
  assert.equal(custom.pvA.length,4);
  api.target('pvA',custom.pvA.find(item=>item.uid===scene.uid));
  nodes.deletePreviewAssociations.onclick({currentTarget:{}});
  dialog.close('delete');
  await Promise.resolve();
  assert.deepEqual(custom.pvA,[unrelated]);
  assert.deepEqual(custom.pvB,[]);
  assert.deepEqual(tracks[0].play_order,[unrelated.src]);
  assert.deepEqual(tracks[1].play_order,[]);
  assert.deepEqual([...selected],[unrelated.uid]);
  assert.equal(hints.size,0);
  api.undoPreview('pvA');api.undoPreview('pvB');
  assert.deepEqual(custom.pvA,[scene,voice,virtual,unrelated]);
  assert.deepEqual(custom.pvB,[copy,sound]);
  assert.deepEqual(tracks[0].play_order,[scene.src,virtual.src,unrelated.src]);
  assert.deepEqual(tracks[1].play_order,[copy.src]);
}
checkLinkedRemoval().then(()=>{
  console.log('PASS: scene split, preview save/restore, association deletion, voice gap cuts and per-action undo');
}).catch(error=>{console.error(error);process.exitCode=1;});
