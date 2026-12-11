const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const html=fs.readFileSync(path.join(__dirname,'..','timeline.html'),'utf8');
function between(a,b){const start=html.indexOf(a),end=html.indexOf(b,start);assert(start>=0&&end>start);return html.slice(start,end);}
{
  const positioning=between('function anchorRect(', 'async function writeLocalSceneEdits(');
  const api=new Function('innerWidth','innerHeight','document','el','setTimeout',positioning+
    ';return {positionNear,showAnchoredDialog};')(1200,800,{},()=>{},()=>{});
  const dialog={style:{},offsetWidth:300,offsetHeight:120,showModal(){this.open=true;}};
  api.showAnchoredDialog(dialog,{left:1000,right:1100,top:720,bottom:750});
  assert(dialog.open);assert.equal(dialog.style.left,'892px');assert.equal(dialog.style.top,'592px');
  api.positionNear(dialog,null);assert.equal(dialog.style.left,'450px');assert.equal(dialog.style.top,'340px');
}
{
  const tracks=[{key:'pv-source',name:'原轨道'}],custom={'pv-source':[
    {uid:'p1',src:'sp0',track:'voice',sub:'player',start:1.25,end:2.5,label:'裁短的对话',color:'#123456',tip:'sample'}]};
  const hidden=new Set(['pv-source:voice:npc']),expanded=new Set(['pv-source:voice']);
  const selected=new Set(['p1']),saved=[];
  const code=between('  function previewSnapshot(', '  function previewDirty(')+
    between('  function restorePreview(', '  function copyPreview(')+
    between('  function copyPreview(', '  async function renamePreview(');
  const copy=new Function('previewTracks','custom','hidden','expanded','selected','savedPreviews','anchorRect',
    'cloneSceneData','msg','renderDialogues', 'let puid=10;const dialogueHash="hash";'+code+';return copyPreview;')(
      tracks,custom,hidden,expanded,selected,saved,()=>null,x=>JSON.parse(JSON.stringify(x)),()=>{},()=>{});
  copy('pv-source');const first=tracks[1];assert.notEqual(first.key,'pv-source');
  assert.equal(first.name,'原轨道 副本');assert.notEqual(custom[first.key][0].uid,'p1');
  assert.equal(custom[first.key][0].start,1.25);assert(selected.has(custom[first.key][0].uid));
  assert(hidden.has(first.key+':voice:npc'));assert(!expanded.has(first.key+':voice'));
  custom[first.key][0].start=1.5;assert.equal(custom['pv-source'][0].start,1.25);
  copy('pv-source');assert.equal(tracks[2].name,'原轨道 副本 2');
  saved.push({id:'pv-closed',name:'已保存的轨道',clips:[{src:'sp1',track:'voice',sub:'npc',start:5,end:7,
    label:'NPC',color:'#123456',tip:'',selected:false}],hidden:[],expanded:[]});
  copy('pv-closed');assert.equal(tracks[3].name,'已保存的轨道 副本');assert.equal(custom[tracks[3].key][0].src,'sp1');
}
{
  const item={uid:'p1',src:'sc2',track:'scenes',start:2,end:4},existing={uid:'p2',src:'sc1',track:'scenes',start:0,end:2};
  const custom={pv:[item,existing]},segments=[{id:'sc1',track:'scenes',sub:'gameplay',start:0,end:2}];
  const marks=[];
  const code=between('  function previewItemMatchesSource(', '  function pushItem(')+
    between('  function adjacentScenes(',"  $('associateLeftScenes').onclick=");
  const invoke=new Function('SEGS','segMap','hidden','custom','associationTarget','$','previewMenu','pushItem',
    'markExistingClip','trackPlay','stopTrackPlay','renderDialogues','msg','const beginPreviewEdit=()=>()=>{};function closePreviewContextMenus(){previewMenu.hidden=true;}'+code+';associateAdjacentScenes("left");');
  invoke(segments,Object.fromEntries(segments.map(s=>[s.id,s])),new Set(),custom,{item,key:'pv'},()=>({value:1}),{},()=>{throw new Error('must not add a duplicate');},
    value=>marks.push(value),{active:false},()=>{},()=>{},()=>{});
  assert.deepEqual(marks,[existing]);assert.equal(custom.pv.length,2);
}
console.log('PASS: anchored dialogs, viewport clamping, independent copies of open/saved tracks, selection/filter preservation and existing-neighbor hints');

(async()=>{
  const track={key:'pv',name:'预览'},clip={uid:'p1',start:1,end:3};
  const custom={pv:[clip]},selected=new Set(['p1']),hidden=new Set(),messages=[];
  const history=between('  function capturePreviewEdit(', '  function previewDirty(');
  const save=between('  async function savePreview(', '  function askPreviewClose(');
  const api=new Function('previewTracks','custom','selected','hidden','msg',
    `const previewHistory=new Map(),previewHistoryLimit=20,associationHints=new Map();
    const trackPlay={active:false},cloneSceneData=structuredClone;
    const MODE='standalone',anchorRect=()=>null,render=()=>{},renderDialogues=()=>{};
    const previewSnapshot=()=>({}),savedPreviews=[];
    let savingPreview=false,previewDrag=false,shouldFail=true;
    async function persistPreviews(){if(shouldFail)throw Error('write failed');}
    ${history}${save}
    return {beginPreviewEdit,undoPreview,savePreview,count:()=>previewHistory.get('pv')?.length||0,
      allowSave:()=>{shouldFail=false;}};`)([track],custom,selected,hidden,message=>messages.push(message));

  api.beginPreviewEdit('pv')();
  assert.equal(api.count(),0);
  const commit=api.beginPreviewEdit('pv');
  clip.start=2;selected.delete('p1');hidden.add('pv:scenes:gameplay');commit();
  api.undoPreview('pv');
  assert.equal(custom.pv[0].start,1);
  assert(selected.has('p1'));assert.equal(hidden.size,0);
  for(let i=0;i<20;i++){
    const step=api.beginPreviewEdit('pv');
    custom.pv[0].end+=1;step();
  }
  assert.equal(api.beginPreviewEdit('pv'),null);
  assert.match(messages.at(-1),/20.*保存/);
  assert.equal(await api.savePreview(track),false);
  assert.equal(api.count(),20);
  api.allowSave();
  assert.equal(await api.savePreview(track),true);
  assert.equal(api.count(),0);
  assert.equal(custom.pv[0].end,23);
  console.log('PASS: preview edit history preserves edits on failed save and clears on successful save');
})().catch(error=>{console.error(error);process.exitCode=1;});
