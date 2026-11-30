"""Idempotent Service Slot Scheduler for the Morning Fault Queue."""

import csv
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List

TRIAGED_QUEUE_PATH = Path("data") / "triaged_fault_queue.json"
OUTPUT_CSV_PATH = Path("data") / "booked_appointments.csv"
DB_PATH = Path("data") / "booking_state.db"
EXPECTED_MESSAGE_COUNT = 300


def find_slots_csv() -> Path:
    """Automatically locate the open slots CSV file inside the data/ directory."""
    data_dir = Path("data")
    for f in data_dir.glob("*.csv"):
        if "slot" in f.name.lower() and "booked" not in f.name.lower():
            return f
    raise FileNotFoundError("Could not find any open slots CSV file inside the 'data/' folder.")


def route_channel(item: Dict[str, Any]) -> str:
    """Determine the optimal service channel based on triage tags and symptoms."""
    triage = item["triage"]
    text = f"{item['message_subject']} {item['message_text']}".lower()
    alert = str(item["vehicle_alert_code"])

    if triage["urgency_tag"] == "safety_urgent" or any(
        w in text for w in ["clunk", "suspension", "thump", "shimmy", "wobble", "rattle", "knock", "bouncy"]
    ):
        return "service_center_bay"

    if (
        any(w in text for w in ["wiper", "washer", "charge port", "flap", "latch", "phone key", "key card"])
        or "WIP_" in alert
        or "CP_" in alert
    ):
        return "mobile_service_visit"

    if any(w in text for w in ["screen", "reboot", "froze", "camera", "range", "battery"]) or "UI_" in alert:
        return "remote_ota_or_diagnostic"

    return "support_callback"


def init_db(db_path: Path) -> sqlite3.Connection:
    """Initialize SQLite state store for strict idempotency."""
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS processed_messages")
    cur.execute("DROP TABLE IF EXISTS booked_slots")
    cur.execute("CREATE TABLE processed_messages (message_id TEXT PRIMARY KEY, appointment_id TEXT)")
    cur.execute("CREATE TABLE booked_slots (slot_id TEXT PRIMARY KEY, appointment_id TEXT)")
    conn.commit()
    return conn


def book_slot(
    conn: sqlite3.Connection,
    appointment_id: str,
    primary_id: str,
    merged_ids: str,
    slot_row: Dict[str, Any],
    vehicle_bundle: Dict[str, Any],
    notes: str,
) -> Dict[str, Any]:
    """Idempotent booking tool wrapper: blocks duplicate message or slot bookings."""
    cur = conn.cursor()
    all_ids = [primary_id] + ([] if merged_ids == "NONE" else merged_ids.split("|"))

    cur.execute("SELECT 1 FROM booked_slots WHERE slot_id = ?", (slot_row["slot_id"],))
    if cur.fetchone():
        raise ValueError(f"Idempotency block: slot {slot_row['slot_id']} is already booked.")

    for mid in all_ids:
        cur.execute("SELECT 1 FROM processed_messages WHERE message_id = ?", (mid,))
        if cur.fetchone():
            raise ValueError(f"Idempotency block: message {mid} was already processed.")

    cur.execute("INSERT INTO booked_slots VALUES (?, ?)", (slot_row["slot_id"], appointment_id))
    for mid in all_ids:
        cur.execute("INSERT INTO processed_messages VALUES (?, ?)", (mid, appointment_id))
    conn.commit()

    return {
        "appointment_id": appointment_id,
        "slot_id": slot_row["slot_id"],
        "slot_date": slot_row["slot_date"],
        "slot_start_time": slot_row["slot_start_time"],
        "duration_minutes": int(slot_row["duration_minutes"]),
        "slot_type": slot_row["slot_type"],
        "bay_id": slot_row["bay_id"],
        "technician_id": slot_row["technician_id"],
        "service_center": vehicle_bundle["service_center"],
        "customer_name": vehicle_bundle["customer_name"],
        "vehicle_info": vehicle_bundle["vehicle_info"],
        "priority_tier": vehicle_bundle["priority_tier"],
        "primary_message_id": primary_id,
        "merged_message_ids": merged_ids,
        "alert_codes": vehicle_bundle["alert_codes"],
        "action_notes": notes,
    }


def main() -> None:
    slots_csv_path = find_slots_csv()
    print(f"Reading open slots from: {slots_csv_path}")

    with TRIAGED_QUEUE_PATH.open("r", encoding="utf-8") as f:
        triaged_items: List[Dict[str, Any]] = json.load(f)

    assert len(triaged_items) == EXPECTED_MESSAGE_COUNT, (
        f"Expected {EXPECTED_MESSAGE_COUNT} triaged items, got {len(triaged_items)}"
    )

    with slots_csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        slots: List[Dict[str, Any]] = list(csv.DictReader(f))

    for s in slots:
        s["booked"] = False
        s["duration_minutes"] = int(s["duration_minutes"])

    # Group by distinct physical vehicle (customer + VIN + model + year)
    bundles_map: Dict[tuple, List[Dict[str, Any]]] = {}
    for item in triaged_items:
        item["target_channel"] = route_channel(item)
        key = (
            item["customer_name"],
            item["vin_last6"],
            item["vehicle_model"],
            item["model_year"],
        )
        bundles_map.setdefault(key, []).append(item)

    tier_map = {"safety_urgent": "P1_SAFETY", "soon": "P2_OPERATIONAL", "routine": "P3_ROUTINE"}
    tier_rank = {"P1_SAFETY": 1, "P2_OPERATIONAL": 2, "P3_ROUTINE": 3}

    vehicle_bundles: List[Dict[str, Any]] = []
    for key, group in bundles_map.items():
        group.sort(key=lambda x: x["priority_rank"])
        primary = group[0]
        merged_ids = "|".join(x["message_id"] for x in group[1:]) if len(group) > 1 else "NONE"
        alerts = "|".join(sorted({x["vehicle_alert_code"] for x in group if x["vehicle_alert_code"] != "NONE"})) or "NONE"
        p_tier = tier_map[primary["triage"]["urgency_tag"]]

        sub_rank = 0 if primary["triage"]["triggered_by_alert_code"] else 1
        req_duration = 90 if (len(group) > 1 and primary["target_channel"] == "service_center_bay") else 60

        vehicle_bundles.append(
            {
                "primary_message_id": primary["message_id"],
                "merged_message_ids": merged_ids,
                "customer_name": key[0],
                "vehicle_info": f"{key[3]} {key[2]} | VIN:{key[1]}",
                "service_center": primary["service_center"],
                "priority_tier": p_tier,
                "sort_key": (tier_rank[p_tier], sub_rank, primary["priority_rank"]),
                "target_channel": primary["target_channel"],
                "req_duration": req_duration,
                "alert_codes": alerts,
                "reasoning": primary["triage"]["reasoning"],
            }
        )

    vehicle_bundles.sort(key=lambda x: x["sort_key"])

    conn = init_db(DB_PATH)
    appointments: List[Dict[str, Any]] = []

    for idx, bundle in enumerate(vehicle_bundles, start=1):
        candidates = [
            s for s in slots
            if not s["booked"]
            and s["slot_type"] == bundle["target_channel"]
            and s["duration_minutes"] >= bundle["req_duration"]
        ]
        if not candidates:
            candidates = [s for s in slots if not s["booked"] and s["slot_type"] == bundle["target_channel"]]
        if not candidates:
            candidates = [s for s in slots if not s["booked"]]

        chosen = candidates[0]
        chosen["booked"] = True

        notes = bundle["reasoning"]
        if bundle["priority_tier"] == "P1_SAFETY" and chosen["slot_date"] > "2026-11-16":
            notes = f"MONDAY OVERFLOW (Trigger immediate do-not-drive callback) | {notes}"

        apt_id = f"APT-{idx:04d}"
        record = book_slot(
            conn=conn,
            appointment_id=apt_id,
            primary_id=bundle["primary_message_id"],
            merged_ids=bundle["merged_message_ids"],
            slot_row=chosen,
            vehicle_bundle=bundle,
            notes=notes,
        )
        appointments.append(record)

    conn.close()

    fieldnames = [
        "appointment_id",
        "slot_id",
        "slot_date",
        "slot_start_time",
        "duration_minutes",
        "slot_type",
        "bay_id",
        "technician_id",
        "service_center",
        "customer_name",
        "vehicle_info",
        "priority_tier",
        "primary_message_id",
        "merged_message_ids",
        "alert_codes",
        "action_notes",
    ]

    with OUTPUT_CSV_PATH.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(appointments)

    total_accounted = sum(
        1 + (0 if r["merged_message_ids"] == "NONE" else len(r["merged_message_ids"].split("|")))
        for r in appointments
    )
    assert total_accounted == EXPECTED_MESSAGE_COUNT, f"Audit failed: {total_accounted} != {EXPECTED_MESSAGE_COUNT}"
    assert len({r["slot_id"] for r in appointments}) == len(appointments), "Audit failed: duplicate slot_id"

    print(f"Scheduling complete! Saved {len(appointments)} unique vehicle appointments to '{OUTPUT_CSV_PATH}'.")
    print(f"Audit check passed: {total_accounted}/{EXPECTED_MESSAGE_COUNT} messages accounted for with 0 duplicates.")


if __name__ == "__main__":
    main()
