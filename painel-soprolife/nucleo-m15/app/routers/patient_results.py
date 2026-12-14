"""M26.4 — o lado ADMINISTRATIVO do portal de resultados.

Fica no Command Center, atrás do Tailscale e do papel operacional, e é onde
o link, o QR Code e a mensagem de WhatsApp aparecem. Nada disto existe na
superfície pública: o processo do portal não sabe gerar link nenhum, porque
não tem a chave que os deriva.

Quatro ações, todas sobre UM laudo:

    GET    …/acesso-resultado           o que existe hoje (+ link, QR, mensagem)
    POST   …/acesso-resultado           gerar — ou regerar, matando o anterior
    POST   …/acesso-resultado/revogar   matar o link e derrubar sessões
    POST   …/acesso-resultado/enviado   registrar que o operador abriu o envio

O link e o QR **não** entram na listagem da fila. Um token por linha, em
resposta de lote, ficaria na memória do navegador de todo mundo que abre a
tela — e a tela abre sozinha. Aqui ele só sai quando alguém pede aquele
laudo, e a saída é auditada.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..db import get_db
from ..errors import ReportDomainError, resolve_request_id
from ..models import (
    RESULTADO_ACESSADO,
    RESULTADO_DISPONIVEL,
    RESULTADO_ENVIADO,
    RESULTADO_REVOGADO,
    ExternalSignedDocument,
    PatientResultAccess,
    Person,
    ReportDocument,
    SpirometryExam,
    User,
)
from ..security import ROLE_OPERACIONAL, require_role
from ..services import followup
from ..services import instagram_feed
from ..services import patient_results as prs
from ..services.qrcode_svg import to_svg

router = APIRouter(prefix="/laudos", tags=["resultados-paciente"])

STATUS_ROTULOS = {
    RESULTADO_DISPONIVEL: "Disponível",
    RESULTADO_ENVIADO: "Enviado",
    RESULTADO_ACESSADO: "Acessado",
    RESULTADO_REVOGADO: "Revogado",
}

MOTIVO_SEM_TELEFONE = "Telefone não cadastrado"


class PedidoDeGeracao(BaseModel):
    # Regerar é destrutivo para o link ANTERIOR, então é explícito. Sem esta
    # flag a chamada é idempotente e devolve o que já existe.
    regenerar: bool = False


class PedidoDeRevogacao(BaseModel):
    motivo: str = Field(min_length=3, max_length=120)


class PedidoDeEnvio(BaseModel):
    canal: str = Field(default="whatsapp_manual", max_length=40)


def _exigir_portal() -> None:
    if not get_settings().portal_enabled:
        raise ReportDomainError(
            503,
            "portal_desabilitado",
            "O portal de resultados não está habilitado nesta instalação.",
        )


def _documento(db: Session, document_id: str) -> ReportDocument:
    documento = db.get(ReportDocument, document_id)
    if documento is None:
        raise ReportDomainError(404, "laudo_nao_encontrado", "Laudo não encontrado.")
    return documento


def _acesso(db: Session, document_id: str) -> PatientResultAccess | None:
    return db.execute(
        select(PatientResultAccess).where(
            PatientResultAccess.report_document_id == document_id
        )
    ).scalar_one_or_none()


def _iso(valor) -> str | None:
    return valor.isoformat() if valor else None


def resumo_do_acesso(acesso: PatientResultAccess | None) -> dict:
    """O que a FILA mostra: estado e datas. Sem link, sem QR, sem token.

    É esta função que o `list_delivery_queue` usa. Ela existe separada de
    `_detalhe` justamente para que seja impossível o token cair numa
    resposta de lote por descuido de quem editar a fila depois.
    """

    if acesso is None:
        return {"existe": False}
    return {
        "existe": True,
        "status": acesso.status,
        "status_rotulo": STATUS_ROTULOS.get(acesso.status, acesso.status),
        "criado_em": _iso(acesso.created_at),
        "enviado_em": _iso(acesso.sent_at),
        "primeiro_acesso_em": _iso(acesso.first_access_at),
        "ultimo_acesso_em": _iso(acesso.last_access_at),
        "revogado_em": _iso(acesso.revoked_at),
        "expira_em": _iso(acesso.expires_at),
        "expirado": prs.is_expired(acesso),
        # Para a equipe: o link está em resfriamento ou travado por
        # tentativas erradas? A saída legítima é "Gerar novo link".
        "bloqueado": prs.is_locked(acesso),
        "travado": prs.is_hard_locked(acesso),
        "downloads": acesso.download_count,
    }


def _detalhe(db: Session, acesso: PatientResultAccess) -> dict:
    """Resumo + o material de entrega: link, QR e mensagem pronta."""

    token = prs.derive_token(acesso.id, acesso.generation)
    link = prs.public_url(token)
    pessoa = db.get(Person, acesso.person_id)
    corpo = resumo_do_acesso(acesso)
    corpo["link"] = link
    # QR sempre para a PÁGINA, jamais para o PDF. Um QR que abrisse o
    # arquivo direto seria um documento médico sem segundo fator, colado
    # numa folha que qualquer um fotografa.
    corpo["qr_svg"] = to_svg(link)
    mensagem = prs.build_message(pessoa, link) if pessoa else ""
    corpo["mensagem"] = mensagem
    contato = prs.patient_phone(db, pessoa) if pessoa else None
    if contato is None:
        corpo["whatsapp"] = {
            "disponivel": False,
            "motivo": MOTIVO_SEM_TELEFONE,
        }
    else:
        corpo["whatsapp"] = {
            "disponivel": True,
            "telefone": contato.valor,
            "url": prs.whatsapp_url(contato.valor_normalizado, mensagem),
        }
    return corpo


@router.get("/{document_id}/acesso-resultado")
def ver_acesso(
    document_id: str,
    request: Request,
    db: Session = Depends(get_db),
    operador: User = Depends(require_role(ROLE_OPERACIONAL)),
) -> dict:
    """Mostra o acesso deste laudo. Só aqui o link é derivado e auditado."""

    _exigir_portal()
    _documento(db, document_id)
    acesso = _acesso(db, document_id)
    if acesso is None:
        return {"existe": False}
    audit(
        db,
        "resultado_acesso_link_exibido",
        entidade="patient_result_accesses",
        entidade_id=acesso.id,
        user_id=operador.id,
        request_id=resolve_request_id(request.headers.get("X-Request-ID")),
        detalhes={"status": acesso.status},
    )
    corpo = _detalhe(db, acesso)
    db.commit()
    return corpo


@router.post("/{document_id}/acesso-resultado")
def gerar_acesso(
    document_id: str,
    payload: PedidoDeGeracao,
    request: Request,
    db: Session = Depends(get_db),
    operador: User = Depends(require_role(ROLE_OPERACIONAL)),
) -> dict:
    """Gera o acesso de um laudo histórico, ou troca o link por um novo.

    Existe porque a automação vale **daqui para frente**: nenhum resultado
    antigo é enviado a ninguém sozinho. Para os laudos que já estavam
    assinados quando a M26.4 subiu, alguém clica — um por um, com nome do
    paciente na tela.
    """

    _exigir_portal()
    documento = _documento(db, document_id)
    request_id = resolve_request_id(request.headers.get("X-Request-ID"))
    acesso = _acesso(db, document_id)

    if acesso is not None and not payload.regenerar:
        return _detalhe(db, acesso)

    if acesso is not None:
        prs.regenerate(db, acesso, user_id=operador.id, request_id=request_id)
        db.commit()
        return _detalhe(db, acesso)

    assinado = db.execute(
        select(ExternalSignedDocument)
        .where(ExternalSignedDocument.report_document_id == documento.id)
        .where(ExternalSignedDocument.status.in_(prs.ESTADOS_ENTREGAVEIS_MANUAL))
        .order_by(ExternalSignedDocument.received_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if assinado is None:
        raise ReportDomainError(
            409,
            "sem_laudo_assinado",
            "Este laudo ainda não tem um PDF assinado pronto para entrega.",
        )
    criado = prs.ensure_access(
        db,
        assinado,
        user_id=operador.id,
        request_id=request_id,
        permitir_entregue=True,
    )
    if criado is None:
        raise ReportDomainError(
            409,
            "acesso_nao_pode_ser_criado",
            "Não foi possível criar o acesso deste laudo.",
        )
    db.commit()
    return _detalhe(db, criado)


@router.post("/{document_id}/acesso-resultado/revogar")
def revogar_acesso(
    document_id: str,
    payload: PedidoDeRevogacao,
    request: Request,
    db: Session = Depends(get_db),
    operador: User = Depends(require_role(ROLE_OPERACIONAL)),
) -> dict:
    """Link morto na hora, PDF fechado, sessão aberta derrubada junto."""

    _exigir_portal()
    _documento(db, document_id)
    acesso = _acesso(db, document_id)
    if acesso is None:
        raise ReportDomainError(
            404, "acesso_nao_encontrado", "Este laudo não tem acesso gerado."
        )
    prs.revoke(
        db,
        acesso,
        user_id=operador.id,
        motivo=payload.motivo,
        request_id=resolve_request_id(request.headers.get("X-Request-ID")),
    )
    db.commit()
    return resumo_do_acesso(acesso)


@router.post("/{document_id}/acesso-resultado/enviado")
def marcar_enviado(
    document_id: str,
    payload: PedidoDeEnvio,
    request: Request,
    db: Session = Depends(get_db),
    operador: User = Depends(require_role(ROLE_OPERACIONAL)),
) -> dict:
    """Registra que o operador ABRIU o envio — não que o paciente recebeu.

    Chamado quando ele clica em "Enviar pelo WhatsApp" ou copia o link. O
    sistema não tem como saber se a mensagem chegou; dizer "entregue" aqui
    seria inventar um fato.
    """

    _exigir_portal()
    _documento(db, document_id)
    acesso = _acesso(db, document_id)
    if acesso is None:
        raise ReportDomainError(
            404, "acesso_nao_encontrado", "Este laudo não tem acesso gerado."
        )
    if acesso.status == RESULTADO_REVOGADO:
        raise ReportDomainError(
            409, "acesso_revogado", "Este acesso foi revogado."
        )
    prs.mark_sent(
        db,
        acesso,
        user_id=operador.id,
        canal=payload.canal[:40],
        request_id=resolve_request_id(request.headers.get("X-Request-ID")),
    )
    db.commit()
    return resumo_do_acesso(acesso)


# ---------------------------------------------- M26.31 — convite Instagram


MOTIVO_NAO_CONTATAR = "Paciente pediu para não ser contatado"
MOTIVO_CONSENTIMENTO_REVOGADO = "Consentimento de WhatsApp revogado"


def _destino_do_convite(db: Session, pessoa: Person) -> dict:
    """A quem o convite pode ir — e, quando não pode, por quê.

    Ordem deliberada: as duas RECUSAS do paciente vêm antes da existência do
    telefone. Um cadastro com `nao_contatar` e número válido não é "pronto
    para enviar"; dizer "Telefone não cadastrado" ali seria mentir sobre o
    motivo. Esta mensagem é de relacionamento, não a entrega de um laudo:
    quem pediu silêncio, ou revogou o consentimento, fica de fora.

    Esta função decide SOZINHA, sem olhar a mensagem, porque ela roda ANTES
    de qualquer coisa — inclusive antes de a Meta ser consultada (ver
    `ver_convite_instagram`).
    """

    if pessoa.nao_contatar:
        return {"disponivel": False, "motivo": MOTIVO_NAO_CONTATAR}
    if followup.whatsapp_consent_status(db, pessoa.id) == "revogado":
        return {"disponivel": False, "motivo": MOTIVO_CONSENTIMENTO_REVOGADO}
    contato = prs.patient_phone(db, pessoa)
    if contato is None:
        return {"disponivel": False, "motivo": MOTIVO_SEM_TELEFONE}
    return {"disponivel": True, "telefone": contato.valor_normalizado}


@router.get("/{document_id}/convite-instagram")
def ver_convite_instagram(
    document_id: str,
    request: Request,
    db: Session = Depends(get_db),
    operador: User = Depends(require_role(ROLE_OPERACIONAL)),
) -> dict:
    """O convite para seguir o Instagram, pronto para o WhatsApp do paciente.

    NÃO é entrega de resultado: não deriva token, não cria nem altera
    `patient_result_accesses` e não registra envio — `sent_at` continua
    significando exatamente "o operador abriu o envio DO RESULTADO". O que
    esta rota reaproveita é o telefone discável do cadastro e o mesmo
    `wa.me` do painel, para que não nasça um segundo jeito de montar
    mensagem de paciente.

    O número não entra na fila (ver `_patient_reference`): sai daqui, para
    UM laudo, com clique explícito e auditado — a mesma regra do link do
    resultado.
    """

    documento = _documento(db, document_id)
    exame = db.get(SpirometryExam, documento.spirometry_exam_id)
    pessoa = (
        db.get(Person, exame.person_id)
        if exame is not None and exame.person_id
        else None
    )
    if pessoa is None:
        raise ReportDomainError(
            404,
            "laudo_sem_paciente",
            "Este laudo não tem paciente vinculado.",
        )
    if pessoa.arquivado:
        raise ReportDomainError(
            409,
            "paciente_arquivado",
            "Este cadastro está arquivado e não recebe mensagens.",
        )
    # Primeiro a pergunta que pode encerrar o assunto: ESTE paciente pode
    # ser contatado? Só depois se procura o que mandar a ele.
    destino = _destino_do_convite(db, pessoa)

    # M26.32 — a publicação mais recente, quando a integração oficial da
    # Meta estiver configurada e respondendo. Esta chamada NÃO levanta
    # exceção e NÃO bloqueia: sem credencial, com a Meta fora do ar ou com
    # token vencido, `permalink` vem `None` e a mensagem é a do perfil —
    # o mesmo convite que a M26.31 entrega hoje.
    #
    # Ela fica DEPOIS da checagem de destino de propósito. Quem pediu para
    # não ser contatado, quem revogou o consentimento e quem não tem
    # telefone discável não geram tráfego para a Meta: não se gasta chamada
    # externa (nem se registra uso num serviço de terceiro) por causa de
    # uma mensagem que já se sabe que não vai sair. Nenhum dado do paciente
    # participa da consulta — ela é sobre a CONTA da clínica —, e manter
    # essa ordem é o que garante que isso continue verdade mesmo se alguém
    # um dia quiser "personalizar" o feed.
    publicacao = (
        instagram_feed.ultima_publicacao(get_settings())
        if destino["disponivel"]
        else instagram_feed.NAO_CONSULTADO
    )
    mensagem = prs.build_instagram_message(pessoa, publicacao.permalink)
    zap = (
        {
            "disponivel": True,
            "url": prs.whatsapp_url(destino["telefone"], mensagem),
        }
        if destino["disponivel"]
        else destino
    )
    audit(
        db,
        "convite_instagram_exibido",
        entidade="report_documents",
        entidade_id=documento.id,
        user_id=operador.id,
        request_id=resolve_request_id(request.headers.get("X-Request-ID")),
        detalhes={
            "report_code": documento.public_code,
            "canal": "whatsapp_manual",
            "status": "disponivel" if zap["disponivel"] else "indisponivel",
            # Qual das três origens montou a mensagem. É o único registro
            # da integração: estado, nunca credencial.
            "fonte_instagram": publicacao.fonte,
        },
    )
    db.commit()
    # A resposta é exatamente a da M26.31: perfil, mensagem e destino. O
    # estado da integração (`publicacao.fonte`) fica SÓ na trilha acima —
    # a tela não o usa, e informação interna que ninguém consome numa
    # resposta HTTP é superfície sem dono.
    return {
        "instagram_url": prs.INSTAGRAM_URL,
        "mensagem": mensagem,
        "whatsapp": zap,
    }
