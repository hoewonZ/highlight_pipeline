const assert=require('node:assert/strict'),fs=require('node:fs');
const html=fs.readFileSync('timeline.html','utf8');
function between(a,b){const i=html.indexOf(a),j=html.indexOf(b,i);assert(i>=0&&j>i);return html.slice(i,j);}
const dialogRole=new Function(between('  function dialogRole(', '  function previewDialogues(')+';return dialogRole;')();
for(const sub of ['player','player_unknown']){
  assert.equal(dialogRole({sub,player_id:2}),'role:2');
  assert.equal(dialogRole({sub,player_id:null}),sub);
}
assert.equal(dialogRole({sub:'player1',player_id:2}),'player1');
const clip={uid:'copy',src:'sp0',track:'voice',sub:'player1',start:1,end:2,
  label:'纠错后的文字',tip:'纠错后的提示',player_id:2,player_name:'预览玩家',player_color:'#abcdef',emotion:'happy'};
const source={id:'sp0',sub:'player1',player_id:1,player_name:'源玩家',player_color:'#123456',emotion:'angry',rms_dbfs:-42,peak_dbfs:-20};
const previewTracks=[{key:'pv1',name:'预览',dialogue_hash:'old-version'}],custom={pv1:[clip]};
const buildRows=new Function('previewTracks','custom','segMap','sidOf','audioSyncPoints','effectiveAudioSync',
  'const audioSyncDuration=()=>5,compactPreview=false,displayTime=t=>t;'+
  between('function waveformPieces(', 'function detectAudioDrops(')+
  between('  function previewDialogues(){','  function currentDialogRows(){')+';return previewDialogues;');
const getRows=buildRows(previewTracks,custom,{sp0:source},c=>c.uid,[],[]);
const row=getRows()[0];
assert.equal(row.label,'纠错后的文字');assert.equal(row.player_id,2);assert.equal(row.emotion,'happy');
assert.equal(row.rms_dbfs,-42);assert.equal(row.peak_dbfs,-20);
const orphanRows=buildRows(previewTracks,custom,{},c=>c.uid,[],[]);
assert.equal(orphanRows().length,1);assert.equal(orphanRows()[0].label,clip.label);
const shifted=buildRows(previewTracks,custom,{sp0:source},c=>c.uid,[{time_ms:1500,delta_ms:500}],
  [{start:1.5,end:5,offset_ms:500}])()[0];
assert.deepEqual(shifted.playbackRanges,[{start:1,end:1.5,shift:0},{start:1.5,end:2.5,shift:.5}]);
assert.equal(shifted.start,1);assert.equal(shifted.end,2);assert.equal(shifted.previewItem,clip);
let persisted;
const save=new Function('anchorRect','previewSnapshot','savedPreviews','persistPreviews','render','msg','notifyNear','MODE','localFramesSelected',
  'const previewHistory=new Map(),previewDrag=false;'+between('  async function savePreview(', '  function askPreviewClose(')+';return savePreview;')(
    ()=>null,g=>({id:g.key,dialogue_hash:g.dialogue_hash,clips:custom[g.key]}),[],async tracks=>{persisted=tracks;},()=>{},()=>{},()=>{},'live',false);
(async()=>{
  assert.equal(await save(previewTracks[0]),true);
  assert.equal(persisted[0].dialogue_hash,'old-version');
  assert.equal(persisted[0].clips[0].label,'纠错后的文字');
  assert.equal(persisted[0].clips[0].emotion,'happy');
  const original=JSON.parse(JSON.stringify({id:'pv2',name:'已纠错预览',clips:[clip]}));
  const saved=[original];let consent=false,writes=0;
  const syncCode='const beginPreviewEdit=()=>()=>{};'+between('  async function syncPreviewDialogues(', '  function renderSavedPreviews(');
  const sync=new Function('previewTracks','savedPreviews','refreshDialogueVersion','syncDialogueClips','askPreviewSync','persistPreviews','notifyDrop','render','renderDialogues','custom',
    'let dialogueDirty=false,savingDialogues=false,dialogueHash="source-hash";'+syncCode+';return syncPreviewDialogues;')(
      [],saved,async()=>true,clips=>({clips:clips.map(c=>({...c,player_id:1,emotion:'angry'})),missing:0}),
      async()=>consent,async tracks=>{writes++;persisted=tracks},()=>{},()=>{},()=>{},{});
  await sync('pv2');assert.equal(writes,0);assert.equal(saved[0].clips[0].player_id,2);
  consent=true;await sync('pv2');assert.equal(writes,1);
  assert.equal(persisted[0].clips[0].player_id,1);assert.equal(persisted[0].clips[0].emotion,'angry');
  assert.equal(persisted[0].clips[0].label,'纠错后的文字');assert.equal(persisted[0].clips[0].start,1);
  console.log('PASS: preview displays and saves independent text, player and emotion despite source changes');
})().catch(e=>{console.error(e);process.exitCode=1});
