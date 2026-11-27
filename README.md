# Morning Fault Queue

Strict Pydantic v2 schemas and validation guardrails for triaging driver fault messages and prioritizing service center slots.

## Prompt Used
> Initialize a new Python repository for the Morning Fault Queue. Create requirements.txt (including pydantic, openai, streamlit, and python-dotenv), a .gitignore file, and a models.py file containing strict Pydantic v2 models for fault message triage and service slot booking. In models.py, implement the following rules and schemas: 1. SafetyAlertCode & Constants: Define the 6 confirmed safety fault codes: ABS_w002, BRK_a001, BRK_w003, EPAS_a191, EPAS_w202, and ESP_w003. 2. FaultTriageResult (Pydantic BaseModel): message_id, urgency_tag, fix_path, triggered_by_alert_code, triggered_by_hidden_rule, reasoning. 3. Model Validation (@model_validator): Enforce consistency so that if triggered_by_alert_code or triggered_by_hidden_rule is True, urgency_tag must be "safety_urgent" and fix_path must be "stop_driving_and_tow". 4. ServiceSlotBooking (Pydantic BaseModel). Include clean type hints, docstrings, and an if __name__ == "__main__": test block.

## Change Made to Output
Added strict field-level constraints (`Field(min_length=1)` for string identifiers/reasoning and `Field(ge=1)` for `priority_rank`) and added a negative unit test in the `__main__` block verifying that a safety-triggered report tagged as `routine` raises a Pydantic `ValidationError`.
