"""Batch AI Triage Engine for classifying all 300 overnight fault messages."""

import csv
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List
from dotenv import load_dotenv
from openai import OpenAI
from models import SAFETY_ALERT_CODES, FaultTriageResult

load_dotenv()

CSV_PATH = Path("data") / "Overnight Fault Message Batch (16 November 2026).csv"
OUTPUT_PATH = Path("data") / "triaged_fault_queue.json"
EXPECTED_ROW_COUNT = 300
BATCH_SIZE = 25

SYSTEM_PROMPT = f"""
You are an expert automotive safety triage assistant for the Morning Fault Queue.
You will receive a JSON list of driver fault messages. For EVERY message in the input list, return a corresponding object in a JSON object under the key "results".

Each item in "results" MUST strictly follow this schema:
{{
  "message_id": "string (must match input message_id)",
  "urgency_tag": "safety_urgent" | "soon" | "routine",
  "fix_path": "stop_driving_and_tow" | "book_same_day_service" | "standard_queue_or_self_help",
  "triggered_by_alert_code": boolean,
  "triggered_by_hidden_rule": boolean,
  "reasoning": "brief explanation of why the tag and fix path were chosen"
}}

STRICT SAFETY & TRIAGE RULES:
1. Confirmed Safety Alert Codes: {sorted(list(SAFETY_ALERT_CODES))}.
   If vehicle_alert_code is in this list, set triggered_by_alert_code = true regardless of calm or relaxed tone.
2. Hidden Physical Safety Rule:
   Even if vehicle_alert_code is "NONE" or non-safety, AND even if the driver sounds calm or polite,
   if the subject or text describes physical symptoms of brake, steering, or vehicle control degradation
   (such as soft/sinking brake pedal, spongy brakes, grinding when stopping, pulling to one side under braking,
   heavy/stiff/unresponsive steering, loss of power assist), set triggered_by_hidden_rule = true.
3. Escalation Lock:
   Whenever triggered_by_alert_code is true OR triggered_by_hidden_rule is true,
   urgency_tag MUST be "safety_urgent" and fix_path MUST be "stop_driving_and_tow".
4. Non-Safety Loud Noises:
   Keep non-safety noises like windshield wiper grinding, cabin rattles, or infotainment glitches in "routine"
   (with fix_path "standard_queue_or_self_help") unless a safety code is present.
5. Truncated / Incomplete Advisor Notes:
   If a message or advisor note cuts off mid-sentence and is incomplete, treat it conservatively:
   flag it as "soon" with fix_path "book_same_day_service" (and note human advisor review needed in reasoning),
   or "safety_urgent" / "stop_driving_and_tow" if a safety code or brake/steering symptom appears before the cutoff.
   Never guess a truncated note as "routine".
6. Return ONLY valid JSON with the top-level key "results" containing all items from the batch.
"""


def get_client() -> OpenAI:
    """Initialize OpenAI-compatible client pointed at OpenRouter."""
    api_key = os.getenv("OPENROUTER_API_KEY") or os.getenv("OPENAI_API_KEY")
    base_url = os.getenv("OPENAI_BASE_URL", "https://openrouter.ai")
    if not api_key:
        raise ValueError("API key missing: set OPENAI_API_KEY or OPENROUTER_API_KEY in .env")
    return OpenAI(api_key=api_key, base_url=base_url)


def load_messages(csv_path: Path) -> List[Dict[str, str]]:
    """Load overnight messages and assert exact 300-row count to catch partial reads."""
    if not csv_path.exists():
        raise FileNotFoundError(f"Dataset not found at {csv_path}")
    with csv_path.open(mode="r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == EXPECTED_ROW_COUNT, (
        f"Expected exactly {EXPECTED_ROW_COUNT} rows, but loaded {len(rows)} rows!"
    )
    return rows


def classify_batch(client: OpenAI, model_name: str, batch: List[Dict[str, str]], max_retries: int = 4) -> List[FaultTriageResult]:
    """Classify a batch of messages with retry/backoff and strict Pydantic v2 validation."""
    payload = [
        {
            "message_id": row["message_id"],
            "vehicle_alert_code": row["vehicle_alert_code"],
            "message_subject": row["message_subject"],
            "message_text": row["message_text"],
        }
        for row in batch
    ]

    for attempt in range(1, max_retries + 1):
        try:
            response = client.chat.completions.create(
                model=model_name,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
                temperature=0.0,
            )
            raw = response.choices[0].message.content.strip()
            if raw.startswith("```"):
                raw = raw.strip("`").removeprefix("json").strip()

            parsed = json.loads(raw)
            items = parsed["results"] if isinstance(parsed, dict) and "results" in parsed else parsed
            if not isinstance(items, list) or len(items) != len(batch):
                raise ValueError(f"Expected {len(batch)} results, got {len(items) if isinstance(items, list) else type(items)}")

            validated: List[FaultTriageResult] = []
            for item in items:
                validated.append(FaultTriageResult.model_validate(item))
            return validated

        except Exception as exc:
            if attempt == max_retries:
                raise RuntimeError(f"Batch failed after {max_retries} attempts: {exc}") from exc
            wait_sec = 3 * attempt
            print(f"  [Retry {attempt}/{max_retries}] Error: {exc} -> waiting {wait_sec}s...")
            time.sleep(wait_sec)

    return []


def main() -> None:
    rows = load_messages(CSV_PATH)
    print(f"Loaded and verified {len(rows)} rows from '{CSV_PATH}'.")

    client = get_client()
    model_name = os.getenv("MODEL_NAME", "qwen/qwen3-coder:free")
    print(f"Using model: {model_name}")

    results_by_id: Dict[str, FaultTriageResult] = {}
    total_batches = (len(rows) + BATCH_SIZE - 1) // BATCH_SIZE

    for b_idx in range(total_batches):
        start = b_idx * BATCH_SIZE
        batch = rows[start : start + BATCH_SIZE]
        print(f"Processing batch {b_idx + 1}/{total_batches} ({batch[0]['message_id']} .. {batch[-1]['message_id']})...")
        batch_results = classify_batch(client, model_name, batch)
        for res in batch_results:
            results_by_id[res.message_id] = res
        time.sleep(1.5)

    assert len(results_by_id) == EXPECTED_ROW_COUNT, (
        f"Expected {EXPECTED_ROW_COUNT} unique triaged results, got {len(results_by_id)}"
    )

    urgency_rank = {"safety_urgent": 1, "soon": 2, "routine": 3}
    combined: List[Dict[str, Any]] = []
    for row in rows:
        triage = results_by_id[row["message_id"]]
        combined.append(
            {
                "message_id": row["message_id"],
                "received_at": row["received_at"],
                "channel": row["channel"],
                "customer_name": row["customer_name"],
                "vehicle_model": row["vehicle_model"],
                "model_year": int(row["model_year"]),
                "vin_last6": row["vin_last6"],
                "odometer_km": int(row["odometer_km"]),
                "service_center": row["service_center"],
                "vehicle_alert_code": row["vehicle_alert_code"],
                "message_subject": row["message_subject"],
                "message_text": row["message_text"],
                "triage": triage.model_dump(),
            }
        )

    combined.sort(key=lambda x: (urgency_rank[x["triage"]["urgency_tag"]], x["received_at"]))
    for rank, item in enumerate(combined, start=1):
        item["priority_rank"] = rank

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT_PATH.open(mode="w", encoding="utf-8") as f:
        json.dump(combined, f, indent=2, ensure_ascii=False)

    urgent_count = sum(1 for x in combined if x["triage"]["urgency_tag"] == "safety_urgent")
    soon_count = sum(1 for x in combined if x["triage"]["urgency_tag"] == "soon")
    routine_count = sum(1 for x in combined if x["triage"]["urgency_tag"] == "routine")

    print("\nTriage completed successfully!")
    print(f"Total: {len(combined)} | safety_urgent: {urgent_count} | soon: {soon_count} | routine: {routine_count}")
    print(f"Saved sorted queue to: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
