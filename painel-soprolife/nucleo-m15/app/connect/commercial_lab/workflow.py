from fastapi import HTTPException
from sqlalchemy import select

from .. import SIM_ACCOUNTS
from ..contracts import Channel
from ..directory import CoreDirectory
from ..omnichannel_lab import PROFILES, SITES
from ..omnichannel_lab.database import query
from ...audit import audit
from ...ids import allocate_public_code
from ...models import ConnectConversation, Followup, Lead, Person
from ...routers import funnel as funnel_api
from ...services import followup, funnel
from ...services.idempotency import payload_fingerprint
from . import agenda, outreach
from .models import CommercialLink, CommercialReceipt

CHANNEL_DIMENSIONS = {
    "instagram": ("instagram", "instagram_direct"), "webchat": ("site", "outro"),
    "whatsapp": ("nao_informado", "whatsapp"),
}
ACCOUNTS = {
    **{("instagram", account): tenant for account, tenant in PROFILES.items()},
    **{("webchat", account): tenant for account, tenant in SITES.items()},
    **{("whatsapp", acc.account_id): acc.tenant for acc in SIM_ACCOUNTS if acc.channel == Channel.WHATSAPP},
}


def locked_conversation(db, tenant, cid, user):
    stmt = select(ConnectConversation).where(
        ConnectConversation.id == cid, ConnectConversation.tenant == tenant)
    conversation = db.scalar(stmt)
    if not conversation or ACCOUNTS.get((conversation.channel, conversation.account_id)) != tenant:
        raise HTTPException(404, "conversation_not_found")
    session = None
    if conversation.channel == "webchat":
        # Mesmo ordenamento da entrada do chat e do adaptador 08-B.
        session = query(db, """SELECT cookie FROM omni_session
            WHERE origin=:origin AND sender=:sender AND closed_at IS NULL
            AND expires>clock_timestamp() FOR UPDATE""",
                        origin=conversation.account_id, sender=conversation.sender_ref).scalar()
    conversation = db.scalar(stmt.with_for_update().execution_options(populate_existing=True))
    if conversation is None:
        raise HTTPException(404, "conversation_not_found")
    if conversation.assigned_to != user.id:
        raise HTTPException(403, "conversation_owner_required")
    return conversation, bool(session)


def patient_matches(db, conversation, term):
    if conversation.observed_archived:
        return []
    directory = CoreDirectory(db)
    candidates = conversation.observed_candidate_ids or []
    restricted = conversation.observed_status in {"suggested", "ambiguous"}
    if term:
        found = directory.search(conversation.tenant, term, limit=30)
        candidates = [pid for pid in found if not restricted or pid in candidates]
    if not candidates:
        return []
    eligible = db.scalars(select(Person.id).where(Person.id.in_(candidates),
                                                 Person.legacy_source == "seed_demo")).all()
    return directory.describe(conversation.tenant, eligible)


def require_person(db, conversation, directory):
    person_id = conversation.identity_person_id
    if conversation.identity_status != "confirmed" or conversation.observed_archived or not person_id:
        raise HTTPException(409, "confirmed_patient_required")
    person = db.get(Person, person_id, with_for_update=True)
    if not person or person.legacy_source != "seed_demo" or not directory.exists(conversation.tenant, person_id):
        raise HTTPException(409, "synthetic_patient_required")
    return person


def open_lead(db, conversation, person, command, user, now):
    if db.get(CommercialLink, conversation.id):
        raise HTTPException(409, "lead_already_linked")
    origin, channel = CHANNEL_DIMENSIONS[conversation.channel]
    if command.lead_id:
        if conversation.tenant != "soprolife":
            raise HTTPException(409, "lead_brand_unverified")
        lead = funnel.lead_for_update(db, str(command.lead_id))
        if (lead.person_id != person.id or lead.canal_entrada != channel or lead.status_funil in funnel.CLOSED
                or db.scalar(select(CommercialLink).where(CommercialLink.lead_id == lead.id))):
            raise HTTPException(409, "lead_not_linkable")
        lead_id = lead.id
    else:
        first = funnel.aware(conversation.first_inbound_at)
        if first is None or first > now:
            raise HTTPException(409, "inbound_required")
        dimensions = funnel_api.Dimensions(
            origem_aquisicao=origin, canal_entrada=channel, unidade_pretendida=command.unit,
            servico_interesse="espirometria" if conversation.tenant == "soprolife" else "outro",
            partner_id=str(command.partner_id) if command.partner_id else None,
            partner_unit_id=str(command.partner_unit_id) if command.partner_unit_id else None,
        )
        funnel_api.check_dimensions(db, dimensions)
        lead = Lead(public_code=allocate_public_code(db, "leads"), person_id=person.id,
                    **dimensions.model_dump(), origem=funnel.ORIGINS[origin], primeiro_contato_em=first,
                    data_primeiro_contato=first.astimezone(funnel.TZ).date(),
                    data_primeiro_contato_precisao="dia", status_funil="NOVO_CONTATO", etapa="novo")
        db.add(lead)
        db.flush()
        funnel.record(db, lead, "NOVO_CONTATO", user.id, at=first)
        lead_id = lead.id
    db.add(CommercialLink(conversation_id=conversation.id, tenant=conversation.tenant, lead_id=lead_id))
    outreach.sync_reply(db, conversation, lead, user)
    db.flush()
    return {"lead_id": lead_id}


def linked_lead(db, conversation, person):
    link = db.get(CommercialLink, conversation.id)
    if not link or link.tenant != conversation.tenant:
        raise HTTPException(409, "lead_required")
    lead = funnel.lead_for_update(db, link.lead_id)
    if lead.person_id != person.id:
        raise HTTPException(409, "lead_patient_changed")
    return link, lead


def context(db, conversation, directory):
    person = require_person(db, conversation, directory)
    if db.get(CommercialLink, conversation.id) is None:
        return {"person_id": person.id, "lead": None, "tasks": []}
    link, lead = linked_lead(db, conversation, person)
    exam, tasks = outreach.task_scope(db, link, lead)
    return {"person_id": person.id, "lead": funnel_api.serialize(lead),
            "exam_id": exam.id if exam else None, "reservation_day": agenda.reservation_day(exam),
            "tasks": [{"id": task.id, "type": task.tipo, "status": task.status, "due": task.due_date}
                      for task in db.scalars(tasks.order_by(Followup.due_date, Followup.id).limit(50))]}


def lead_queue(db, tenant, user, now, offset):
    stmt = (select(ConnectConversation, Lead)
            .join(CommercialLink, CommercialLink.conversation_id == ConnectConversation.id)
            .join(Lead, Lead.id == CommercialLink.lead_id)
            .join(Person, Person.id == Lead.person_id)
            .where(ConnectConversation.tenant == tenant, CommercialLink.tenant == tenant,
                   ConnectConversation.assigned_to == user.id, ConnectConversation.identity_status == "confirmed",
                   ConnectConversation.observed_archived.is_(False), Person.legacy_source == "seed_demo",
                   ConnectConversation.identity_person_id == Lead.person_id,
                   Lead.status_funil.not_in(funnel.CLOSED))
            .order_by(Lead.primeiro_contato_em.desc(), Lead.id).offset(offset).limit(51))
    rows = db.execute(stmt).all()
    directory = CoreDirectory(db)
    items = []
    for conversation, lead in rows[:50]:
        if (ACCOUNTS.get((conversation.channel, conversation.account_id)) != tenant
                or not directory.exists(tenant, lead.person_id)):
            continue
        due = outreach.recovery_due(db, conversation, lead, now)
        if due:
            completed = db.scalar(select(Followup.id).where(
                Followup.person_id == lead.person_id, Followup.origem_entidade == "leads",
                Followup.origem_id == lead.id, Followup.tipo == outreach.TASK_TYPES["recovery"],
                Followup.status != "pendente").limit(1))
            due = completed is None
        if due:
            active = conversation.channel != "webchat" or bool(query(db, """SELECT 1 FROM omni_session
                WHERE origin=:origin AND sender=:sender AND closed_at IS NULL AND expires>clock_timestamp()""",
                origin=conversation.account_id, sender=conversation.sender_ref).scalar())
            try:
                outreach.check_policy(db, conversation, directory, active, now)
            except HTTPException:
                due = False
        items.append({"conversation_id": conversation.id, "lead_id": lead.id, "channel": conversation.channel,
                      "unit": lead.unidade_pretendida, "status": lead.status_funil, "recovery_due": due})
    return {"items": items, "next_offset": offset + 50 if len(rows) > 50 else None}


def execute(db, engine, conversation, active_session, command, request, user, key, now):
    fingerprint = payload_fingerprint(command.model_dump(mode="json"))
    receipt = db.get(CommercialReceipt, (conversation.id, str(command.key)))
    if receipt:
        if receipt.actor_id != user.id or receipt.fingerprint != fingerprint:
            raise HTTPException(409, "command_key_conflict")
        return {**receipt.result, "replayed": True}
    directory = CoreDirectory(db)
    result = apply(db, engine, conversation, active_session, command, request, user, key, now, directory)
    db.add(CommercialReceipt(conversation_id=conversation.id, key=str(command.key), actor_id=user.id,
                             fingerprint=fingerprint, result=result))
    audit(db, "connect.commercial." + command.action, "connect_conversations", conversation.id,
          user.id, request.state.request_id)
    db.commit()
    return {**result, "replayed": False}


def apply(db, engine, conversation, active_session, command, request, user, key, now, directory):
    kind = command.action
    if kind == "confirm":
        person_id = str(command.person_id)
        person = db.get(Person, person_id)
        if not person or person.legacy_source != "seed_demo" or conversation.observed_archived:
            raise HTTPException(404, "synthetic_patient_not_found")
        if db.get(CommercialLink, conversation.id) and conversation.identity_person_id != person_id:
            raise HTTPException(409, "lead_patient_already_linked")
        engine.confirm_identity(conversation.tenant, conversation.id, person_id, user.id, directory)
        return {"person_id": person_id}
    person = require_person(db, conversation, directory)
    if kind == "open_lead":
        return open_lead(db, conversation, person, command, user, now)
    link, lead = linked_lead(db, conversation, person)
    today = now.astimezone(funnel.TZ).date()
    if kind == "sync_reply":
        outreach.sync_reply(db, conversation, lead, user)
        return {"responded": lead.primeira_resposta_em is not None}
    if kind in {"schedule", "reschedule", "cancel"}:
        if (kind == "schedule" and conversation.tenant == "eeglife") != bool(command.modality):
            raise HTTPException(422, "eeg_modality_required_for_eeg_schedule")
        exam = agenda.change(db, link, lead, command, request, user, now)
        task = outreach.sync_reminder(db, person, exam, today=today)
        return {"exam_id": exam.id, "lead_status": lead.status_funil, "task_id": task.id if task else None}
    if kind in {"waiting", "lost"}:
        if lead.status_funil in funnel.CLOSED or agenda.reservation_day(agenda.exam_for(db, link)):
            raise HTTPException(409, "lead_closed_or_scheduled")
        event = "AGUARDANDO_RETORNO" if kind == "waiting" else "PERDIDO"
        funnel_api.transition(lead.id, funnel_api.Transition(evento=event, motivo=command.reason),
                              request, db, user)
        if kind == "lost":
            followup.sync_followup_for_origin(db, person, outreach.TASK_TYPES["recovery"],
                                              "leads", lead.id, due=None, active=False)
        return {"lead_status": lead.status_funil}
    if kind == "plan_followup":
        if command.due < today:
            raise HTTPException(422, "invalid_due_date")
        return {"task_id": outreach.plan(db, person, lead, "followup", command.due).id}
    outreach.check_policy(db, conversation, directory, active_session, now)
    if kind == "plan_recovery":
        if not outreach.recovery_due(db, conversation, lead, now):
            raise HTTPException(409, "recovery_not_due")
        return {"task_id": outreach.plan(db, person, lead, "recovery", today).id}
    task, text, proof = outreach.review(db, conversation, lead, link, str(command.task_id), user, key, now)
    result = outreach.approve(db, engine, directory, conversation, task, text, proof, command, user)
    outreach.sync_reply(db, conversation, lead, user)
    return result
