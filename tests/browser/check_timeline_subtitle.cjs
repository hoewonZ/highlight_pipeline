// End-to-end: PYTHON=python CHROMIUM=/usr/bin/chromium node tests/browser/check_timeline_subtitle.cjs
// Uses Playwright + Chromium, ffmpeg, and the actual timeline preview server.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const os=require('node:os');
const {spawn,spawnSync}=require('node:child_process');
const {once}=require('node:events');
const readline=require('node:readline');
const {chromium}=require('playwright');
const repo=path.resolve(__dirname,'../..');
async function main(){
  const workspace=fs.mkdtempSync(path.join(os.tmpdir(),'timeline-subtitle-'));
  let browser,service;
  try{
    const result=path.join(workspace,'result'),video=path.join(workspace,'short.mp4');
    fs.mkdirSync(result);
    const ffmpeg=spawnSync(process.env.FFMPEG||'ffmpeg',['-loglevel','error','-f','lavfi','-i','color=c=blue:s=640x360:d=6',
      '-c:v','libx264','-pix_fmt','yuv420p',video],{encoding:'utf8'});
    assert.equal(ffmpeg.status,0,ffmpeg.stderr);
    const speech={speech:[{start:1,end:2.5,text:'测试对白',speaker:'player'},{start:3,end:4,text:'相邻保留',speaker:'npc'}],players:[]};
    const write=(name,value)=>fs.writeFileSync(path.join(workspace,name),JSON.stringify(value));
    write('result/speech.json',speech);
    write('result/scenes.json',{video,duration:6,scenes:[{idx:1,start:0,end:6,category:'gameplay',subtype:'gameplay'}]});
    const scene={src:'sc1',track:'scenes',sub:'gameplay',start:0,end:6,label:'场景',color:'#28865b'};
    const voice={src:'sp0',track:'voice',sub:'player',start:1,end:2.5,label:'测试对白',color:'#123456'};
    const other={src:'sp1',track:'voice',sub:'npc',start:3,end:4,label:'相邻保留',color:'#345678'};
    write('preview_tracks.json',{schema_version:1,revision:'test-rev',video,tracks:[
      {id:'pvA',name:'字幕测试轨',clips:[scene,voice,other],hidden:[],expanded:[]},
      {id:'pvB',name:'另一个预览',clips:[scene,voice],hidden:[],expanded:[]}]});
    service=spawn(process.env.PYTHON||'python',['-u','-m','pipeline.preview','--serve','--dir',result,'--video',video,'--port','0'],{cwd:repo});
    const lines=readline.createInterface({input:service.stdout});
    const serviceURL=Promise.race([
      (async()=>{for await(const line of lines){const match=line.match(/http:\/\/127\.0\.0\.1:\d+/);if(match)return match[0];}throw Error('预览服务未返回 URL');})(),
      once(service,'exit').then(([code])=>{throw Error('预览服务提前退出：'+code);})
    ]);
    const url=await serviceURL;
    browser=await chromium.launch({executablePath:process.env.CHROMIUM||undefined,headless:true,args:['--no-sandbox']});
    const page=await browser.newPage({viewport:{width:1480,height:900}});
    const screenshotDir=process.env.SCREENSHOT_DIR;
    const revisedLabel=screenshotDir?'整理一下道具再出发':'样式后 <b>&';
    const newlyAdded='右键新增的测试对白';
    const shot=async name=>{
      if(!screenshotDir)return;
      fs.mkdirSync(screenshotDir,{recursive:true});
      await page.screenshot({path:path.join(screenshotDir,name),animations:'disabled'});
    };
    page.setDefaultTimeout(6500);
    const errors=[];page.on('pageerror',error=>errors.push(error.message));
    const trackA=()=>page.locator('.savedCard').filter({hasText:'字幕测试轨'});
    const row=()=>page.locator('.dialogRow').filter({hasText:/测试对白|样式后|整理一下道具再出发/});
    const dialog=()=>page.locator('#lineSubtitleDialog');
    const disk=()=>JSON.parse(fs.readFileSync(path.join(workspace,'preview_tracks.json'),'utf8'));
    const lookup=(id,src)=>disk().tracks.find(t=>t.id===id).clips.find(clip=>clip.src===src);
    async function reopen(){
      await page.goto(url+'/?'+new URLSearchParams({server:'1',dir:screenshotDir?'示例工作目录 / result':result,video:screenshotDir?'示例录屏.mp4':video}),{waitUntil:'domcontentloaded'});
      await page.waitForFunction(()=>document.querySelector('video').videoHeight>0);
      await trackA().getByRole('button',{name:'恢复',exact:true}).click();
      await row().getByRole('button',{name:'样式…',exact:true}).waitFor();
    }
    await reopen();
    await row().getByRole('button',{name:'样式…',exact:true}).click();
    await dialog().waitFor({state:'visible'});
    await page.locator('#lineSubtitleText').fill(revisedLabel);
    await page.locator('#lineSubtitleSize').fill('25');
    await page.locator('#lineSubtitleColor').fill('invalid');
    await dialog().getByRole('button',{name:'应用到预览',exact:true}).click();
    await page.locator('#lineSubtitleError').filter({hasText:'颜色格式'}).waitFor();
    assert.equal(lookup('pvA','sp0').subtitle_override,undefined);
    const palettes=dialog().locator('.quickColors');
    assert.deepEqual(await palettes.evaluateAll(rows=>rows.map(row=>row.childElementCount)),[4,4]);
    await palettes.nth(0).getByRole('button',{name:'选择颜色 #FFD54F'}).click();
    await palettes.nth(1).getByRole('button',{name:'选择颜色 #26345D'}).click();
    await page.locator('#lineSubtitleStrokeWidth').fill('60');
    assert.deepEqual(await page.locator('#lineStyleSampleText').evaluate(el=>[
      getComputedStyle(el).color,getComputedStyle(el).webkitTextStrokeColor]),
      ['rgb(255, 213, 79)','rgb(38, 52, 93)']);
    await page.locator('#lineSubtitleX').fill('34');
    await page.locator('#lineSubtitleY').fill('55');
    await dialog().getByRole('button',{name:'应用到预览',exact:true}).click();
    await dialog().waitFor({state:'hidden'});
    const caption=page.locator('.previewStyledCaption');
    await caption.waitFor({state:'visible'});
    assert.equal(await caption.textContent(),revisedLabel);
    assert.deepEqual(await caption.evaluate(el=>[el.style.left,el.style.top,getComputedStyle(el).color]),
      ['34%','55%','rgb(255, 213, 79)']);
    assert.equal(await caption.evaluate(el=>getComputedStyle(el).webkitTextStrokeColor),'rgb(38, 52, 93)');
    assert.equal(await page.locator('.chip.styledSubtitle').count(),1);
    assert.equal(lookup('pvA','sp0').subtitle_override,undefined);
    await trackA().locator('.previewUndo').click();
    assert.equal(await page.locator('.chip.styledSubtitle').count(),0);
    await page.locator('.chip').filter({hasText:'测试对白'}).dblclick();
    await dialog().waitFor({state:'visible'});
    await page.locator('#lineSubtitleText').fill(revisedLabel);
    await page.locator('#lineSubtitleColor').fill('#12AB09');
    await palettes.nth(1).getByRole('button',{name:'选择颜色 #FFFFFF'}).click();
    await page.locator('#lineSubtitleFontPath').fill('C:\\Windows\\Fonts\\msyh.ttc');
    await page.locator('#lineSubtitleY').fill('39');
    await Promise.all([page.waitForResponse(r=>r.url().endsWith('/preview-tracks')&&r.request().method()==='POST'&&r.ok()),
      dialog().getByRole('button',{name:'应用并保存当前预览',exact:true}).click()]);
    assert.deepEqual(lookup('pvA','sp0').subtitle_override,{
      color:'#12AB09',stroke_color:'#FFFFFF',font_path:'C:\\Windows\\Fonts\\msyh.ttc',y:39});
    assert.equal(lookup('pvA','sp1').subtitle_override,undefined);
    assert.equal(lookup('pvB','sp0').subtitle_override,undefined);
    assert.deepEqual(JSON.parse(fs.readFileSync(path.join(result,'speech.json'),'utf8')),speech);
    await reopen();
    await page.locator('.chip.styledSubtitle').click({button:'right'});
    await page.locator('#editPreviewLineSubtitle').click();
    assert.equal(await page.locator('#lineSubtitleFontPath').inputValue(),'C:\\Windows\\Fonts\\msyh.ttc');
    assert.equal(await page.locator('#lineSubtitleY').inputValue(),'39');
    await page.locator('#resetLineSubtitle').click();
    await dialog().getByRole('button',{name:'应用到预览',exact:true}).click();
    await Promise.all([page.waitForResponse(r=>r.url().endsWith('/preview-tracks')&&r.request().method()==='POST'&&r.ok()),
      page.getByRole('button',{name:'保存当前预览',exact:true}).click()]);
    assert.equal(lookup('pvA','sp0').subtitle_override,undefined);
    assert.equal(lookup('pvA','sp0').label,revisedLabel);
    // The matching WPF gesture is right-clicking an empty part of the preview voice lane.
    const lane=page.locator('.body[data-preview-voice]').first();
    const box=await lane.boundingBox();
    assert(box,'preview voice lane is present');
    await page.mouse.click(box.x+box.width*.86,box.y+box.height/2,{button:'right'});
    await page.locator('#addPreviewDialogueAtLane').waitFor({state:'visible'});
    await shot('03-HTML-add-menu.png');
    await page.locator('#addPreviewDialogueAtLane').click();
    const range=page.locator('#previewRangeDialog');
    await range.waitFor({state:'visible'});
    assert.equal(await page.locator('#previewRangeTitle').textContent(),'添加预览对白');
    const insertedStart=Number(await page.locator('#previewRangeStart').inputValue());
    assert(insertedStart>4.8&&insertedStart<5.5,'blank-lane click is converted to source time');
    await page.locator('#previewRangeText').fill(newlyAdded);
    await shot('04-HTML-add-dialog.png');
    await range.getByRole('button',{name:'应用到预览'}).click();
    const inserted=page.locator('.dialogRow').filter({hasText:'右键新增的测试对白'});
    await inserted.waitFor({state:'visible'});
    assert(!disk().tracks.find(t=>t.id==='pvA').clips.some(c=>c.label==='右键新增的测试对白'));
    if(screenshotDir){
      await Promise.all([page.waitForResponse(r=>r.url().endsWith('/preview-tracks')&&r.request().method()==='POST'&&r.ok()),
        page.getByRole('button',{name:'保存当前预览',exact:true}).click()]);
      await trackA().getByText('已打开 · 已保存',{exact:true}).waitFor();
      await shot('05-HTML-added-dialogue.png');
    }
    await inserted.click({button:'right'});
    await page.getByRole('menuitem',{name:'分割对白…',exact:true}).click();
    await page.locator('#previewRangeStart').fill((insertedStart+.25).toFixed(3));
    await range.getByRole('button',{name:'应用到预览'}).click();
    assert.equal(await inserted.count(),2);
    await inserted.first().click({button:'right'});
    await page.getByRole('menuitem',{name:'输入裁剪区间…',exact:true}).click();
    await page.locator('#previewRangeStart').fill((insertedStart+.04).toFixed(3));
    await range.getByRole('button',{name:'应用到预览'}).click();
    await Promise.all([page.waitForResponse(r=>r.url().endsWith('/preview-tracks')&&r.request().method()==='POST'&&r.ok()),
      page.getByRole('button',{name:'保存当前预览',exact:true}).click()]);
    const manual=disk().tracks.find(t=>t.id==='pvA').clips.filter(c=>c.label==='右键新增的测试对白');
    assert.equal(manual.length,2);assert.notEqual(manual[0].src,manual[1].src);
    assert(Math.abs(manual[0].start-insertedStart-.04)<.002);
    assert.equal(manual[0].end,manual[1].start);
    assert.deepEqual(JSON.parse(fs.readFileSync(path.join(result,'speech.json'),'utf8')),speech);
    assert.deepEqual(errors,[]);
    console.log('PASS: real HTML player styling, edit entry points, undo, scoped file save, reload/reset, blank-lane dialogue insertion, exact split and trim');
  } finally {
    if(browser)await browser.close();
    if(service&&service.exitCode===null){service.kill();await once(service,'exit').catch(()=>{});}
    fs.rmSync(workspace,{recursive:true,force:true});
  }
}
main().catch(error=>{console.error(error);process.exitCode=1;});
