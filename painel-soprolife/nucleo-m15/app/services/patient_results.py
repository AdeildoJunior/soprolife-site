"""M26.4 — o acesso do paciente ao próprio resultado.

Um só lugar decide o que é um acesso válido, como o link nasce, quando ele
morre e quais dois arquivos ele entrega. O processo público e o painel
privado importam daqui; nenhum dos dois reimplementa a regra.

## O token

`token = base64url(HMAC-SHA256(chave, id_do_acesso || ":" || geração))`

Trinta e dois bytes — 256 bits de saída, sobre uma chave de pelo menos 256
bits. Não é sequencial, não é derivável de nada público e não é adivinhável
sem a chave.

O banco guarda apenas `sha256(token)`. Isso resolve os dois requisitos que
normalmente brigam entre si:

- **nunca armazenar o segredo** — o processo público compara hashes e não
  tem como reconstruir link nenhum, nem que leia a tabela inteira;
- **poder reenviar o mesmo link** — o painel privado re-deriva o token
  quando o operador pede, porque a chave vive só no EnvironmentFile dele.

Revogar/regenerar é incrementar `generation`: o hash muda, o link que estava
no WhatsApp para de funcionar no mesmo instante, e a linha continua inteira
para a auditoria.

O token nunca é escrito em `audit_logs` (a allowlist de `app/audit.py` não
tem chave para ele), nunca em log de acesso (uvicorn sobe com `access_log`
desligado) e nunca na querystring — ele viaja no FRAGMENTO da URL, que o
navegador não envia ao servidor.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..ids import new_uuid
from ..models import (
    ASSINADO_ACEITO,
    ASSINADO_ENTREGUE,
    ASSINADO_VALIDADO_EXTERNAMENTE,
    RESULTADO_ACESSADO,
    RESULTADO_COOLDOWN_MINUTOS,
    RESULTADO_COOLDOWNS_PROGRESSIVOS_MINUTOS,
    RESULTADO_NIVEL_TRAVA,
    RESULTADO_DISPONIVEL,
    RESULTADO_ENVIADO,
    RESULTADO_MAX_TENTATIVAS,
    RESULTADO_REVOGADO,
    EegResultAccess,
    EegResultSession,
    EegExam,
    ExternalSignedDocument,
    PatientResultAccess,
    PatientResultSession,
    Person,
    PersonContact,
    PhysicianProfile,
    ReportDocument,
    ReportDocumentVersion,
    SpirometryExam,
)

# Estados do documento assinado que autorizam entrega ao paciente. São os
# mesmos dois que a fila administrativa já considera "pronto para entrega":
# o aceite automático da M25.29H e a conferência externa histórica.
#
# `recebido_validacao_pendente` (legado), `em_conferencia` e `recusado` ficam
# de fora, e é essa lista — não o chamador — que garante isso.
ESTADOS_ENTREGAVEIS = (ASSINADO_ACEITO, ASSINADO_VALIDADO_EXTERNAMENTE)
# O caminho MANUAL ("Gerar acesso ao resultado", para laudos históricos)
# aceita também o que já foi entregue pelos canais antigos: o documento é o
# mesmo, assinado e íntegro, e negar o portal a ele seria punir o paciente
# por a entrega ter acontecido antes de o portal existir. O gatilho
# automático continua estrito.
ESTADOS_ENTREGAVEIS_MANUAL = (*ESTADOS_ENTREGAVEIS, ASSINADO_ENTREGUE)

MOTIVO_REGENERADO = "acesso_regenerado"


def agora() -> datetime:
    return datetime.now(timezone.utc)


def _como_utc(valor: datetime | None) -> datetime | None:
    """SQLite devolve datetime ingênuo; comparar sem tzinfo explode em prod."""

    if valor is None:
        return None
    return valor if valor.tzinfo is not None else valor.replace(tzinfo=timezone.utc)


# ------------------------------------------------------------- o segredo


def derive_token(access_id: str, generation: int) -> str:
    """O link deste acesso, nesta geração. Determinístico e re-derivável."""

    chave = get_settings().resolved_portal_token_key().encode()
    bruto = hmac.new(
        chave, f"{access_id}:{generation}".encode(), hashlib.sha256
    ).digest()
    return base64.urlsafe_b64encode(bruto).decode().rstrip("=")


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def public_url(token: str) -> str:
    """O endereço que o paciente reconhece, com o segredo no FRAGMENTO.

    O fragmento (`#t=`) não sai do navegador: não entra em log de acesso, não
    vai no cabeçalho Referer e não atravessa proxy. Um token em querystring
    estaria hoje no log do nginx e amanhã no backup dele.
    """

    base = get_settings().portal_public_base_url
    if not base:
        raise ValueError(
            "M15_PORTAL_PUBLIC_BASE_URL não configurado — nenhum link é "
            "inventado (fail-closed)."
        )
    return f"{base}/#t={token}"


# ------------------------------------------------------- criar / reapontar


@dataclass(frozen=True)
class ResultadoAcesso:
    """O que o painel privado precisa saber, com o link já derivado."""

    acesso: PatientResultAccess
    token: str

    @property
    def url(self) -> str:
        return public_url(self.token)


def _versao_assinada(
    db: Session, assinado: ExternalSignedDocument
) -> ReportDocumentVersion | None:
    return db.get(ReportDocumentVersion, assinado.report_document_version_id)


def ensure_access(
    db: Session,
    assinado: ExternalSignedDocument,
    *,
    user_id: str | None = None,
    request_id: str | None = None,
    permitir_entregue: bool = False,
) -> PatientResultAccess | None:
    """O GATILHO. Chamado logo depois de o documento entrar em entregável.

    Devolve o acesso vigente, ou `None` quando não há acesso a criar. As
    recusas são silenciosas de propósito: este é um efeito colateral do
    fluxo clínico da médica, e uma exceção aqui derrubaria o recebimento de
    um PDF assinado que já foi aceito — trocaria um problema de entrega por
    um problema clínico.

    Nunca cria acesso para prévia, para PDF sem assinatura nem para
    documento recusado: as guardas documentais da M25.29H já decidiram isso
    ANTES, e o que chega aqui só passa se o status for entregável. A
    verificação é repetida mesmo assim — é barata, e um chamador novo com a
    ordem errada seria um vazamento.
    """

    settings = get_settings()
    if not settings.portal_enabled:
        return None
    permitidos = (
        ESTADOS_ENTREGAVEIS_MANUAL if permitir_entregue else ESTADOS_ENTREGAVEIS
    )
    if assinado.status not in permitidos:
        return None

    documento = db.get(ReportDocument, assinado.report_document_id)
    if documento is None:
        return None
    versao = _versao_assinada(db, assinado)
    if versao is None or versao.report_document_id != documento.id:
        return None
    exame = db.get(SpirometryExam, documento.spirometry_exam_id)
    if exame is None or exame.person_id is None:
        return None
    pessoa = db.get(Person, exame.person_id)
    if pessoa is None or pessoa.arquivado:
        return None

    existente = db.execute(
        select(PatientResultAccess)
        .where(PatientResultAccess.report_document_id == documento.id)
        .with_for_update()
    ).scalar_one_or_none()

    if existente is not None:
        if existente.status == RESULTADO_REVOGADO:
            # Uma revogação foi um ato deliberado de alguém. Um PDF novo não
            # a desfaz por conta própria — o administrador clica em "Gerar
            # novo acesso" quando quiser reabrir. O que este ramo garante é
            # que o fato fique registrado, e não que o link ressuscite.
            audit(
                db,
                "resultado_acesso_nao_recriado_revogado",
                entidade="patient_result_accesses",
                entidade_id=existente.id,
                user_id=user_id,
                request_id=request_id,
                detalhes={
                    "report_code": documento.public_code,
                    "status": existente.status,
                },
            )
            return existente
        if existente.report_document_version_id == versao.id:
            return existente
        # PDF assinado NOVO substituindo o anterior: o acesso passa a
        # apontar para a versão vigente, mantendo o mesmo link (que já pode
        # estar no WhatsApp do paciente) e toda a trilha de datas.
        existente.signed_document_id = assinado.id
        existente.report_document_version_id = versao.id
        existente.expires_at = agora() + timedelta(
            days=settings.portal_access_ttl_days
        )
        audit(
            db,
            "resultado_acesso_atualizado",
            entidade="patient_result_accesses",
            entidade_id=existente.id,
            user_id=user_id,
            request_id=request_id,
            detalhes={
                "report_code": documento.public_code,
                "exam_code": exame.public_code,
                "signed_document_id": assinado.id,
                "report_version_id": versao.id,
                "sha256": versao.sha256,
            },
        )
        return existente

    # O id é gerado AQUI, e não pelo default da coluna, porque o token
    # deriva dele: inserir com `token_sha256` vazio para preencher no flush
    # seguinte colidiria no índice único assim que dois acessos nascessem na
    # mesma janela.
    novo_id = new_uuid()
    acesso = PatientResultAccess(
        id=novo_id,
        person_id=pessoa.id,
        spirometry_exam_id=exame.id,
        report_document_id=documento.id,
        signed_document_id=assinado.id,
        report_document_version_id=versao.id,
        token_sha256=token_digest(derive_token(novo_id, 1)),
        generation=1,
        status=RESULTADO_DISPONIVEL,
        created_at=agora(),
        expires_at=agora() + timedelta(days=settings.portal_access_ttl_days),
        created_by_user_id=user_id,
    )
    db.add(acesso)
    db.flush()
    audit(
        db,
        "resultado_acesso_criado",
        entidade="patient_result_accesses",
        entidade_id=acesso.id,
        user_id=user_id,
        request_id=request_id,
        detalhes={
            "report_code": documento.public_code,
            "exam_code": exame.public_code,
            "signed_document_id": assinado.id,
            "report_version_id": versao.id,
            "sha256": versao.sha256,
            "modo": "automatico" if user_id is None else "manual",
        },
    )
    return acesso


def regenerate(
    db: Session,
    acesso: PatientResultAccess,
    *,
    user_id: str,
    request_id: str | None = None,
) -> PatientResultAccess:
    """Novo link, o anterior morto no mesmo instante. Nenhuma linha apagada."""

    settings = get_settings()
    acesso.generation += 1
    acesso.token_sha256 = token_digest(
        derive_token(acesso.id, acesso.generation)
    )
    acesso.status = RESULTADO_DISPONIVEL
    acesso.revoked_at = None
    acesso.revoked_motivo = None
    acesso.revoked_by_user_id = None
    acesso.sent_at = None
    acesso.failed_attempts = 0
    acesso.locked_until = None
    acesso.lockout_level = 0
    acesso.expires_at = agora() + timedelta(
        days=settings.portal_access_ttl_days
    )
    revoke_sessions(db, acesso)
    audit(
        db,
        "resultado_acesso_regenerado",
        entidade="patient_result_accesses",
        entidade_id=acesso.id,
        user_id=user_id,
        request_id=request_id,
        detalhes={"version": acesso.generation, "status": acesso.status},
    )
    return acesso


def revoke(
    db: Session,
    acesso: PatientResultAccess,
    *,
    user_id: str,
    motivo: str,
    request_id: str | None = None,
) -> PatientResultAccess:
    """Link morto, PDF fechado, sessão viva derrubada. Trilha preservada."""

    acesso.status = RESULTADO_REVOGADO
    acesso.revoked_at = agora()
    acesso.revoked_motivo = motivo[:120]
    acesso.revoked_by_user_id = user_id
    revoke_sessions(db, acesso)
    audit(
        db,
        "resultado_acesso_revogado",
        entidade=acesso.__tablename__,
        entidade_id=acesso.id,
        user_id=user_id,
        request_id=request_id,
        detalhes={"motivo": motivo[:120], "status": acesso.status},
    )
    return acesso


def mark_sent(
    db: Session,
    acesso: PatientResultAccess,
    *,
    user_id: str,
    canal: str,
    request_id: str | None = None,
) -> PatientResultAccess:
    """Registra que o operador ABRIU o envio — nunca que o paciente recebeu.

    O sistema não tem como saber se a mensagem chegou, muito menos se foi
    lida. `sent_at` diz o que de fato aconteceu aqui dentro.
    """

    if acesso.sent_at is None:
        acesso.sent_at = agora()
    if acesso.status == RESULTADO_DISPONIVEL:
        acesso.status = RESULTADO_ENVIADO
    audit(
        db,
        "resultado_acesso_enviado",
        entidade="patient_result_accesses",
        entidade_id=acesso.id,
        user_id=user_id,
        request_id=request_id,
        detalhes={"canal": canal, "status": acesso.status},
    )
    return acesso


# ------------------------------------------------- restauração de backup

# Um backup antigo devolve o hash de links já revogados ou trocados. E como o
# token deriva de (id, generation), reemitir a partir da geração restaurada
# recriaria um link que já circulou. O salto afasta as duas coisas.
SALTO_GERACAO_RESTAURACAO = 1000
MOTIVO_RESTAURACAO = "restauracao_de_backup"


def invalidate_after_restore(
    db: Session, *, user_id: str, executar: bool = False
) -> dict[str, int]:
    """Depois de restaurar um backup, e ANTES de religar o portal.

    O banco restaurado não sabe o que foi revogado depois dele, então a
    única leitura segura é não confiar em link nenhum: todos os acessos
    vigentes são revogados, todas as sessões caem e a geração salta. A
    equipe reemite por paciente, com auditoria. Sem `executar`, só conta.
    Rodar de novo mais tarde derruba também o que a equipe já reemitiu.
    """

    total = {"acessos": 0, "revogados": 0, "sessoes": 0}
    for model, modelo_sessao in (
        (PatientResultAccess, PatientResultSession),
        (EegResultAccess, EegResultSession),
    ):
        consulta = select(model)
        if executar:
            consulta = consulta.with_for_update()
        for acesso in db.execute(consulta).scalars().all():
            total["acessos"] += 1
            vigente = acesso.status != RESULTADO_REVOGADO
            total["revogados"] += vigente
            if not executar:
                total["sessoes"] += len(db.execute(
                    select(modelo_sessao.id).where(
                        modelo_sessao.access_id == acesso.id,
                        modelo_sessao.revoked_at.is_(None),
                    )
                ).all())
                continue
            # Também nos já revogados: reemiti-los derivaria a geração
            # seguinte, que pode ter circulado depois do backup.
            acesso.generation += SALTO_GERACAO_RESTAURACAO
            total["sessoes"] += revoke_sessions(db, acesso)
            if vigente:
                revoke(db, acesso, user_id=user_id, motivo=MOTIVO_RESTAURACAO)
    return total


# ----------------------------------------------------- validade e fatores


def is_expired(acesso: PatientResultAccess, *, referencia: datetime | None = None) -> bool:
    limite = _como_utc(acesso.expires_at)
    return limite is None or limite <= (referencia or agora())


def is_hard_locked(acesso: PatientResultAccess) -> bool:
    """Travado até nova emissão do link pela equipe."""

    return (acesso.lockout_level or 0) >= RESULTADO_NIVEL_TRAVA


def is_locked(acesso: PatientResultAccess, *, referencia: datetime | None = None) -> bool:
    if is_hard_locked(acesso):
        return True
    ate = _como_utc(acesso.locked_until)
    return ate is not None and ate > (referencia or agora())


def cooldown_minutes(nivel: int) -> int:
    """Resfriamento do nível (1, 2, 3...). Nível >= trava: sem prazo."""

    tabela = RESULTADO_COOLDOWNS_PROGRESSIVOS_MINUTOS or (RESULTADO_COOLDOWN_MINUTOS,)
    return tabela[min(max(nivel, 1), len(tabela)) - 1]


def find_by_token(db: Session, token: str) -> PatientResultAccess | None:
    """Localiza pelo HASH. O token bruto nunca chega ao banco."""

    if not token or len(token) > 200:
        return None
    model = EegResultAccess if token.startswith("eeg_") else PatientResultAccess
    return db.execute(select(model).where(
        model.token_sha256 == token_digest(token)
    )).scalar_one_or_none()


def check_birthdate(pessoa: "PacientePortal", valor: date) -> bool:
    """Segundo fator. Comparação de datas, sem margem e sem aproximação.

    Cadastro SEM data de nascimento nunca autentica — o campo é opcional no
    domínio, e tratar ausência como "qualquer data serve" transformaria um
    cadastro incompleto em porta aberta.
    """

    if pessoa.data_nascimento is None:
        return False
    return pessoa.data_nascimento == valor


def reserve_attempt(db: Session, acesso: PatientResultAccess) -> bool:
    """Reserva UMA tentativa no banco ANTES de comparar a data.

    É um UPDATE condicional e atômico: só passa se o link não está em
    resfriamento, não está travado e ainda tem tentativas na janela. Duas
    requisições simultâneas no mesmo link disputam a mesma linha — no
    PostgreSQL a segunda espera a primeira e reavalia o WHERE —, então
    nenhuma corrida permite mais de RESULTADO_MAX_TENTATIVAS comparações
    por janela, nem tentativas distribuídas por muitos IPs, nem um restart
    do processo. Devolve False quando a tentativa não pode acontecer.
    """

    model = type(acesso)
    momento = agora()
    resultado = db.execute(
        update(model)
        .where(model.id == acesso.id)
        .where(model.failed_attempts < RESULTADO_MAX_TENTATIVAS)
        .where(model.lockout_level < RESULTADO_NIVEL_TRAVA)
        .where((model.locked_until.is_(None)) | (model.locked_until <= momento))
        .values(failed_attempts=model.failed_attempts + 1)
        .execution_options(synchronize_session=False)
    )
    db.refresh(acesso)
    return resultado.rowcount == 1


def register_failure(db: Session, acesso: PatientResultAccess) -> bool:
    """A tentativa reservada falhou. Fecha a janela quando ela se esgota.

    O contador já subiu em `reserve_attempt`. Aqui só se decide o bloqueio:
    esgotada a janela, o nível sobe um degrau e o resfriamento cresce; no
    nível de trava, o link para até a equipe emitir outro. O nível NÃO
    zera com o fim do resfriamento — é isso que impede ciclos infinitos.
    Devolve True quando esta falha aplicou um bloqueio.
    """

    model = type(acesso)
    nivel_novo = (acesso.lockout_level or 0) + 1
    if nivel_novo >= RESULTADO_NIVEL_TRAVA:
        ate = None
    else:
        ate = agora() + timedelta(minutes=cooldown_minutes(nivel_novo))
    resultado = db.execute(
        update(model)
        .where(model.id == acesso.id)
        .where(model.failed_attempts >= RESULTADO_MAX_TENTATIVAS)
        .values(failed_attempts=0, lockout_level=model.lockout_level + 1, locked_until=ate)
        .execution_options(synchronize_session=False)
    )
    db.refresh(acesso)
    return resultado.rowcount == 1


def register_success(acesso: PatientResultAccess) -> None:
    momento = agora()
    acesso.failed_attempts = 0
    acesso.locked_until = None
    acesso.lockout_level = 0
    if acesso.first_access_at is None:
        acesso.first_access_at = momento
    acesso.last_access_at = momento
    if acesso.status in (RESULTADO_DISPONIVEL, RESULTADO_ENVIADO):
        acesso.status = RESULTADO_ACESSADO


def register_download(acesso: PatientResultAccess) -> None:
    acesso.download_count += 1
    acesso.last_download_at = agora()


# ------------------------------------------------------------- sessões


def create_session(db: Session, acesso: PatientResultAccess) -> tuple[str, PatientResultSession]:
    """Devolve (segredo em claro, linha). O banco fica só com o hash."""

    settings = get_settings()
    segredo = secrets.token_urlsafe(32)
    model = EegResultSession if isinstance(acesso, EegResultAccess) else PatientResultSession
    sessao = model(
        access_id=acesso.id,
        token_hash=hashlib.sha256(segredo.encode()).hexdigest(),
        created_at=agora(),
        expires_at=agora()
        + timedelta(minutes=settings.portal_session_ttl_minutes),
    )
    db.add(sessao)
    db.flush()
    return segredo, sessao


def load_session(
    db: Session, sessao_id: str, segredo: str
) -> tuple[PatientResultSession, PatientResultAccess] | None:
    """Fail-closed em cada porta: sessão, acesso, revogação e prazo."""

    eeg = sessao_id.startswith("eeg:")
    model = EegResultSession if eeg else PatientResultSession
    sessao = db.get(model, sessao_id[4:] if eeg else sessao_id)
    if sessao is None or sessao.revoked_at is not None:
        return None
    if not hmac.compare_digest(
        sessao.token_hash, hashlib.sha256(segredo.encode()).hexdigest()
    ):
        return None
    limite = _como_utc(sessao.expires_at)
    if limite is None or limite <= agora():
        return None
    acesso = db.get(EegResultAccess if eeg else PatientResultAccess, sessao.access_id)
    if acesso is None or acesso.status == RESULTADO_REVOGADO:
        return None
    if is_expired(acesso):
        return None
    if eeg:
        from .eeg_results import valid_document
        if valid_document(db, acesso) is None:
            return None
    return sessao, acesso


def revoke_sessions(db: Session, acesso: PatientResultAccess) -> int:
    model = EegResultSession if isinstance(acesso, EegResultAccess) else PatientResultSession
    vivas = db.execute(
        select(model).where(
            model.access_id == acesso.id,
            model.revoked_at.is_(None),
        )
    ).scalars().all()
    momento = agora()
    for sessao in vivas:
        sessao.revoked_at = momento
    return len(vivas)


# ------------------------------------------- leitura ESTREITA do portal
#
# O processo público lê o MÍNIMO de colunas de que precisa, em vez de
# carregar as entidades inteiras pelo ORM. Não é preciosismo: é o que
# permite dar ao papel de banco do portal um GRANT por COLUNA
# (scripts/sql/m26-4-portal-db-role.sql). Com `db.get(Person, ...)` o
# SELECT traria `cpf`, `observacao` e o resto do cadastro — e o GRANT teria
# de ser da tabela toda. Do jeito que está, o CPF de um paciente não é
# legível pelo processo que está na internet nem que alguém o peça.


@dataclass(frozen=True)
class PacientePortal:
    id: str
    nome_completo: str
    data_nascimento: date | None
    arquivado: bool


@dataclass(frozen=True)
class ExamePortal:
    id: str
    data_exame: date | None


@dataclass(frozen=True)
class VersaoPortal:
    id: str
    report_document_id: str
    kind: str
    version_number: int
    storage_path: str
    sha256: str
    size_bytes: int
    page_count: int


def load_patient(db: Session, person_id: str) -> PacientePortal | None:
    linha = db.execute(
        select(
            Person.id,
            Person.nome_completo,
            Person.data_nascimento,
            Person.arquivado,
        ).where(Person.id == person_id)
    ).first()
    return PacientePortal(*linha) if linha else None


def load_exam(db: Session, exam_id: str) -> ExamePortal | None:
    linha = db.execute(
        select(SpirometryExam.id, SpirometryExam.data_exame).where(
            SpirometryExam.id == exam_id
        )
    ).first()
    return ExamePortal(*linha) if linha else None


_COLUNAS_VERSAO = (
    ReportDocumentVersion.id,
    ReportDocumentVersion.report_document_id,
    ReportDocumentVersion.kind,
    ReportDocumentVersion.version_number,
    ReportDocumentVersion.storage_path,
    ReportDocumentVersion.sha256,
    ReportDocumentVersion.size_bytes,
    ReportDocumentVersion.page_count,
)


# -------------------------------------------------------- os documentos


def signed_version(
    db: Session, acesso: PatientResultAccess
) -> VersaoPortal | None:
    """EXATAMENTE a versão apontada pelo acesso. Nunca "o último PDF"."""

    if isinstance(acesso, EegResultAccess):
        from .eeg_results import valid_document
        return valid_document(db, acesso)
    linha = db.execute(
        select(*_COLUNAS_VERSAO).where(
            ReportDocumentVersion.id == acesso.report_document_version_id
        )
    ).first()
    if linha is None:
        return None
    versao = VersaoPortal(*linha)
    # Contenção redundante de propósito: a versão TEM de pertencer ao mesmo
    # laudo do acesso. Se um dia alguém apontar a coluna para outro
    # documento, o download morre aqui em vez de entregar o PDF errado.
    if versao.report_document_id != acesso.report_document_id:
        return None
    return versao


def technical_version(
    db: Session, acesso: PatientResultAccess
) -> VersaoPortal | None:
    """A MIR original do MESMO laudo — a versão `original` deste documento.

    O vínculo é pelo `report_document_id` do acesso, que por sua vez nasceu
    do exame daquela pessoa. Não há caminho aqui por onde o técnico de outro
    exame entre.
    """

    if isinstance(acesso, EegResultAccess):
        return None
    linha = db.execute(
        select(*_COLUNAS_VERSAO)
        .where(
            ReportDocumentVersion.report_document_id
            == acesso.report_document_id,
            ReportDocumentVersion.kind == "original",
        )
        .order_by(ReportDocumentVersion.version_number.desc())
    ).first()
    return VersaoPortal(*linha) if linha else None


# ------------------------------------------- M26.19 — verificação pública
#
# A sexta coisa que a superfície pública sabe fazer: confirmar que um código
# impresso no rodapé de um laudo corresponde a um documento real e liberado.
# Sem sessão, sem 2º fator — qualquer pessoa com o código (a própria
# paciente, um convênio, um empregador) pode conferir. Por isso o retorno é
# ainda mais estreito que o do acesso pessoal: nada de paciente, nada de
# exame, nada clínico — só o que já está impresso no papel.


@dataclass(frozen=True)
class LaudoVerificacaoPortal:
    id: str
    public_code: str
    validation_code: str
    status: str
    released_at: datetime | None
    released_physician_profile_id: str | None
    current_version_id: str | None


@dataclass(frozen=True)
class MedicaVerificacaoPortal:
    id: str
    professional_name: str
    crm_number: str | None
    crm_state: str | None
    crm_display: str | None
    rqe: str | None


def find_report_by_validation_code(
    db: Session, codigo: str
) -> LaudoVerificacaoPortal | None:
    linha = db.execute(
        select(
            ReportDocument.id,
            ReportDocument.public_code,
            ReportDocument.validation_code,
            ReportDocument.status,
            ReportDocument.released_at,
            ReportDocument.released_physician_profile_id,
            ReportDocument.current_version_id,
        ).where(ReportDocument.validation_code == codigo)
    ).first()
    return LaudoVerificacaoPortal(*linha) if linha else None


def load_physician_public(
    db: Session, profile_id: str
) -> MedicaVerificacaoPortal | None:
    """Só o registro profissional PÚBLICO — o mesmo que já sai no rodapé do
    laudo (nome, CRM, RQE). Nada do que vive na conta de autenticação."""

    linha = db.execute(
        select(
            PhysicianProfile.id,
            PhysicianProfile.professional_name,
            PhysicianProfile.crm_number,
            PhysicianProfile.crm_state,
            PhysicianProfile.crm_display,
            PhysicianProfile.rqe,
        ).where(PhysicianProfile.id == profile_id)
    ).first()
    return MedicaVerificacaoPortal(*linha) if linha else None


def version_sha256(db: Session, version_id: str) -> str | None:
    """Só o hash — é o único pedaço de `VersaoPortal` que a verificação usa."""

    linha = db.execute(
        select(ReportDocumentVersion.sha256).where(
            ReportDocumentVersion.id == version_id
        )
    ).first()
    return linha[0] if linha else None


# ------------------------------------------------------------- WhatsApp


def _primeiro_nome(nome: str) -> str:
    partes = [p for p in (nome or "").strip().split() if p]
    return partes[0] if partes else "paciente"


MENSAGEM_WHATSAPP = (
    "Olá, {primeiro_nome}.\n\n"
    "Seu resultado de espirometria realizado pela SoproLife já está "
    "disponível.\n\n"
    "Acesse com segurança pelo link:\n"
    "{link}\n\n"
    "Para visualizar os documentos, será necessário confirmar sua data de "
    "nascimento.\n\n"
    "SoproLife Diagnósticos e Soluções em Saúde"
)


def build_message(pessoa, link: str) -> str:
    """A mensagem pronta. Sem resultado clínico, sem CPF, sem código interno.

    O que ela contém: primeiro nome, o fato de existir um resultado de
    espirometria, o link e a instrução do segundo fator. Nada do laudo.
    """

    return MENSAGEM_WHATSAPP.format(
        primeiro_nome=_primeiro_nome(pessoa.nome_completo), link=link
    )


def patient_phone(db: Session, pessoa) -> PersonContact | None:
    """O telefone discável do paciente, se houver. Ausência não é erro."""

    contatos = db.execute(
        select(PersonContact).where(
            PersonContact.person_id == pessoa.id,
            PersonContact.ativo.is_(True),
            PersonContact.nao_discavel.is_(False),
            PersonContact.tipo.in_(["whatsapp", "telefone"]),
        )
    ).scalars().all()
    if not contatos:
        return None
    principais = [c for c in contatos if c.principal]
    whatsapp = [c for c in (principais or contatos) if c.tipo == "whatsapp"]
    return (whatsapp or principais or contatos)[0]


# ------------------------------------------------ M26.31 — convite Instagram
#
# O endereço do perfil oficial vive AQUI, uma vez. Ele já aparece no site
# público, mas lá é MARKUP de página (header, rodapé, `sameAs` do JSON-LD) —
# marcação não é fonte de configuração para o painel, e o site público está
# fora do alcance desta tela. O que não existia era um ponto no núcleo que
# soubesse o perfil; a alternativa seria a URL solta no JavaScript da tela de
# laudos, onde ninguém a encontraria para trocar. Mudou o perfil: muda esta
# linha, e a mensagem inteira acompanha.
INSTAGRAM_URL = "https://www.instagram.com/soprolife"

MENSAGEM_INSTAGRAM = (
    "Olá, {primeiro_nome}.\n\n"
    "Acompanhe a SoproLife diariamente no Instagram para receber "
    "informações, orientações e conteúdos sobre saúde respiratória:\n"
    "{instagram}\n\n"
    "SoproLife Diagnósticos e Soluções em Saúde"
)

# M26.32 — a mesma mensagem quando há publicação recente para mostrar.
#
# Duas escolhas de formatação que FAVORECEM a prévia, sem prometê-la: quem
# decide se renderiza o cartão é o WhatsApp (e o que o Instagram serve a
# ele), não nós. Não existe aqui, e não deve existir, prévia própria.
#
#   - o permalink ocupa uma linha sozinho — URL isolada é a forma que o
#     WhatsApp reconhece melhor; colada a texto, costuma virar só link azul;
#   - o @ do perfil fecha a mensagem como TEXTO, não como segunda URL —
#     havendo duas URLs, a prévia tende a sair da primeira, e a primeira
#     tem de ser a publicação.
MENSAGEM_INSTAGRAM_PUBLICACAO = (
    "Olá, {primeiro_nome}.\n\n"
    "Acompanhe a SoproLife diariamente no Instagram para receber "
    "informações, orientações e conteúdos sobre saúde respiratória.\n\n"
    "Veja nossa publicação mais recente:\n"
    "{publicacao}\n\n"
    "Siga @soprolife para acompanhar as próximas publicações.\n\n"
    "SoproLife Diagnósticos e Soluções em Saúde"
)


def build_instagram_message(pessoa, publicacao: str | None = None) -> str:
    """O convite pronto: primeiro nome, o convite e um endereço só.

    `publicacao` é o permalink da última publicação, quando a integração
    oficial da Meta conseguiu obtê-lo. Ausente — porque não há credencial,
    porque a Meta não respondeu ou porque a conta não tem publicação — a
    mensagem é a do perfil, que é exatamente a M26.31. O padrão é `None` de
    propósito: nenhum chamador é obrigado a saber que a integração existe.

    Deliberadamente NÃO carrega o link do resultado. São duas conversas
    diferentes, e juntá-las faria o token do paciente viajar numa mensagem
    de relacionamento — que é a mensagem com mais chance de ser reencaminhada
    para o grupo da família.
    """

    primeiro_nome = _primeiro_nome(pessoa.nome_completo)
    if publicacao:
        return MENSAGEM_INSTAGRAM_PUBLICACAO.format(
            primeiro_nome=primeiro_nome, publicacao=publicacao
        )
    return MENSAGEM_INSTAGRAM.format(
        primeiro_nome=primeiro_nome,
        instagram=INSTAGRAM_URL,
    )


def whatsapp_url(telefone_normalizado: str, mensagem: str) -> str:
    """`wa.me` com a mensagem pronta — o operador só aperta ENVIAR.

    Não existe integração oficial Meta WhatsApp Cloud API neste projeto (a
    auditoria da M26.4 confirmou), e improvisar bot ou automação de WhatsApp
    Web seria trocar uma entrega auditável por uma que a Meta derruba e que
    ninguém consegue explicar. Quando a Cloud API entrar, ela vira outro
    CANAL do mesmo serviço — este arquivo não muda de forma.
    """

    return f"https://wa.me/{telefone_normalizado}?text={quote(mensagem)}"
