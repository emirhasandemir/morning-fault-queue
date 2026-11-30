# Morning Fault Queue

Strict Pydantic v2 schemas and validation guardrails for triaging driver fault messages and prioritizing service center slots.

## Prompt Used
> Initialize a new Python repository for the Morning Fault Queue. Create requirements.txt (including pydantic, openai, streamlit, and python-dotenv), a .gitignore file, and a models.py file containing strict Pydantic v2 models for fault message triage and service slot booking. In models.py, implement the following rules and schemas: 1. SafetyAlertCode & Constants: Define the 6 confirmed safety fault codes: ABS_w002, BRK_a001, BRK_w003, EPAS_a191, EPAS_w202, and ESP_w003. 2. FaultTriageResult (Pydantic BaseModel): message_id, urgency_tag, fix_path, triggered_by_alert_code, triggered_by_hidden_rule, reasoning. 3. Model Validation (@model_validator): Enforce consistency so that if triggered_by_alert_code or triggered_by_hidden_rule is True, urgency_tag must be "safety_urgent" and fix_path must be "stop_driving_and_tow". 4. ServiceSlotBooking (Pydantic BaseModel). Include clean type hints, docstrings, and an if __name__ == "__main__": test block.

## Change Made to Output
Added strict field-level constraints (`Field(min_length=1)` for string identifiers/reasoning and `Field(ge=1)` for `priority_rank`) and added a negative unit test in the `__main__` block verifying that a safety-triggered report tagged as `routine` raises a Pydantic `ValidationError`.

## Batch Triage Run (300 Overnight Messages)

### Prompt Used
> Build a Python script named triage.py in this repository to classify all 300 overnight fault messages from "data/Overnight Fault Message Batch (16 November 2026).csv" (asserting that exactly 300 rows are loaded so any partial read fails immediately) using the Pydantic v2 schemas in models.py and a free model via the OpenRouter API. Load OPENROUTER_API_KEY (or OPENAI_API_KEY) from the local .env file using python-dotenv, and initialize the OpenAI client pointed at https://openrouter.ai. Iterate through all 300 messages and call the model at temperature=0.0 with a strict system prompt implementing these rules: tag as safety_urgent with fix_path stop_driving_and_tow whenever vehicle_alert_code is one of the 6 confirmed safety codes (ABS_w002, BRK_a001, BRK_w003, EPAS_a191, EPAS_w202, ESP_w003) OR when the text describes physical brake, steering, or vehicle control degradation regardless of a calm tone or NONE alert code; keep non-safety loud noises like wiper grinding in routine; and flag truncated or mid-sentence cut-off advisor notes conservatively for human review rather than guessing them as routine. Parse each response into FaultTriageResult to enforce the safety validator, include retry logic with backoff for API rate limits or validation failures, sort the final results with safety_urgent first, save all 300 validated results to data/triaged_fault_queue.json, and run the script to verify the results.
>
## Slot Scheduling & Safety Evaluation

### Idempotent Slot Booking (`book_slots.py`)
- Groups triaged messages by unique physical vehicle (`customer_name`, `vin_last6`, `vehicle_model`, `model_year`) to prevent double-booking while keeping repeat owners' different vehicles separate.
- Enforces code-level idempotency via a local SQLite state store (`processed_messages` and `booked_slots`).
- Prioritizes `P1_SAFETY` vehicles first and routes Monday bay overflow cases to Tuesday's earliest slots with an immediate do-not-drive callback flag.
- **Output:** [`data/booked_appointments.csv`](data/booked_appointments.csv) (299 unique vehicle appointments accounting for 300/300 messages).

### Safety Benchmark Report (`evaluate_safety.py`)
- Evaluates triage predictions against Hannah's 60 `hand_checked == TRUE` labels using `message_id` as the match key and `hand_checked_safety_fault` as ground truth.
- **Report:** [`data/safety_evaluation_report.md`](data/safety_evaluation_report.md)

### Execution Summary
- Verified exact 300-row dataset load from `data/Overnight Fault Message Batch (16 November 2026).csv`.
- Classified and validated all 300 records through `FaultTriageResult`: **103 `safety_urgent`**, **10 `soon`**, and **187 `routine`**.
- Saved the prioritized queue (sorted with `safety_urgent` first) to `data/triaged_fault_queue.json`.

## Slot Scheduling & Safety Evaluation

### Idempotent Slot Booking (`book_slots.py`)
- Groups triaged messages by unique physical vehicle (`customer_name`, `vin_last6`, `vehicle_model`, `model_year`) to prevent double-booking while keeping repeat owners' different vehicles separate.
- Enforces code-level idempotency via a local SQLite state store (`processed_messages` and `booked_slots`).
- Prioritizes `P1_SAFETY` vehicles first and routes Monday bay overflow cases to Tuesday's earliest slots with an immediate do-not-drive callback flag.
- **Output:** [`data/booked_appointments.csv`](data/booked_appointments.csv) (299 unique vehicle appointments accounting for 300/300 messages).

### Safety Benchmark Report (`evaluate_safety.py`)
- Evaluates triage predictions against Hannah's 60 `hand_checked == TRUE` labels using `message_id` as the match key and `hand_checked_safety_fault` as ground truth.
- **Report:** [`data/safety_evaluation_report.md`](data/safety_evaluation_report.md)

## Morning Fault Queue Streamlit App (`app.py`)

### Prompt Used
> Build a clean, operational Streamlit dashboard in `app.py` for the Morning Fault Queue that loads `data/triaged_fault_queue.json`, joins it with `data/booked_appointments.csv` on `message_id`, and uses the Pydantic v2 schemas in `models.py` and the idempotent `book_slot` wrapper in `book_slots.py`. Sort the queue strictly by: 1) urgency tier (`safety_urgent` -> `soon` -> `routine`), 2) active safety alert codes or immobilized/stranded vehicles ahead of calm-tone hidden-rule cases, and 3) chronological arrival (`received_at` ascending, oldest first) so angry tone never jumps the line. Display top KPI summary metrics (including a count of late `safety_urgent` slots scheduled past the next day and `Needs Review` items), add a sidebar `Needs Review` filter for calm-tone hidden-rule cases and cut-off advisor notes (verifying `MSG-10165` and `MSG-10170` surface there), flag any `safety_urgent` card whose slot is past the next day with a `DO-NOT-DRIVE CALLBACK / TOW REQUIRED` banner, and provide a live **Paste New Message** triage form that classifies incoming messages via `FaultTriageResult`, assigns an open slot via `book_slots.py`, and dynamically inserts the card into its rightful sorted queue rank.

### Key Features & Improvements
- **Interactive Dispatch & Booking Join:** Joins `data/triaged_fault_queue.json` with `data/booked_appointments.csv` on `message_id` and assigns open slots on the fly via `book_slots.py`.
- **Deterministic Tie-Breaking:** `safety_urgent` -> `soon` -> `routine`, sub-sorted by active alert/stranded status and oldest `received_at` first so angry tone never jumps the line.
- **`Needs Review` Filter:** Isolates calm-tone hidden physical safety rules (`triggered_by_hidden_rule == True`, such as `MSG-10165` and `MSG-10170`) and truncated/cut-off advisor notes for quick human verification.
- **Late Safety Slot Guardrail:** Compares each `safety_urgent` slot date against the dispatch window and flags any slot scheduled past the next day (`> 2026-11-17`) with a `DO-NOT-DRIVE CALLBACK / TOW REQUIRED` warning and top-level KPI counter.
- **Live Triage Box:** Validates newly pasted messages via `FaultTriageResult` (`models.py`) and dynamically inserts the card into its rightful sorted queue rank.

### Live Triage Verification (`MSG-10309`)
![MSG-10309 Safety Urgent Triage](data/msg_10309_safety_triage.png)
