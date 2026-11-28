"""CONNECT-07-B — agenda integrada: guarda ÚNICA entre a agenda canônica e o Connect.

PostgreSQL de teste (fixture `lab` do 07-A: caixa + aplicação comercial no mesmo banco).
Concorrência real com threads; só dados sintéticos. Prova que NÃO há reserva duplicada da
mesma pessoa (mesmo dia na espirometria, mesmo horário no EEG) por nenhuma combinação de
caminhos — e que agendamentos LEGÍTIMOS continuam passando.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import threading
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import EegEnrollment, EegExam, Person, SpirometryExam
from app.services.funnel import TZ
from tests.test_connect_commercial_lab import BASE, command, conversation, direct, lab  # noqa: F401
from tests.test_connect import enabled  # noqa: F401
from tests.test_connect_persistence import pg_engine  # noqa: F401

API = "/api/v1"
PENDING = ("Agendado", "Aguardando", "Remarcado")


def pending_spiro(database, person_id):
    with Session(database) as db:
        return db.scalar(select(func.count()).select_from(SpirometryExam).where(
            SpirometryExam.person_id == person_id, SpirometryExam.status.in_(PENDING)))


def manual_lead(inbox, auth, person_id):
    r = inbox.post(API + "/funil/contatos", headers=auth, json={
        "person_id": person_id, "idempotency_key": "lead-" + uuid4().hex[:10], "servico_interesse": "espirometria",
        "canal_entrada": "whatsapp" if False else "nao_informado"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def connect_lead(inbox, api, clock, operator, patient):
    direct(inbox, clock, "soprolife")
    path, _ = conversation(inbox, "soprolife", operator, "instagram")
    command(api, path, operator, "confirm", person_id=patient)
    command(api, path, operator, "open_lead", unit="barra")
    return path


def schedule_manual(inbox, auth, lead_id, day):
    r = inbox.post(API + f"/funil/contatos/{lead_id}/eventos", headers=auth,
                   json={"evento": "AGENDADO", "data_prevista": day.isoformat()})
    return r.status_code


def schedule_connect(api, auth, path, when):
    r = api.post(path + "/commands", headers=auth,
                 json={"key": str(uuid4()), "action": "schedule", "when": when.isoformat()})
    return r.status_code


def race(*calls):
    barrier = threading.Barrier(len(calls))

    def go(fn):
        barrier.wait()
        return fn()
    with ThreadPoolExecutor(len(calls)) as pool:
        return sorted(pool.map(go, calls))


# ------------------------------------------------------------------ duplicata entre caminhos diferentes

def test_canonical_and_connect_never_double_book_the_same_person_and_day(lab):
    database, inbox, api, operator, admin, patient, clock, _ = lab
    path = connect_lead(inbox, api, clock, operator, patient)
    manual = manual_lead(inbox, operator, patient)
    when = clock[0] + timedelta(days=3)
    day = when.astimezone(TZ).date()
    codes = race(lambda: schedule_manual(inbox, operator, manual, day),
                 lambda: schedule_connect(api, operator, path, when))
    assert codes == [200, 409]                                   # uma reserva; a outra é recusada
    assert pending_spiro(database, patient) == 1


def test_same_lead_from_both_paths_has_no_deadlock(lab):
    """Ordem de trava única (pessoa → lead): Connect e funil no MESMO lead, ao mesmo tempo."""
    database, inbox, api, operator, admin, patient, clock, _ = lab
    path = connect_lead(inbox, api, clock, operator, patient)
    lead_id = api.get(path, headers=operator).json()["lead"]["id"]
    when = clock[0] + timedelta(days=4)
    codes = race(lambda: schedule_manual(inbox, operator, lead_id, when.astimezone(TZ).date()),
                 lambda: schedule_connect(api, operator, path, when))
    assert all(c in (200, 409) for c in codes) and 200 in codes      # nunca 500 (impasse) nem duas reservas
    assert pending_spiro(database, patient) == 1


# ------------------------------------------------------------------ agendamentos LEGÍTIMOS continuam

def test_same_person_on_different_days_is_allowed(lab):
    database, inbox, api, operator, admin, patient, clock, _ = lab
    path = connect_lead(inbox, api, clock, operator, patient)
    manual = manual_lead(inbox, operator, patient)
    when = clock[0] + timedelta(days=3)
    codes = race(lambda: schedule_manual(inbox, operator, manual, (when + timedelta(days=1)).astimezone(TZ).date()),
                 lambda: schedule_connect(api, operator, path, when))
    assert codes == [200, 200] and pending_spiro(database, patient) == 2


def test_different_people_on_the_same_day_are_allowed(lab):
    database, inbox, api, operator, admin, patient, clock, _ = lab
    with Session(database) as db:
        other = Person(public_code="C" + uuid4().hex[:8], nome_completo="Outra Pessoa Sintética",
                       nome_normalizado="outra pessoa sintetica", legacy_source="seed_demo")
        db.add(other)
        db.commit()
        other_id = other.id
    a, b = manual_lead(inbox, operator, patient), manual_lead(inbox, operator, other_id)
    day = (clock[0] + timedelta(days=5)).astimezone(TZ).date()
    assert race(lambda: schedule_manual(inbox, operator, a, day), lambda: schedule_manual(inbox, operator, b, day)) \
        == [200, 200]


def test_rescheduling_keeps_its_own_day_free_but_not_an_occupied_one(lab):
    database, inbox, api, operator, admin, patient, clock, _ = lab
    a, b = manual_lead(inbox, operator, patient), manual_lead(inbox, operator, patient)
    d1 = (clock[0] + timedelta(days=6)).astimezone(TZ).date()
    d2 = d1 + timedelta(days=1)
    assert schedule_manual(inbox, operator, a, d1) == 200
    assert schedule_manual(inbox, operator, b, d2) == 200
    moved = inbox.post(API + f"/funil/contatos/{b}/eventos", headers=operator,
                       json={"evento": "REMARCADO", "data_prevista": d1.isoformat()})
    assert moved.status_code == 409 and "reserva pendente" in moved.text      # dia ocupado pela outra
    same = inbox.post(API + f"/funil/contatos/{a}/eventos", headers=operator,
                      json={"evento": "REMARCADO", "data_prevista": d1.isoformat()})
    assert same.status_code == 200                                              # a própria reserva não conta


def test_cancelled_reservation_frees_the_day_and_realization_is_not_blocked(lab):
    database, inbox, api, operator, admin, patient, clock, _ = lab
    a, b = manual_lead(inbox, operator, patient), manual_lead(inbox, operator, patient)
    day = (clock[0] + timedelta(days=7)).astimezone(TZ).date()
    assert schedule_manual(inbox, operator, a, day) == 200
    done = inbox.post(API + "/espirometrias", headers=operator, json={
        "person_id": patient, "status": "Realizado", "data_exame": day.isoformat(),
        "continuar_sem_rastreamento": True})
    assert done.status_code == 201, done.text                                   # realização nunca é barrada
    dup = inbox.post(API + "/espirometrias", headers=operator, json={
        "person_id": patient, "data_exame": day.isoformat(), "continuar_sem_rastreamento": True})
    assert dup.status_code == 409 and dup.json()["erro"]["mensagem"]            # pendente duplicada pelo cadastro
    assert inbox.post(API + f"/funil/contatos/{a}/eventos", headers=operator,
                      json={"evento": "CANCELADO", "motivo": "horario"}).status_code == 200
    assert schedule_manual(inbox, operator, b, day) == 200                      # cancelada libera o dia


# ------------------------------------------------------------------ EEG: mesmo horário

def test_eeg_same_person_same_time_once_other_time_and_spirometry_same_day_allowed(lab):
    database, inbox, api, operator, admin, patient, clock, _ = lab
    with Session(database) as db:
        enrollment = db.scalar(select(EegEnrollment.id).where(EegEnrollment.person_id == patient))
    when = (clock[0] + timedelta(days=8)).replace(microsecond=0)

    def create(at):
        return lambda: inbox.post(API + "/eeg/exames", headers=admin, json={
            "enrollment_id": enrollment, "modalidade_codigo": "vigilia", "origem_tipo": "direto",
            "agendado_para": at.isoformat()}).status_code

    assert race(create(when), create(when)) == [201, 409]                 # mesmo horário: uma só
    assert create(when + timedelta(hours=2))() == 201                      # outro horário: legítimo
    with Session(database) as db:
        assert db.scalar(select(func.count()).select_from(EegExam).where(EegExam.enrollment_id == enrollment)) == 2
    lead = manual_lead(inbox, operator, patient)
    assert schedule_manual(inbox, operator, lead, when.astimezone(TZ).date()) == 200   # espirometria no mesmo dia


def test_connect_eeg_reschedule_respects_the_canonical_guard(lab):
    database, inbox, api, operator, admin, patient, clock, _ = lab
    direct(inbox, clock, "eeglife")
    path, _ = conversation(inbox, "eeglife", admin, "instagram")
    command(api, path, admin, "confirm", person_id=patient)
    command(api, path, admin, "open_lead", unit="barra")
    first = (clock[0] + timedelta(days=9)).replace(microsecond=0)
    command(api, path, admin, "schedule", when=first.isoformat(), modality="vigilia")
    with Session(database) as db:
        enrollment = db.scalar(select(EegEnrollment.id).where(EegEnrollment.person_id == patient))
    busy = first + timedelta(hours=3)
    assert inbox.post(API + "/eeg/exames", headers=admin, json={
        "enrollment_id": enrollment, "modalidade_codigo": "vigilia", "origem_tipo": "direto",
        "agendado_para": busy.isoformat()}).status_code == 201              # outro exame da pessoa, outro horário
    command(api, path, admin, "reschedule", when=busy.isoformat(), status=409)     # remarcar para cima dele: não
    command(api, path, admin, "reschedule", when=(busy + timedelta(hours=2)).isoformat())   # horário livre: sim
