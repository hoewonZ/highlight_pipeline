const assert=require('node:assert/strict');
const {spawn,spawnSync}=require('node:child_process');
const fs=require('node:fs'),path=require('node:path'),os=require('node:os');
const {once}=require('node:events');
const readline=require('node:readline');
const repo=path.resolve(__dirname,'..');
const html=fs.readFileSync(path.join(repo,'timeline.html'),'utf8');
const between=(first,last)=>{
  const start=html.indexOf(first),end=html.indexOf(last,start);
  assert(start>=0&&end>start,[first,last].join(' → '));return html.slice(start,end);
};
const code=between('function needsTimingReview(', 'function dialogueAttributes(')+
  between('  function unresolvedTiming(', '  function pushItem(')+
  between('  function parseLineSubtitle(', '  function openLineSubtitleEditor(')+
  between('  function previewRangeBounds(', '  function openPreviewRangeFromMenu(')+
  between('  function replacePreviewScene(', '  function cutSelectedVoiceGaps(')+
  between('  function recordPreviewVoiceTiming(', '  function confirmPreviewVoiceTiming(')+
  between('  function previewSnapshot(', '  function capturePreviewEdit(')+
  between('  function validatePreviewDocument(', '  const audioSyncDuration=')+
  between('  function restorePreview(', '  function copyPreview(');
const build=new Function('custom','savedSpeechDocument',
  `let puid=20;
   const previewTracks=[{key:'pvA',name:'剪辑 A'},{key:'pvB',name:'剪辑 B'}],
     selected=new Set(),hidden=new Set(),associationHints=new Map(),expanded=new Set(),DUR=9,dialogueHash="",
     trackViewTypes=new Set(),trackViewCategories=new Set(),EMOTIONS={};
   const segMap={sp0:{start:1,end:5},sc1:{start:0,end:9}};
   const beginPreviewEdit=()=>()=>progress.n++;
   const cloneSceneData=structuredClone,speakerColor=()=>"#123456",validPlayerColor=value=>value||"";
   const renderDialogues=()=>{},msg=()=>{},progress={n:0};
   ${code}
   return {applyLineSubtitle,parseLineSubtitle,trimPreviewRange,splitPreviewVoiceAt,createPreviewVoice,
     validatePreviewDocument,restorePreview,previewSnapshot,previewTracks,selected,progress};`);
const video='/fake/demo.mp4',voice={uid:'p1',src:'sp0',track:'voice',sub:'player',start:1,end:5,label:'台词甲',
  tip:'提示：台词甲',color:'#123456',timing_confirmation:{start:1,end:5}};
const linked={uid:'p2',src:'virtual-scene:p1',track:'scenes',sub:'gameplay',start:1,end:5,label:'虚拟场景',
  color:'#123456',tip:'手工关联',virtual_scene:true,virtual_voice_src:voice.src};
const other={...structuredClone(voice),uid:'p4'};
const savedSpeech={video,players:[],speech:[{start:1,end:5,text:'台词甲',speaker:'player',rms_dbfs:-19,peak_dbfs:-5,
  timing:{status:'review',range_kind:'review_only',review_range:[.8,5.2]}}]};
const copy=structuredClone(savedSpeech);
const custom={pvA:[voice,linked],pvB:[other]};
const api=build(custom,savedSpeech);
assert.throws(()=>api.parseLineSubtitle({color:'#bad'}),/颜色/);
assert.throws(()=>api.parseLineSubtitle({size:'Infinity'}),/字号/);
assert.throws(()=>api.parseLineSubtitle({font_path:'/tmp/font.ttf'}),/绝对字体路径/);
const style=api.parseLineSubtitle({color:'#ffd54f',size:'22.5',x:'0',y:100,font_path:'C:\\Windows\\Fonts\\x.ttf'});
assert.equal(style.x,0);assert.equal(style.y,100);assert.equal(style.color,'#FFD54F');
assert.throws(()=>api.applyLineSubtitle('pvA',other,'不允许',style),/已变化/);
api.applyLineSubtitle('pvA',voice,'对白 <b>&',style);
assert.equal(voice.tip,'提示：对白 <b>&');
assert.deepEqual(voice.subtitle_override,style);assert.notEqual(voice.subtitle_override,style);
assert.equal(other.label,'台词甲');assert.equal(other.subtitle_override,undefined);
assert.throws(()=>api.splitPreviewVoiceAt('pvA',voice,1),/至少保留/);
api.selected.add(voice.uid);
assert(api.splitPreviewVoiceAt('pvA',voice,2.5));
const [left,right,before,after]=custom.pvA;
assert.match(right.src,/^preview-voice:/);
assert.equal(left.end,right.start);assert.equal(right.end,5);
assert(api.selected.has(right.uid));assert.notEqual(right.subtitle_override,left.subtitle_override);
assert.deepEqual(right.subtitle_override,style);
assert.deepEqual(left.timing_confirmation,{start:1,end:2.5});
assert.deepEqual(right.timing_confirmation,{start:2.5,end:5});
assert.equal(right.rms_dbfs,-19);assert.equal(right.peak_dbfs,-5);
assert.equal(before.virtual_voice_src,left.src);assert.equal(after.virtual_voice_src,right.src);
assert.equal(before.end,2.5);assert.equal(after.start,2.5);
assert.throws(()=>api.trimPreviewRange('pvA',right,0,4),/区间须位于/);
assert(api.trimPreviewRange('pvA',right,3,4));
assert.equal(right.timing_confirmation,undefined);
assert.equal(after.start,2.5,'split virtual scene keeps independent trim');
assert.throws(()=>api.createPreviewVoice('pvA',7,6,'空'),/终点/);
assert(api.createPreviewVoice('pvA',6,7,'手动对白'));
assert.equal(custom.pvA.at(-1).label,'手动对白');
assert.deepEqual(savedSpeech,copy);
assert.equal(api.progress.n,4);
const doc={schema_version:1,video,tracks:api.previewTracks.map(api.previewSnapshot)};
const validated=api.validatePreviewDocument(doc);
assert.deepEqual(validated[0].clips[0].subtitle_override,style);
assert.equal(validated[0].clips[1].rms_dbfs,-19);
assert.equal(validated[1].clips[0].subtitle_override,undefined);
const load=build({},savedSpeech);
const first={...validated[0],id:'pvRoundtrip'};
load.restorePreview(first);
assert.deepEqual(load.previewSnapshot(load.previewTracks.at(-1)),first);

async function persistThroughPreviewServer(){
  const directory=fs.mkdtempSync(path.join(os.tmpdir(),'timeline-line-edits-'));
  const result=path.join(directory,'result');fs.mkdirSync(result);
  const speechPath=path.join(result,'speech.json');
  fs.writeFileSync(speechPath,JSON.stringify(savedSpeech));
  const service=spawn(process.env.PYTHON||'python',['-u','-m','pipeline.preview','--serve','--dir',result,'--port','0'],{cwd:repo});
  const exit=once(service,'exit');
  try{
    const serviceUrl=(async()=>{for await(const line of readline.createInterface({input:service.stdout})){
      const match=line.match(/http:\/\/127\.0\.0\.1:\d+/);if(match)return match[0];
    }throw Error('预览服务没有返回 URL');})();
    const url=await Promise.race([serviceUrl,exit.then(([code])=>{throw Error('预览服务退出：'+code);})]);
    const response=await fetch(url+'/preview-tracks',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(doc)});
    const saved=await response.json();assert(response.ok,JSON.stringify(saved));
    const loaded=await (await fetch(url+'/preview-tracks')).json();
    assert.deepEqual(loaded.tracks,doc.tracks);
    assert.deepEqual(JSON.parse(fs.readFileSync(path.join(directory,'preview_tracks.json'),'utf8')).tracks,doc.tracks);
    assert.deepEqual(JSON.parse(fs.readFileSync(speechPath,'utf8')),copy);
    const builder=spawnSync(process.env.PYTHON||'python',['-c',`
from pipeline.preview import validate_preview_tracks
from pipeline.subtitle_override import validate_subtitle_override
from pipeline.build_jianying import build_content
import json, sys
sys.path.insert(0, "tests")
from test_line_subtitle_style import template
doc=validate_preview_tracks(json.load(open(sys.argv[1], encoding="utf-8")))
assert validate_subtitle_override(doc["tracks"][0]["clips"][0])["size"] == 22.5
assert validate_subtitle_override(doc["tracks"][0]["clips"][1])["color"] == "#FFD54F"
assert validate_subtitle_override(doc["tracks"][1]["clips"][0]) == {}
base = template()
base["duration"] = 9_000_000
for track in base["tracks"]:
    for segment in track["segments"]:
        segment["target_timerange"]["duration"] = base["duration"]
        segment["source_timerange"]["duration"] = base["duration"]
draft, report = build_content(base, doc, "pvA")
materials = {row["id"]:row for row in draft["materials"]["texts"]}
styled = next(row for row in report["dialogues"] if row["src"] == "sp0")
sub = next(seg for track in draft["tracks"] if track["type"] == "text" for seg in track["segments"]
           if seg["id"] == styled["subtitle_segment_ids"][0])
assert sub["clip"]["transform"] == {"x": -1, "y": -1}
assert json.loads(materials[sub["material_id"]]["content"])["styles"][0]["size"] == 22.5
assert materials[sub["material_id"]]["text_color"] == "#ffd54f"

`,path.join(directory,'preview_tracks.json')],{cwd:repo,encoding:'utf8'});
    assert.equal(builder.status,0,builder.stderr);
  } finally {
    if(service.exitCode===null){service.kill();await exit.catch(()=>{});}
    fs.rmSync(directory,{recursive:true,force:true});
  }
}
persistThroughPreviewServer().then(()=>console.log('PASS: line styles, precise timing edits, linked clips and actual preview HTTP persistence'))
 .catch(error=>{console.error(error);process.exitCode=1;});
