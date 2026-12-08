"""Part G — Application Insights telemetry for the Voice Form Assistant.

app.py imports this module and calls init_telemetry() before Flask or the Azure
AI SDKs are imported, so their instrumentation attaches (Part G, Pitfall 1).

What is emitted:
- Automatic request telemetry for every HTTP call (from configure_azure_monitor).
- A pipeline.form_turn trace with child spans stage.speech_to_text and
  stage.language_analysis.
- The domain metric form_first_try_rate, recorded when a form is submitted:
  the share of the form's fields that were filled from speech and never corrected.
- Part G standard metrics: stt_confidence, stt_audio_seconds, stage_latency_ms
  (per stage) and language_fields_found.
- A pipeline.outcome custom event on each pipeline call (span event).
- An in-memory call log behind GET /telemetry-summary.

Transcripts and names are deliberately NOT written to telemetry.
"""

import logging
import os
import statistics
from collections import deque

from opentelemetry import metrics, trace

log = logging.getLogger(__name__)

tracer = trace.get_tracer("voice-form-assistant")
meter = metrics.get_meter("voice-form-assistant")

form_first_try_rate = meter.create_histogram(
    "form_first_try_rate",
    unit="1",
    description="Share of form fields filled from speech and never corrected, per submitted form",
)
tts_char_count = meter.create_histogram(
    "tts_char_count",
    unit="{character}",
    description="Characters synthesized per text-to-speech request",
)
form_corrections = meter.create_histogram(
    "form_corrections",
    unit="1",
    description="Manual corrections made before a form was submitted",
)
stt_confidence = meter.create_histogram(
    "stt_confidence",
    unit="1",
    description="Speech-to-text overall confidence per audio recording (0 to 1)",
)
stt_audio_seconds = meter.create_histogram(
    "stt_audio_seconds",
    unit="s",
    description="Duration of each transcribed audio recording",
)
stage_latency_ms = meter.create_histogram(
    "stage_latency_ms",
    unit="ms",
    description="Latency per pipeline stage (attribute: stage)",
)
language_fields_found = meter.create_histogram(
    "language_fields_found",
    unit="{field}",
    description="Form fields extracted from one transcript by the language stage",
)

# In-memory log of recent pipeline calls for GET /telemetry-summary (most recent 500).
_call_log: deque = deque(maxlen=500)


def init_telemetry() -> bool:
    """Start Application Insights export. Returns False (and logs) if no connection string is set."""
    connection_string = os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING")
    if not connection_string:
        log.warning("APPLICATIONINSIGHTS_CONNECTION_STRING not set; telemetry is disabled")
        return False

    from azure.monitor.opentelemetry import configure_azure_monitor

    configure_azure_monitor(connection_string=connection_string)
    return True


def record_submission(first_try_fields: int, total_fields: int, corrections: int) -> None:
    """Emit the domain metric for one submitted form."""
    form_first_try_rate.record(first_try_fields / total_fields)
    form_corrections.record(corrections)


def record_stt(confidence: float | None, duration_seconds: float) -> None:
    """Emit STT metrics for one transcribed recording."""
    if confidence is not None:
        stt_confidence.record(confidence)
    stt_audio_seconds.record(duration_seconds)


def record_stage(stage: str, milliseconds: float) -> None:
    stage_latency_ms.record(milliseconds, {"stage": stage})


def record_pipeline_call(outcome: dict) -> None:
    """Log one completed pipeline call and emit it as a custom event on the current span.

    outcome holds only numbers and labels. Transcripts and names are never included.
    """
    _call_log.append(outcome)
    language_fields_found.record(outcome["fields_found"])
    trace.get_current_span().add_event("pipeline.outcome", attributes={
        k: v for k, v in outcome.items() if v is not None
    })


def telemetry_summary() -> dict:
    """Summary of recent pipeline calls, from the in-memory log (Part G8)."""
    if not _call_log:
        return {"message": "No calls yet"}

    recordings = [e for e in _call_log if e["confidence"] is not None]
    summary = {
        "total_calls": len(_call_log),
        "recordings_with_confidence": len(recordings),
    }
    if recordings:
        confs = sorted(e["confidence"] for e in recordings)
        p95_index = min(len(confs) - 1, int(len(confs) * 0.95))
        summary.update({
            "avg_confidence": round(statistics.mean(confs), 3),
            "min_confidence": round(confs[0], 3),
            "p95_confidence": round(confs[p95_index], 3),
        })
    for stage in ("stt_ms", "language_ms"):
        values = sorted(e[stage] for e in _call_log if e.get(stage) is not None)
        if values:
            summary[f"avg_{stage}"] = round(statistics.mean(values), 1)
            summary[f"p95_{stage}"] = round(values[min(len(values) - 1, int(len(values) * 0.95))], 1)
    return summary
