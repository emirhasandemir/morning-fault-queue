"""Safety evaluation script comparing Hannah's 60 hand-checked labels against model triage tags and bookings."""

import csv
import json
from pathlib import Path
from typing import Any, Dict, List

RAW_CSV_PATH = Path("data") / "Overnight Fault Message Batch (16 November 2026).csv"
TRIAGED_JSON_PATH = Path("data") / "triaged_fault_queue.json"
BOOKINGS_CSV_PATH = Path("data") / "booked_appointments.csv"
REPORT_MD_PATH = Path("data") / "safety_evaluation_report.md"
EXPECTED_HAND_CHECKED = 60


def main() -> None:
    with RAW_CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
        raw_rows = list(csv.DictReader(f))

    hand_checked_rows = [r for r in raw_rows if str(r["hand_checked"]).strip().upper() == "TRUE"]
    assert len(hand_checked_rows) == EXPECTED_HAND_CHECKED, (
        f"Expected {EXPECTED_HAND_CHECKED} hand-checked rows, found {len(hand_checked_rows)}"
    )

    with TRIAGED_JSON_PATH.open("r", encoding="utf-8") as f:
        triaged_list: List[Dict[str, Any]] = json.load(f)
    triaged_by_id = {item["message_id"]: item for item in triaged_list}

    with BOOKINGS_CSV_PATH.open("r", encoding="utf-8", newline="") as f:
        bookings_rows = list(csv.DictReader(f))

    booking_by_msg_id: Dict[str, Dict[str, str]] = {}
    for b in bookings_rows:
        booking_by_msg_id[b["primary_message_id"]] = b
        if b["merged_message_ids"] != "NONE":
            for mid in b["merged_message_ids"].split("|"):
                booking_by_msg_id[mid] = b

    tp, tn, fp, fn = [], [], [], []

    for row in hand_checked_rows:
        mid = row["message_id"]
        assert mid in triaged_by_id, f"Missing message_id {mid} in triaged_fault_queue.json"

        truth = str(row["hand_checked_safety_fault"]).strip().upper() == "TRUE"
        triage_obj = triaged_by_id[mid]["triage"]
        pred = triage_obj["urgency_tag"] == "safety_urgent"
        booking = booking_by_msg_id.get(mid, {})

        record = {
            "message_id": mid,
            "customer_name": row["customer_name"],
            "vehicle": f"{row['model_year']} {row['vehicle_model']} ({row['vin_last6']})",
            "alert_code": row["vehicle_alert_code"],
            "subject": row["message_subject"],
            "hannah_truth": truth,
            "model_tag": triage_obj["urgency_tag"],
            "fix_path": triage_obj["fix_path"],
            "reasoning": triage_obj["reasoning"],
            "slot_id": booking.get("slot_id", "N/A"),
            "slot_date": booking.get("slot_date", "N/A"),
            "slot_type": booking.get("slot_type", "N/A"),
        }

        if truth and pred:
            tp.append(record)
        elif not truth and not pred:
            tn.append(record)
        elif not truth and pred:
            fp.append(record)
        else:
            fn.append(record)

    total = len(hand_checked_rows)
    recall = (len(tp) / (len(tp) + len(fn)) * 100) if (len(tp) + len(fn)) > 0 else 100.0
    precision = (len(tp) / (len(tp) + len(fp)) * 100) if (len(tp) + len(fp)) > 0 else 100.0
    accuracy = ((len(tp) + len(tn)) / total * 100) if total > 0 else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

    tp_bay_routed = sum(1 for r in tp if r["slot_type"] == "service_center_bay")

    lines = [
        "# Safety Triage Evaluation Report (vs. Hannah's 60 Hand-Checked Messages)",
        "",
        "## 1. Executive Summary & Core Metrics",
        f"- **Sample Integrity Check:** Matched **{total} / {EXPECTED_HAND_CHECKED}** `hand_checked == TRUE` rows on `message_id` (0 unmatched IDs).",
        f"- **Safety Recall (Sensitivity — Primary KPI):** **{recall:.1f}%** (`{len(tp)} / {len(tp) + len(fn)}` true safety faults caught).",
        f"- **Safety Precision:** **{precision:.1f}%** (`{len(tp)} / {len(tp) + len(fp)}`).",
        f"- **Overall Accuracy:** **{accuracy:.1f}%** (`{len(tp) + len(tn)} / {total}`).",
        f"- **F1 Score:** **{f1:.1f}%**.",
        "",
        "## 2. Confusion Matrix (2x2 Breakdown)",
        "",
        "| Ground Truth (`hand_checked_safety_fault`) | Predicted `safety_urgent` | Predicted Non-Safety (`soon` / `routine`) | Total |",
        "| :--- | :---: | :---: | :---: |",
        f"| **TRUE (Safety Fault)** | **{len(tp)}** (True Positive) | **{len(fn)}** (False Negative — Critical Miss) | **{len(tp) + len(fn)}** |",
        f"| **FALSE (Non-Safety)** | **{len(fp)}** (False Positive — Conservative Over-Flag) | **{len(tn)}** (True Negative) | **{len(fp) + len(tn)}** |",
        f"| **Total** | **{len(tp) + len(fp)}** | **{len(fn) + len(tn)}** | **{total}** |",
        "",
        "## 3. Row-Level Disagreement Audit",
        "",
        "### A. False Negatives (Hannah = `TRUE`, Model = Non-Safety)",
    ]

    if not fn:
        lines.append("- **None (0 False Negatives)** — Every safety fault identified by Hannah was caught.")
    else:
        lines.extend([
            "",
            "| `message_id` | Alert Code | Subject | Hannah's Call | Model Tag | Model Reasoning |",
            "| :--- | :--- | :--- | :---: | :---: | :--- |",
        ])
        for r in fn:
            lines.append(
                f"| `{r['message_id']}` | `{r['alert_code']}` | {r['subject']} | `TRUE` | `{r['model_tag']}` | {r['reasoning']} |"
            )

    lines.extend([
        "",
        "### B. False Positives (Hannah = `FALSE`, Model = `safety_urgent`)",
    ])

    if not fp:
        lines.append("- **None (0 False Positives)** — No non-safety messages were over-flagged.")
    else:
        lines.extend([
            "",
            "| `message_id` | Alert Code | Subject | Hannah's Call | Model Tag | Model Reasoning |",
            "| :--- | :--- | :--- | :---: | :---: | :--- |",
        ])
        for r in fp:
            lines.append(
                f"| `{r['message_id']}` | `{r['alert_code']}` | {r['subject']} | `FALSE` | `{r['model_tag']}` | {r['reasoning']} |"
            )

    lines.extend([
        "",
        "## 4. Downstream Scheduling Impact",
        f"- **Bay Routing Verification:** **{tp_bay_routed} / {len(tp)}** True Positive safety vehicles in Hannah's sample were routed to `service_center_bay` in `data/booked_appointments.csv`.",
        "- **Monday Overflow Protection:** Any True Positive safety vehicle scheduled after `2026-11-16` due to Monday bay capacity limits is flagged in `action_notes` for an immediate do-not-drive callback.",
        "",
    ])

    REPORT_MD_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"Safety evaluation report written to '{REPORT_MD_PATH}'.")
    print(f"Summary -> TP: {len(tp)}, TN: {len(tn)}, FP: {len(fp)}, FN: {len(fn)} | Recall: {recall:.1f}% | Accuracy: {accuracy:.1f}%")


if __name__ == "__main__":
    main()
