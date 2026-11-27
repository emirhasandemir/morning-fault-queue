"""Pydantic v2 schemas and validation rules for the Morning Fault Queue."""

from typing import Literal, Set
from pydantic import BaseModel, Field, ValidationError, model_validator

SafetyAlertCode = Literal[
    "ABS_w002",
    "BRK_a001",
    "BRK_w003",
    "EPAS_a191",
    "EPAS_w202",
    "ESP_w003",
]

SAFETY_ALERT_CODES: Set[str] = {
    "ABS_w002",
    "BRK_a001",
    "BRK_w003",
    "EPAS_a191",
    "EPAS_w202",
    "ESP_w003",
}


class FaultTriageResult(BaseModel):
    """Structured triage output produced when evaluating a driver fault message."""

    message_id: str = Field(..., min_length=1, description="Unique identifier for the driver message.")
    urgency_tag: Literal["safety_urgent", "soon", "routine"] = Field(
        ..., description="Triage urgency classification."
    )
    fix_path: Literal[
        "stop_driving_and_tow",
        "book_same_day_service",
        "standard_queue_or_self_help",
    ] = Field(..., description="Recommended service action path.")
    triggered_by_alert_code: bool = Field(
        ...,
        description="True if vehicle_alert_code matches one of the 6 confirmed safety codes.",
    )
    triggered_by_hidden_rule: bool = Field(
        ...,
        description=(
            "True if vehicle_alert_code is NONE or non-safety, but text describes "
            "brake, steering, or control degradation regardless of calm tone."
        ),
    )
    reasoning: str = Field(
        ..., min_length=1, description="Brief explanation of why the tag and fix path were chosen."
    )

    @model_validator(mode="after")
    def enforce_safety_escalation(self) -> "FaultTriageResult":
        """Enforce safety_urgent and stop_driving_and_tow when any safety trigger is True."""
        if self.triggered_by_alert_code or self.triggered_by_hidden_rule:
            if self.urgency_tag != "safety_urgent":
                raise ValueError(
                    "urgency_tag must be 'safety_urgent' when triggered_by_alert_code "
                    "or triggered_by_hidden_rule is True."
                )
            if self.fix_path != "stop_driving_and_tow":
                raise ValueError(
                    "fix_path must be 'stop_driving_and_tow' when triggered_by_alert_code "
                    "or triggered_by_hidden_rule is True."
                )
        return self


class ServiceSlotBooking(BaseModel):
    """Prioritized service queue booking linked to a fault triage result."""

    triage_result: FaultTriageResult
    driver_name: str = Field(..., min_length=1)
    vehicle_model: str = Field(..., min_length=1)
    service_center: str = Field(..., min_length=1)
    priority_rank: int = Field(..., ge=1)
    assigned_slot: str = Field(..., min_length=1)


if __name__ == "__main__":
    # 1. Positive test: Calm tone, NONE alert code, soft-pedal symptom triggers hidden rule
    sample_triage = FaultTriageResult(
        message_id="MSG-10002",
        urgency_tag="safety_urgent",
        fix_path="stop_driving_and_tow",
        triggered_by_alert_code=False,
        triggered_by_hidden_rule=True,
        reasoning=(
            "Driver reports a soft, sinking brake pedal despite calm tone and NONE alert code; "
            "escalated via hidden physical safety rule."
        ),
    )
    assert sample_triage.urgency_tag == "safety_urgent"
    assert sample_triage.fix_path == "stop_driving_and_tow"

    # 2. Negative test: Ensure mismatched urgency_tag raises ValidationError when safety rule triggers
    try:
        FaultTriageResult(
            message_id="MSG-10003",
            urgency_tag="routine",
            fix_path="standard_queue_or_self_help",
            triggered_by_alert_code=False,
            triggered_by_hidden_rule=True,
            reasoning="Should fail validation because safety trigger is True.",
        )
        raise AssertionError("Expected ValidationError was not raised!")
    except ValidationError:
        pass

    booking = ServiceSlotBooking(
        triage_result=sample_triage,
        driver_name="Alex Mercer",
        vehicle_model="Model S",
        service_center="Istanbul Central Hub",
        priority_rank=1,
        assigned_slot="08:00 AM - Immediate Tow Bay",
    )
    print("All positive and negative validation tests passed successfully:")
    print(booking.model_dump_json(indent=2))
