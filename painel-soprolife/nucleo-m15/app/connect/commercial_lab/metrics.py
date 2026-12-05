"""Coortes do funil vinculadas ao Connect, filtradas por marca no banco."""
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, select

from ...models import ConnectConversation, ConnectOutbox, EegExam, Lead
from ...services import funnel
from .models import CommercialLink


def conversions(db, tenant, start, end, now):
    if end < start or (end - start).days > 730 or end == date.max:
        funnel.fail("Período inválido (máximo 731 dias).")
    accepted = (select(func.min(ConnectOutbox.sent_at)).where(
        ConnectOutbox.tenant == tenant, ConnectOutbox.state == "sent",
        ConnectOutbox.conversation_id == CommercialLink.conversation_id,
        ConnectOutbox.sent_at >= Lead.primeiro_contato_em, ConnectOutbox.sent_at <= now).correlate(CommercialLink, Lead)
        .scalar_subquery())
    stmt = (select(Lead, ConnectConversation.channel, EegExam.realizado_em, accepted)
            .join(CommercialLink, CommercialLink.lead_id == Lead.id)
            .join(ConnectConversation, (ConnectConversation.id == CommercialLink.conversation_id)
                  & (ConnectConversation.tenant == tenant))
            .outerjoin(EegExam, EegExam.id == CommercialLink.eeg_exam_id)
            .where(CommercialLink.tenant == tenant,
                   Lead.primeiro_contato_em >= datetime.combine(start, time.min, funnel.TZ),
                   Lead.primeiro_contato_em < datetime.combine(end + timedelta(days=1), time.min, funnel.TZ),
                   Lead.primeiro_contato_em <= now))
    groups = defaultdict(list)
    rows = []
    for lead, channel, eeg_done, sent in db.execute(stmt):
        realized = lead.realizado_em if tenant == "soprolife" else eeg_done
        row = {"primeiro_contato_em": lead.primeiro_contato_em,
               "primeira_resposta_em": lead.primeira_resposta_em or sent,
               "agendado_em": lead.agendado_em, "realizado_em": realized,
               "status_funil": "EXAME_REALIZADO" if realized else lead.status_funil}
        rows.append(row)
        groups[channel, lead.unidade_pretendida, lead.partner_unit_id].append(row)
    return {"marca": tenant, "total": funnel.summarize(rows), "grupos": [
        {"canal": channel, "unidade": unit, "unidade_parceira_id": partner_unit, **funnel.summarize(group)}
        for (channel, unit, partner_unit), group in sorted(groups.items(), key=lambda item: str(item[0]))]}
