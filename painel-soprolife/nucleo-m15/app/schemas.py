"""Schemas Pydantic de entrada — validação fail-closed (extra='forbid').

PCMSO saiu da operação ativa: nenhuma modalidade, funil ou origem PCMSO
existe na M15. Dados históricos permanecem apenas nas fontes legadas.
"""

from datetime import date, datetime
from decimal import Decimal
import re
import unicodedata
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from .finance_categories import CATEGORIA_CONSULTA as _CATEGORIA_CONSULTA
from .finance_categories import CATEGORIA_ESPIROMETRIA as _CATEGORIA_ESPIROMETRIA
from .finance_categories import CATEGORIA_REPASSE_MEDICO as _CATEGORIA_REPASSE_MEDICO
from .finance_categories import canonizar_categoria
from .normalize import contains_clinical_info, contains_pii_like

# Dinheiro: Decimal com 2 casas (quantização ROUND_HALF_UP na camada de
# serviço); percentual: Decimal 0..100. Nunca float.
Money = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
MoneyOrZero = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
Percent = Annotated[Decimal, Field(ge=0, le=100, max_digits=5, decimal_places=2)]

IdentificadorExternoOriginal = Annotated[str, StringConstraints(strip_whitespace=False, max_length=40)]

Modalidade = Literal["residencial", "cowork", "clinica_parceira", "indefinida"]
ModalidadeConsulta = Literal["teleconsulta", "residencial", "cowork", "clinica_parceira"]
ServicoInteresse = Literal["espirometria", "consulta", "ambos", "outro"]
EtapaLead = Literal[
    "novo", "em_contato", "agendado", "convertido", "perdido",
    "nao_respondeu", "aguardando_retomada",
]
StatusExame = Literal["Aguardando", "Realizado", "Laudo Liberado", "Cancelado", "Remarcado"]
StatusConsulta = Literal["Agendada", "Realizada", "Cancelada", "Remarcada", "Não compareceu"]
StatusEncaminhamento = Literal[
    "Recebido da clínica", "Aguardando contato", "Contato realizado", "Agendado",
    "Realizado", "Laudo enviado", "Cancelado", "Não compareceu",
    "Aguardando pagamento", "Concluído",
]
StatusPagamento = Literal["Recebido", "Pendente", "Parcial", "Cortesia", "Cancelado"]
FormaPagamento = Literal["Pix", "Dinheiro", "Cartão", "Outro"]
OrigemPreco = Literal["Tabela", "Promoção", "Parceria", "Negociação", "Cortesia"]
TipoRepasse = Literal["percentual", "fixo", "nenhum"]

# M32 — código IBGE (7 dígitos) do município onde o exame foi realizado.
# Sempre textual (nunca int, para preservar zero à esquerda se algum dia
# existir): mesma forma do TSCMun nacional que services/nfse_national já usa.
# String vazia é o sinal explícito de "limpar o campo" no PATCH — mesma
# convenção já usada por partner_id/partner_unit_id neste arquivo. Não é
# validado contra a lista de municípios suportados pelo caminho fiscal
# restrito: essa é uma decisão de negócio de services/nfse_national/
# service_location.py (fail-closed lá), não do formato de entrada aqui.
_MUNICIPIO_IBGE_RE = re.compile(r"^[0-9]{7}$")


def _validar_municipio_atendimento_ibge(v: str | None) -> str | None:
    if v is None or v == "":
        return v
    if not _MUNICIPIO_IBGE_RE.fullmatch(v):
        raise ValueError("município IBGE deve ter exatamente 7 dígitos.")
    return v


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TokenRequest(StrictModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=200)
    # M21 — "Manter conectado neste dispositivo". Ausente = sessão que morre
    # com o navegador (padrão conservador).
    manter_conectado: bool = False


# ------------------------------------------------------ administração (M15.3A)

PapelUsuario = Literal["admin", "gestor", "operacional", "leitura", "eeg_operador", "eeg_tecnico", "medical_eeg", "eeg_financeiro"]

_EMAIL_RE = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"

# Senha nunca trafega em URL nem aparece em log/auditoria — só em corpo POST.
SENHA_MIN = 10


class AdminUserCreate(StrictModel):
    email: str = Field(min_length=5, max_length=200, pattern=_EMAIL_RE)
    nome: str = Field(min_length=2, max_length=200)
    papel: PapelUsuario = "leitura"
    senha: str = Field(min_length=SENHA_MIN, max_length=200)

    @field_validator("email")
    @classmethod
    def _email_lower(cls, v: str) -> str:
        return v.lower()


class AdminUserUpdate(StrictModel):
    """Papel e estado — troca de senha tem endpoint próprio."""

    papel: PapelUsuario | None = None
    ativo: bool | None = None


class AdminPasswordReset(StrictModel):
    senha: str = Field(min_length=SENHA_MIN, max_length=200)


class ContactIn(StrictModel):
    tipo: Literal["whatsapp", "telefone", "email", "outro"]
    valor: str = Field(min_length=1, max_length=200)
    principal: bool = False


# M25.26 — `people.sexo` existe desde a M25.2 e é impresso no laudo, mas
# nenhum schema o aceitava e nenhuma rota o gravava: era coluna morta, e o
# laudo imprimia "não informado" para todo mundo, sem que houvesse qualquer
# forma de corrigir isso pela interface. Conjunto fechado — o laudo é
# documento médico, não campo de texto livre.
Sexo = Literal["feminino", "masculino", "outro"]


class PersonCreate(StrictModel):
    nome_completo: str = Field(min_length=2, max_length=300)
    # M25.18 — CFM 2.381/2024 pede CPF "quando houver". Opcional de verdade:
    # aceita máscara ou só dígitos, e a validação dos verificadores acontece
    # em `services/cpf.py` (única porta de entrada do valor).
    cpf: str | None = Field(default=None, max_length=20)
    data_nascimento: date | None = None
    sexo: Sexo | None = None
    observacao: str | None = Field(default=None, max_length=4000)
    contatos: list[ContactIn] = []
    consentimento_whatsapp: Literal["concedido", "revogado", "desconhecido"] | None = None
    # M68 — comprovante opaco devolvido por POST /pessoas/identificacao-assistida
    # quando o SERPRO confirmou CPF + nascimento. Só serve para registrar na
    # auditoria SE o nome veio confirmado e SE foi editado; nunca é gravado.
    identificacao_oficial: str | None = Field(default=None, max_length=200)


class PersonCpfLookup(StrictModel):
    """M68 — busca EXATA por CPF, sempre no corpo POST (nunca na URL)."""

    cpf: str = Field(min_length=1, max_length=20)


class IdentificacaoAssistidaIn(StrictModel):
    """M68 — par da Consulta CPF v3, no corpo POST (nunca na URL)."""

    cpf: str = Field(min_length=1, max_length=20)
    data_nascimento: date


class PersonUpdate(StrictModel):
    nome_completo: str | None = Field(default=None, min_length=2, max_length=300)
    # String vazia DESVINCULA o CPF; ausente significa "não mexa".
    cpf: str | None = Field(default=None, max_length=20)
    data_nascimento: date | None = None
    sexo: Sexo | None = None
    status: Literal["ativo", "inativo"] | None = None
    nao_contatar: bool | None = None
    observacao: str | None = Field(default=None, max_length=4000)


class PatientRegistrationUpdate(StrictModel):
    """Campos administrativos seguros; IDs e conteúdo clínico não entram."""

    nome_completo: str | None = Field(default=None, min_length=2, max_length=300)
    telefone: str | None = Field(default=None, max_length=200)
    email: str | None = Field(default=None, max_length=200, pattern=_EMAIL_RE)
    data_nascimento: date | None = None
    sexo: Sexo | None = None

    @field_validator("email")
    @classmethod
    def _registration_email_lower(cls, v: str | None) -> str | None:
        return v.lower() if v else v


class ConsentIn(StrictModel):
    canal: Literal["whatsapp", "telefone", "email"]
    status: Literal["concedido", "revogado", "desconhecido"]
    origem: str | None = Field(default=None, max_length=120)
    observacao: str | None = Field(default=None, max_length=2000)


RelationshipType = Literal[
    "mother", "father", "legal_guardian", "grandparent", "other"
]


class PersonRelationshipCreate(StrictModel):
    guardian_person_id: str = Field(min_length=36, max_length=36)
    relationship_type: RelationshipType
    is_legal_guardian: bool = False
    active: bool = True


# M26.33 — relação do DESTINATÁRIO com o PACIENTE. Sem `legal_guardian`:
# representação legal pertence a `PersonRelationshipCreate`, com evidência.
ResultDeliveryRelationshipType = Literal[
    "daughter", "son", "spouse", "parent", "sibling", "other"
]


class ResultDeliveryAuthorizationCreate(StrictModel):
    recipient_person_id: str = Field(min_length=36, max_length=36)
    relationship_type: ResultDeliveryRelationshipType
    active: bool = True


class ResultDeliveryAuthorizationDeactivate(StrictModel):
    reason_code: Literal[
        "authorization_withdrawn", "superseded", "administrative_correction"
    ]


class PersonRelationshipDeactivate(StrictModel):
    reason_code: Literal[
        "relationship_ended", "superseded", "administrative_correction"
    ]


class LeadCreate(StrictModel):
    person_id: str
    origem: str | None = Field(default=None, max_length=120)
    canal_entrada: str | None = Field(default=None, max_length=60)
    servico_interesse: ServicoInteresse | None = None
    modalidade: Modalidade | None = None
    etapa: EtapaLead = "novo"
    data_primeiro_contato: str | None = Field(default=None, max_length=40)
    data_retomada_manual: date | None = None
    responsavel: str | None = Field(default=None, max_length=120)
    observacao: str | None = Field(default=None, max_length=4000)


class LeadUpdate(StrictModel):
    etapa: EtapaLead | None = None
    modalidade: Modalidade | None = None
    data_retomada_manual: date | None = None
    responsavel: str | None = Field(default=None, max_length=120)
    observacao: str | None = Field(default=None, max_length=4000)


PosicaoRealizacao = Literal[
    "sentada", "decubito_dorsal", "em_pe", "outra", "nao_informada"
]


class MedicoSolicitante(StrictModel):
    """Médico que pediu o exame. Opcional; CRM só acompanha um nome."""

    medico_solicitante_nome: str | None = Field(default=None, max_length=120)
    medico_solicitante_crm: str | None = Field(default=None, max_length=20)

    @field_validator("medico_solicitante_nome", "medico_solicitante_crm")
    @classmethod
    def _limpar_medico_solicitante(cls, v: str | None) -> str | None:
        limpo = " ".join((v or "").split())
        if any(unicodedata.category(c) == "Cc" for c in limpo):
            raise ValueError("Médico solicitante contém caractere inválido.")
        return limpo or None

    @field_validator("medico_solicitante_crm")
    @classmethod
    def _crm_solicitante(cls, v: str | None) -> str | None:
        # Como está no pedido: "5240927-9", "52.40927-9", "12345/RJ". O
        # prefixo "CRM" é do laudo e não entra no valor.
        if v is not None and not re.fullmatch(
            r"[0-9][0-9.\-]*(?: ?[/\-]? ?[A-Za-z]{2})?", v
        ):
            raise ValueError("CRM do solicitante inválido. Informe só o número, ex.: 12345-6.")
        return v

    @model_validator(mode="after")
    def _crm_exige_nome(self):
        if self.medico_solicitante_crm and not self.medico_solicitante_nome:
            raise ValueError("Informe o nome do médico solicitante junto do CRM.")
        return self


class ExamCreate(MedicoSolicitante):
    lead_id: str | None = None
    continuar_sem_rastreamento: bool = False
    person_id: str
    data_exame: str | None = Field(default=None, max_length=40)
    modalidade: Literal["residencial", "cowork", "clinica_parceira"] | None = None
    local_atendimento: str | None = Field(default=None, max_length=200)
    partner_id: str | None = None
    partner_unit_id: str | None = None
    status: StatusExame = "Aguardando"
    broncodilatador: bool | None = None
    origem: str | None = Field(default=None, max_length=120)
    responsavel: str | None = Field(default=None, max_length=120)
    idempotency_key: str | None = Field(default=None, min_length=4, max_length=64)
    observacao: str | None = Field(default=None, max_length=4000)
    # M32 — município (IBGE, 7 dígitos) onde o exame foi FISICAMENTE
    # realizado. Nunca inferido de local_atendimento/parceiro/paciente — ver
    # SpirometryExam.municipio_atendimento_ibge (M31) e
    # services/nfse_national/service_location.py.
    municipio_atendimento_ibge: str | None = Field(default=None, max_length=7)
    # Equipamento/fonte estruturada da manobra. Opcional (NULL = não
    # informado). Só `MIR_SPIROBANK_SMART_II` faz o laudo imprimir a
    # observação técnica de FET — ver SpirometryExam.equipamento_fonte.
    equipamento_fonte: (
        Literal["MIR_SPIROBANK_SMART_II", "KOKO", "OUTRO"] | None
    ) = None
    # LIFE-SPIROMETRY-MULTI-EXAM-01 — posição da manobra; ausente = não
    # informada (nunca presumida). Ver models.POSICAO_REALIZACAO_ROTULOS.
    posicao_realizacao: PosicaoRealizacao | None = None
    # Identificador do paciente como o equipamento o recebeu (ex.: CPF + "-").
    # Preservado; nunca vira CPF cadastral. Ver services/spirometry_external_id.
    identificador_externo_original: IdentificadorExternoOriginal | None = None
    confirmar_vinculo_identificador: bool = False

    @field_validator("municipio_atendimento_ibge")
    @classmethod
    def _check_municipio_atendimento_ibge(cls, v: str | None) -> str | None:
        return _validar_municipio_atendimento_ibge(v)


class ExamUpdate(StrictModel):
    status: StatusExame | None = None
    data_exame: str | None = Field(default=None, max_length=40)
    broncodilatador: bool | None = None
    responsavel: str | None = Field(default=None, max_length=120)
    observacao: str | None = Field(default=None, max_length=4000)
    # M25.17 — local de realização editável.
    #
    # A M25.17 fez o laudo DERIVAR origem e unidade destes campos, em vez de
    # perguntá-los ao operador. Isso só é honesto se existir onde corrigi-los:
    # 13 dos 18 exames em produção vieram de importação sem `modalidade`, e
    # sem esta edição a mensagem "corrija o cadastro do atendimento" apontaria
    # para uma tela que não existe.
    #
    # `partner_unit_id` aceita string vazia para DESVINCULAR — distinguir
    # "não mexa" (ausente) de "remova" (vazio) é necessário para desfazer um
    # vínculo errado.
    modalidade: Literal["residencial", "cowork", "clinica_parceira"] | None = None
    partner_id: str | None = None
    partner_unit_id: str | None = None
    # M32 — ausente = não mexe (preserva o valor gravado); "" explícito
    # desvincula (mesma convenção de partner_id/partner_unit_id acima); um
    # código de 7 dígitos válido grava o novo município.
    municipio_atendimento_ibge: str | None = Field(default=None, max_length=7)
    # M26.36 — ausente = não mexe; `true` declara reteste de controle sem
    # cobrança (não remunera repasse médico); `false` desfaz a declaração.
    reteste_sem_cobranca: bool | None = None
    # Equipamento/fonte estruturada. Ausente = não mexe (preserva o gravado).
    # É por aqui que o operador INFORMA o aparelho no recebimento de um exame
    # cadastrado sem ele. Só `MIR_SPIROBANK_SMART_II` dispara a observação de FET.
    equipamento_fonte: (
        Literal["MIR_SPIROBANK_SMART_II", "KOKO", "OUTRO"] | None
    ) = None
    # Ausente = não mexe.
    posicao_realizacao: PosicaoRealizacao | None = None

    @field_validator("municipio_atendimento_ibge")
    @classmethod
    def _check_municipio_atendimento_ibge(cls, v: str | None) -> str | None:
        return _validar_municipio_atendimento_ibge(v)


class ConsultationCreate(StrictModel):
    person_id: str
    data_consulta: str | None = Field(default=None, max_length=40)
    modalidade: ModalidadeConsulta | None = None
    profissional: str | None = Field(default=None, max_length=200)
    status: StatusConsulta = "Agendada"
    origem: str | None = Field(default=None, max_length=120)
    responsavel: str | None = Field(default=None, max_length=120)
    idempotency_key: str | None = Field(default=None, min_length=4, max_length=64)
    observacao: str | None = Field(default=None, max_length=4000)


class ConsultationUpdate(StrictModel):
    status: StatusConsulta | None = None
    data_consulta: str | None = Field(default=None, max_length=40)
    profissional: str | None = Field(default=None, max_length=200)
    observacao: str | None = Field(default=None, max_length=4000)


class PartnerCreate(StrictModel):
    nome: str = Field(min_length=2, max_length=200)
    tipo: Literal["clinica", "consultorio", "outro"] = "clinica"
    status: Literal["prospecto", "em_negociacao", "ativa", "pausada", "encerrada"] = "prospecto"
    cidade: str | None = Field(default=None, max_length=120)
    observacao: str | None = Field(default=None, max_length=4000)


class PartnerUpdate(StrictModel):
    nome: str | None = Field(default=None, min_length=2, max_length=200)
    tipo: Literal["clinica", "consultorio", "outro"] | None = None
    status: Literal["prospecto", "em_negociacao", "ativa", "pausada", "encerrada"] | None = None
    cidade: str | None = Field(default=None, max_length=120)
    observacao: str | None = Field(default=None, max_length=4000)


class PartnerUnitCreate(StrictModel):
    partner_id: str
    nome: str = Field(min_length=1, max_length=200)
    bairro: str | None = Field(default=None, max_length=120)
    cidade: str | None = Field(default=None, max_length=120)
    observacao: str | None = Field(default=None, max_length=2000)


class PartnerUnitUpdate(StrictModel):
    nome: str | None = Field(default=None, min_length=1, max_length=200)
    bairro: str | None = Field(default=None, max_length=120)
    cidade: str | None = Field(default=None, max_length=120)
    ativo: bool | None = None
    observacao: str | None = Field(default=None, max_length=2000)


class PartnerContactCreate(StrictModel):
    partner_id: str
    partner_unit_id: str | None = None
    nome: str = Field(min_length=2, max_length=200)
    cargo: str | None = Field(default=None, max_length=120)
    telefone: str | None = Field(default=None, max_length=40)
    email: str | None = Field(default=None, max_length=200)
    principal: bool = False
    observacao: str | None = Field(default=None, max_length=2000)


class PartnerContactUpdate(StrictModel):
    partner_unit_id: str | None = None
    nome: str | None = Field(default=None, min_length=2, max_length=200)
    cargo: str | None = Field(default=None, max_length=120)
    telefone: str | None = Field(default=None, max_length=40)
    email: str | None = Field(default=None, max_length=200)
    principal: bool | None = None
    ativo: bool | None = None
    observacao: str | None = Field(default=None, max_length=2000)


class PartnershipCreate(StrictModel):
    partner_id: str
    status: Literal["em_negociacao", "ativa", "pausada", "encerrada"] = "em_negociacao"
    data_inicio: str | None = Field(default=None, max_length=40)
    modelo_repasse: Literal["percentual", "fixo", "nenhum", "indefinido"] = "indefinido"
    percentual_repasse: Percent | None = None
    valor_repasse_fixo: MoneyOrZero | None = None
    responsavel_soprolife: str | None = Field(default=None, max_length=120)
    responsavel_followup: Literal["soprolife", "parceiro"] = "soprolife"
    observacao: str | None = Field(default=None, max_length=4000)


class PartnershipUpdate(StrictModel):
    """Atualização de parceria — papel gestor/admin (repasses são sensíveis)."""

    status: Literal["em_negociacao", "ativa", "pausada", "encerrada"] | None = None
    data_inicio: str | None = Field(default=None, max_length=40)
    modelo_repasse: Literal["percentual", "fixo", "nenhum", "indefinido"] | None = None
    percentual_repasse: Percent | None = None
    valor_repasse_fixo: MoneyOrZero | None = None
    responsavel_soprolife: str | None = Field(default=None, max_length=120)
    responsavel_followup: Literal["soprolife", "parceiro"] | None = None
    observacao: str | None = Field(default=None, max_length=4000)


class ReferralCreate(StrictModel):
    """Criação operacional do encaminhamento — SEM campos financeiros.

    Valores, repasses e recebimentos entram por ReferralFinanceUpdate,
    protegido pelo papel gestor.
    """

    person_id: str
    partner_id: str
    partner_unit_id: str | None = None
    partner_contact_id: str | None = None
    data_encaminhamento: str | None = Field(default=None, max_length=40)
    servico_solicitado: Literal["espirometria", "consulta", "ambos", "outro"] | None = None
    data_agendada: date | None = None
    status: StatusEncaminhamento = "Recebido da clínica"
    responsavel_soprolife: str | None = Field(default=None, max_length=120)
    observacao_operacional: str | None = Field(default=None, max_length=4000)
    autorizacao_contato_soprolife: bool | None = None
    responsavel_followup: Literal["soprolife", "parceiro"] = "soprolife"


class ReferralUpdate(StrictModel):
    """Atualização operacional — SEM campos financeiros."""

    status: StatusEncaminhamento | None = None
    partner_unit_id: str | None = None
    partner_contact_id: str | None = None
    data_agendada: date | None = None
    data_realizacao: date | None = None
    spirometry_exam_id: str | None = None
    consultation_id: str | None = None
    laudo_enviado: bool | None = None
    data_envio_laudo: date | None = None
    responsavel_soprolife: str | None = Field(default=None, max_length=120)
    observacao_operacional: str | None = Field(default=None, max_length=4000)
    autorizacao_contato_soprolife: bool | None = None
    responsavel_followup: Literal["soprolife", "parceiro"] | None = None
    proximo_followup: date | None = None


class ReferralFinanceUpdate(StrictModel):
    """Campos financeiros do encaminhamento — exclusivo de gestor/admin."""

    financial_entry_id: str | None = None
    valor_cobrado: MoneyOrZero | None = None
    valor_recebido: MoneyOrZero | None = None
    tipo_repasse: TipoRepasse | None = None
    valor_repasse: MoneyOrZero | None = None
    percentual_repasse: Percent | None = None
    status_repasse: Literal["previsto", "aguardando", "pago", "cancelado"] | None = None


class InteractionCreate(StrictModel):
    person_id: str
    canal: Literal["whatsapp", "telefone", "email", "presencial", "outro"]
    direcao: Literal["enviado", "recebido"] = "enviado"
    resumo: str | None = Field(default=None, max_length=4000)
    resultado: str | None = Field(default=None, max_length=60)
    followup_id: str | None = None


class FollowupCreate(StrictModel):
    # ``person_id`` é o alias legado do paciente. Clientes novos devem enviar
    # ``patient_person_id`` e podem apontar o contato para o responsável.
    person_id: str | None = None
    patient_person_id: str | None = None
    contact_person_id: str | None = None
    tipo: Literal["manual", "lead_sem_atendimento"] = "manual"
    due_date: date | None = None
    responsavel: str | None = Field(default=None, max_length=120)
    observacao: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _validate_patient(self):
        if self.person_id is None and self.patient_person_id is None:
            raise ValueError("patient_person_id é obrigatório")
        if (
            self.person_id is not None
            and self.patient_person_id is not None
            and self.person_id != self.patient_person_id
        ):
            raise ValueError("person_id e patient_person_id divergem")
        return self

    @property
    def resolved_patient_person_id(self) -> str:
        return self.patient_person_id or self.person_id  # type: ignore[return-value]


class FollowupComplete(StrictModel):
    resultado: str | None = Field(default=None, max_length=120)
    observacao: str | None = Field(default=None, max_length=2000)


class FollowupRetry(StrictModel):
    nova_data: date
    observacao: str | None = Field(default=None, max_length=2000)


class WhatsAppConfirm(StrictModel):
    """Registro de interação APÓS confirmação humana do envio manual."""

    resumo: str | None = Field(default=None, max_length=2000)
    resultado: Literal["enviado", "sem_resposta", "respondeu", "numero_invalido"] = "enviado"


_FINANCE_PII_MSG = (
    "Payload financeiro não pode conter nome, telefone, CPF, e-mail ou dado clínico."
)


def _reject_finance_pii(v: str | None) -> str | None:
    if v and (contains_pii_like(v) or contains_clinical_info(v)):
        raise ValueError(_FINANCE_PII_MSG)
    return v


def _normalize_finance_category(v):
    """Normaliza ANTES dos limites e do detector de PII.

    Assim caracteres invisíveis/NFKC não escondem telefone, CPF ou outro dado
    que o validador precisa enxergar, e o max_length é aplicado à forma que
    realmente seria persistida.
    """
    if v is not None and not isinstance(v, str):
        return v  # o validador de tipo do Pydantic produz o 422 apropriado
    return canonizar_categoria(v)


class FinancialEntryCreate(StrictModel):
    """Financeiro é separado dos dados pessoais: só IDs técnicos.

    extra='forbid' já rejeita chaves como nome/telefone/cpf; os validadores
    abaixo bloqueiam PII e informação clínica em texto livre (fail-closed,
    deliberadamente conservador: qualquer coisa parecida com identificação
    pessoal é recusada).
    """

    tipo: Literal["receita", "despesa", "repasse"]
    categoria: str | None = Field(default=None, max_length=60)
    descricao: str | None = Field(default=None, max_length=300)
    valor: Money
    moeda: Literal["BRL"] = "BRL"
    data_competencia: str | None = Field(default=None, max_length=40)
    data_recebimento: date | None = None
    status: StatusPagamento = "Pendente"
    forma_pagamento: FormaPagamento | None = None
    origem_preco: OrigemPreco | None = None
    spirometry_exam_id: str | None = None
    consultation_id: str | None = None
    partner_referral_id: str | None = None
    idempotency_key: str | None = Field(default=None, min_length=4, max_length=64)

    _categoria_canonica = field_validator("categoria", mode="before")(
        _normalize_finance_category
    )
    _no_pii = field_validator("categoria", "descricao")(_reject_finance_pii)


class FinancialEntryUpdate(StrictModel):
    """Atualização do lançamento — gestor/admin.

    `valor` e `tipo` são imutáveis de propósito: correção de valor é um novo
    lançamento (trilha íntegra), nunca uma edição silenciosa.
    """

    categoria: str | None = Field(default=None, max_length=60)
    descricao: str | None = Field(default=None, max_length=300)
    status: StatusPagamento | None = None
    data_recebimento: date | None = None
    forma_pagamento: FormaPagamento | None = None
    origem_preco: OrigemPreco | None = None

    _categoria_canonica = field_validator("categoria", mode="before")(
        _normalize_finance_category
    )
    _no_pii = field_validator("categoria", "descricao")(_reject_finance_pii)


class ConciliacaoItemCreate(StrictModel):
    """Um item da conciliação de exames extra-Pastore — R$ evidenciado."""

    spirometry_exam_id: str
    valor: Money
    status: StatusPagamento = "Recebido"
    data_recebimento: date | None = None
    forma_pagamento: FormaPagamento | None = None
    origem_preco: OrigemPreco | None = None
    descricao: str | None = Field(default=None, max_length=300)

    _no_pii = field_validator("descricao")(_reject_finance_pii)


# ------------------------------------------------- atendimento único (M20)

TipoAtendimento = Literal[
    "espirometria_soprolife",
    "espirometria_pastore",
    "espirometria_maclin",
    "espirometria_alergocare",
    "consulta_soprolife",
    "espirometria_consulta_soprolife",
]

TIPOS_COM_ESPIROMETRIA = (
    "espirometria_soprolife",
    "espirometria_pastore",
    "espirometria_maclin",
    "espirometria_alergocare",
    "espirometria_consulta_soprolife",
)
TIPOS_COM_CONSULTA = ("consulta_soprolife", "espirometria_consulta_soprolife")
# Pastore só se aplica quando o tipo é explicitamente Espirometria Pastore.
TIPO_PASTORE = "espirometria_pastore"

# Categorias da receita PRÓPRIA de um exame/consulta (o lançamento que o
# atendimento cria sozinho). Compartilhadas entre attendances.py (quem cria)
# e finance.py (quem bloqueia duplicata manual da mesma receita — M23.1)
# para as duas nunca divergirem por um literal digitado diferente.
#
# M23.1 (correção da revisão crítica): a definição mora em
# app/finance_categories.py junto do contrato de normalização; aqui só
# reexportamos para não quebrar quem já importava de schemas.
CATEGORIA_ESPIROMETRIA = _CATEGORIA_ESPIROMETRIA
CATEGORIA_CONSULTA = _CATEGORIA_CONSULTA
CATEGORIA_REPASSE_MEDICO = _CATEGORIA_REPASSE_MEDICO


class AtendimentoEspirometria(MedicoSolicitante):
    lead_id: str | None = None
    continuar_sem_rastreamento: bool = False
    parceria_comercial: str | None = Field(default=None, min_length=1, max_length=40)
    recebido_por: Literal["soprolife", "parceiro", "dividido"] | None = None
    data_exame: str = Field(min_length=4, max_length=40)
    status: StatusExame = "Realizado"
    broncodilatador: bool | None = None
    modalidade: Literal["residencial", "cowork", "clinica_parceira"] | None = None
    local_atendimento: str | None = Field(default=None, max_length=200)
    partner_id: str | None = None
    partner_unit_id: str | None = None
    origem: str | None = Field(default=None, max_length=120)
    responsavel: str | None = Field(default=None, max_length=120)
    observacao: str | None = Field(default=None, max_length=4000)
    # Acompanhamento explícito; sem isto vale a regra vigente do exame.
    proximo_followup: date | None = None
    # M32 — município (IBGE, 7 dígitos) onde o exame foi realizado.
    municipio_atendimento_ibge: str | None = Field(default=None, max_length=7)
    # Equipamento/fonte estruturada da manobra. Opcional (NULL = não
    # informado); só `MIR_SPIROBANK_SMART_II` dispara a observação de FET.
    equipamento_fonte: (
        Literal["MIR_SPIROBANK_SMART_II", "KOKO", "OUTRO"] | None
    ) = None
    # LIFE-SPIROMETRY-MULTI-EXAM-01 — posição da manobra; ausente = não
    # informada (nunca presumida). Ver models.POSICAO_REALIZACAO_ROTULOS.
    posicao_realizacao: PosicaoRealizacao | None = None
    # Identificador do paciente como o equipamento o recebeu (ex.: CPF + "-").
    # Preservado; nunca vira CPF cadastral. Ver services/spirometry_external_id.
    identificador_externo_original: IdentificadorExternoOriginal | None = None
    confirmar_vinculo_identificador: bool = False
    # M26.36 no próprio lançamento: reteste de controle não tem cobrança —
    # recusa financeiro de espirometria no mesmo atendimento.
    reteste_sem_cobranca: bool = False

    @field_validator("municipio_atendimento_ibge")
    @classmethod
    def _check_municipio_atendimento_ibge(cls, v: str | None) -> str | None:
        return _validar_municipio_atendimento_ibge(v)


class AtendimentoConsulta(StrictModel):
    """Consulta SoproLife. Retorno NUNCA é assumido — precisa ser escolhido."""

    data_consulta: str = Field(min_length=4, max_length=40)
    status: StatusConsulta = "Realizada"
    modalidade: ModalidadeConsulta | None = None
    profissional: str | None = Field(default=None, max_length=200)
    origem: str | None = Field(default=None, max_length=120)
    responsavel: str | None = Field(default=None, max_length=120)
    observacao: str | None = Field(default=None, max_length=4000)
    retorno: Literal["sem_retorno", "data", "intervalo_meses"] = "sem_retorno"
    retorno_data: date | None = None
    retorno_intervalo_meses: int | None = Field(default=None, ge=1, le=60)

    @model_validator(mode="after")
    def _retorno_coerente(self):
        if self.retorno == "data" and self.retorno_data is None:
            raise ValueError("retorno='data' exige retorno_data.")
        if self.retorno == "intervalo_meses" and self.retorno_intervalo_meses is None:
            raise ValueError("retorno='intervalo_meses' exige retorno_intervalo_meses.")
        if self.retorno == "sem_retorno" and (
            self.retorno_data is not None or self.retorno_intervalo_meses is not None
        ):
            raise ValueError("retorno='sem_retorno' não aceita data nem intervalo.")
        return self


class AtendimentoFinanceiroExame(StrictModel):
    """Componente financeiro da espirometria — valor sempre explícito."""

    valor: Money
    status: StatusPagamento = "Recebido"
    data_competencia: str | None = Field(default=None, max_length=40)
    data_recebimento: date | None = None
    forma_pagamento: FormaPagamento | None = None
    origem_preco: OrigemPreco | None = None


class AtendimentoFinanceiroConsulta(StrictModel):
    """Componente financeiro da consulta — receita BRUTA da SoproLife.

    O repasse ao médico é obrigação separada e auditável à parte: nunca
    reduz nem substitui a receita bruta. Um repasse de 100% continua sendo
    repasse — a receita bruta permanece dentro do controle da SoproLife.
    """

    valor_bruto: Money
    status: StatusPagamento = "Recebido"
    data_competencia: str | None = Field(default=None, max_length=40)
    data_recebimento: date | None = None
    forma_pagamento: FormaPagamento | None = None
    origem_preco: OrigemPreco | None = None
    # Regra de repasse: percentual determinístico OU valor explícito.
    repasse_medico_percentual: Percent | None = None
    repasse_medico_valor: Money | None = None
    repasse_medico_status: StatusPagamento = "Pendente"

    @model_validator(mode="after")
    def _repasse_coerente(self):
        if (
            self.repasse_medico_percentual is not None
            and self.repasse_medico_valor is not None
        ):
            raise ValueError(
                "Informe o repasse por percentual OU por valor, nunca os dois."
            )
        if (
            self.repasse_medico_valor is not None
            and self.repasse_medico_valor > self.valor_bruto
        ):
            raise ValueError("Repasse ao médico não pode exceder a receita bruta.")
        return self


class AtendimentoFinanceiro(StrictModel):
    espirometria: AtendimentoFinanceiroExame | None = None
    consulta: AtendimentoFinanceiroConsulta | None = None


class _AtendimentoBlocos(StrictModel):
    """Tipo + blocos do atendimento, sem dizer de onde vem o paciente.

    M25.26 — a coerência entre tipo e blocos é a MESMA para o paciente já
    cadastrado e para o paciente criado junto. Ela mora aqui uma vez só: se
    cada fluxo tivesse a sua cópia, um dia um deles aceitaria a combinação que
    o outro recusa, e o Pastore é justamente onde isso custaria caro.
    """

    tipo: TipoAtendimento
    espirometria: AtendimentoEspirometria | None = None
    consulta: AtendimentoConsulta | None = None
    financeiro: AtendimentoFinanceiro | None = None
    idempotency_key: str | None = Field(default=None, min_length=4, max_length=64)

    @model_validator(mode="after")
    def _blocos_coerentes(self):
        precisa_exame = self.tipo in TIPOS_COM_ESPIROMETRIA
        precisa_consulta = self.tipo in TIPOS_COM_CONSULTA
        if precisa_exame and self.espirometria is None:
            raise ValueError(f"O tipo '{self.tipo}' exige o bloco 'espirometria'.")
        if not precisa_exame and self.espirometria is not None:
            raise ValueError(f"O tipo '{self.tipo}' não aceita o bloco 'espirometria'.")
        if precisa_consulta and self.consulta is None:
            raise ValueError(f"O tipo '{self.tipo}' exige o bloco 'consulta'.")
        if not precisa_consulta and self.consulta is not None:
            raise ValueError(f"O tipo '{self.tipo}' não aceita o bloco 'consulta'.")

        exame = self.espirometria
        parceria_do_tipo = {
            "espirometria_maclin": "maclin",
            "espirometria_alergocare": "alergocare",
        }.get(self.tipo)
        if exame and parceria_do_tipo:
            if exame.parceria_comercial not in (None, parceria_do_tipo):
                raise ValueError("Parceria comercial diverge do tipo de atendimento.")
            exame.parceria_comercial = parceria_do_tipo
        if exame and exame.parceria_comercial:
            if not exame.recebido_por:
                raise ValueError("Informe quem recebeu do paciente: SoproLife, parceiro ou pagamento dividido.")
            if self.tipo == TIPO_PASTORE:
                raise ValueError("Partilha comercial não pode ser combinada com Pastore.")
            if not self.financeiro or not self.financeiro.espirometria:
                raise ValueError("Novo atendimento de parceria exige o valor bruto do exame.")
        if self.tipo == TIPO_PASTORE:
            if not (exame and exame.partner_id):
                raise ValueError("Espirometria Pastore exige o parceiro.")
            if not exame.partner_unit_id:
                raise ValueError("Espirometria Pastore exige a unidade operacional.")
            if self.financeiro is not None:
                raise ValueError(
                    "Espirometria Pastore não aceita pagamento direto do paciente."
                )
        elif exame is not None and not exame.parceria_comercial and (exame.partner_id or exame.partner_unit_id):
            # Atendimento SoproLife (inclusive o combinado) NUNCA é Pastore.
            raise ValueError(
                "Atendimento SoproLife não aceita parceiro/unidade — "
                "use o tipo 'espirometria_pastore'."
            )

        fin = self.financeiro
        if fin is not None:
            if fin.espirometria is not None and not precisa_exame:
                raise ValueError("Financeiro de espirometria sem espirometria no tipo.")
            if fin.consulta is not None and not precisa_consulta:
                raise ValueError("Financeiro de consulta sem consulta no tipo.")
        return self


class AtendimentoCreate(_AtendimentoBlocos):
    """Fluxo único de novo atendimento (M20) — paciente JÁ cadastrado."""

    person_id: str


class AtendimentoNovoPacienteCreate(_AtendimentoBlocos):
    """M25.26 — paciente novo e atendimento numa ÚNICA operação atômica.

    Antes desta missão a Central fazia `POST /pessoas` e, só depois de a
    pessoa existir, `POST /atendimentos`. Se o segundo falhasse — validação do
    exame, rede, F5 —, o paciente ficava criado sozinho, e o operador
    tipicamente tentava de novo do zero e criava o mesmo paciente outra vez.

    `confirmar_duplicado` é o registro explícito da decisão humana: sem ele,
    encontrar candidato semelhante devolve 409 com a lista de candidatos, e
    quem opera escolhe entre usar o existente ou criar assim mesmo. Fusão
    automática continua não existindo em lugar nenhum do núcleo.
    """

    pessoa: PersonCreate
    confirmar_duplicado: bool = False


StatusFechamentoPastore = Literal[
    "incluido", "enviado", "a_receber", "recebido", "cancelado"
]


class PastoreSettlementCreate(StrictModel):
    partner_unit_id: str
    competencia: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    observacao: str | None = Field(default=None, max_length=4000)


class PastoreSettlementUpdate(StrictModel):
    # "recebido" só nasce pelo endpoint de recebimento, que cria o recibo.
    status: Literal["incluido", "enviado", "a_receber", "cancelado"] | None = None
    valor_total: Money | None = None
    data_envio: date | None = None
    observacao: str | None = Field(default=None, max_length=4000)


class PastoreSettlementReceive(StrictModel):
    valor_confirmado: Money
    data_recebimento: date
    forma_pagamento: FormaPagamento
    idempotency_key: str = Field(min_length=4, max_length=64)


class ConciliacaoLoteRequest(StrictModel):
    """Envio em lote — só commita se a soma bater com o pendente atual."""

    itens: list[ConciliacaoItemCreate] = Field(min_length=1, max_length=20)
    total_esperado: Money


class TransferCreate(StrictModel):
    partner_id: str
    partnership_id: str | None = None
    partner_referral_id: str | None = None
    settlement_id: str | None = None
    financial_entry_id: str | None = None
    valor: Money
    status: Literal["previsto", "aguardando", "pago", "cancelado"] = "previsto"
    data_prevista: date | None = None
    data_pagamento: date | None = None
    idempotency_key: str | None = Field(default=None, min_length=4, max_length=64)


class PhysicianTransferCreate(StrictModel):
    physician_profile_id: str = Field(min_length=36, max_length=36)
    competencia: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    expected_eligible_report_count: int = Field(ge=1)
    unit_amount: Money
    paid_amount: MoneyOrZero = Decimal("0.00")
    payment_date: date | None = None

    @model_validator(mode="after")
    def _payment_pair(self):
        if (self.paid_amount > 0) != (self.payment_date is not None):
            raise ValueError(
                "Valor pago e data do pagamento devem ser informados juntos."
            )
        return self


class PhysicianTransferPayment(StrictModel):
    paid_amount: Money
    payment_date: date


class FinanceSearch(StrictModel):
    """Busca de lançamentos por corpo POST — código ou nome nunca em URL."""

    q: str | None = Field(default=None, max_length=200)
    pagina: int = Field(default=1, ge=1)
    tamanho: int = Field(default=25, ge=1, le=100)


class DuplicateCheck(StrictModel):
    """Pré-checagem de duplicados ANTES de criar a pessoa — somente leitura.

    Recebe nome/telefones via corpo POST (nunca URL) e devolve candidatos;
    a decisão de prosseguir é sempre humana, nunca fusão automática.
    """

    nome_completo: str | None = Field(default=None, min_length=2, max_length=300)
    telefones: list[str] = Field(default_factory=list, max_length=5)
    # Opcional: permite distinguir "duplicado forte" (mesmo nome + nascimento)
    # de "aviso" (só telefone igual, comum entre irmãos no WhatsApp da mãe).
    data_nascimento: date | None = None


class PersonSearch(StrictModel):
    """Busca de pessoas por corpo POST — nome nunca vai para query string/logs."""

    q: str | None = Field(default=None, max_length=200)
    status: Literal["ativo", "inativo"] | None = None
    nao_contatar: bool | None = None
    pagina: int = Field(default=1, ge=1)
    tamanho: int = Field(default=25, ge=1, le=100)


class MigrationApproval(StrictModel):
    """Aprovação humana de execução de snapshot — todos os identificadores
    exatos e digitados; nada é assumido nem aprovado automaticamente."""

    sha256: str = Field(min_length=64, max_length=64,
                        pattern=r"^[0-9a-f]{64}$")
    mapping_version: str = Field(min_length=1, max_length=40)
    dry_run_batch_id: str = Field(min_length=36, max_length=36)
    observacao: str | None = Field(default=None, max_length=2000)


class MultiSheetDryRunRequest(StrictModel):
    """Nome simples do envelope já presente no diretório privado aprovado."""

    envelope: str = Field(
        min_length=1,
        max_length=200,
        pattern=r"^[^/\\\x00]+$",
    )


class MultiSheetReviewDecision(StrictModel):
    """Decisão sanitizada; nunca recebe nem devolve o conteúdo da linha."""

    decisao: Literal[
        "resolvido",
        "excluido",
        "adiado",
        "vincular_candidato",
        "criar_pessoa",
        "create_minor_patient_with_guardian",
        "manter_primeira",
        "manter_segunda",
        "manter_ambas",
    ]
    mapping_version: str = Field(min_length=1, max_length=40)


class IdentityDecision(StrictModel):
    """Decisão humana sobre candidato de identidade — nunca funde registros."""

    decisao: Literal["pessoas_diferentes", "possivel_mesma_pessoa", "adiar"]
    observacao: str | None = Field(default=None, max_length=2000)


# ------------------------------------------------------------------ CRM (M19)

class CrmPacienteBusca(StrictModel):
    """Busca da lista canônica de pacientes — nome sempre por corpo POST."""

    q: str | None = Field(default=None, max_length=200)
    fila: str | None = Field(default=None, max_length=40)
    origem: str | None = Field(default=None, max_length=120)
    status_acompanhamento: str | None = Field(default=None, max_length=40)
    somente_sem_telefone: bool = False
    situacao: Literal["atrasado", "hoje", "proximo", "futuro", "sem_data", "nao_contatar"] | None = None
    ordenar_por: Literal["proximo_contato", "ultimo_exame", "nome", "ultima_interacao"] = "proximo_contato"
    pagina: int = Field(default=1, ge=1)
    tamanho: int = Field(default=25, ge=1, le=100)


class CrmContatoRegistro(StrictModel):
    """Resultado explícito de uma tentativa de contato (M19 §9).

    Cada envio cria exatamente UM registro auditável de tentativa; o efeito
    no follow-up é derivado do resultado escolhido pelo operador.
    """

    followup_id: str | None = None
    person_id: str | None = None
    resultado: Literal[
        "contato_realizado",
        "nao_respondeu",
        "reagendar",
        "nao_deseja_contato",
        "telefone_invalido",
    ]
    canal: Literal["whatsapp", "telefone", "email", "presencial", "outro"] = "whatsapp"
    nova_data: date | None = None
    observacao: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _coerencia(self):
        if not self.followup_id and not self.person_id:
            raise ValueError("Informe followup_id ou person_id.")
        if self.resultado == "reagendar" and self.nova_data is None:
            raise ValueError("Reagendar exige nova_data.")
        if self.observacao and contains_pii_like(self.observacao):
            raise ValueError(
                "Observação operacional não pode conter telefone, CPF ou e-mail."
            )
        return self


# ------------------------------------------------------------ M24C — laudos
#
# Texto clínico (texto_tooltip/texto_completo) é AUTORADO PELO administrador
# do template, não digitado livremente por quem compõe um laudo — por isso
# não passa pelos guardas de PII/clínico usados em campos operacionais
# (esses guardas existem para impedir que um dado de PACIENTE vaze num
# campo que não é clínico; aqui o campo é literalmente o texto clínico).

ReportPlacement = Literal["topo", "rodape"]
CODIGO_TEMPLATE_RE = r"^[A-Z0-9][A-Z0-9_-]{1,47}$"
BrazilUF = Literal[
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT",
    "MS", "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN", "RS", "RO",
    "RR", "SC", "SP", "SE", "TO",
]
PhysicianVerificationStatus = Literal["pending", "verified", "rejected"]
ReportOriginType = Literal[
    "pastore",
    "coworking",
    "residencial",
    "clinica_parceira",
    "empresa_pcmso",
    "outro",
]
ReportTemplateStatus = Literal["draft", "approved", "retired"]
ReportReassignmentReason = Literal[
    "assignment_correction",
    "physician_unavailable",
    "profile_suspended",
    "operational_redistribution",
]
ReportCorrectionReason = Literal[
    "clinical_correction",
    "identification_correction",
    "technical_document_correction",
]
# M25.24 — encerramento operacional do EXAME. Fechado de propósito: o campo
# decide o que some da fila, e texto livre viraria vinte grafias da mesma
# coisa. Precisa ficar igual a `services/exam_closure.CLOSURE_REASONS` — há
# teste que falha se as duas listas divergirem.
ExamClosureReason = Literal[
    "encaminhado_laudo_externo",
    "laudado_externamente",
    "laudo_externo_ja_entregue",
    "laudo_externo_e_teste_do_fluxo",
    "duplicidade_operacional",
    "atendimento_cancelado",
]


def normalize_crm_number(value: str) -> str:
    """Canonical CRM representation: digits only, preserving leading zero."""

    digits = re.sub(r"\D", "", value or "")
    if not (1 <= len(digits) <= 12):
        raise ValueError("CRM deve conter de 1 a 12 dígitos.")
    return digits


VERIFICATION_REFERENCE_RE = r"^[A-Za-z0-9][A-Za-z0-9_.-]{3,63}$"


class PhysicianProfileAdminUpdate(StrictModel):
    """Administra vínculo explícito e perfil sem criar uma nova conta."""

    grant_physician_role: bool = True
    professional_name: str | None = Field(default=None, min_length=2, max_length=220)
    crm_number: str | None = Field(default=None, min_length=1, max_length=40)
    crm_state: BrazilUF | None = None
    rqe: str | None = Field(default=None, max_length=30)
    # M25.3 — campos de identificação que o laudo nativo já imprimia mas que
    # nenhuma rota sabia gravar. `crm_display` é APENAS formatação: o router
    # exige que seus dígitos sejam idênticos aos de `crm_number`.
    crm_display: str | None = Field(default=None, max_length=30)
    especialidade: str | None = Field(default=None, max_length=120)
    active: bool | None = None
    verification_status: PhysicianVerificationStatus | None = None
    # M24D — referência técnica segura da verificação (código/ID do processo
    # de checagem CRM/UF junto ao conselho). Obrigatória para transicionar
    # para "verified"; nunca texto livre nem dado identificável de paciente.
    verification_reference: str | None = Field(
        default=None, pattern=VERIFICATION_REFERENCE_RE
    )

    @field_validator("professional_name")
    @classmethod
    def _normalize_professional_name(
        cls, value: str | None
    ) -> str | None:
        if value is None:
            return None
        normalized = " ".join(value.split())
        if len(normalized) < 2:
            raise ValueError("Nome profissional é obrigatório.")
        return normalized

    @field_validator("crm_number")
    @classmethod
    def _normalize_crm(cls, value: str | None) -> str | None:
        return normalize_crm_number(value) if value is not None else None

    @field_validator("crm_display", "especialidade")
    @classmethod
    def _normalize_optional_identity(cls, value: str | None) -> str | None:
        """Colapsa espaços e trata string vazia como "limpar o campo".

        O CHECK do banco recusa valor presente porém em branco; normalizar
        aqui mantém a API previsível em vez de devolver 500 na constraint.
        """
        if value is None:
            return None
        normalized = " ".join(value.split())
        return normalized or None


class ReportReassignment(StrictModel):
    physician_profile_id: str = Field(min_length=36, max_length=36)
    expected_assignment_id: str = Field(min_length=36, max_length=36)
    reason_code: ReportReassignmentReason


class ExternalReportReferral(StrictModel):
    fornecedor: str = Field(min_length=1, max_length=120)
    motivo: str = Field(min_length=1, max_length=200)


class ExternalReportCompletion(StrictModel):
    medico: str = Field(min_length=1, max_length=120)
    concluido_em: AwareDatetime


class ExternalReportDelivery(StrictModel):
    confirmado: Literal[True]


class ExamOperationalClosure(StrictModel):
    """M25.24 — encerra UM exame como histórico, sem apagar nada.

    A observação é obrigatória e curta: é o único lugar onde o caso concreto
    fica escrito ("laudo entregue pela Pastore em julho"), e sem ela o motivo
    fechado sozinho não explica nada seis meses depois. Ela é metadado
    OPERACIONAL — não entra em PDF clínico nem em laudo nenhum.
    """

    motivo: ExamClosureReason
    observacao: str = Field(min_length=3, max_length=200)


class ExamOperationalReopen(StrictModel):
    """Devolve o exame à fila. Motivo obrigatório, pela mesma razão."""

    observacao: str = Field(min_length=3, max_length=200)


class ReportPhysicianRecovery(StrictModel):
    """Recuperação admin-only de laudo preso quando o médico fica indisponível
    depois do primeiro rascunho clínico (M24D). Motivo é fixo e fechado —
    não aceita texto livre."""

    physician_profile_id: str = Field(min_length=36, max_length=36)
    expected_assignment_id: str = Field(min_length=36, max_length=36)


class ReportCorrectiveCreate(StrictModel):
    reason_code: ReportCorrectionReason


class ReportTemplateCreate(StrictModel):
    codigo: str = Field(min_length=2, max_length=48, pattern=CODIGO_TEMPLATE_RE)
    titulo: str = Field(min_length=2, max_length=200)
    texto_tooltip: str | None = Field(default=None, max_length=240)
    texto_completo: str = Field(default="", max_length=8000)
    ativo: bool = True
    status: ReportTemplateStatus = "draft"
    clinically_approved: bool = False

    @model_validator(mode="after")
    def _approval_coherent(self):
        if self.clinically_approved != (self.status == "approved"):
            raise ValueError(
                "Template aprovado exige status='approved' e clinically_approved=true."
            )
        return self


class ReportTemplateUpdate(StrictModel):
    titulo: str | None = Field(default=None, min_length=2, max_length=200)
    texto_tooltip: str | None = Field(default=None, max_length=240)
    texto_completo: str | None = Field(default=None, max_length=8000)
    ativo: bool | None = None
    status: ReportTemplateStatus | None = None
    clinically_approved: bool | None = None


class ReportDocumentCompose(StrictModel):
    """Corpo de POST .../compor — gera uma nova versão de RASCUNHO."""

    template_id: str | None = None
    interpretation_text: str = Field(min_length=1, max_length=8000)
    page_number: int = Field(ge=1, le=300)
    placement: ReportPlacement


# ---------------------------------------------------------------- M25.2
#
# Laudo próprio da SoproLife: catálogo fechado de conclusões, prévia
# nativa, liberação consciente e adendo append-only.


class ReportNativeDraft(StrictModel):
    """Corpo de POST .../laudo/previa — gera a prévia do laudo nativo.

    `final_text` é o texto que a médica realmente vai assinar. Quando
    omitido, o servidor monta o texto determinístico a partir dos códigos
    do catálogo; quando enviado, vale a redação da médica.
    """

    conclusion_code: str = Field(min_length=2, max_length=40)
    conclusion_custom_text: str | None = Field(default=None, max_length=2000)
    bronchodilator_code: str | None = Field(default=None, max_length=40)
    final_text: str | None = Field(default=None, max_length=6000)
    observations: str | None = Field(default=None, max_length=2000)


class ReportReleaseRequest(StrictModel):
    """Corpo de POST .../assinar-e-liberar.

    Exige confirmação consciente e a identidade EXATA do conteúdo que a
    médica viu na prévia: assinar às cegas ou assinar conteúdo substituído
    por concorrência é recusado.
    """

    confirmacao: Literal["ASSINAR E LIBERAR"]
    expected_version_id: str = Field(min_length=36, max_length=36)
    expected_text_sha256: str = Field(min_length=64, max_length=64)

    @field_validator("expected_text_sha256")
    @classmethod
    def _hex_sha256(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", normalized):
            raise ValueError("Hash de conteúdo inválido.")
        return normalized


class ReportAddendumCreate(StrictModel):
    """Corpo de POST .../adendo — acrescenta sem reescrever o anterior."""

    body_text: str = Field(min_length=3, max_length=4000)
    confirmacao: Literal["PUBLICAR ADENDO"]


class QualifiedSignatureCallback(BaseModel):
    """M25.7 — retorno do VIDaaS, amarrado à solicitação que o originou.

    Os três campos são obrigatórios: `state` localiza a solicitação, `nonce`
    prova que o retorno pertence àquela ida específica, e `credential_id` é
    o que a autoridade devolveu. Faltando qualquer um, não há como distinguir
    um retorno legítimo de um reenvio.
    """

    state: str = Field(min_length=16, max_length=200)
    nonce: str = Field(min_length=8, max_length=200)
    credential_id: str = Field(min_length=1, max_length=200)

    @field_validator("state", "nonce", "credential_id")
    @classmethod
    def _sem_espacos(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Valor obrigatório ausente.")
        return normalized


class BatchDownloadRequest(BaseModel):
    """M25.8 — seleção para o pacote de assinatura.

    `document_ids` vazio significa "todos os laudos aguardando assinatura
    atribuídos a mim" — a opção "baixar todos os revisados" da tela. Nunca
    significa "todos do sistema": o filtro por médica é aplicado no servidor,
    não confiando na lista que o navegador mandou.
    """

    document_ids: list[str] = Field(default_factory=list, max_length=500)
    incluir_mir: bool = False

    @field_validator("document_ids")
    @classmethod
    def _sem_vazios(cls, value: list[str]) -> list[str]:
        limpos = [item.strip() for item in value if item and item.strip()]
        if len(set(limpos)) != len(limpos):
            raise ValueError("A seleção tem laudos repetidos.")
        return limpos


# --------------------------------------------- M25.20 — assinatura externa


class SignatureBatchDownloadRequest(BaseModel):
    """Quais laudos concluídos a médica quer levar para assinar.

    Diferente da M25.8, aqui a seleção é OBRIGATÓRIA e explícita. "Baixar
    tudo" sem escolher já produziu, na prática, pacotes com laudos que a
    médica não pretendia assinar naquele momento; a tela oferece
    "Selecionar todos", que preenche a lista de forma visível.
    """

    document_ids: list[str] = Field(min_length=1, max_length=200)

    @field_validator("document_ids")
    @classmethod
    def _sem_vazios(cls, value: list[str]) -> list[str]:
        limpos = [item.strip() for item in value if item and item.strip()]
        if not limpos:
            raise ValueError("Selecione ao menos um laudo.")
        if len(set(limpos)) != len(limpos):
            raise ValueError("A seleção tem laudos repetidos.")
        return limpos


class SignatureBatchConfirmRequest(BaseModel):
    """Confirmação ÚNICA do lote conferido.

    A médica confirma o lote inteiro uma vez, depois de ver a tela de
    conferência. `signed_document_ids` é o recorte que ela aceitou — sempre
    um subconjunto do que o servidor identificou naquele lote.
    """

    batch_id: str = Field(min_length=1, max_length=36)
    signed_document_ids: list[str] = Field(min_length=1, max_length=200)

    @field_validator("signed_document_ids")
    @classmethod
    def _sem_vazios(cls, value: list[str]) -> list[str]:
        limpos = [item.strip() for item in value if item and item.strip()]
        if not limpos:
            raise ValueError("Nenhum documento foi confirmado.")
        if len(set(limpos)) != len(limpos):
            raise ValueError("A confirmação tem documentos repetidos.")
        return limpos


class ExternalValidationRequest(BaseModel):
    """Registro de uma conferência de assinatura feita FORA da SoproLife.

    O sistema não valida a cadeia ICP-Brasil. O que é gravado aqui é o
    testemunho de que alguém conferiu em um validador externo — e o registro
    diz exatamente isso. Nunca guarda senha, certificado ou chave.
    """

    metodo: Literal["validar_iti", "conferencia_externa_equivalente"]
    confirmacao: str = Field(min_length=1, max_length=120)
    referencia: str | None = Field(default=None, max_length=200)

    @field_validator("confirmacao")
    @classmethod
    def _confirmacao_consciente(cls, value: str) -> str:
        esperado = "confirmo a conferencia externa"
        normalizado = (
            unicodedata.normalize("NFKD", value.strip().lower())
            .encode("ascii", "ignore")
            .decode("ascii")
        )
        if normalizado != esperado:
            raise ValueError(
                "Digite 'Confirmo a conferência externa' para registrar."
            )
        return value.strip()

    @field_validator("referencia")
    @classmethod
    def _referencia_limpa(cls, value: str | None) -> str | None:
        if value is None:
            return None
        limpo = value.strip()
        return limpo or None


# ═══════════════════════════════════════════════════════════════════════════
# EEGLife — Fase 2A
#
# Atendimento recebe valor explícito para FinancialEntry; os dados clínicos
# permanecem separados. Laudo e NFS-e dependem de ações posteriores.
# ═══════════════════════════════════════════════════════════════════════════


class EegVinculoCreate(StrictModel):
    """Vincula uma pessoa JÁ EXISTENTE à operação da EEGLife.

    Não cria pessoa e não altera cadastro: só declara o vínculo. É o caminho
    de quem já é paciente da SoproLife e passa a fazer EEG — a identidade
    corporativa continua sendo uma só.
    """

    person_id: str = Field(min_length=1, max_length=36)
    origem: str | None = Field(default=None, max_length=40)
    observacao: str | None = Field(default=None, max_length=500)


class EegPessoaBusca(StrictModel):
    q: str | None = Field(default=None, max_length=200)
    corporativo: bool = False
    pagina: int = Field(default=1, ge=1)
    tamanho: int = Field(default=25, ge=1, le=100)


class EegPessoaCreate(StrictModel):
    """Cadastra pessoa NOVA já vinculada à EEGLife.

    Se houver correspondência segura com pessoa existente, o servidor recusa e
    devolve os candidatos: reaproveitar a identidade é decisão do operador, e
    criar duplicata por engano é o que esta recusa evita.
    """

    nome_completo: str = Field(min_length=2, max_length=300)
    cpf: str | None = Field(default=None, max_length=20)
    data_nascimento: date | None = None
    sexo: Sexo | None = None
    telefone: str | None = Field(default=None, max_length=200)
    email: str | None = Field(default=None, max_length=200, pattern=_EMAIL_RE)
    origem: str | None = Field(default=None, max_length=40)
    observacao: str | None = Field(default=None, max_length=500)
    # Confirmação explícita de que o operador viu os candidatos e mesmo assim
    # quer uma pessoa nova. Sem isto, correspondência segura bloqueia.
    consentimento_whatsapp: Literal["concedido", "revogado", "desconhecido"] | None = None
    confirmar_nova_pessoa: bool = False

    @field_validator("data_nascimento")
    @classmethod
    def nascimento_passado(cls, value):
        if value and value > date.today():
            raise ValueError("Nascimento não pode estar no futuro.")
        return value

    @field_validator("telefone")
    @classmethod
    def telefone_valido(cls, value):
        if value:
            from .normalize import normalize_phone
            if not normalize_phone(value) or not 10 <= len(normalize_phone(value)) <= 15:
                raise ValueError("Informe telefone válido com DDD/DDI.")
        return value


class EegExameCreate(StrictModel):
    enrollment_id: str = Field(min_length=1, max_length=36)
    modalidade_codigo: str = Field(min_length=1, max_length=40)
    origem_tipo: str = Field(default="direto", max_length=20)
    partner_unit_id: str | None = Field(default=None, max_length=36)
    agendado_para: datetime | None = None
    tecnico_responsavel: str | None = Field(default=None, max_length=200)
    observacao: str | None = Field(default=None, max_length=500)


class EegAtendimentoCreate(EegExameCreate):
    # Exactly one identity source; legacy enrollment payload remains supported.
    enrollment_id: str | None = Field(default=None, min_length=1, max_length=36)
    person_id: str | None = Field(default=None, min_length=1, max_length=36)
    nova_pessoa: EegPessoaCreate | None = None
    consentimento_whatsapp: Literal["concedido", "revogado", "desconhecido"] | None = None
    status_inicial: Literal["agendado", "confirmado", "realizado"] = "agendado"
    agendado_para: datetime
    local_atendimento: str = Field(min_length=2, max_length=200)
    municipio_atendimento_ibge: str = Field(pattern=r"^[0-9]{7}$")
    origem_canal: Literal["direto", "site", "whatsapp", "indicacao", "parceiro", "outro"]
    valor: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    reteste_sem_cobranca: bool = False
    forma_pagamento: Literal["pix", "dinheiro", "cartao", "transferencia", "outro"] | None = None
    data_recebimento: date | None = None
    pagamento_status: Literal["Pendente", "Recebido"] = "Pendente"
    idempotency_key: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")

    @model_validator(mode="after")
    def valor_reteste(self):
        if sum(v is not None for v in (self.enrollment_id, self.person_id, self.nova_pessoa)) != 1:
            raise ValueError('Selecione uma pessoa existente ou informe uma pessoa nova.')
        if self.status_inicial == 'realizado' and self.agendado_para > datetime.now(self.agendado_para.tzinfo):
            raise ValueError('Exame realizado não pode ter data futura.')
        if self.reteste_sem_cobranca:
            if self.valor != 0 or self.pagamento_status != 'Pendente' or self.data_recebimento:
                raise ValueError('Reteste sem cobrança exige valor zero e nenhum recebimento.')
        elif self.valor <= 0:
            raise ValueError('Informe valor positivo ou declare reteste sem cobrança.')
        if self.data_recebimento and self.data_recebimento > date.today():
            raise ValueError('Recebimento não pode estar no futuro.')
        return self

    @field_validator("agendado_para")
    @classmethod
    def horario_com_fuso(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Data/hora deve conter fuso horário.")
        return value


class EegPagamentoUpdate(StrictModel):
    status: Literal["Pendente", "Recebido"]
    data_recebimento: date | None = None


class EegExameStatusUpdate(StrictModel):
    status: str = Field(min_length=1, max_length=30)
    # Quando informado, substitui o "agora" do carimbo. Serve para registrar
    # um exame que aconteceu ontem, sem inventar horário.
    ocorrido_em: datetime | None = None
    observacao: str | None = Field(default=None, max_length=500)


class EegArquivoTecnicoCreate(StrictModel):
    """METADADOS do traçado. Nenhum campo carrega conteúdo de arquivo.

    Tudo é opcional menos a origem: registrar que o traçado existe no
    equipamento já é informação, e exigir canais/frequência de quem ainda não
    tem o dado faria o operador inventar número.
    """

    armazenamento_origem: str = Field(min_length=1, max_length=40)
    referencia_externa: str | None = Field(default=None, max_length=200)
    nome_logico: str | None = Field(default=None, max_length=200)
    formato: str | None = Field(default=None, max_length=40)
    mime_type: str | None = Field(default=None, max_length=80)
    tamanho_bytes: int | None = Field(default=None, ge=0)
    sha256: str | None = Field(default=None, min_length=64, max_length=64)
    duracao_segundos: int | None = Field(default=None, ge=0)
    canais: int | None = Field(default=None, ge=1, le=512)
    frequencia_hz: int | None = Field(default=None, ge=1, le=100000)
    equipamento: str | None = Field(default=None, max_length=200)
    observacao: str | None = Field(default=None, max_length=500)


class EegEnvioLaudoCreate(StrictModel):
    """Envio ao laudador — agnóstico de provedor, e manual nesta fase.

    Nenhuma integração é presumida: não há API de terceiro aqui. O que se
    registra é o que de fato foi feito por uma pessoa.
    """

    destino_tipo: str = Field(min_length=1, max_length=20)
    destino_nome: str = Field(min_length=2, max_length=200)
    metodo: str = Field(min_length=1, max_length=40)
    protocolo_externo: str | None = Field(default=None, max_length=200)
    enviado_em: datetime | None = None
    observacao: str | None = Field(default=None, max_length=500)
