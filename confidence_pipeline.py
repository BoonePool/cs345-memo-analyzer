"""Part H, Option 2 (CSC 645): confidence-aware retry pipeline.

1. Words with confidence below WORD_FLAG_THRESHOLD are flagged so the UI can highlight them.
2. If the overall confidence is below RETRY_THRESHOLD, the recording is transcribed once more
   with the other English locale (en-US <-> en-GB). The result with the higher overall
   confidence is kept.
3. Every decision is logged to a local SQLite database. Transcript text is NOT logged,
   because it can contain names.

The Speech call is passed in as a parameter, so the logic can be unit-tested without Azure.
"""

import os
import sqlite3
import threading
from datetime import datetime, timezone

WORD_FLAG_THRESHOLD = 0.70
RETRY_THRESHOLD = 0.85
DB_PATH = os.environ.get("CONFIDENCE_DB", "data/confidence_log.db")

_lock = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS transcriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    duration_seconds REAL,
    word_count INTEGER NOT NULL,
    language_first TEXT,
    confidence_first REAL,
    retry_language TEXT,
    confidence_retry REAL,
    confidence_final REAL,
    retry_chosen INTEGER NOT NULL,
    flagged_word_count INTEGER NOT NULL,
    decision TEXT NOT NULL
)
"""


def flag_words(words: list[dict]) -> list[dict]:
    return [w for w in words if w["confidence"] < WORD_FLAG_THRESHOLD]


def alternate_locale(language: str | None) -> str | None:
    """en-US <-> en-GB. Other languages return None: no English retry applies."""
    if not language:
        return None
    lowered = language.lower()
    if lowered == "en-us":
        return "en-GB"
    if lowered == "en-gb":
        return "en-US"
    return None


def _connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(_SCHEMA)
    return conn


def log_decision(row: dict) -> None:
    with _lock, _connect() as conn:
        conn.execute(
            "INSERT INTO transcriptions (created_at, duration_seconds, word_count, language_first, "
            "confidence_first, retry_language, confidence_retry, confidence_final, retry_chosen, "
            "flagged_word_count, decision) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
                row["duration_seconds"],
                row["word_count"],
                row["language_first"],
                row["confidence_first"],
                row["retry_language"],
                row["confidence_retry"],
                row["confidence_final"],
                int(row["retry_chosen"]),
                row["flagged_word_count"],
                row["decision"],
            ),
        )
    conn.close()


def transcribe_with_retry(path: str, transcribe) -> dict:
    """Run the Part H pipeline. `transcribe(path, language=None)` returns the /transcribe body."""
    first = transcribe(path)
    first_conf = first["confidence"]
    retry_language = None
    second = None
    decision = "accepted_first"

    if first_conf is None:
        decision = "skipped_no_confidence"
    elif first_conf < RETRY_THRESHOLD:
        retry_language = alternate_locale(first["language"])
        if retry_language is None:
            decision = "skipped_non_english"
        else:
            second = transcribe(path, language=retry_language)
            if second["confidence"] is not None and second["confidence"] > first_conf:
                decision = "retry_chosen"
            else:
                decision = "retry_not_better"

    final = second if decision == "retry_chosen" else first
    flagged = flag_words(final["words"])

    log_decision({
        "duration_seconds": final["duration_seconds"],
        "word_count": len(final["words"]),
        "language_first": first["language"],
        "confidence_first": first_conf,
        "retry_language": retry_language,
        "confidence_retry": second["confidence"] if second else None,
        "confidence_final": final["confidence"],
        "retry_chosen": decision == "retry_chosen",
        "flagged_word_count": len(flagged),
        "decision": decision,
    })

    return {
        **final,
        "flagged_words": flagged,
        "retry": {
            "decision": decision,
            "first_confidence": first_conf,
            "retry_language": retry_language,
            "retry_confidence": second["confidence"] if second else None,
        },
    }


def stats() -> dict:
    """Aggregate over every transcription logged by this app instance."""
    with _lock, _connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*), "
            "SUM(CASE WHEN decision LIKE 'retry%' THEN 1 ELSE 0 END), "
            "SUM(retry_chosen), "
            "AVG(confidence_first), AVG(confidence_final), "
            "AVG(flagged_word_count), SUM(flagged_word_count), "
            "SUM(CASE WHEN decision = 'skipped_non_english' THEN 1 ELSE 0 END) "
            "FROM transcriptions"
        ).fetchone()
    conn.close()
    total, retries, chosen, mean_first, mean_final, mean_flagged, total_flagged, non_english = row
    return {
        "transcriptions": total,
        "retries_attempted": retries or 0,
        "retries_chosen": chosen or 0,
        "retry_rate": round((retries or 0) / total, 3) if total else None,
        "mean_confidence_first": round(mean_first, 3) if mean_first is not None else None,
        "mean_confidence_final": round(mean_final, 3) if mean_final is not None else None,
        "mean_flagged_words": round(mean_flagged, 2) if mean_flagged is not None else None,
        "flagged_words_total": total_flagged or 0,
        "skipped_non_english": non_english or 0,
        "thresholds": {"word_flag": WORD_FLAG_THRESHOLD, "retry": RETRY_THRESHOLD},
    }
