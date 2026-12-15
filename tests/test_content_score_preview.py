import json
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

if __name__=='__main__':unittest.main()
