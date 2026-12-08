# app.py — entry point (Azure App Service looks for this filename).
# load_dotenv() and telemetry init run before any other import, so the Azure SDK
# clients see their environment variables and Application Insights instruments
# Flask and the Speech/Language SDKs (Part G, Pitfall 1).
from dotenv import load_dotenv

load_dotenv()

from telemetry import (  # noqa: E402
    init_telemetry, record_pipeline_call, record_stage, record_stt, record_submission,
    telemetry_summary, tracer, tts_char_count,
)

init_telemetry()

import os  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
from datetime import date  # noqa: E402

from flask import Flask, jsonify, request  # noqa: E402

from form_schema import FIELD_ORDER, FIELDS, REQUEST_TYPE_LABELS, REQUEST_TYPES  # noqa: E402
from language_service import extract_fields  # noqa: E402
from session import FieldState, FormSession, store  # noqa: E402
from speech_service import (  # noqa: E402
    TranscriptionError,
    UnsupportedAudioFormat,
    convert_to_wav,
    transcribe_file,
)
from tts_service import MAX_CHARS, SynthesisError, synthesize  # noqa: E402
from confidence_pipeline import stats as confidence_stats, transcribe_with_retry  # noqa: E402

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB, per Part B2
# WAV is read directly; the others are converted to WAV with ffmpeg first (Part B3).
ALLOWED_EXTENSIONS = {".wav", ".mp3", ".m4a", ".ogg", ".webm"}
TEMP_DIR = "temp_audio"

app = Flask(__name__, static_folder="static", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES


@app.route("/")
def index():
    """The form UI (Part E)."""
    return app.send_static_file("index.html")


@app.errorhandler(413)
def too_large(_):
    return jsonify(error="File too large; maximum upload size is 25 MB"), 413


class BadUpload(Exception):
    """Client error in the uploaded audio (maps to 400 or 415)."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


class LanguageError(Exception):
    """Azure AI Language failed (maps to HTTP 502)."""


def _transcribe_upload(upload) -> dict:
    """Save an uploaded file to temp_audio/, transcribe it, and always delete the files."""
    extension = os.path.splitext(upload.filename)[1].lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise BadUpload(
            f"Unsupported file type '{extension}'. Upload a WAV, MP3, M4A, OGG or WebM file", 415
        )

    os.makedirs(TEMP_DIR, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=TEMP_DIR, suffix=extension)
    wav_path = None
    try:
        with os.fdopen(fd, "wb") as handle:
            upload.save(handle)
        if extension != ".wav":
            wav_path = convert_to_wav(temp_path)
        return transcribe_with_retry(wav_path or temp_path, transcribe_file)
    finally:
        for path in (temp_path, wav_path):
            if path and os.path.exists(path):
                os.remove(path)


# ---------------------------------------------------------------- Part B

@app.route("/transcribe", methods=["POST"])
def transcribe():
    upload = request.files.get("audio")
    if upload is None or upload.filename == "":
        return jsonify(error="Send a multipart upload with a field named 'audio'"), 400
    try:
        return jsonify(_transcribe_upload(upload)), 200
    except BadUpload as exc:
        return jsonify(error=str(exc)), exc.status
    except UnsupportedAudioFormat as exc:
        return jsonify(error=str(exc)), 415
    except TranscriptionError as exc:
        return jsonify(error=f"Speech service error: {exc}"), 500


# ------------------------------------------------- Voice Form Assistant

def _display(field_name: str, value: str) -> str:
    if field_name == "date":
        return date.fromisoformat(value).strftime("%A, %B %d, %Y").replace(" 0", " ")
    if field_name == "request_type":
        return REQUEST_TYPE_LABELS.get(value, value)
    return value


def _state(session: FormSession) -> dict:
    """Build the response body the frontend renders and reads aloud."""
    fields = {}
    missing = []
    for name in FIELD_ORDER:
        state = session.fields.get(name)
        if state is None:
            fields[name] = None
            missing.append(name)
        else:
            fields[name] = {
                "label": FIELDS[name]["label"],
                "value": state.value,
                "display": _display(name, state.value),
                "source": state.source,
                "first_try": state.first_try,
            }

    if missing:
        next_question = FIELDS[missing[0]]["question"]
        confirmation = None
    else:
        next_question = None
        parts = [
            f"your name is {session.fields['name'].value}",
            f"the date is {_display('date', session.fields['date'].value)}",
            f"the request is a {_display('request_type', session.fields['request_type'].value)}",
        ]
        confirmation = "Let me confirm: " + ", ".join(parts[:-1]) + ", and " + parts[-1] + ". Is that correct?"

    return {
        "session_id": session.id,
        "status": session.status,
        "turns": session.turns,
        "corrections": session.corrections,
        "fields": fields,
        "missing": missing,
        "next_question": next_question,
        "confirmation_text": confirmation,
    }


def _apply_candidates(session: FormSession, candidates: dict) -> None:
    for name in FIELD_ORDER:
        if name in candidates and name not in session.fields:
            c = candidates[name]
            session.fields[name] = FieldState(
                value=c["value"],
                confidence=c["confidence"],
                source_text=c["source_text"],
                source="speech",
                first_try=True,
            )
    session.status = "confirming" if len(session.fields) == len(FIELD_ORDER) else "collecting"


@app.route("/form/start", methods=["POST"])
def form_start():
    session = store.create()
    return jsonify(_state(session)), 201


def _speech_stage(upload, timings: dict) -> dict:
    """Stage 1 (Part G span stage.speech_to_text): audio in, transcription result out."""
    started = time.perf_counter()
    with tracer.start_as_current_span("stage.speech_to_text") as span:
        result = _transcribe_upload(upload)
        timings["stt_ms"] = round((time.perf_counter() - started) * 1000, 1)
        record_stt(result["confidence"], result["duration_seconds"])
        record_stage("speech_to_text", timings["stt_ms"])
        if result["confidence"] is not None:
            span.set_attribute("stt.confidence", result["confidence"])
        span.set_attribute("stt.duration_seconds", result["duration_seconds"])
        span.set_attribute("stt.word_count", len(result["words"]))
        span.set_attribute("stt.language", result["language"])
        span.set_attribute("stt.flagged_word_count", len(result["flagged_words"]))  # Part H
        span.set_attribute("stt.retry_decision", result["retry"]["decision"])  # Part H
        if not result["transcript"]:
            raise BadUpload("No speech was detected in the recording. Please try again", 400)
        return result


def _language_stage(transcript: str, timings: dict) -> dict:
    """Stage 2 (Part G span stage.language_analysis): transcript in, form candidates out."""
    started = time.perf_counter()
    with tracer.start_as_current_span("stage.language_analysis") as span:
        try:
            candidates = extract_fields(transcript)
        except Exception as exc:
            raise LanguageError(str(exc)) from exc
        timings["language_ms"] = round((time.perf_counter() - started) * 1000, 1)
        record_stage("language_analysis", timings["language_ms"])
        span.set_attribute("language.fields_found", len(candidates))
        timings["fields_found"] = len(candidates)
        return candidates


@app.route("/form/turn", methods=["POST"])
def form_turn():
    """One spoken (or typed) answer. Accepts multipart 'audio' or JSON {'text'}."""
    session_id = request.values.get("session_id") or (request.get_json(silent=True) or {}).get("session_id")
    session = store.get(session_id) if session_id else store.create()
    if session is None:
        return jsonify(error="Unknown session_id; call POST /form/start"), 404
    if session.status == "submitted":
        return jsonify(error="This form was already submitted"), 409

    upload = request.files.get("audio")
    body = request.get_json(silent=True) or {}
    has_audio = upload is not None and bool(upload.filename)
    typed = (body.get("text") or "").strip()
    if not has_audio and not typed:
        return jsonify(error="Send an 'audio' upload or a JSON 'text' field"), 400

    flagged_words: list = []
    timings: dict = {}
    try:
        with tracer.start_as_current_span("pipeline.form_turn") as root:
            root.set_attribute("form.session_id", session.id)
            root.set_attribute("form.input", "audio" if has_audio else "text")
            if has_audio:
                speech = _speech_stage(upload, timings)
                transcript = speech["transcript"]
                flagged_words = speech["flagged_words"]
                timings["confidence"] = speech["confidence"]
                timings["audio_seconds"] = speech["duration_seconds"]
            else:
                transcript = typed
            candidates = _language_stage(transcript, timings)
    except BadUpload as exc:
        return jsonify(error=str(exc)), exc.status
    except UnsupportedAudioFormat as exc:
        return jsonify(error=str(exc)), 415
    except TranscriptionError as exc:
        return jsonify(error=f"Speech service error: {exc}"), 500
    except LanguageError as exc:
        return jsonify(error=f"Language service error: {exc}"), 502

    session.turns += 1
    _apply_candidates(session, candidates)
    body_out = _state(session)
    body_out["transcript"] = transcript
    body_out["heard"] = sorted(candidates)
    body_out["flagged_words"] = flagged_words  # Part H: words below 0.70, for UI highlighting
    # Part G custom event: outcome of this pipeline run. No transcript or names are included.
    record_pipeline_call({
        "input": "audio" if has_audio else "text",
        "confidence": timings.get("confidence"),
        "audio_seconds": timings.get("audio_seconds"),
        "stt_ms": timings.get("stt_ms"),
        "language_ms": timings["language_ms"],
        "fields_found": timings["fields_found"],
        "flagged_word_count": len(flagged_words),
    })
    return jsonify(body_out), 200


@app.route("/form/correct", methods=["POST"])
def form_correct():
    """Manual correction of one field (tap-to-edit fallback). Counts against first-try accuracy."""
    body = request.get_json(silent=True) or {}
    session = store.get(body.get("session_id", ""))
    if session is None:
        return jsonify(error="Unknown session_id"), 404
    if session.status == "submitted":
        return jsonify(error="This form was already submitted"), 409

    name = body.get("field")
    value = (body.get("value") or "").strip()
    if name not in FIELDS:
        return jsonify(error=f"field must be one of {FIELD_ORDER}"), 400
    if not value:
        return jsonify(error="value is required"), 400
    if name == "request_type" and value not in REQUEST_TYPES:
        return jsonify(error=f"request_type must be one of {list(REQUEST_TYPES)}"), 400
    if name == "date":
        try:
            value = date.fromisoformat(value).isoformat()
        except ValueError:
            return jsonify(error="date must be YYYY-MM-DD"), 400

    previous = session.fields.get(name)
    if previous and previous.value == value:
        # Confirming a value the user already has is not a correction; keep its first-try status.
        return jsonify(_state(session)), 200
    if previous:
        session.corrections += 1
    session.fields[name] = FieldState(
        value=value, confidence=1.0, source_text=None, source="correction", first_try=False
    )
    session.status = "confirming" if len(session.fields) == len(FIELD_ORDER) else "collecting"
    return jsonify(_state(session)), 200


@app.route("/form/confirm", methods=["POST"])
def form_confirm():
    """The user has heard the confirmation and says it is correct."""
    body = request.get_json(silent=True) or {}
    session = store.get(body.get("session_id", ""))
    if session is None:
        return jsonify(error="Unknown session_id"), 404
    if len(session.fields) < len(FIELD_ORDER):
        return jsonify(error="Form is not complete yet", missing=_state(session)["missing"]), 409
    session.status = "submitted"
    first_try = sum(1 for f in session.fields.values() if f.first_try)
    record_submission(first_try, len(FIELD_ORDER), session.corrections)  # domain metric (Part G)
    return jsonify(_state(session)), 200


@app.route("/form/<session_id>", methods=["GET"])
def form_get(session_id: str):
    session = store.get(session_id)
    if session is None:
        return jsonify(error="Unknown session_id"), 404
    return jsonify(_state(session)), 200


@app.route("/telemetry-summary", methods=["GET"])
def telemetry_summary_route():
    """Part G8: summary of recent pipeline calls, without opening the Azure Portal."""
    return jsonify(telemetry_summary()), 200


@app.route("/stats", methods=["GET"])
def stats():
    """Part H: aggregate confidence statistics and retry decisions across all transcriptions."""
    return jsonify(confidence_stats()), 200


# ---------------------------------------------------------------- Part D

@app.route("/tts", methods=["POST"])
def tts():
    """Synthesize a question or confirmation. JSON {'text'} in, MP3 out."""
    text = ((request.get_json(silent=True) or {}).get("text") or "").strip()
    if not text:
        return jsonify(error="Send a JSON 'text' field"), 400
    if len(text) > MAX_CHARS:
        return jsonify(error=f"text must be {MAX_CHARS} characters or fewer"), 400

    try:
        with tracer.start_as_current_span("stage.text_to_speech") as span:
            span.set_attribute("tts.char_count", len(text))
            started = time.perf_counter()
            audio = synthesize(text)
            record_stage("text_to_speech", round((time.perf_counter() - started) * 1000, 1))
            tts_char_count.record(len(text))
    except SynthesisError as exc:
        return jsonify(error=f"Speech service error: {exc}"), 500
    return app.response_class(audio, mimetype="audio/mpeg")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
