const fs=require('node:fs'),assert=require('node:assert/strict');
const html=fs.readFileSync('timeline.html','utf8');
function between(a,b){const i=html.indexOf(a),j=html.indexOf(b,i);assert(i>=0&&j>i);return html.slice(i,j);}
const source={start:1381.66,end:1410.805,text:'她知道',timing:{status:'review',
  reasons:['invalid_segment_bounds','missing_words'],words:[],review_range:[1381.66,1410.805]}};
const map={sp0:{id:'sp0',track:'voice',sub:'player2',start:source.start,end:source.end,label:source.text}};
const custom={pv:[]},messages=[];
const api=new Function('segMap','custom','savedSpeechDocument','msg',
  'let puid=0;const previewTracks=[{key:"pv"}],dialogueHash="hash";'+
  'const existingPreviewItem=(k,s)=>custom[k].find(c=>c.src===s);'+
  'const dialogueAttributes=()=>({}),cloneSceneData=v=>JSON.parse(JSON.stringify(v));'+
  between('function needsTimingReview(', 'function dialogueAttributes(')+
  between('  function unresolvedTiming(', '  function delTrack(')+
  'return {pushItem,unresolvedTiming,previewNeedsTimingReview};')(map,custom,{speech:[source]},v=>messages.push(v));
assert.equal(api.pushItem('pv','sp0'),null);assert.equal(custom.pv.length,0);
assert(messages[0].includes('时间待复核'));
const draft=api.pushItem('pv','sp0',null,true);
assert(draft&&api.unresolvedTiming(draft));
draft.start=1384.7;draft.end=1385.3;
assert(api.unresolvedTiming(draft));
draft.timing_confirmation={start:draft.start,end:draft.end};
assert(!api.unresolvedTiming(draft));
draft.end+=.1;assert(api.unresolvedTiming(draft));

const fresh={src:'sp0',track:'voice',start:source.start,end:source.end,timing:source.timing};
const record=new Function(between('  function recordPreviewVoiceTiming(', '  function confirmPreviewVoiceTiming(')+
  'return recordPreviewVoiceTiming;')();
assert(api.unresolvedTiming(fresh));
record(fresh);
assert(!api.unresolvedTiming(fresh),'explicitly reviewed, unchanged boundaries can be confirmed');
const listeners={},doc={addEventListener(name,fn){listeners[name]=fn;},removeEventListener(name){delete listeners[name];}};
const ordinary={src:'sp1',track:'voice',start:10,end:11};
const ordinarySource={id:'sp1',track:'voice',start:10,end:11};
const virtual={src:'virtual-scene:test',track:'scenes',virtual_scene:true,virtual_voice_src:'sp1',start:10,end:11};
const resize=new Function('segMap','document','custom','previewNeedsTimingReview',`
  let previewDrag=false;
  const DUR=21349.421,pps=4,compactPreview=false,$=()=>null,displayTime=t=>t,sidOf=s=>s.src;
  const beginPreviewEdit=()=>()=>{},window={addEventListener(){},removeEventListener(){}};
  const renderDialogues=()=>{},trackPlay={active:false};
  ${between('  function startResize(', '  /* ---------- 定位')}
  return startResize;
`)({...map,sp1:ordinarySource},doc,{pv:[fresh,ordinary,virtual]},api.previewNeedsTimingReview);
const down={clientX:0,stopPropagation(){},preventDefault(){}};
resize(fresh,'l','pv',down);
listeners.mousemove({clientX:12});
listeners.mouseup();
assert.equal(fresh.start,source.start+3);
assert.equal(fresh.timing_confirmation,undefined);
assert(api.unresolvedTiming(fresh));
record(fresh);
assert(!api.unresolvedTiming(fresh));
resize(ordinary,'l','pv',down);
listeners.mousemove({clientX:-2});listeners.mouseup();
resize(ordinary,'r','pv',down);
listeners.mousemove({clientX:3});listeners.mouseup();
assert.deepEqual([ordinary.start,ordinary.end],[9.5,11.75]);
assert.deepEqual([virtual.start,virtual.end],[9.5,11.75]);
assert.deepEqual([ordinarySource.start,ordinarySource.end],[10,11]);
assert(!api.unresolvedTiming(ordinary));
console.log('PASS: real HTML functions block uncertain windows, allow review editing, require confirmation and invalidate it after resizing');
