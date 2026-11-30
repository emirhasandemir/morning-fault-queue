# Safety Triage Evaluation Report (vs. Hannah's 60 Hand-Checked Messages)

## 1. Executive Summary & Core Metrics
- **Sample Integrity Check:** Matched **60 / 60** `hand_checked == TRUE` rows on `message_id` (0 unmatched IDs).
- **Safety Recall (Sensitivity — Primary KPI):** **96.7%** (`58 / 60` true safety faults caught).
- **Safety Precision:** **100.0%** (`58 / 58`).
- **Overall Accuracy:** **96.7%** (`58 / 60`).
- **F1 Score:** **98.3%**.

## 2. Confusion Matrix (2x2 Breakdown)

| Ground Truth (`hand_checked_safety_fault`) | Predicted `safety_urgent` | Predicted Non-Safety (`soon` / `routine`) | Total |
| :--- | :---: | :---: | :---: |
| **TRUE (Safety Fault)** | **58** (True Positive) | **2** (False Negative — Critical Miss) | **60** |
| **FALSE (Non-Safety)** | **0** (False Positive — Conservative Over-Flag) | **0** (True Negative) | **0** |
| **Total** | **58** | **2** | **60** |

## 3. Row-Level Disagreement Audit

### A. False Negatives (Hannah = `TRUE`, Model = Non-Safety)

| `message_id` | Alert Code | Subject | Hannah's Call | Model Tag | Model Reasoning |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `MSG-10165` | `NONE` | quick question about a noise | `TRUE` | `routine` | Grinding noise from front wheels while stopped at lights is described as a noise issue with no warning lights and no brake pedal degradation or pulling under braking described. |
| `MSG-10170` | `NONE` | steering a bit off | `TRUE` | `routine` | Gentle pull on a straight, flat road with hands off is not described as pulling under braking or heavy/stiff steering; no alert code or hidden safety symptom is present. |

### B. False Positives (Hannah = `FALSE`, Model = `safety_urgent`)
- **None (0 False Positives)** — No non-safety messages were over-flagged.

## 4. Downstream Scheduling Impact
- **Bay Routing Verification:** **58 / 58** True Positive safety vehicles in Hannah's sample were routed to `service_center_bay` in `data/booked_appointments.csv`.
- **Monday Overflow Protection:** Any True Positive safety vehicle scheduled after `2026-11-16` due to Monday bay capacity limits is flagged in `action_notes` for an immediate do-not-drive callback.
