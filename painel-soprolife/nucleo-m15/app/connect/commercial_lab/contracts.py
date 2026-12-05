from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from ...schemas import StrictModel
from ...services import funnel

Tenant = Literal["soprolife", "eeglife"]


class PatientSearch(StrictModel):
    term: str | None = Field(default=None, min_length=2, max_length=60)


class Command(StrictModel):
    key: UUID
    action: Literal["confirm", "open_lead", "sync_reply", "schedule", "reschedule", "cancel",
                    "waiting", "lost", "plan_recovery", "plan_followup", "approve"]
    person_id: UUID | None = None
    lead_id: UUID | None = None
    unit: str | None = None
    partner_id: UUID | None = None
    partner_unit_id: UUID | None = None
    when: AwareDatetime | None = None
    modality: str | None = Field(default=None, max_length=40)
    reason: str | None = None
    due: date | None = None
    task_id: UUID | None = None
    review: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def validate_action(self):
        required = {
            "confirm": {"person_id"}, "schedule": {"when"},
            "reschedule": {"when"}, "plan_followup": {"due"}, "approve": {"task_id", "review"},
        }.get(self.action, set())
        optional = {
            "open_lead": {"unit", "lead_id", "partner_id", "partner_unit_id"}, "schedule": {"modality"},
            "cancel": {"reason"}, "waiting": {"reason"}, "lost": {"reason"},
        }.get(self.action, set())
        supplied = self.model_fields_set - {"key", "action"}
        if not required <= supplied <= required | optional or any(
            getattr(self, name) is None for name in supplied
        ):
            raise ValueError("Campos incompatíveis com a ação.")
        if self.action == "open_lead" and (bool(self.lead_id) == bool(self.unit)
                or (self.lead_id and (self.partner_id or self.partner_unit_id))):
            raise ValueError("Selecione um lead existente ou a unidade do novo lead.")
        if self.unit is not None and self.unit not in funnel.UNITS:
            raise ValueError("Unidade inválida.")
        if self.reason is not None and self.reason not in funnel.REASONS:
            raise ValueError("Motivo inválido.")
        return self
