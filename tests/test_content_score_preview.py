import json
from pathlib import Path
import shutil
import subprocess
import unittest
from pipeline.content_scoring import score_intervals, preview_projection
from pipeline.preview import validate_preview_tracks


class ContentScorePreviewTests(unittest.TestCase):
    def fixture(self):
        scenes=[dict(idx=1,start=0,end=20,category='gameplay')]
        zones=[dict(start=0,end=20,type='combat')]
        clips=[dict(track='scenes',src='sc1',sub='gameplay',start=1,end=4,label='交锋',color='#123456',selected=True)]
        score=score_intervals([[1,4]],scenes,zones,[],narrative_annotations=[dict(start=1,end=4,role='boss_intro',complete=True,ref='checked-frame',reason='intro')],dialogue_units=[])
        score['clip_projection']=preview_projection(clips)
        score['source_projection']=dict(scenes=[[1,0,20000000,'gameplay']],zones=[[0,20000000,'combat']],dialogue_hash='')
        return scenes,zones,dict(id='pv-fixture',name='评分',clips=clips,scoring=score,hidden=[],expanded=[])

    def test_python_rejects_inconsistent_score_and_preserves_good_score(self):
        _,_,track=self.fixture();doc=dict(schema_version=1,tracks=[track])
        self.assertIs(validate_preview_tracks(doc),doc)
        track['scoring']['total']=float('nan')
        with self.assertRaises(ValueError):validate_preview_tracks(doc)

    @unittest.skipUnless(shutil.which('node'),'Node is needed for timeline logic tests')
    def test_browser_data_roundtrip_and_stale_detection(self):
        html=(Path(__file__).resolve().parents[1]/'timeline.html').read_text('utf-8')
        def between(start,end):return html[html.index(start):html.index(end,html.index(start))]
        functions='\n'.join([between('  function validateContentScore(', '  function previewSnapshot('),
            between('  function previewSnapshot(', '  function previewDirty('),
            between('  function validatePreviewDocument(', '  function previewDocument('),
            between('  function restorePreview(', '  function copyPreview(')])
        scenes,zones,track=self.fixture()
        js="const assert=require('node:assert/strict');\n"+functions+"\n"
        js+='const DATA='+json.dumps(dict(scenes=scenes,zones=zones))+';\nconst input='+json.dumps(track)+';\n'
        js+='''
        const cloneSceneData=x=>JSON.parse(JSON.stringify(x));
        let dialogueHash='',puid=0;const EMOTIONS={},previewTracks=[],custom={},selected=new Set(),hidden=new Set(),expanded=new Set();
        const validPlayerColor=x=>x||'',msg=()=>{},renderDialogues=()=>{};
        const el=(tag,className,textContent)=>({tag,className,textContent});
        const loaded=validatePreviewDocument({schema_version:1,tracks:[input]})[0];
        assert.deepEqual(loaded.scoring,input.scoring);
        for(const model_id of ['game-content-v1','game-content-v2'])assert.throws(()=>validateContentScore({...input.scoring,model_id}));
        restorePreview(loaded);const snapshot=previewSnapshot(previewTracks[0]);
        assert.deepEqual(snapshot.scoring,input.scoring);assert.equal(scoreIsCurrent(snapshot),true);
        const scoreLabel=contentScoreElement(snapshot);assert.equal(scoreLabel.tag,"small");assert.match(scoreLabel.textContent,/综合/);
        const historicalEventScore={final:1.2,scene:{score:1},dialog:{score:null},sound:{score:2},narrative:{score:1}};
        assert.match(contentScoreText(historicalEventScore),/综合（旧版） 1\.20.*玩家对白 待评/);
        assert.match(contentScoreText({final:1.2}),/场景 待评.*声音 待评/);
        const selectedBefore=custom[input.id][0].selected;custom[input.id][0].label='文字修改';
        assert.equal(scoreIsCurrent(previewSnapshot(previewTracks[0])),true);
        custom[input.id][0].end+=.5;assert.equal(scoreIsCurrent(previewSnapshot(previewTracks[0])),false);
        custom[input.id][0].end-=.5;DATA.scenes[0].category='game_ui';assert.equal(scoreIsCurrent(snapshot),false);
        console.log('score metadata roundtrip, rendering, and invalidation passed');
        '''
        result=subprocess.run(['node','-e',js],capture_output=True,text=True,encoding='utf-8')
        self.assertEqual(result.returncode,0,result.stderr)


if __name__=='__main__':unittest.main()
