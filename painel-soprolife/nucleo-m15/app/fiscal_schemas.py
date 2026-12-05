"""Closed fiscal inputs: technical configuration, never patient/clinical free text."""
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

Environment = Literal['mock', 'restricted', 'production']
# M70 — 'PASTORE' is the one partner flow with a fiscal model: the NFS-e is
# SoproLife's own share, taken from the partnership rule. PASTORE_A/B/SPLIT
# remain vocabulary only.
Flow = Literal['DIRECT', 'HOME', 'PASTORE', 'PASTORE_A', 'PASTORE_B', 'SPLIT', 'EEG']


class FiscalInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class TaxConfiguration(FiscalInput):
    national_service_code: str | None = Field(None, min_length=1, max_length=40)
    municipal_service_code: str | None = Field(None, min_length=1, max_length=40)
    service_list_item: str | None = Field(None, min_length=1, max_length=40)
    tax_rate: Decimal | None = Field(None, ge=0, le=100, max_digits=8, decimal_places=5)
    tax_regime: str | None = Field(None, min_length=1, max_length=40)
    withholding: bool | None = None
    enforceability: str | None = Field(None, min_length=1, max_length=40)
    incidence: str | None = Field(None, min_length=1, max_length=40)
    municipality: str | None = Field(None, min_length=1, max_length=40)
    ibs_cbs_treatment: str | None = Field(None, min_length=1, max_length=40)
    # These are explicit policy decisions, not runtime assumptions.
    amount_basis: Literal['financial_entry.valor',
                          'partnership.valor_recebido_por_exame'] | None = None
    competence_rule: Literal['service_date'] | None = None
    issuer: Literal['SOPROLIFE'] | None = None
    recipient: Literal['service_person'] | None = None
    own_revenue_confirmed: Literal[True] | None = None
    validation_reference: str | None = Field(None, min_length=1, max_length=100, pattern=r'^[A-Za-z0-9_.:-]+$')

    def missing_fields(self) -> list[str]:
        return sorted(key for key, value in self.model_dump().items()
                      if value is None and not key.startswith("eeg_"))


class EegTaxConfiguration(TaxConfiguration):
    # Só EEG: aprovação explícita do perfil de tributos compartilhado e dos
    # códigos do serviço EEG. Não contém emitente, credenciais ou certificado.
    eeg_national_configuration_id: str | None = Field(None, min_length=36, max_length=36)
    eeg_modalidades: list[str] | None = Field(None, min_length=1, max_length=20)
    eeg_nbs_code: str | None = Field(None, pattern=r"^(?:[0-9]{9})?$")



class PolicyCreate(FiscalInput):
    version: str = Field(min_length=1, max_length=60, pattern=r'^[A-Za-z0-9_.-]+$')
    environment: Environment
    flow: Flow
    service: Literal['spirometry', 'eeg'] = 'spirometry'
    effective_from: date
    effective_to: date
    validation_state: Literal['draft', 'validated'] = 'draft'
    configuration: TaxConfiguration | EegTaxConfiguration

    @model_validator(mode='after')
    def valid_policy(self):
        if self.effective_to < self.effective_from:
            raise ValueError('Vigência invertida.')
        if self.validation_state == 'validated' and self.configuration.missing_fields():
            raise ValueError('Política incompleta: ' + ', '.join(self.configuration.missing_fields()))
        if self.service == 'eeg':
            if self.flow != 'EEG':
                raise ValueError('Política EEG exige fluxo EEG.')
            if self.validation_state == 'validated' and (not isinstance(self.configuration, EegTaxConfiguration) or any(v is None for v in (
                    self.configuration.eeg_national_configuration_id,
                    self.configuration.eeg_modalidades, self.configuration.eeg_nbs_code))):
                raise ValueError('EEG exige classificação, modalidades e perfil tributário explicitamente validados.')
        elif self.flow == 'EEG':
            raise ValueError('Fluxo EEG exige serviço EEG.')
        return self


class PrepareRequest(FiscalInput):
    spirometry_exam_id: str = Field(min_length=36, max_length=36)


class GroupedPrepareRequest(FiscalInput):
    """M26.34 — vários exames e UM tomador escolhido, numa nota só.

    O limite superior existe para que um clique não componha um documento
    arbitrariamente grande: a conferência humana precisa caber numa tela, e a
    descrição do serviço num campo de 200 caracteres.
    """

    spirometry_exam_ids: list[str] = Field(min_length=2, max_length=12)
    recipient_person_id: str = Field(min_length=36, max_length=36)

    @model_validator(mode='after')
    def _ids_tecnicos_distintos(self):
        if len(set(self.spirometry_exam_ids)) != len(self.spirometry_exam_ids):
            raise ValueError('Exame repetido na composição.')
        for value in self.spirometry_exam_ids:
            if len(value) != 36:
                raise ValueError('Identificador de exame inválido.')
        return self


class GroupedRecipientChange(FiscalInput):
    recipient_person_id: str = Field(min_length=36, max_length=36)


class AccessKeyLookup(FiscalInput):
    chave: str = Field(min_length=50, max_length=53)


class DocumentSearch(FiscalInput):
    numero: str | None = Field(None, pattern=r"^[0-9]{1,13}$")
    chave: str | None = Field(None, min_length=50, max_length=53)
    paciente: str | None = Field(None, min_length=3, max_length=160)
    de: date | None = None
    ate: date | None = None
    cursor: UUID | None = None

    @model_validator(mode="after")
    def validate_filters(self):
        if not any((self.numero, self.chave, self.paciente, self.de, self.ate)):
            raise ValueError("Informe ao menos um filtro.")
        if self.de and self.ate and self.de > self.ate:
            raise ValueError("O início do período deve preceder o fim.")
        return self


class PortalObservation(FiscalInput):
    status: Literal['autorizada', 'indisponivel', 'nao_localizada', 'rejeicao_vinculada',
                    'rejeicao_dps', 'rejeicao_prestador', 'rejeicao_intermediario',
                    'cancelada', 'cancelada_deferida', 'cancelada_oficio', 'substituida']


class OperationRequest(FiscalInput):
    idempotency_key: str = Field(min_length=8, max_length=64, pattern=r'^[A-Za-z0-9_.:-]+$')


class BatchRequest(OperationRequest):
    document_ids: list[str] = Field(min_length=1, max_length=100)


class ProductionIssueConfirmation(OperationRequest):
    """M66 — the second click. Echoes back exactly what the modal showed; the
    server refuses unless every field still matches the facts."""
    preparation_id: str = Field(min_length=36, max_length=36)
    amount: str = Field(min_length=1, max_length=20, pattern=r'^\d+\.\d{2}$')
    confirmation: str = Field(min_length=1, max_length=80)
