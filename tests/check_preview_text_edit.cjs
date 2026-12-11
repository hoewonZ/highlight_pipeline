const assert=require('node:assert/strict'),fs=require('node:fs');
const html=fs.readFileSync('timeline.html','utf8');
const start=html.indexOf('  function editablePreviewDialogue('),end=html.indexOf("  $('addPlayer').onclick=",start);
assert(start>0&&end>start);
const original={speech:[{start:1,end:5,text:'原始文字',speaker:'player1',emotion:'happy',confidence:.9}]};
const source=structuredClone(original),clip={src:'sp0',track:'voice',sub:'player1',label:'原始文字',tip:'提示：原始文字',start:2,end:4};
const row={previewItem:clip,previewKey:'pv1',sourceId:'sp0',sub:'player1'};
const npc={src:'sp1',track:'voice',sub:'npc',label:'原始 NPC',start:5,end:6};
const npcRow={previewItem:npc,previewKey:'pv2',sub:'npc'};
let saves=0,posts=0,savedTracks,fail=false,server=structuredClone(original);
const context={previewTracks:[{key:'pv1'},{key:'pv2'}],custom:{pv1:[clip],pv2:[npc]},savedSpeechDocument:structuredClone(original),
  savedSpeechSnapshot:JSON.stringify(original),speechDocument:source,segMap:{sp0:{label:'原始文字',tip:'提示：原始文字'}},DATA:{},
  dialogueRevision:'rev1',dialogueHash:'hash1',dialogueDirty:false,savingDialogues:false,my:1,GEN:1,MODE:'live',localFramesSelected:false,
  dialogueStatus(){},renderDialogues(){},notifyDrop(){},refreshDialogueVersion:async()=>true,cloneSceneData:structuredClone,
  savingPreview:false,previewDrag:false,savedPreviews:[],previewHistory:new Map(),
  beginPreviewEdit:(...keys)=>{
    if(keys.some(key=>context.previewHistory.get(key)?.length>=20))return null;
    return ()=>keys.forEach(key=>context.previewHistory.set(key,[...(context.previewHistory.get(key)||[]),{}]));
  },
  previewSnapshot:g=>({id:g.key,clips:structuredClone(g.key==='pv1'?[clip]:[npc])}),
  persistPreviews:async tracks=>{saves++;if(fail)throw Error('write failed');savedTracks=tracks;},
  fetch:async(url,options)=>{posts++;assert.equal(url,'/speech-document');const body=JSON.parse(options.body);
    assert.equal(body.revision,'rev1');assert.deepEqual(body.text_updates,[{src:'sp0',text:'改正文字',expected_text:'原始文字'}]);
    server.speech[0].text=body.text_updates[0].text;
    return {ok:true,json:async()=>({document:structuredClone(server),revision:'rev2',dialogue_hash:'hash2'})};}};
const api=new Function(...Object.keys(context),html.slice(start,end)+';return {editablePreviewDialogue,savePreviewDialogueEdits,syncPreviewTextToSource};')(...Object.values(context));
(async()=>{
  assert(api.editablePreviewDialogue(npcRow));
  assert(!api.editablePreviewDialogue({...row,previewItem:null}));
  const edits=[{row,before:clip.label,text:'改正文字'},{row:npcRow,before:npc.label,text:'改正 NPC'}];
  await assert.rejects(api.savePreviewDialogueEdits([edits[0],{...edits[1],text:' '}]),/不能为空/);
  await assert.rejects(api.savePreviewDialogueEdits([{...edits[0],before:'过期文字'}]),/已变化/);
  assert.equal(saves,0);
  fail=true;
  await assert.rejects(api.savePreviewDialogueEdits(edits),/write failed/);
  assert.equal(clip.label,'原始文字');assert.equal(npc.label,'原始 NPC');assert.equal(context.previewHistory.size,0);
  fail=false;
  assert.deepEqual(await api.savePreviewDialogueEdits(edits),{count:2,staged:false});
  assert.equal(saves,2);
  assert.deepEqual(savedTracks.map(track=>track.clips[0].label),['改正文字','改正 NPC']);
  assert.equal(clip.tip,'提示：改正文字');assert.equal(context.previewHistory.size,0);
  assert.equal(source.speech[0].text,'原始文字');assert.equal(posts,0);
  await api.syncPreviewTextToSource(npcRow);assert.equal(posts,0);
  await api.syncPreviewTextToSource(row);
  assert.equal(posts,1);assert.equal(source.speech[0].text,'改正文字');
  assert.deepEqual(server.speech[0],{...original.speech[0],text:'改正文字'});
  assert.equal(clip.start,2);assert.equal(clip.end,4);
  assert.equal(context.segMap.sp0.label,'改正文字');
  context.previewHistory.set('pv2',[{operation:'delete'}]);
  const pending={row:npcRow,before:npc.label,text:'暂存文字'};
  assert.deepEqual(await api.savePreviewDialogueEdits([pending]),{count:1,staged:true});
  assert.equal(npc.label,'暂存文字');
  assert.equal(savedTracks[1].clips[0].label,'改正 NPC');
  assert.equal(context.previewHistory.get('pv2').length,2);
  assert.equal(saves,2);
  context.previewHistory.set('pv2',Array(20).fill({}));
  await assert.rejects(api.savePreviewDialogueEdits([{...pending,before:npc.label,text:'再改一次'}]),/请先保存/);
  assert.equal(npc.label,'暂存文字');
  assert.equal(saves,2);
  console.log('PASS: filtered preview dialogue changes save atomically, preserve failed edits and sync source text explicitly');
})().catch(e=>{console.error(e);process.exitCode=1;});
