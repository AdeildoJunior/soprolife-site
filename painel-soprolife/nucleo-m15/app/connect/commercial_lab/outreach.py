"""Planejamento de tarefas do CRM e revisão de respostas transacionais."""
import hmac
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select

from ..adapters import keyed_digest
from ..engine import SERVICE_WINDOW
from ...models import ConnectOutbox, ConnectSuppression, EegExam, Followup, Interaction
from ...ids import allocate_public_code
from ...services import followup, funnel
from .agenda import exam_for, reservation_day

TASK_TYPES = {"recovery": "lead_sem_atendimento", "reminder": "lembrete_agendamento", "followup": "manual"}
TEXT = {
    "recovery": "Olá! Ainda podemos ajudar com seu atendimento?",
    "reminder": "Olá! Lembramos que há um atendimento agendado. Podemos ajudar com a confirmação?",
    "followup": "Olá! Podemos ajudar com o acompanhamento do seu atendimento?",
}


def accepted_reply(db, conversation, *, latest=False, since=None):
    aggregate = func.max if latest else func.min
    stmt = select(aggregate(ConnectOutbox.sent_at)).where(
        ConnectOutbox.tenant == conversation.tenant, ConnectOutbox.conversation_id == conversation.id,
        ConnectOutbox.state == "sent")
    if since is not None:
        stmt = stmt.where(ConnectOutbox.sent_at >= since)
    return funnel.aware(db.scalar(stmt))


def sync_reply(db, conversation, lead, user):
    sent = accepted_reply(db, conversation, since=lead.primeiro_contato_em)
    if sent and not lead.primeira_resposta_em:
        lead.primeira_resposta_em = sent
        if lead.status_funil == "NOVO_CONTATO":
            lead.status_funil, lead.etapa = "PRIMEIRA_RESPOSTA", "em_contato"
        funnel.record(db, lead, "PRIMEIRA_RESPOSTA", user.id, at=sent)


def check_policy(db, conversation, directory, active_session, now):
    key = (conversation.tenant, conversation.channel, conversation.account_id, conversation.sender_ref)
    policy = directory.policy(conversation.tenant, conversation.identity_person_id)
    if (conversation.state == "blocked" or db.get(ConnectSuppression, key)
            or policy.archived or policy.do_not_contact
            or policy.consent_whatsapp == "revogado"):
        raise HTTPException(409, "contact_blocked")
    if conversation.channel == "whatsapp" and policy.consent_whatsapp != "concedido":
        raise HTTPException(409, "consent_required")
    from ...config import get_settings
    if get_settings().connect_privacy_onboarding:
        # CONNECT-PRIVACY-02 — recuperação comercial é contato PROATIVO: exige consentimento de
        # lembretes vigente (do interlocutor ou, com pessoa confirmada, o canônico da pessoa).
        from .. import privacy as pv
        from ..privacy_engine import _HOOK
        catalog = _HOOK.catalog if _HOOK else pv.PolicyCatalog.load()
        person = conversation.identity_person_id if conversation.identity_status == "confirmed" else None
        ledger = pv.SqlLedger(db)
        snap = pv.snapshot(ledger.events(conversation.tenant, conversation.sender_ref),
                           catalog.current(conversation.tenant), person_id=person,
                           minor_hint=bool(person and directory.is_minor(conversation.tenant, person)),
                           canonical=ledger.canonical(conversation.tenant, person) if person else None)
        ok, why = pv.allows(snap, "lembretes")
        if not ok:
            raise HTTPException(409, "privacy_lembretes_" + why)
    if conversation.channel == "webchat" and not active_session:
        raise HTTPException(409, "session_closed")
    inbound = funnel.aware(conversation.last_inbound_at)
    if inbound is None or not inbound <= now < inbound + SERVICE_WINDOW:
        raise HTTPException(409, "service_window_closed")


def recovery_due(db, conversation, lead, now):
    if lead.status_funil in (*funnel.CLOSED, "AGENDADO", "REMARCADO"):
        return False
    inbound = funnel.aware(conversation.last_inbound_at)
    sent = accepted_reply(db, conversation, latest=True)
    if inbound is None or (sent and inbound > sent):
        return False
    delay = timedelta(minutes=10) if conversation.channel == "webchat" else timedelta(hours=2)
    return now >= (sent or inbound) + delay


def plan(db, person, lead, kind, due):
    # Uma recuperação por oportunidade, mesmo com outra chave após conclusão.
    if kind == "recovery":
        existing = db.scalar(select(Followup).where(Followup.person_id == person.id,
            Followup.origem_entidade == "leads", Followup.origem_id == lead.id,
            Followup.tipo == TASK_TYPES[kind]).order_by(Followup.created_at.desc()))
        if existing:
            return existing
    task, reason = followup.schedule_followup(db, person, TASK_TYPES[kind], "leads", lead.id,
                                              due=due, due_manual=kind == "followup")
    if task is None:
        raise HTTPException(409, reason)
    return task


def sync_reminder(db, person, exam, *, today):
    origin = "eeg_exams" if isinstance(exam, EegExam) else "spirometry_exams"
    day = reservation_day(exam)
    due = max(today, day - timedelta(days=1)) if day else None
    task, _ = followup.sync_followup_for_origin(db, person, TASK_TYPES["reminder"], origin, exam.id,
                                                due=due, active=day is not None)
    return task


def task_scope(db, link, lead):
    exam = exam_for(db, link)
    clauses = [and_(Followup.origem_entidade == "leads", Followup.origem_id == lead.id,
                    Followup.tipo.in_((TASK_TYPES["recovery"], TASK_TYPES["followup"])))]
    if exam:
        origin = "eeg_exams" if isinstance(exam, EegExam) else "spirometry_exams"
        clauses.append(and_(Followup.origem_entidade == origin, Followup.origem_id == exam.id,
                            Followup.tipo == TASK_TYPES["reminder"]))
    return exam, select(Followup).where(Followup.person_id == lead.person_id, or_(*clauses))


def review(db, conversation, lead, link, task_id, user, key, now):
    exam, scoped = task_scope(db, link, lead)
    task = db.scalar(scoped.where(Followup.id == task_id).with_for_update())
    if task is None:
        raise HTTPException(404, "task_not_found")
    if (task.status != "pendente" or task.due_date is None
            or task.due_date > now.astimezone(funnel.TZ).date()
            or task.controlado_por_parceiro or task.contact_person_id not in (None, task.person_id)):
        raise HTTPException(409, "task_not_eligible")
    kind = next(kind for kind, label in TASK_TYPES.items() if label == task.tipo)
    day = reservation_day(exam)
    if kind == "reminder" and (not day or day < now.astimezone(funnel.TZ).date()):
        raise HTTPException(409, "reservation_unavailable")
    if kind == "recovery" and not recovery_due(db, conversation, lead, now):
        raise HTTPException(409, "recovery_not_due")
    # Inclui a versão da conversa e as evidências que podem mudar fora dela.
    preview = TEXT[kind]
    proof = keyed_digest(key, "connect07-review", repr((
        conversation.id, conversation.version, lead.person_id, lead.status_funil,
        task.id, task.due_date, user.id, day, getattr(exam, "agendado_para", None),
        accepted_reply(db, conversation, latest=True), preview,
    )))
    return task, preview, proof


def approve(db, engine, directory, conversation, task, preview, proof, command, user):
    if not hmac.compare_digest(proof, command.review):
        raise HTTPException(409, "review_changed")
    message = engine.reply(conversation.tenant, conversation.id, preview, user.id, directory,
                           reply_key=command.key)
    delivery = engine.delivery(conversation.tenant, conversation.id, message.id)
    if not delivery or delivery.state != "sent":
        # O rollback externo também desfaz item de outbox, aceite e cotas desta operação.
        raise HTTPException(409, "simulation_not_accepted")
    if conversation.channel == "whatsapp":
        followup.record_confirmed_interaction(db, task, user.id, None, "connect_simulado")
    else:
        db.add(Interaction(public_code=allocate_public_code(db, "interactions"),
                           person_id=task.person_id, canal=conversation.channel, direcao="enviado",
                           resultado="connect_simulado", user_id=user.id, followup_id=task.id))
        task.tentativas += 1
    followup.complete_followup(db, task, user.id, resultado="connect_simulado")
    return {"task_id": task.id, "delivery_id": delivery.id, "simulated": True}
