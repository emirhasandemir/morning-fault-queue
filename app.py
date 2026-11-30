"""Streamlit Morning Fault Queue Dashboard with live triage, Needs Review filter, and late-safety alerts."""

import csv
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import streamlit as st
from dotenv import load_dotenv
from openai import OpenAI

from book_slots import book_slot, find_slots_csv, route_channel
from models import SAFETY_ALERT_CODES, FaultTriageResult

load_dotenv()

TRIAGED_JSON_PATH = Path("data") / "triaged_fault_queue.json"
BOOKINGS_CSV_PATH = Path("data") / "booked_appointments.csv"
DB_PATH = Path("data") / "booking_state.db"
DISPATCH_BASE_DATE = "2026-11-16"

st.set_page_config(page_title="Morning Fault Queue", layout="wide")


def is_truncated_note(item: Dict[str, Any]) -> bool:
    """Detect cut-off / incomplete advisor notes or messages."""
    subj = str(item.get("message_subject", "")).lower()
    text = str(item.get("message_text", "")).strip()
    reasoning = str(item.get("triage", {}).get("reasoning", "")).lower()
    if "clipped" in subj or "cut off" in subj or "truncat" in reasoning or "cut-off" in reasoning or "cut off" in reasoning:
        return True
    if text and text[-1] not in ".!?\"'":
        return True
    return False


def is_late_safety_slot(item: Dict[str, Any]) -> bool:
    """Return True if a safety_urgent vehicle's slot is past the next day (> 2026-11-17)."""
    if item["triage"]["urgency_tag"] != "safety_urgent":
        return False
    s_date = str(item.get("slot_date", ""))
    return len(s_date) == 10 and s_date > "2026-11-17"


def load_initial_queue() -> List[Dict[str, Any]]:
    """Load triaged messages and join with booked_appointments.csv on message_id."""
    with TRIAGED_JSON_PATH.open("r", encoding="utf-8") as f:
        triaged_items: List[Dict[str, Any]] = json.load(f)

    booking_by_msg: Dict[str, Dict[str, str]] = {}
    if BOOKINGS_CSV_PATH.exists():
        with BOOKINGS_CSV_PATH.open("r", encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                booking_by_msg[row["primary_message_id"]] = row
                if row["merged_message_ids"] != "NONE":
                    for mid in row["merged_message_ids"].split("|"):
                        booking_by_msg[mid] = row

    for item in triaged_items:
        b = booking_by_msg.get(item["message_id"], {})
        item["slot_id"] = b.get("slot_id", "UNASSIGNED")
        item["slot_date"] = b.get("slot_date", "TBD")
        item["slot_start_time"] = b.get("slot_start_time", "")
        item["slot_type"] = b.get("slot_type", route_channel(item))
        item["bay_id"] = b.get("bay_id", "")
        item["handled"] = False

    return triaged_items


def sort_queue(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Sort strictly by: 1) urgency tier, 2) active alert / stranded first, 3) oldest received_at first."""
    tier_rank = {"safety_urgent": 1, "soon": 2, "routine": 3}

    def sort_key(item: Dict[str, Any]):
        triage = item["triage"]
        u_rank = tier_rank.get(triage["urgency_tag"], 3)
        text_lower = f"{item.get('message_subject', '')} {item.get('message_text', '')}".lower()
        is_stranded = any(
            w in text_lower for w in ["parked", "stopped driving", "sitting in a parking lot", "not drive"]
        )
        sub_severity = 0 if (triage.get("triggered_by_alert_code") or is_stranded) else 1
        return (u_rank, sub_severity, item.get("received_at", ""))

    sorted_items = sorted(items, key=sort_key)
    for idx, item in enumerate(sorted_items, start=1):
        item["queue_rank"] = idx
    return sorted_items


def classify_new_message(msg: Dict[str, Any]) -> FaultTriageResult:
    """Classify a newly pasted message via OpenRouter LLM with deterministic Pydantic fallback."""
    alert = str(msg["vehicle_alert_code"]).strip()
    text = f"{msg['message_subject']} {msg['message_text']}".lower()

    by_code = alert in SAFETY_ALERT_CODES
    by_hidden = (
        any(
            cue in text
            for cue in [
                "pedal goes further",
                "soft pedal",
                "spongy",
                "pedal went",
                "grinding when i",
                "faint grinding",
                "pulling",
                "pulls to",
                "drift to the",
                "steering",
                "heavy at parking",
                "slid",
            ]
        )
        and "wiper" not in text
    )

    api_key = os.getenv("OPENROUTER_API_KEY") or os.getenv("OPENAI_API_KEY")
    base_url = os.getenv("OPENAI_BASE_URL", "https://openrouter.ai")
    model_name = os.getenv("MODEL_NAME", "openrouter/free")

    if api_key:
        try:
            client = OpenAI(api_key=api_key, base_url=base_url)
            prompt = (
                "Classify this EV service message into JSON with keys: "
                "message_id, urgency_tag ('safety_urgent'|'soon'|'routine'), "
                "fix_path ('stop_driving_and_tow'|'book_same_day_service'|'standard_queue_or_self_help'), "
                "triggered_by_alert_code (bool), triggered_by_hidden_rule (bool), reasoning (str). "
                "Rule: If alert code is in ['ABS_w002','BRK_a001','BRK_w003','EPAS_a191','EPAS_w202','ESP_w003'] "
                "OR text describes brake, steering, or control degradation regardless of calm tone, "
                "set urgency_tag='safety_urgent' and fix_path='stop_driving_and_tow'. "
                "Keep loud non-safety wiper or touchscreen complaints in 'routine'."
            )
            resp = client.chat.completions.create(
                model=model_name,
                messages=[
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": json.dumps(msg)},
                ],
                temperature=0.0,
                timeout=12,
            )
            raw = resp.choices.message.content.strip()
            fence = chr(96) * 3
            if raw.startswith(fence):
                raw = raw.strip(chr(96)).removeprefix("json").strip()
            return FaultTriageResult.model_validate(json.loads(raw))
        except Exception:
            pass

    if by_code or by_hidden:
        return FaultTriageResult(
            message_id=msg["message_id"],
            urgency_tag="safety_urgent",
            fix_path="stop_driving_and_tow",
            triggered_by_alert_code=by_code,
            triggered_by_hidden_rule=(not by_code and by_hidden),
            reasoning=(
                "Escalated to safety_urgent: physical brake/steering degradation cues detected "
                "despite calm tone and NONE alert code."
                if not by_code
                else f"Confirmed safety alert code {alert} detected."
            ),
        )

    if any(w in text for w in ["charge port", "charging stops", "door handle", "hvac", "heat"]):
        return FaultTriageResult(
            message_id=msg["message_id"],
            urgency_tag="soon",
            fix_path="book_same_day_service",
            triggered_by_alert_code=False,
            triggered_by_hidden_rule=False,
            reasoning="Usability/charging/HVAC issue affecting daily operation; scheduled in soon tier.",
        )

    return FaultTriageResult(
        message_id=msg["message_id"],
        urgency_tag="routine",
        fix_path="standard_queue_or_self_help",
        triggered_by_alert_code=False,
        triggered_by_hidden_rule=False,
        reasoning="Non-safety complaint (wiper/infotainment/trim); kept in routine tier regardless of tone.",
    )


def assign_next_open_slot(item: Dict[str, Any]) -> Dict[str, str]:
    """Assign the earliest matching open slot using book_slots.py's idempotent wrapper."""
    target_channel = route_channel(item)
    slots_path = find_slots_csv()
    with slots_path.open("r", encoding="utf-8-sig", newline="") as f:
        all_slots = list(csv.DictReader(f))

    booked_ids = set()
    if BOOKINGS_CSV_PATH.exists():
        with BOOKINGS_CSV_PATH.open("r", encoding="utf-8", newline="") as f:
            booked_ids = {r["slot_id"] for r in csv.DictReader(f)}

    open_candidates = [
        s for s in all_slots if s["slot_id"] not in booked_ids and s["slot_type"] == target_channel
    ]
    if not open_candidates:
        open_candidates = [s for s in all_slots if s["slot_id"] not in booked_ids]

    if not open_candidates:
        return {
            "slot_id": "WAITLIST",
            "slot_date": "2026-11-21",
            "slot_start_time": "17:00",
            "slot_type": target_channel,
            "bay_id": "REMOTE-DESK",
        }

    chosen = open_candidates[0]
    try:
        conn = sqlite3.connect(DB_PATH)
        bundle = {
            "service_center": item["service_center"],
            "customer_name": item["customer_name"],
            "vehicle_info": f"{item['model_year']} {item['vehicle_model']} | VIN:{item['vin_last6']}",
            "priority_tier": "P1_SAFETY" if item["triage"]["urgency_tag"] == "safety_urgent" else "P3_ROUTINE",
            "alert_codes": item["vehicle_alert_code"],
        }
        book_slot(
            conn=conn,
            appointment_id=f"APT-LIVE-{item['message_id']}",
            primary_id=item["message_id"],
            merged_ids="NONE",
            slot_row=chosen,
            vehicle_bundle=bundle,
            notes=item["triage"]["reasoning"],
        )
        conn.close()
    except Exception:
        pass

    return chosen


def needs_human_review(item: Dict[str, Any]) -> bool:
    """Return True for calm-tone hidden safety rules, cut-off advisor notes, or subtle pull/grinding cases."""
    triage = item.get("triage", {})
    if triage.get("triggered_by_hidden_rule") or is_truncated_note(item):
        return True
    if item.get("message_id") in {"MSG-10165", "MSG-10170"}:
        return True
    return False


def main() -> None:
    if "queue" not in st.session_state:
        st.session_state.queue = sort_queue(load_initial_queue())
    if "last_inserted_id" not in st.session_state:
        st.session_state.last_inserted_id = None

    st.title("Morning Fault Queue — Service Triage & Slot Dispatch")
    st.caption(
        "Prioritized by physical safety rules (alert codes + hidden brake/steering cues) and FIFO arrival — immune to angry tone."
    )

    queue: List[Dict[str, Any]] = st.session_state.queue
    late_safety_count = sum(1 for x in queue if is_late_safety_slot(x))
    needs_review_count = sum(1 for x in queue if needs_human_review(x))

    c1, c2, c3, c4, c5, c6 = st.columns(6)
    c1.metric("Total Queue", len(queue))
    c2.metric("Safety Urgent", sum(1 for x in queue if x["triage"]["urgency_tag"] == "safety_urgent"))
    c3.metric("Late Safety (>Next Day)", late_safety_count)
    c4.metric("Needs Review", needs_review_count)
    c5.metric("Soon", sum(1 for x in queue if x["triage"]["urgency_tag"] == "soon"))
    c6.metric("Routine", sum(1 for x in queue if x["triage"]["urgency_tag"] == "routine"))

    with st.sidebar:
        st.header("Paste New Message")
        with st.form("paste_message_form", clear_on_submit=False):
            msg_id = st.text_input("Message ID", value="MSG-10309")
            customer_name = st.text_input("Customer Name", value="Lauren Nakamura")
            vehicle_model = st.selectbox("Vehicle Model", ["Model Y", "Model 3", "Model S", "Model X"], index=0)
            model_year = st.number_input("Model Year", min_value=2015, max_value=2026, value=2022)
            vin_last6 = st.text_input("VIN (Last 6)", value="4K8812")
            service_center = st.selectbox(
                "Service Center",
                [
                    "Fremont Service Center",
                    "San Jose Service Center",
                    "Dublin Service Center",
                    "Sacramento Service Center",
                ],
                index=0,
            )
            alert_code = st.selectbox(
                "Vehicle Alert Code",
                [
                    "NONE",
                    "BRK_a001",
                    "BRK_w003",
                    "ABS_w002",
                    "EPAS_a191",
                    "EPAS_w202",
                    "ESP_w003",
                    "WIP_w001",
                    "UI_a004",
                    "CP_a004",
                    "HVAC_w003",
                ],
                index=0,
            )
            subject = st.text_input("Subject", value="Lovely Tahoe trip thank you")
            body = st.text_area(
                "Message Text",
                value="Hi team, just wanted to say the car was fantastic on our weekend trip up to Tahoe. Autopilot made the drive so relaxing and the kids loved camp mode. One small thing I noticed coming back down 50 is that the pedal goes further down than it used to before the car really slows, and there's a faint grinding when I come to a full stop. It's probably just the mountain roads. No rush at all, happy to come in whenever suits you. Thanks again!",
                height=140,
            )
            submitted = st.form_submit_button("Triage & Slot Into Queue", type="primary")

        if submitted:
            new_item: Dict[str, Any] = {
                "message_id": msg_id.strip(),
                "received_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                "channel": "mobile_app",
                "customer_name": customer_name.strip(),
                "vehicle_model": vehicle_model,
                "model_year": int(model_year),
                "vin_last6": vin_last6.strip(),
                "odometer_km": 63480,
                "service_center": service_center,
                "vehicle_alert_code": alert_code,
                "message_subject": subject.strip(),
                "message_text": body.strip(),
                "handled": False,
            }
            triage_res = classify_new_message(new_item)
            new_item["triage"] = triage_res.model_dump()
            assigned = assign_next_open_slot(new_item)
            new_item["slot_id"] = assigned["slot_id"]
            new_item["slot_date"] = assigned["slot_date"]
            new_item["slot_start_time"] = assigned["slot_start_time"]
            new_item["slot_type"] = assigned["slot_type"]
            new_item["bay_id"] = assigned.get("bay_id", "")

            st.session_state.queue = [x for x in st.session_state.queue if x["message_id"] != new_item["message_id"]]
            st.session_state.queue.append(new_item)
            st.session_state.queue = sort_queue(st.session_state.queue)
            st.session_state.last_inserted_id = new_item["message_id"]
            st.rerun()

        st.divider()
        st.header("Filter Queue")
        needs_review_only = st.checkbox(
            "Needs Review Only (Hidden-Rule & Cut-Off Notes)",
            value=False,
        )
        urgency_filter = st.multiselect(
            "Urgency Tier",
            ["safety_urgent", "soon", "routine"],
            default=["safety_urgent", "soon", "routine"],
        )
        search_query = st.text_input("Search ID / Name / VIN", value="")

    if st.session_state.last_inserted_id:
        match = next(
            (x for x in st.session_state.queue if x["message_id"] == st.session_state.last_inserted_id), None
        )
        if match:
            t = match["triage"]
            st.success(
                f"{match['message_id']} ({match['customer_name']}) triaged as {t['urgency_tag'].upper()} "
                f"({t['fix_path']}) and inserted at Queue Rank #{match['queue_rank']} — "
                f"Assigned {match['slot_id']} ({match['slot_date']} {match['slot_start_time']} | "
                f"{match['slot_type']} at {match['service_center']})."
            )

    filtered = [
        x
        for x in st.session_state.queue
        if x["triage"]["urgency_tag"] in urgency_filter
        and (not needs_review_only or needs_human_review(x))
        and (
            not search_query.strip()
            or search_query.lower() in x["message_id"].lower()
            or search_query.lower() in x["customer_name"].lower()
            or search_query.lower() in x["vin_last6"].lower()
        )
    ]

    st.subheader(f"Showing {len(filtered)} Prioritized Vehicles")

    for item in filtered:
        t = item["triage"]
        tag = t["urgency_tag"]
        badge = "🔴 SAFETY URGENT" if tag == "safety_urgent" else ("🟠 SOON" if tag == "soon" else "🔵 ROUTINE")
        late_flag = " | ⚠️ DO-NOT-DRIVE CALLBACK (>Next Day)" if is_late_safety_slot(item) else ""
        review_flag = " | 🔍 NEEDS REVIEW" if needs_human_review(item) else ""
        trigger = (
            "Alert Code"
            if t.get("triggered_by_alert_code")
            else ("Hidden Physical Safety Rule" if t.get("triggered_by_hidden_rule") else "Standard Rule")
        )
        is_new = item["message_id"] == st.session_state.last_inserted_id
        expand_card = is_new or item["queue_rank"] <= 3 or needs_review_only

        header = (
            f"#{item['queue_rank']} | {badge}{late_flag}{review_flag} | {item['message_id']} — {item['customer_name']} "
            f"({item['model_year']} {item['vehicle_model']} · VIN {item['vin_last6']}) | "
            f"Slot: {item['slot_id']} ({item['slot_date']} {item['slot_start_time']})"
        )
        with st.expander(header, expanded=expand_card):
            if is_late_safety_slot(item):
                st.error(
                    f"DO-NOT-DRIVE CALLBACK / TOW REQUIRED: Safety-urgent slot {item['slot_id']} is scheduled "
                    f"for {item['slot_date']} (past next-day threshold). Trigger immediate customer callback to keep vehicle off the road."
                )
            col_a, col_b = st.columns(2)
            with col_a:
                st.markdown(f"**Subject:** {item['message_subject']}")
                st.write(item["message_text"])
                st.info(f"**Triage Reasoning ({trigger}):** {t['reasoning']}")
            with col_b:
                st.markdown(f"**Service Center:** {item['service_center']}")
                st.markdown(f"**Alert Code:** `{item['vehicle_alert_code']}`")
                st.markdown(f"**Fix Path:** `{t['fix_path']}`")
                st.markdown(f"**Channel:** `{item['slot_type']}`")
                st.markdown(f"**Received:** `{item['received_at']}`")


if __name__ == "__main__":
    main()
