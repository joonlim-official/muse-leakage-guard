#!/usr/bin/env python3
"""Synthetic tests for voiceprint.py analysis + audio helpers.
No real audio, no embeddings, no model: the torch/speechbrain import is
lazy in voiceprint.py, so the pure functions import cleanly anywhere."""
import importlib.util
import os
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = importlib.util.spec_from_file_location(
    "voiceprint", os.path.join(HERE, "..", "voiceprint.py"))
vp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vp)


class TestSpeechGate(unittest.TestCase):
    def test_loud_compressed_signal_still_gates_speech(self):
        # Regression: a loud call recording (high noise floor,
        # compressed range) must not measure ~0 active speech.
        rng = np.random.default_rng(0)
        noise = rng.normal(0, 0.07, 16000 * 6).astype(np.float32)
        speech = rng.normal(0, 0.13, 16000 * 3).astype(np.float32)
        audio = np.concatenate([noise, speech, noise])
        self.assertGreater(vp.active_seconds(audio), 2.0)

    def test_silence_measures_zero(self):
        audio = np.zeros(16000 * 4, dtype=np.float32)
        self.assertEqual(vp.active_seconds(audio), 0.0)

    def test_speech_span_duration_cut(self):
        rng = np.random.default_rng(1)
        audio = rng.normal(0, 0.12, 16000 * 10).astype(np.float32)
        seg, act = vp.speech_span(audio, duration_s=3.0)
        self.assertEqual(len(seg), 16000 * 3)
        self.assertGreater(act, 1.5)


class TestAnalysis(unittest.TestCase):
    def setUp(self):
        self.genuine = [0.55, 0.62, 0.71, 0.80]
        self.impostor = [0.05, 0.12, 0.21, 0.30]
        self.pairs = ([("genuine", s) for s in self.genuine]
                      + [("impostor", s) for s in self.impostor])

    def test_sweep_endpoints(self):
        table = vp.sweep(self.pairs, [0.31, 0.54])
        self.assertEqual(table[0]["false_accepts"], 0)
        self.assertEqual(table[0]["false_rejects"], 0)
        self.assertEqual(table[1]["false_rejects"], 0)
        self.assertEqual(table[1]["recall"], 1.0)

    def test_candidate_threshold_rules_ordering(self):
        rules = vp.candidate_thresholds(self.genuine, self.impostor)
        self.assertGreater(rules["margin_+0.08"], rules["min0FA_baseline"])
        self.assertGreater(rules["asym_0.65"], rules["midpoint_baseline"])
        self.assertLess(rules["asym_0.65"], min(self.genuine))

    def test_clopper_pearson_zero_successes(self):
        # 0/50 observed -> 95% upper bound ~5.8%, never 0.
        self.assertAlmostEqual(vp.clopper_pearson_upper(0, 50), 0.058, places=2)
        self.assertGreater(vp.clopper_pearson_upper(0, 12), 0.20)

    def test_loso_counts_held_out_accepts(self):
        records = ([("genuine", "spk_target", s) for s in self.genuine]
                   + [("impostor", "spk_a", 0.10), ("impostor", "spk_a", 0.15),
                      ("impostor", "spk_b", 0.44), ("impostor", "spk_b", 0.20)])
        acc, tot, per = vp.loso_far(records, lambda g, i: round(max(i) + 0.08, 4))
        # spk_b's 0.44 exceeds the threshold learned without it (0.15+0.08).
        self.assertEqual(per["spk_b"]["accepted"], 1)
        self.assertEqual(per["spk_a"]["accepted"], 0)
        self.assertEqual((acc, tot), (1, 4))

    def test_min_dcf_prefers_blocking_impostors(self):
        t = vp.min_dcf_threshold(self.genuine, self.impostor)
        self.assertGreater(t, max(self.impostor))
        self.assertLessEqual(t, min(self.genuine))

    def test_asym_rule_absent_on_overlap(self):
        # Overlapping distributions: the asymmetric split would land
        # below the worst impostor; it must be omitted, not inverted.
        rules = vp.candidate_thresholds([0.20, 0.50], [0.10, 0.30])
        self.assertNotIn("asym_0.65", rules)
        rules = vp.candidate_thresholds(self.genuine, self.impostor)
        self.assertIn("asym_0.65", rules)

    def test_min_dcf_prior_direction(self):
        # p_target near 1 (genuine trials dominate) with equal costs must
        # tolerate impostor-side risk to protect recall: threshold drops
        # toward the genuine minimum. The swapped-prior bug did the
        # opposite.
        g, i = [0.50, 0.60], [0.40, 0.55]
        t_hi = vp.min_dcf_threshold(g, i, c_fa=1.0, c_fr=1.0, p_target=0.99)
        t_lo = vp.min_dcf_threshold(g, i, c_fa=1.0, c_fr=1.0, p_target=0.01)
        self.assertLess(t_hi, t_lo)


if __name__ == "__main__":
    unittest.main()
