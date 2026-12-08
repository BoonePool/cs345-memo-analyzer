"""Unit tests for the Part H confidence pipeline. No Azure calls: transcribe is a fake."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import confidence_pipeline as cp  # noqa: E402


def body(confidence, language="en-US", words=None):
    return {
        "transcript": "hello there",
        "language": language,
        "duration_seconds": 2.0,
        "confidence": confidence,
        "words": words if words is not None else [],
    }


class FakeSpeech:
    """Returns a scripted result per locale and records the calls."""

    def __init__(self, first, retry=None):
        self.first = first
        self.retry = retry
        self.calls = []

    def __call__(self, path, language=None):
        self.calls.append(language)
        if language is None:
            return self.first
        return self.retry


class ConfidencePipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        cp.DB_PATH = self.tmp.name

    def tearDown(self):
        os.unlink(self.tmp.name)

    def test_high_confidence_is_not_retried(self):
        speech = FakeSpeech(body(0.92))
        result = cp.transcribe_with_retry("x.wav", speech)
        self.assertEqual(speech.calls, [None])
        self.assertEqual(result["retry"]["decision"], "accepted_first")

    def test_low_confidence_retries_with_en_gb_and_keeps_better(self):
        speech = FakeSpeech(body(0.70), retry=body(0.90, language="en-GB"))
        result = cp.transcribe_with_retry("x.wav", speech)
        self.assertEqual(speech.calls, [None, "en-GB"])
        self.assertEqual(result["retry"]["decision"], "retry_chosen")
        self.assertEqual(result["confidence"], 0.90)

    def test_retry_that_is_not_better_keeps_first_result(self):
        speech = FakeSpeech(body(0.80), retry=body(0.60, language="en-GB"))
        result = cp.transcribe_with_retry("x.wav", speech)
        self.assertEqual(result["retry"]["decision"], "retry_not_better")
        self.assertEqual(result["confidence"], 0.80)

    def test_en_gb_detected_retries_with_en_us(self):
        speech = FakeSpeech(body(0.50, language="en-GB"), retry=body(0.95, language="en-US"))
        cp.transcribe_with_retry("x.wav", speech)
        self.assertEqual(speech.calls, [None, "en-US"])

    def test_non_english_is_not_retried(self):
        speech = FakeSpeech(body(0.50, language="es-ES"))
        result = cp.transcribe_with_retry("x.wav", speech)
        self.assertEqual(speech.calls, [None])
        self.assertEqual(result["retry"]["decision"], "skipped_non_english")

    def test_missing_confidence_is_not_retried(self):
        speech = FakeSpeech(body(None))
        result = cp.transcribe_with_retry("x.wav", speech)
        self.assertEqual(result["retry"]["decision"], "skipped_no_confidence")

    def test_words_below_threshold_are_flagged(self):
        words = [
            {"word": "good", "offset": 0, "duration": 0.3, "confidence": 0.95},
            {"word": "unclear", "offset": 0.3, "duration": 0.3, "confidence": 0.55},
            {"word": "borderline", "offset": 0.6, "duration": 0.3, "confidence": 0.70},
        ]
        result = cp.transcribe_with_retry("x.wav", FakeSpeech(body(0.92, words=words)))
        self.assertEqual([w["word"] for w in result["flagged_words"]], ["unclear"])

    def test_decisions_are_logged_without_transcript_text(self):
        cp.transcribe_with_retry("x.wav", FakeSpeech(body(0.70), retry=body(0.90, language="en-GB")))
        cp.transcribe_with_retry("x.wav", FakeSpeech(body(0.95)))
        stats = cp.stats()
        self.assertEqual(stats["transcriptions"], 2)
        self.assertEqual(stats["retries_attempted"], 1)
        self.assertEqual(stats["retries_chosen"], 1)
        self.assertAlmostEqual(stats["mean_confidence_first"], 0.825)
        self.assertAlmostEqual(stats["mean_confidence_final"], 0.925)

        import sqlite3

        conn = sqlite3.connect(self.tmp.name)
        columns = [row[1] for row in conn.execute("PRAGMA table_info(transcriptions)")]
        conn.close()
        self.assertNotIn("transcript", columns)

    def test_empty_stats(self):
        stats = cp.stats()
        self.assertEqual(stats["transcriptions"], 0)
        self.assertIsNone(stats["retry_rate"])


class AlternateLocaleTests(unittest.TestCase):
    def test_locales(self):
        self.assertEqual(cp.alternate_locale("en-US"), "en-GB")
        self.assertEqual(cp.alternate_locale("en-gb"), "en-US")
        self.assertIsNone(cp.alternate_locale("fr-FR"))
        self.assertIsNone(cp.alternate_locale(None))


if __name__ == "__main__":
    unittest.main()
