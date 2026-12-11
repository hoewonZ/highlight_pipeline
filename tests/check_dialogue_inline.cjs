const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'..','timeline.html'),'utf8');
function between(a,b){const i=html.indexOf(a),j=html.indexOf(b,i);assert(i>=0&&j>i);return html.slice(i,j);}
function node(tag,cls='',text=''){
  return {tag,className:cls,textContent:text,children:[],attrs:{},dataset:{},scrollTop:20,
    style:{setProperty(k,v){this[k]=v;},removeProperty(k){delete this[k];}},classList:{toggle(){},add(){}},
    append(...values){this.children.push(...values);},appendChild(value){this.children.push(value);return value;},
    replaceChildren(...values){this.children=values;},setAttribute(k,v){this.attrs[k]=v;}};
}
const doc={players:[{id:1,name:'Alice',color:'#185fa5'},{id:2,name:'Bob',color:'#ffdd00'}],
  speech:[{text:'你好',speaker:'player',start:1,end:4}]};
const globals={players:[]};
const row={id:'sp0',track:'voice',label:'你好',sub:'player',start:1,end:4};
const dialogues=[row],segMap={sp0:row};
let activeRow=row,volumeRows=null;
const previewClip={uid:'pc1',src:'sp0',track:'voice',label:'你好',sub:'player',start:1.5,end:3,player_id:null,emotion:null};
const untouched={...previewClip,uid:'pc2'};
const custom={pv:[previewClip],other:[untouched]};
const typeSelect=node('select');typeSelect.value='all';
typeSelect.replaceChildren=function(...options){this.options=options;};
const ui={dialogList:node('div'),batchDialogues:{},dialogSearch:{value:''},dialogType:typeSelect,emotionFilter:{value:'all'},dialogCount:{},
  playerRoster:node('div'),dialogueEditStatus:node('small'),saveDialogues:node('button'),
  dialogVolume:Object.assign(node('input'),{value:'-120',min:'-120'}),dialogVolumeValue:node('output'),
  dialogVolumeControl:node('label'),dialogVolumeHint:node('span')};
ui.dialogList.clientHeight=200;
ui.dialogList.getBoundingClientRect=()=>({top:100,bottom:100+ui.dialogList.clientHeight});
ui.dialogList.replaceChildren=function(fragment){
  this.children=[fragment];this.scrollTop=0;
  let offset=0;
  fragment.children.forEach(row=>{
    const start=offset,height=100+(row.children.find(n=>n.className==='dialogText')?.textContent.length||0);
    row.getBoundingClientRect=()=>{
      const top=100+start-this.scrollTop;
      return {top,bottom:top+height,height};
    };
    offset+=height;
  });
  this.scrollHeight=Math.max(this.clientHeight,offset);
};
const helpers=between('const EMOTIONS=', 'function anchorRect(');
const code=between('  function playerAvatar(', '  let checkingDialogueVersion=')+
  between('  function markDialogue(', "  $('addPlayer').onclick=")+
  between('  function updateDialogCursor(', '  function locateDialogue(')+
  between('  function renderDialogues(', "  $('sourceDialogTab').onclick=");
const api=new Function('speechDocument','segMap','el','document','$','currentDialogRows','speakerColor','speakerName','custom','dialogues','Option','globalPlayerSettings',
  helpers+';const savedSpeechDocument=speechDocument;'+between('  function unresolvedTiming(', '  function pushItem(')+
  ';let dialogueDirty=false,dialogTab="source",dialogFocused=null,dialogMatches,dialogNodes=new Map(),dialogActive=new Set(),curT=0,followedDialogue=null;'+
  'const MODE="local",savingDialogues=false,dialogMenu={},fmt=String,beginPreviewEdit=()=>()=>{};const dialogRole=s=>s.sub;function refreshCompactTimeline(){}function render(){}'+
  'function highlightDialog(node,text){node.textContent=text;}function locateDialogue(){throw Error("controls must not seek");}function openDialogueMenu(){}'+code+
  ';return {renderDialogues,renderPlayerRoster,updateDialogCursor,dirty:()=>dialogueDirty,setTab:tab=>{dialogTab=tab;}};')(
    doc,segMap,node,{createDocumentFragment:()=>node('fragment'),createElement:tag=>node(tag)},
    id=>ui[id],()=>volumeRows||[activeRow],()=> '#185fa5',()=> '玩家',custom,dialogues,function Option(text,value){Object.assign(this,{text,value});},globals);
function displayed(){return ui.dialogList.children[0].children[0];}
function event(){return {preventDefault(){},stopPropagation(){}};}
api.renderDialogues();
const first=displayed(),speaker=first.children[0].children[0],avatars=speaker.children[0].children;
assert.equal(avatars.length,2);assert.equal(avatars[0].textContent,'A');assert.equal(avatars[1].textContent,'B');
assert.equal(avatars[1].style['--avatar-color'],'#ffdd00');assert.equal(avatars[1].style['--avatar-ink'],'#17212b');
ui.dialogList.scrollTop=20;avatars[1].onclick(event());
assert.equal(doc.speech[0].player_id,2);assert.equal(displayed().children[0].children[0].textContent,'Bob');
assert.equal(displayed().style['--speaker-color'],'#ffdd00');assert.equal(ui.dialogList.scrollTop,20);
// Assigned dialogue rows must keep their controls and allow reassignment / clearing.
let playerButtons=displayed().children[0].children[0].children[0].children;
assert.equal(playerButtons.length,2);
assert.equal(playerButtons[1].attrs['aria-pressed'],'true');
playerButtons[0].onclick(event());
assert.equal(doc.speech[0].player_id,1);
assert.equal(displayed().children[0].children[0].textContent,'Alice');
playerButtons=displayed().children[0].children[0].children[0].children;
assert.equal(playerButtons[0].attrs['aria-pressed'],'true');
playerButtons[0].onclick(event());
assert.equal(doc.speech[0].player_id,null);
assert.equal(displayed().children[0].children[0].textContent,'玩家');
assert.equal(ui.dialogList.scrollTop,20);
const quickEmotions=()=>displayed().children.find(n=>n.className==='dialogEmotions').children
  .filter(b=>b.className!=='emotionOverflow'&&b.textContent!=='游玩');
let emotions=quickEmotions();
assert.equal(emotions.length,7);assert(emotions.every(b=>b.attrs['aria-pressed']==='false'));
assert.deepEqual(emotions.slice(-3).map(button=>button.textContent),['惊恐','失败','胜利']);
emotions[0].onclick(event());assert.equal(doc.speech[0].emotion,'happy');
emotions=quickEmotions();
assert.equal(emotions.filter(b=>b.attrs['aria-pressed']==='true').length,1);
emotions[2].onclick(event());assert.equal(doc.speech[0].emotion,'focused');
emotions=quickEmotions();
assert.equal(emotions.filter(b=>b.attrs['aria-pressed']==='true').length,1);
emotions[2].onclick(event());assert.equal(doc.speech[0].emotion,null);assert(api.dirty());
activeRow={...previewClip,id:previewClip.uid,sourceId:'sp0',previewItem:previewClip,previewKey:'pv',previewTrack:'预览 1'};
api.renderDialogues();
let preview=displayed(),icons=preview.children[0].children[0].children[0].children;
assert.equal(icons.length,2);icons[0].onclick(event());
assert.equal(previewClip.player_id,1);assert.equal(doc.speech[0].player_id,null);
assert.equal(previewClip.player_name,'Alice');assert.equal(previewClip.player_color,'#185fa5');
assert.equal(displayed().children[0].children[0].textContent,'Alice');
icons=displayed().children[0].children[0].children[0].children;
icons[1].onclick(event());
assert.equal(previewClip.player_id,2);assert.equal(doc.speech[0].player_id,null);
assert.equal(previewClip.player_name,'Bob');
icons=displayed().children[0].children[0].children[0].children;
icons[1].onclick(event());
assert.equal(previewClip.player_id,null);assert.equal(doc.speech[0].player_id,null);
assert.equal(previewClip.player_name,'');

emotions=quickEmotions();
assert(emotions.every(b=>!b.disabled));emotions[1].onclick(event());
assert.equal(previewClip.emotion,'angry');assert.equal(doc.speech[0].emotion,null);
assert.equal(previewClip.start,1.5);assert.equal(previewClip.end,3);
assert.equal(untouched.player_id,null);assert.equal(untouched.emotion,null);
emotions=quickEmotions();
assert.equal(emotions.filter(b=>b.attrs['aria-pressed']==='true').length,1);
emotions[1].onclick(event());assert.equal(previewClip.emotion,null);assert.equal(doc.speech[0].emotion,null);
doc.player_voice={count:2};
doc.speech[0].speaker=row.sub='player1';
activeRow=row;
segMap.sp1={...row,id:'sp1',sub:'player2'};
dialogues.push(segMap.sp1);
doc.speech.push({...doc.speech[0],speaker:'player2',manual_player_id:1,player_id:1});
api.renderPlayerRoster();
const binding=index=>ui.playerRoster.children[index].children[2];
function bind(index,value){const select=binding(index);select.value=value;select.onchange();}
assert.deepEqual(binding(1).children.map(option=>option.value),['','player1','player2']);
assert.equal(ui.playerRoster.children[1].children[0].children[0].style['--avatar-color'],'#ffdd00');
bind(1,'player1');
assert.deepEqual(doc.voice_bindings,{player1:2});
assert.equal(binding(1).value,'player1');
assert.equal(doc.speech[0].player_id,2);
assert.equal(typeSelect.value,'role:2');
assert.equal(displayed().children[0].children[0].textContent,'Bob');
assert.equal(displayed().children[0].children[0].children[0].children.length,0);
assert(typeSelect.options.some(option=>option.value==='player1'));
bind(0,'player1');
assert.deepEqual(doc.voice_bindings,{player1:1});
assert.equal(binding(1).value,'');
bind(0,'player2');
assert.deepEqual(doc.voice_bindings,{player2:1});
assert.equal(doc.speech[0].player_id,null);
bind(1,'player2');
assert.equal(doc.speech[1].player_id,2);
bind(1,'');
assert.deepEqual(doc.voice_bindings,{});
assert.equal(doc.speech[1].player_id,1);
assert.equal(segMap.sp1.player_id,1);
bind(1,'player1');
bind(1,'');
assert.equal(doc.speech[0].player_id,null);
assert.equal(typeSelect.value,'player1');
doc.voice_bindings={player1:2,player2:2};
api.renderPlayerRoster();
assert.equal(binding(1).value,'multiple');
assert.deepEqual(doc.voice_bindings,{player1:2,player2:2});
bind(1,'');
api.setTab('preview');api.renderPlayerRoster();
assert.equal(binding(1),undefined);
api.setTab('source');
dialogues.pop();doc.speech.pop();delete segMap.sp1;
doc.speech[0].speaker=row.sub='player_unknown';
api.renderDialogues('player_unknown');
playerButtons=displayed().children[0].children[0].children[0].children;
playerButtons[1].onclick(event());
assert.equal(doc.speech[0].manual_player_id,2);
assert.equal(doc.speech[0].player_id,2);
assert.deepEqual(doc.voice_bindings,{});
assert(typeSelect.options.some(option=>option.value==='role:2'));
previewClip.sub='player_unknown';
previewClip.emotion='angry';
activeRow={...activeRow,...previewClip,sourceId:'sp0',previewItem:previewClip,previewKey:'pv'};
api.renderDialogues();
playerButtons=displayed().children[0].children[0].children[0].children;
playerButtons[0].onclick(event());
assert.equal(doc.speech[0].manual_player_id,2);
assert.equal(previewClip.player_id,1);
assert.equal(previewClip.emotion,'angry');
playerButtons=displayed().children[0].children[0].children[0].children;
playerButtons[0].onclick(event());
assert.equal(doc.speech[0].manual_player_id,2);
assert.equal(previewClip.player_id,null);
// Volume threshold keeps unknown legacy levels and NPCs, and composes with existing filters.
const makeRow=(id,sub,level,emotion=null)=>({id,sub,rms_dbfs:level,peak_dbfs:-10,label:'音量测试',start:1,end:2,emotion});
volumeRows=[makeRow('quiet','player1',-60),makeRow('edge','player_unknown',-40,'happy'),
  makeRow('loud','player',0),makeRow('missing','player',null),makeRow('legacy','player',undefined),
  makeRow('invalid','player',NaN),makeRow('npc','npc',-80)];
const shown=()=>ui.dialogList.children[0].children.filter(n=>n.className==='dialogRow').map(n=>n.dataset.segmentId);
api.renderDialogues('all');
assert.equal(shown().length,7);assert.equal(ui.dialogVolumeValue.textContent,'全部');
assert.equal(ui.dialogVolume.disabled,false);
assert.match(ui.dialogVolume.title,/已测量/);
assert.equal(ui.dialogVolumeControl.title,ui.dialogVolume.title);
ui.dialogVolume.value='-40';api.renderDialogues();
assert.deepEqual(shown(),['edge','loud','missing','legacy','invalid','npc']);
assert.equal(ui.dialogCount.textContent,'6 / 7 句');
assert.equal(ui.dialogVolumeValue.textContent,'≥ -40 dBFS');
const timing=displayed().children[0].children.find(n=>n.className==='dialogTiming');
assert.equal(timing.children[0].tag,'time');
assert(timing.children.some(n=>n.className==='dialogLevel'&&n.textContent==='-40.0 dBFS'));
ui.emotionFilter.value='happy';api.renderDialogues();assert.deepEqual(shown(),['edge']);
ui.dialogSearch.value='不匹配';api.renderDialogues();assert.deepEqual(shown(),[]);
ui.dialogSearch.value='';ui.emotionFilter.value='all';
api.renderDialogues('player1');assert.deepEqual(shown(),[]);
ui.dialogVolume.value='-120';api.renderDialogues();assert.deepEqual(shown(),['quiet']);
ui.dialogVolume.value='0';api.renderDialogues('all');assert(shown().includes('loud'));
volumeRows=[makeRow('old','player',null)];api.renderDialogues();
assert.equal(ui.dialogVolume.disabled,true);assert.deepEqual(shown(),['old']);
assert.equal(ui.dialogVolumeValue.textContent,'全部');
assert(ui.dialogVolumeHint.textContent.includes('暂无'));
console.log('PASS: group binding, role filters, and manual assignment or clearing for ungrouped dialogue');
console.log('PASS: player RMS volume threshold, inclusive boundary, legacy data and combined filters');
// Preview review badges remain visible until the exact edited range is confirmed.
volumeRows=null;activeRow={...previewClip,id:previewClip.uid,sourceId:'sp0',previewItem:previewClip,previewKey:'pv',previewTrack:'预览'};
doc.speech[0].timing={status:'review',reasons:['invalid_segment_bounds'],words:[]};
delete previewClip.timing_confirmation;
api.renderDialogues('all');
assert(JSON.stringify(ui.dialogList).includes('草稿自动略过 · 时间待复核'));
previewClip.timing_confirmation={start:previewClip.start,end:previewClip.end};
api.renderDialogues();
assert(!JSON.stringify(ui.dialogList).includes('草稿自动略过 · 时间待复核'));
console.log('PASS: preview marks automatically skipped dialogue and clears badge after timing confirmation');
api.setTab('preview');
previewClip.text_pending=true;
volumeRows=[activeRow,{...activeRow,id:'resolved',label:'已确认',previewItem:untouched}];
api.renderDialogues('text-pending');
assert.deepEqual(shown(),[activeRow.id]);
assert(JSON.stringify(ui.dialogList).includes('文本待定'));
delete previewClip.text_pending;
api.renderDialogues();
assert.deepEqual(shown(),[]);
api.renderDialogues('all');
console.log('PASS: pending-text filter and badge are independent of timing confirmation');
// A redraw must keep a visible row in place even if the content above it changes height.
volumeRows=Array.from({length:8},(_,index)=>({...activeRow,id:'preview-'+index,label:'short'}));
api.renderDialogues(undefined,true);
ui.dialogList.scrollTop=335;
const rowTop=id=>ui.dialogList.children[0].children.find(n=>n.dataset.segmentId===id).getBoundingClientRect().top;
const anchorTop=rowTop('preview-3');
volumeRows[1].label+=' text that increases row height';
api.renderDialogues();
assert.equal(rowTop('preview-3'),anchorTop);
// If the first visible row disappears, keep the following visible row in place.
const nextTop=rowTop('preview-4');
volumeRows.splice(3,1);
api.renderDialogues();
assert.equal(rowTop('preview-4'),nextTop);
// A shortened row should still be on screen if its old offset is deeper than its new height.
volumeRows[2].label='long '.repeat(80);
api.renderDialogues(undefined,true);
ui.dialogList.scrollTop=rowTop('preview-2')-100+200;
volumeRows[2].label='short';
api.renderDialogues();
assert.equal(rowTop('preview-2'),100);
api.renderDialogues(undefined,true);
assert.equal(ui.dialogList.scrollTop,0);
console.log('PASS: dialogue redraw preserves the visible rows after edits and deletions');

const list=ui.dialogList;
list.clientHeight=330;
volumeRows=Array.from({length:5},(_,index)=>({
  ...activeRow,id:'playback-'+index,label:'short',start:index,end:index+1
}));
api.renderDialogues(undefined,true);
const rowCenter=index=>rowTop('playback-'+index)+52.5;
const viewportCenter=list.getBoundingClientRect().top+list.clientHeight/2;
const follow=index=>api.updateDialogCursor(index+0.5,true);
follow(0);
assert.equal(list.scrollTop,0);
assert(rowCenter(0)<viewportCenter);
follow(1);
assert.equal(list.scrollTop,0);
assert(rowCenter(1)<viewportCenter);
follow(2);
assert(list.scrollTop>0);
assert.equal(rowCenter(2),viewportCenter);
const scrollBottom=list.scrollHeight-list.clientHeight;
follow(3);
assert.equal(list.scrollTop,scrollBottom);
assert(rowCenter(3)>viewportCenter);
follow(4);
assert.equal(list.scrollTop,scrollBottom);
assert(rowCenter(4)>rowCenter(3));
assert.equal(rowCenter(4)+52.5,list.getBoundingClientRect().bottom);
follow(0);
assert.equal(list.scrollTop,0);
assert.equal(rowTop('playback-0'),100);
console.log('PASS: dialogue follows the midpoint within the natural scroll bounds');

// A matching global name keeps the workspace ID, and an unused global player
// does not enter the source roster until the user actually assigns that player.
globals.players.push({name:'Alice',color:'#aa1111'},{name:'Charlie',color:'#292999'});
volumeRows=null;api.setTab('source');activeRow=row;
api.renderDialogues('all',true);
const candidates=displayed().children[0].children[0].children[0].children;
assert.equal(candidates.length,3);
assert.equal(doc.players.length,2);
candidates[2].onclick(event());
assert.equal(doc.players.length,3);
assert.equal(doc.players[0].color,'#185fa5');
assert.equal(doc.speech[0].player_id,doc.players[2].id);
assert.equal(doc.players[2].name,'Charlie');
console.log('PASS: reusable global players preserve local IDs and register when assigned');
