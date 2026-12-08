"""Part G8 tests: the in-memory call log and GET /telemetry-summary.

Runs without Azure: the connection string is blanked before app import so
nothing is exported, and the language stage is replaced with a fake.
"""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
# load_dotenv() does not override variables that are already set, so this keeps
# the test run from exporting telemetry to Application Insights.
os.environ["APPLICATIONINSIGHTS_CONNECTION_STRING"] = ""

import telemetry  # noqa: E402
import app as app_module  # noqa: E402


def _outcome(confidence, stt_ms=100.0, language_ms=50.0):
    return {
        "input": "audio",
        "confidence": confidence,
        "audio_seconds": 3.0,
        "stt_ms": stt_ms,
        "language_ms": language_ms,
        "fields_found": 2,
        "flagged_word_count": 0,
    }


class TelemetrySummaryTests(unittest.TestCase):
    def setUp(self):
        telemetry._call_log.clear()

    def test_empty_log_says_no_calls(self):
        self.assertEqual(telemetry.telemetry_summary(), {"message": "No calls yet"})

    def test_average_and_minimum_confidence(self):
        telemetry._call_log.extend([_outcome(0.9), _outcome(0.7)])
        summary = telemetry.telemetry_summary()
        self.assertEqual(summary["total_calls"], 2)
        self.assertEqual(summary["recordings_with_confidence"], 2)
        self.assertAlmostEqual(summary["avg_confidence"], 0.8)
        self.assertEqual(summary["min_confidence"], 0.7)

    def test_typed_turns_have_no_confidence(self):
        telemetry._call_log.append(_outcome(None, stt_ms=None))
        summary = telemetry.telemetry_summary()
        self.assertEqual(summary["total_calls"], 1)
        self.assertNotIn("avg_confidence", summary)
        self.assertNotIn("avg_stt_ms", summary)
        self.assertEqual(summary["avg_language_ms"], 50.0)


class TelemetrySummaryEndpointTests(unittest.TestCase):
    def setUp(self):
        telemetry._call_log.clear()
        self.client = app_module.app.test_client()

    def test_endpoint_reports_a_typed_turn(self):
        fake_candidates = {"name": {"value": "Jordan Lee", "confidence": 0.9, "source_text": "Jordan Lee"}}
        with mock.patch.object(app_module, "extract_fields", return_value=fake_candidates):
            session_id = self.client.post("/form/start").get_json()["session_id"]
            turn = self.client.post("/form/turn", json={"session_id": session_id, "text": "My name is Jordan Lee"})
        self.assertEqual(turn.status_code, 200)

        body = self.client.get("/telemetry-summary").get_json()
        self.assertEqual(body["total_calls"], 1)
        self.assertNotIn("transcript", body)
        self.assertNotIn("Jordan", str(body))  # no names in telemetry output

    def test_endpoint_with_no_calls(self):
        body = self.client.get("/telemetry-summary").get_json()
        self.assertEqual(body, {"message": "No calls yet"})


if __name__ == "__main__":
    unittest.main()
