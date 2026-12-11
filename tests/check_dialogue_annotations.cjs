const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {webcrypto}=require('node:crypto'),{spawnSync}=require('node:child_process');
const html=fs.readFileSync(path.join(__dirname,'..','timeline.html'),'utf8');
function between(a,b){const i=html.indexOf(a),j=html.indexOf(b,i);assert(i>=0&&j>i);return html.slice(i,j);}
const helpers=between('const EMOTIONS=', 'function anchorRect(');
const doc={players:[{id:1,name:'玩家甲',color:'#185fa5'},{id:2,name:'玩家乙',color:'#d85a30'}],speech:[
  {start:1,end:5,text:'你好',speaker:'player',player_id:1,emotion:'happy'}]};
const api=new Function('crypto','TextEncoder',helpers+';return {hashDialogues,dialogueAttributes,validPlayerColor,avatarInk,normalizePlayerIds,canAssignDialoguePlayer,matchesVoiceSource};')(webcrypto,TextEncoder);
(async()=>{
  const original=JSON.parse(JSON.stringify(doc)),hash=await api.hashDialogues(doc);
  const bundledPython=path.join(__dirname,'..','.venv-gpu','Scripts','python.exe');
  const python=process.env.PYTHON||(fs.existsSync(bundledPython)?bundledPython:'python');
  const result=spawnSync(python,['-X','utf8','-c','import json,sys;from pipeline.dialogue_storage import dialogue_hash;print(dialogue_hash(json.load(sys.stdin)))'],
    {input:JSON.stringify(doc),encoding:'utf8',cwd:path.join(__dirname,'..')});
  assert.equal(result.status,0,result.stderr);assert.equal(result.stdout.trim(),hash);
  const legacy={players:[{id:2,name:'保留'},{id:'player-long-old-id',name:'旧玩家'}],speech:[{player_id:'player-long-old-id'}]};
  assert(api.normalizePlayerIds(legacy));assert.deepEqual(legacy.players.map(p=>p.id),[2,3]);
  assert.equal(legacy.speech[0].player_id,3);assert(!api.normalizePlayerIds(legacy));
  const recolored=JSON.parse(JSON.stringify(doc));recolored.players[0].color='#ffcc00';
  assert.notEqual(await api.hashDialogues(recolored),hash);
  assert.equal(api.avatarInk('#ffffff'),'#17212b');assert.equal(api.avatarInk('#000000'),'#ffffff');
  const saved=JSON.parse(JSON.stringify(doc)),draft=JSON.parse(JSON.stringify(doc));
  const source={id:'sp0',track:'voice'},map={sp0:source};let rendered=0;
  const markCode=between('  function markDialogue(', "  $('addPlayer').onclick=");
  const marking=new Function('speechDocument','segMap','dialogueAttributes','dialogMenu','$','renderDialogues','canAssignDialoguePlayer',
    'let dialogueDirty=false;function dialogueStatus(){}'+markCode+';return {markDialogue,dirty:()=>dialogueDirty};')(
      draft,map,api.dialogueAttributes,{},()=>{},()=>{rendered++;},api.canAssignDialoguePlayer);
  marking.markDialogue('sp0','player_id',2);marking.markDialogue('sp0','emotion','angry');
  assert.equal(draft.speech[0].player_id,2);assert.equal(draft.speech[0].emotion,'angry');
  assert.equal(saved.speech[0].player_id,1);assert(marking.dirty());assert.equal(rendered,2);
  assert.notEqual(await api.hashDialogues(draft),hash);assert.equal(source.player_name,'玩家乙');
  assert.equal(source.player_color,'#d85a30');
  const sync=new Function('savedSpeechDocument','dialogueAttributes',between('  function syncDialogueClips(', '  async function syncPreviewDialogues(')+';return syncDialogueClips;')(draft,api.dialogueAttributes);
  const clip={src:'sp0',track:'voice',sub:'player',uid:'p-copy',start:2,end:4,label:'你好',player_id:1,emotion:'happy'};
  const synced=sync([clip]);assert.equal(synced.missing,0);assert.equal(synced.clips[0].player_id,2);
  assert.equal(synced.clips[0].emotion,'angry');assert.equal(synced.clips[0].start,2);assert.equal(synced.clips[0].end,4);
  assert.equal(synced.clips[0].uid,'p-copy');assert.equal(clip.player_id,1);
  assert.equal(synced.clips[0].player_color,'#d85a30');
  const corrected={...clip,label:'纠错后的对白',tip:'纠错后的提示',emotion:'focused'};
  assert(api.matchesVoiceSource(corrected,draft.speech[0]));
  assert(!api.matchesVoiceSource(corrected,undefined));
  draft.player_voice={count:2};
  const syncedCorrected=sync([corrected]);
  assert.equal(syncedCorrected.missing,0);
  assert.equal(syncedCorrected.clips[0].label,corrected.label);
  assert.equal(syncedCorrected.clips[0].tip,corrected.tip);
  assert.equal(syncedCorrected.clips[0].emotion,'angry');
  assert.equal(syncedCorrected.clips[0].player_id,2);
  const playersOnly=sync([corrected],{players:true,emotions:false,text:false}).clips[0];
  assert.equal(playersOnly.player_id,2);assert.equal(playersOnly.emotion,'focused');assert.equal(playersOnly.label,corrected.label);
  const emotionsOnly=sync([corrected],{players:false,emotions:true,text:false}).clips[0];
  assert.equal(emotionsOnly.player_id,corrected.player_id);assert.equal(emotionsOnly.emotion,'angry');assert.equal(emotionsOnly.label,corrected.label);
  const textOnly=sync([corrected],{players:false,emotions:false,text:true}).clips[0];
  assert.equal(textOnly.label,draft.speech[0].text);assert.equal(textOnly.emotion,'focused');assert.equal(textOnly.player_id,corrected.player_id);
  delete draft.player_voice;
  assert.equal(sync([{src:'sp99',track:'voice'}]).missing,1);
  marking.markDialogue('sp0','player_id',null);marking.markDialogue('sp0','emotion',null);
  assert.equal(draft.speech[0].player_id,null);assert.equal(draft.speech[0].emotion,null);
  const persistence=between('  function previewSnapshot(', '  function previewDirty(')+between('  function validatePreviewDocument(', '  function previewDocument(');
  const tracks={pv:[{...clip,player_name:'玩家甲',player_color:'#185fa5'}]};
  const savedApi=new Function('custom','selected','hidden','expanded','dialogueHash','EMOTIONS','validPlayerColor',persistence+';return {previewSnapshot,validatePreviewDocument};')(
    tracks,new Set(),new Set(),new Set(),hash,{happy:'高兴',angry:'生气',focused:'专注',speechless:'无语'},api.validPlayerColor);
  const snapshot=savedApi.previewSnapshot({key:'pv',name:'测试',dialogue_hash:hash});
  const restored=savedApi.validatePreviewDocument({schema_version:1,tracks:[snapshot]})[0];
  assert.equal(restored.dialogue_hash,hash);assert.equal(restored.clips[0].player_id,1);assert.equal(restored.clips[0].emotion,'happy');
  assert.equal(restored.clips[0].start,2);assert.deepEqual(doc,original);
  assert.equal(restored.clips[0].player_color,'#185fa5');
  console.log('PASS: cross-language SHA-256, exclusive draft annotations, saved-state isolation, attribute sync preserving trims, missing-source detection and snapshot round trips');
})().catch(error=>{console.error(error);process.exitCode=1;});
