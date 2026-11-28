"""Delega as mutações às operações existentes de agenda e funil."""
from sqlalchemy import select

from ...models import EegEnrollment, EegExam, SpirometryExam
from ...routers import eeg, funnel as funnel_api
from ...schemas import EegExameCreate, EegExameStatusUpdate
from ...services import eeg_flow, funnel

PENDING = ("Agendado", "Aguardando", "Remarcado")
EEG_PENDING = (eeg_flow.AGENDADO, eeg_flow.CONFIRMADO)


def exam_for(db, link):
    if link.tenant == "eeglife":
        return db.get(EegExam, link.eeg_exam_id, with_for_update=True) if link.eeg_exam_id else None
    exams = db.scalars(select(SpirometryExam).where(
        SpirometryExam.lead_id == link.lead_id).with_for_update()).all()
    if len(exams) > 1:
        funnel.fail("Selecione a reserva na agenda de espirometria.", 409)
    return exams[0] if exams else None


def reservation_day(exam):
    if isinstance(exam, EegExam):
        if exam.status in EEG_PENDING and exam.agendado_para:
            return funnel.aware(exam.agendado_para).astimezone(funnel.TZ).date()
    elif exam and exam.status in PENDING:
        return exam.data_exame
    return None


def change(db, link, lead, command, request, user, now):
    exam = exam_for(db, link)
    kind, when = command.action, command.when
    if kind == "schedule":
        if exam or lead.status_funil in funnel.CLOSED:
            funnel.fail("O contato já tem reserva ou está encerrado.", 409)
    elif reservation_day(exam) is None:
        funnel.fail("Reserva ativa não encontrada.", 409)
    if when and (when <= now or when <= funnel.aware(lead.primeiro_contato_em)):
        funnel.fail("Informe uma data futura.")
    day = when.astimezone(funnel.TZ).date() if when else None
    event = {"schedule": "AGENDADO", "reschedule": "REMARCADO", "cancel": "CANCELADO"}[kind]
    if link.tenant == "soprolife":
        if day and db.scalar(select(SpirometryExam.id).where(
            SpirometryExam.person_id == lead.person_id, SpirometryExam.data_exame == day,
            SpirometryExam.status.in_(PENDING), SpirometryExam.id != (exam.id if exam else "")
        ).limit(1)):
            funnel.fail("Já existe reserva desse paciente nessa data.", 409)
        if kind == "reschedule" and day == reservation_day(exam):
            funnel.fail("Informe outra data para remarcar.", 409)
        funnel_api.transition(lead.id, funnel_api.Transition(
            evento=event, data_prevista=day, motivo=command.reason), request, db, user)
        return exam_for(db, link)

    previous = reservation_day(exam)
    if kind == "schedule":
        enrollment = db.scalar(select(EegEnrollment).where(
            EegEnrollment.person_id == lead.person_id, EegEnrollment.status == "ativo").with_for_update())
        if not enrollment:
            funnel.fail("Vínculo EEGLife indisponível.", 409)
        if db.scalar(select(EegExam.id).where(
            EegExam.enrollment_id == enrollment.id, EegExam.agendado_para == when,
            EegExam.status.in_(EEG_PENDING)
        ).limit(1)):
            funnel.fail("Já existe reserva desse paciente nesse horário.", 409)
        unit_id = lead.partner_unit_id
        result = eeg.criar_exame(EegExameCreate(
            enrollment_id=enrollment.id, modalidade_codigo=command.modality or "",
            origem_tipo="parceiro" if unit_id else "direto", partner_unit_id=unit_id,
            agendado_para=when), request, db, user)
        link.eeg_exam_id = result["id"]
        exam = exam_for(db, link)
        lead.agendado_em, lead.etapa = now, "agendado"
    else:
        if when and db.scalar(select(EegExam.id).where(
            EegExam.enrollment_id == exam.enrollment_id, EegExam.agendado_para == when,
            EegExam.id != exam.id, EegExam.status.in_(EEG_PENDING)
        ).limit(1)):
            funnel.fail("Já existe reserva desse paciente nesse horário.", 409)
        new_status = eeg_flow.CANCELADO if kind == "cancel" else eeg_flow.AGENDADO
        eeg.mudar_status(exam.id, EegExameStatusUpdate(status=new_status, ocorrido_em=when), request, db, user)
    lead.status_funil = event
    if day:
        lead.exame_previsto_em = day
    if kind == "cancel":
        lead.motivo_encerramento = command.reason
    # related_exam_id referencia somente spirometry_exams. O vínculo EEG fica na integração.
    funnel.record(db, lead, event, user.id, previous=previous if kind == "reschedule" else None,
                  reason=command.reason, at=now)
    return exam
