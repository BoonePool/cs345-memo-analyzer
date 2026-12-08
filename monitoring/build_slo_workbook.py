"""Track 2 (Reliability): build and publish the SLO workbook for the Voice Form Assistant.

SLO: 90% of POST /form/turn requests are good, where good means no HTTP 5xx and the request
finishes within 8 seconds. 4xx responses (user input errors) are excluded. The error budget
is the remaining 10%.

Usage (from the project root):
    .venv/bin/python monitoring/build_slo_workbook.py            # writes monitoring/slo_workbook.json
    .venv/bin/python monitoring/build_slo_workbook.py --publish  # also creates or updates the workbook

The workbook resource has a fixed name, so re-running --publish updates it in place.
"""

import json
import subprocess
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESOURCE_GROUP = "cs345-speech-rg"
APP_INSIGHTS = "cs345-insights"
LOCATION = "northcentralus"
WORKBOOK_NAME = str(uuid.uuid5(uuid.NAMESPACE_URL, "cs345-voice-form-slo"))
WINDOW = "7d"
TARGET_PCT = 90.0
LATENCY_MS = 8000

SLI_BASE = (
    f'requests | where timestamp > ago({WINDOW}) and name == "POST /form/turn" '
    f'and resultCode !startswith "4"'
)

SLI_SUMMARY = f"""{SLI_BASE}
| summarize total = count(), good = countif(toint(resultCode) < 500 and duration <= {LATENCY_MS})
| extend sli_pct = round(100.0 * good / total, 2), target_pct = {TARGET_PCT},
         budget_used_pct = round(100.0 * (total - good) / (total * {(100 - TARGET_PCT) / 100}), 1)
| project ["Valid requests"] = total, ["Good requests"] = good, ["SLI %"] = sli_pct,
          ["Target %"] = target_pct, ["Error budget used %"] = budget_used_pct"""

SLI_OVER_TIME = f"""{SLI_BASE}
| summarize total = count(), good = countif(toint(resultCode) < 500 and duration <= {LATENCY_MS}) by bin(timestamp, 1h)
| extend SLI = round(100.0 * good / total, 2), Target = {TARGET_PCT}
| project timestamp, SLI, Target"""

FAILURES = f"""requests | where timestamp > ago({WINDOW}) and name == "POST /form/turn"
| where toint(resultCode) >= 500 or duration > {LATENCY_MS}
| project timestamp, resultCode, duration_ms = duration, operation_Id
| order by timestamp desc"""

STAGE_LATENCY = f"""dependencies | where timestamp > ago({WINDOW})
| where name in ("stage.speech_to_text", "stage.language_analysis", "stage.text_to_speech")
| summarize requests = count(), p50_ms = round(percentile(duration, 50), 0),
            p90_ms = round(percentile(duration, 90), 0), max_ms = round(max(duration), 0) by Stage = name
| order by p90_ms desc"""

INTRO = (
    "## Voice Form Assistant: SLO workbook (Track 2, Reliability)\n\n"
    f"**SLO:** {TARGET_PCT:.0f}% of `POST /form/turn` requests are good over the last 7 days. "
    f"Good means no HTTP 5xx and completion within {LATENCY_MS / 1000:.0f} seconds. "
    "4xx responses are excluded because they are user input errors.\n\n"
    f"**Error budget:** {100 - TARGET_PCT:.0f}% of valid requests may be bad. "
    "The 'Error budget used %' cell goes above 100 when the SLO is breached."
)


def query_item(name: str, title: str, query: str, visualization: str) -> dict:
    return {
        "type": 3,
        "name": name,
        "content": {
            "version": "KqlItem/1.0",
            "query": query,
            "size": 0,
            "title": title,
            "queryType": 0,
            "resourceType": "microsoft.insights/components",
            "visualization": visualization,
        },
    }


def build(app_insights_id: str) -> dict:
    items = [
        {"type": 1, "name": "intro", "content": {"json": INTRO}},
        query_item("sli-summary", "SLI and error budget (7 days)", SLI_SUMMARY, "table"),
        query_item("sli-time", "SLI per hour vs target", SLI_OVER_TIME, "timechart"),
        query_item("stage-latency", "Per-stage latency (spans)", STAGE_LATENCY, "table"),
        query_item("failures", "Requests that broke the SLO", FAILURES, "table"),
    ]
    return {
        "version": "Notebook/1.0",
        "items": items,
        "fallbackResourceIds": [app_insights_id],
        "$schema": "https://github.com/Microsoft/Application-Insights-Workbooks/blob/master/schema/workbook.json",
    }


def main() -> None:
    app_insights_id = subprocess.run(
        ["az", "monitor", "app-insights", "component", "show", "-g", RESOURCE_GROUP,
         "-a", APP_INSIGHTS, "--query", "id", "-o", "tsv"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()

    serialized = build(app_insights_id)
    out = HERE / "slo_workbook.json"
    out.write_text(json.dumps(serialized, indent=2))
    print(f"wrote {out.name}")

    if "--publish" not in sys.argv:
        return

    subscription = app_insights_id.split("/")[2]
    url = (
        f"https://management.azure.com/subscriptions/{subscription}/resourceGroups/{RESOURCE_GROUP}"
        f"/providers/Microsoft.Insights/workbooks/{WORKBOOK_NAME}?api-version=2022-04-01"
    )
    body = {
        "location": LOCATION,
        "kind": "shared",
        "properties": {
            "displayName": "CS345 Voice Form SLO",
            "category": "workbook",
            "version": "1.0",
            "sourceId": app_insights_id,
            "serializedData": json.dumps(serialized),
        },
    }
    body_path = HERE / ".workbook_body.json"
    body_path.write_text(json.dumps(body))
    try:
        subprocess.run(
            ["az", "rest", "--method", "put", "--url", url, "--body", f"@{body_path}", "-o", "none"],
            check=True,
        )
    finally:
        body_path.unlink(missing_ok=True)
    print(f"published workbook {WORKBOOK_NAME} (display name: CS345 Voice Form SLO)")


if __name__ == "__main__":
    main()
