// Exercise the actual timeline load -> runtime group -> save snapshot functions.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname, '..', 'timeline.html'), 'utf8');
function between(start, end) {
  const a = html.indexOf(start), b = html.indexOf(end, a);
  assert(a >= 0 && b > a);
  return html.slice(a, b);
}
const run = new Function(`
  const cloneSceneData=x=>JSON.parse(JSON.stringify(x));
  const EMOTIONS={},validPlayerColor=x=>x||'',dialogueHash='';
  const previewTracks=[],custom={},hidden=new Set(),expanded=new Set(),selected=new Set();let puid=0;
  function msg(){}function renderDialogues(){}
  ${between('  function validatePreviewDocument(', '  function previewDocument(')}
  ${between('  function previewSnapshot(', '  function previewDirty(')}
  ${between('  function restorePreview(', '  function copyPreview(')}
  return doc=>{
    const tracks=validatePreviewDocument(doc);
    restorePreview(tracks[0]);
    const snapshot=previewSnapshot(previewTracks[0]);
    if(JSON.stringify(snapshot)!==JSON.stringify(tracks[0]))throw new Error('Restoring a saved preview must preserve its saved state');
    return snapshot;
  };
`)();
const cover = {manifest:'cover_assets.json',selected_id:'cover-one',candidates:[{
  id:'cover-one',title:'初入江湖\n六十六天续命路',frame_time:6821,
  background:{path:'原帧.png',scale:1.3,x:960,y:540},
  png_layers:[{path:'独立素材.png',x:1200,y:650,scale:.9}],
  title_style:{font_path:'中文字体.ttf',x:500,y:220}
}]};
const subtitleOverride={font_path:'C:/Windows/Fonts/msyh.ttf',size:16,color:'#FF8800',x:25,y:66};
const output=run({schema_version:1,tracks:[{id:'pvtest',name:'精简流程',clips:[
  {src:'sp0',track:'voice',sub:'player',start:1,end:2,timing:{start:1,end:2},text_pending:true,subtitle_override:subtitleOverride}
],cover}]});
assert.deepEqual(output.cover,cover);
assert.deepEqual(output.clips[0].subtitle_override,subtitleOverride);
output.cover.candidates[0].title='新标题';
assert.equal(cover.candidates[0].title,'初入江湖\n六十六天续命路');
console.log('Cover roundtrip preserves independent layers, timestamps, layout and font.');
