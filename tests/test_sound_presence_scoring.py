import unittest

from pipeline.content_scoring import score_intervals, validate_scoring


class SoundPresenceTests(unittest.TestCase):
    def score(self, confidence, speech=(), scene='gameplay', **extra):
        zone = dict(start=0, end=10, type='music',
                    category_confidences=confidence,
                    category_thresholds=dict(combat=.15, speech=.3, music=.3))
        zone.update(extra)
        return score_intervals([[0, 10]], [dict(idx=1, start=0, end=10, category=scene)],
                               [zone], list(speech), narrative_annotations=[], dialogue_units=[])

    def test_presence_and_combinations(self):
        for confidence, expected in [
            (dict(combat=0, speech=0, music=.8), 3),
            (dict(combat=0, speech=.4, music=0), 5),
            (dict(combat=0, speech=.4, music=.8), 6),
            (dict(combat=0, speech=0, music=0), 2),
            (dict(combat=.8, speech=.9, music=.9), 10),
        ]:
            result = self.score(confidence)
            self.assertAlmostEqual(result['sound']['score'], expected)
            self.assertEqual(result['sound']['legacy_seconds'], 0)
            validate_scoring(result)

    def test_support_bonus_only_overlaps_actual_evidence(self):
        c = dict(combat=0, speech=.8, music=.8)
        result = self.score(c, [dict(start=2, end=4, speaker='npc', text='intro')])
        self.assertAlmostEqual(result['sound']['score'], 6.2)
        self.assertAlmostEqual(self.score(c, scene='dialogue')['sound']['score'], 7)

    def test_confidence_not_value_and_top_k_not_used(self):
        c = dict(combat=0, speech=.3, music=.3)
        self.assertEqual(self.score(c)['sound']['score'], 6)
        c.update(speech=.99, music=.99)
        self.assertEqual(self.score(c)['sound']['score'], 6)
        self.assertEqual(self.score(dict(combat=0, speech=.2, music=.2),
                                    ast_top=[['Speech', .99]])['sound']['score'], 2)

    def test_silence_and_legacy(self):
        c = dict(combat=.9, speech=.9, music=.9)
        self.assertEqual(self.score(c, type='silence')['sound']['score'], 0)
        result = self.score(c, category_confidences=None, has_speech=True)
        self.assertEqual(result['sound']['score'], 6)
        self.assertEqual(result['sound']['legacy_seconds'], 10)
        self.assertEqual(result['status'], 'provisional')

    def test_invalid_confidence_rejected(self):
        with self.assertRaises(ValueError):
            self.score(dict(combat=0, speech=float('nan'), music=.5))
