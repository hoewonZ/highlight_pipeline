const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {spawnSync}=require('node:child_process');
const html=fs.readFileSync(path.join(__dirname,'..','timeline.html'),'utf8');
function between(a,b){const i=html.indexOf(a),j=html.indexOf(b,i);assert(i>=0&&j>i);return html.slice(i,j);}
const track={key:'pv-test',name:'生成的预览'},custom={'pv-test':[]},hidden=new Set(),selected=new Set();
const sources={
  sc1:{id:'sc1',track:'scenes',sub:'gameplay',start:0,end:2,label:'原场景',color:'#123456'},
  sp0:{id:'sp0',track:'voice',sub:'player',start:5,end:6,label:'补充对白',color:'#123456'},
  zn0:{id:'zn0',track:'zones',sub:'ambience',start:4,end:7,label:'环境音',color:'#123456'},
  'ev:test':{id:'ev:test',track:'events',sub:'conversation',start:4,end:8,label:'同期事件',color:'#123456'},
  sc2:{id:'sc2',track:'scenes',sub:'gameplay',start:20,end:30},
  sc10:{id:'sc10',track:'scenes',sub:'gameplay',start:40,end:45,scene:{source_scene:{idx:10}}},
  sc11:{id:'sc11',track:'scenes',sub:'gameplay',start:45,end:50,scene:{source_scene:{idx:10}}},
  sc12:{id:'sc12',track:'scenes',sub:'gameplay',start:60,end:70}
};
const api=new Function('previewTracks','custom','segMap','hidden','selected','expanded','crypto',
  'let puid=0;const previewDrag=false,savingPreview=false,previewHistory=new Map(),previewHistoryLimit=20;const dialogueHash="",CAT={dialogue:"#123456"};'+
  'const cloneSceneData=x=>JSON.parse(JSON.stringify(x));'+
  'const savedSpeechDocument={speech:[{}],players:[]};'+
  'function dialogueAttributes(){return {};}function render(){}function msg(){}function renderDialogues(){}'+
  'const SEGS=Object.values(segMap);'+
  'let associationTarget=null;const trackPlay={active:false};'+
  'const nodes={};const $=id=>nodes[id]||(nodes[id]={});'+
  'function closePreviewContextMenus(){}function markExistingClip(){}function stopTrackPlay(){}'+
  between('  function existingPreviewItem(', '  function associationCount(')+
  between('function needsTimingReview(', 'function dialogueAttributes(')+
  between('  function unresolvedTiming(', '  function delTrack(')+
  between('  function supplementVirtualScene(', "  $('removeSceneAlignment').onclick=")+
  between('  function previewSnapshot(', '  function previewDirty(')+
  between("  $('associatePreview').onclick=", "  $('supplementVirtualScene').onclick=")+
  ';return {push:pushItem,supplement:supplementVirtualScene,snapshot:previewSnapshot,'+
  'associate(key,item){associationTarget={key,item};nodes.associatePreview.onclick();}};')(
    [track],custom,sources,hidden,selected,new Set(),require('node:crypto'));
api.push(track.key,'sc1');const voice=api.push(track.key,'sp0');
api.associate(track.key,voice);
assert(custom[track.key].some(c=>c.src==='zn0'));
assert(!custom[track.key].some(c=>c.track==='events'));
assert.equal(api.push(track.key,'ev:test'),null);
api.supplement(track.key,voice);
let snapshot=api.snapshot(track);
assert.equal(snapshot.clips.length,4);
const virtual=snapshot.clips.find(c=>c.virtual_scene);
assert.equal(virtual.track,'scenes');assert.equal(virtual.virtual_voice_src,'sp0');
assert.equal(virtual.start,5);assert.equal(virtual.end,6);
api.supplement(track.key,voice);assert.equal(custom[track.key].length,4);
const document={schema_version:1,tracks:[snapshot]};
const result=spawnSync(process.env.PYTHON||'python',['-c',
  'import json,sys; from pipeline.preview import validate_preview_tracks; validate_preview_tracks(json.load(sys.stdin))'],
  {cwd:path.join(__dirname,'..'),input:JSON.stringify(document),encoding:'utf8'});
assert.equal(result.status,0,result.stderr);

const snippets=custom[track.key];
const line={uid:'v-test',src:'sp1',track:'voice',start:23,end:27};
const edited=[{uid:'p-left',src:'preview-split:left',track:'scenes',start:20,end:24,scene_split:{source:'sc2'}},
              {uid:'p-right',src:'preview-split:right',track:'scenes',start:26,end:30,scene_split:{source:'sc2'}}];
snippets.push(line,...edited);
api.associate(track.key,line);api.associate(track.key,line);
assert.deepEqual(snippets.slice(-3),[line,...edited],'Association restored the original scene over split preview pieces');

const oldScene={uid:'old-parent',src:'sc10',track:'scenes',start:40,end:50};
const nextLine={uid:'v-next',src:'sp2',track:'voice',start:46,end:49};
snippets.push(oldScene,nextLine);
api.associate(track.key,nextLine);
assert(!snippets.some(clip=>clip.src==='sc11'),'Association duplicated a newly split source scene already covered by the older copy');
oldScene.end=45;
api.associate(track.key,nextLine);api.associate(track.key,nextLine);
assert.equal(snippets.filter(clip=>clip.src==='sc11').length,1,'A disjoint split scene was skipped or added twice');

const coveredLine={uid:'v-covered',src:'sp3',track:'voice',start:64,end:66};
snippets.push(coveredLine,{uid:'virtual-cover',src:'virtual-scene:cover',track:'scenes',start:64,end:66,virtual_scene:true,virtual_voice_src:'sp3'});
api.associate(track.key,coveredLine);
assert(!snippets.some(clip=>clip.src==='sc12'),'Association added a source scene over an already covered virtual scene');
console.log('PASS: dialogue association and virtual scene pass server validation');
