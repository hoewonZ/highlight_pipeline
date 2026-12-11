// Exercise the actual generated menu handlers without a browser dependency.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'..','timeline.html'),'utf8');
function between(first,last){const a=html.indexOf(first),b=html.indexOf(last,a);assert(a>=0&&b>a);return html.slice(a,b);}
const menuCode=between('  function addDialogueToPreview(', '  function highlightDialog(');
const pushCode=between('function needsTimingReview(', 'function dialogueAttributes(')+
  between('  function previewItemMatchesSource(', '  function delTrack(');
const newCode=between('  function newTrack(', '  /* 预览轨片段左右边缘');
function element(tag,cls,text){return {tag,className:cls,textContent:text||'',children:[],style:{},hidden:true,
  offsetWidth:240,offsetHeight:100,appendChild(n){this.children.push(n);},
  replaceChildren(){this.children=[];},setAttribute(){}};}
const menu=element('div'),sceneMenu={},previewMenu={},tracks=[],custom={},hidden=new Set();
const play={active:false},messages=[];
let renders=0,stops=0;
const source={id:'sp0',track:'voice',sub:'player',start:1,end:3,label:'玩家对话',color:'#123456',tip:'text'};
const npc={...source,id:'sp1',sub:'npc',start:5,end:7,label:'NPC对话'};
const map={sp0:source,sp1:npc};
const api=new Function('el','dialogMenu','sceneMenu','previewMenu','previewTracks','custom','segMap','hidden',
  'renderDialogues','render','msg','hideSceneThumb','cancelSplit','innerWidth','innerHeight','$',
  'trackPlay','stopTrackPlay', 'let puid=0,trackSeq=0;const beginPreviewEdit=()=>()=>{};const dialogueHash="hash",speechDocument={players:[],speech:[{},{}]},savedSpeechDocument=speechDocument,EMOTIONS={happy:"高兴",angry:"生气",focused:"专注",speechless:"无语"};const dialogueAttributes=()=>({});function markDialogue(){}function closePreviewContextMenus(){previewMenu.hidden=true;}function newPreviewFromDialogue(add){add(newTrack());}function availablePlayers(){return speechDocument.players;}'+between('function canAssignDialoguePlayer(', 'function matchesVoiceSource(')+pushCode+newCode+menuCode+
  ';return {openDialogueMenu,addDialogueToPreview,newTrack};')(
  element,menu,sceneMenu,previewMenu,tracks,custom,map,hidden,
  ()=>{renders++;},()=>{},text=>messages.push(text),()=>{},()=>{},1200,800,
  ()=>{},play,()=>{stops++;play.active=false;});
const choices=()=>{const i=menu.children.findIndex(n=>n.textContent.startsWith('分配玩家'));return i<0?menu.children:menu.children.slice(0,i);};
const open=s=>{let prevented=false;api.openDialogueMenu(s,{clientX:50,clientY:100,
  preventDefault(){prevented=true;},stopPropagation(){}});assert(prevented);assert(!menu.hidden);};
open(source);
assert.equal(choices().length,1);
assert.equal(choices()[0].textContent,'新建预览轨道并加入');
choices()[0].onclick();
const first=tracks[0].key;
assert.equal(custom[first].length,1);
assert.equal(custom[first][0].src,'sp0');
open(npc);
assert.equal(choices().length,1);
choices()[0].onclick();
assert.equal(custom[first].length,2);
open(npc);
assert(choices()[0].disabled);
api.addDialogueToPreview(first,npc);
assert.equal(custom[first].length,2);
const second=api.newTrack();
tracks[1].name='<img src=x onerror=bad()> & 第二条';
open(source);
assert.equal(choices().length,3);
assert(choices()[1].disabled);
assert.equal(choices()[2].textContent,'加入「'+tracks[1].name+'」');
hidden.add(second+':voice:player');
play.active=true;play.k=second;
choices()[2].onclick();
assert.equal(custom[second][0].src,'sp0');
assert(!hidden.has(second+':voice:player'));
assert.equal(stops,1);
const third=api.newTrack();
api.addDialogueToPreview(third,{...source,id:'p-copy',sourceId:'sp0',start:1.25,end:2.5,label:'裁短后的对话'});
assert.equal(custom[third][0].start,1.25);
assert.equal(custom[third][0].end,2.5);
assert.equal(custom[third][0].label,'裁短后的对话');
assert.equal(custom[first][0].start,1);
assert(renders>=4);
console.log('PASS: zero/one/multiple tracks, duplicate prevention, literal track names, playback, visibility and trimmed copies');
