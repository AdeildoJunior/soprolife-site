from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hmac
import json
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.connect.commercial_lab.api import create_app as commercial_app
from app.connect.commercial_lab.models import CommercialLink, install_schema
from app.connect.crypto import keyring_from_settings
from app.db import get_db
from app.main import create_app
from app.models import Consent, ConnectOutbox, EegEnrollment, EegExam, Followup, FunnelEvent, Interaction
from app.models import Lead, Person, PersonContact, SpirometryExam
from app.security import issue_token
from app.services import followup
from app.services.funnel import TZ
from tests.conftest import _make_user
from tests.test_connect import KEY, enabled  # noqa: F401
from tests.test_connect_persistence import pg_engine  # noqa: F401

BASE = "/api/v1/connect"
SECRET = b"synthetic-commercial-signature-key-07"
ORIGIN = "https://soprolife.example"


@pytest.fixture
def lab(enabled, pg_engine, monkeypatch):
    monkeypatch.setenv("M15_CONNECT_OMNICHANNEL_LAB", "true")
    monkeypatch.setenv("M15_CONNECT_SIM_SECRET", SECRET.decode())
    get_settings.cache_clear()
    schema = Path(__file__).resolve().parents[1] / "app/connect/omnichannel_lab/schema.sql"
    with pg_engine.begin() as connection:
        connection.exec_driver_sql(schema.read_text())
    install_schema(pg_engine)
    clock = [datetime.now(timezone.utc)]
    suffix = uuid4().hex[:8]
    phone = "55210000" + str(uuid4().int % 10000).zfill(4)
    with Session(pg_engine) as db:
        operator = _make_user(db, f"op-{suffix}@teste.local", "operacional")
        admin = _make_user(db, f"admin-{suffix}@teste.local", "admin")
        person = Person(public_code="C" + suffix, nome_completo="Pessoa Sintética",
                        nome_normalizado="pessoa sintetica", legacy_source="seed_demo")
        db.add(person)
        db.flush()
        db.add_all([
            PersonContact(person_id=person.id, tipo="whatsapp", valor=phone, valor_normalizado=phone,
                          principal=True, nao_discavel=True),
            EegEnrollment(person_id=person.id, consentimento_whatsapp="concedido"),
            Consent(person_id=person.id, canal="whatsapp", status="concedido"),
        ])
        db.commit()
        person_id = person.id
        op, adm = [{"Authorization": "Bearer " + issue_token(u.id, u.password_hash)}
                   for u in (operator, admin)]

    def database():
        with Session(pg_engine) as db:
            yield db

    source = create_app()
    source.dependency_overrides[get_db] = database
    cipher = keyring_from_settings(get_settings(), other_secrets=(KEY, SECRET))
    target = commercial_app(pg_engine, identity_key=KEY, signature_key=SECRET, cipher=cipher,
                            clock=lambda: clock[0])
    with TestClient(source, base_url=ORIGIN) as inbox, TestClient(target) as api:
        yield pg_engine, inbox, api, op, adm, person_id, clock, phone


def direct(inbox, clock, tenant, sender=None, content="Olá"):
    account = "900000000000001" if tenant == "soprolife" else "900000000000002"
    payload = {"object": "instagram", "entry": [{"id": account, "messaging": [{
        "recipient": {"id": account}, "sender": {"id": sender or str(uuid4())},
        "timestamp": int((clock[0] - timedelta(hours=3)).timestamp() * 1000),
        "message": {"mid": uuid4().hex, "text": content},
    }]}]}
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.digest(SECRET, body, "sha256").hex()
    result = inbox.post(BASE + "/lab/instagram", content=body, headers={"X-Hub-Signature-256": signature})
    assert result.json() == {"processed": 1}, result.text


def conversation(inbox, tenant, auth, channel):
    result = inbox.get(BASE + "/inbox", headers=auth, params={"tenant": tenant, "channel": channel})
    cid = result.json()["itens"][0]["id"]
    claimed = inbox.post(BASE + f"/conversations/{cid}/assign", headers=auth, params={"tenant": tenant})
    assert claimed.status_code == 200, claimed.text
    return f"{BASE}/commercial/{tenant}/conversations/{cid}", cid


def command(api, path, auth, action, key=None, status=200, **data):
    result = api.post(path + "/commands", headers=auth,
                      json={"key": key or str(uuid4()), "action": action, **data})
    assert result.status_code == status, result.text
    return result.json()


def test_direct_commercial_flow_concurrency_and_canonical_agenda(lab, monkeypatch):
    database, inbox, api, operator, admin, patient, clock, _ = lab
    direct(inbox, clock, "soprolife")
    path, cid = conversation(inbox, "soprolife", operator, "instagram")
    matches = api.post(path + "/patients/search", headers=operator, json={"term": "Pessoa Sintética"})
    assert patient in {row["id"] for row in matches.json()["items"]}
    command(api, path, operator, "open_lead", unit="barra", status=409)
    command(api, path, operator, "confirm", person_id=patient)
    key = str(uuid4())
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: command(api, path, operator, "open_lead", key, unit="barra"), range(2)))
    assert results[0]["lead_id"] == results[1]["lead_id"]
    assert sorted(row["replayed"] for row in results) == [False, True]
    lead_id = results[0]["lead_id"]
    command(api, path, operator, "open_lead", key, unit="ipanema", status=409)
    command(api, path, admin, "waiting", status=403)
    command(api, path, operator, "waiting", reason="sem_retorno")
    queue = api.get(BASE + "/commercial/soprolife/leads", headers=operator).json()["items"]
    assert any(item["conversation_id"] == cid and item["recovery_due"] for item in queue)
    recovery = command(api, path, operator, "plan_recovery")["task_id"]
    assert command(api, path, operator, "plan_recovery")["task_id"] == recovery
    review = api.get(path + f"/review/{recovery}", headers=operator).json()
    bad = command(api, path, operator, "approve", task_id=recovery, review="a" * 64, status=409)
    assert "review_changed" in str(bad)
    with Session(database) as db:
        assert db.scalar(select(func.count()).select_from(ConnectOutbox).where(
            ConnectOutbox.conversation_id == cid)) == 0
    approve_key = str(uuid4())

    def fail_completion(*args, **kwargs):
        raise HTTPException(409, "injected_completion_failure")

    with monkeypatch.context() as patch:
        patch.setattr(followup, "complete_followup", fail_completion)
        command(api, path, operator, "approve", approve_key, task_id=recovery,
                review=review["review"], status=409)
    with Session(database) as db:
        assert not db.scalar(select(ConnectOutbox.id).where(ConnectOutbox.conversation_id == cid))
        assert db.get(Followup, recovery).status == "pendente"
    with ThreadPoolExecutor(2) as pool:
        approved = list(pool.map(lambda _: command(api, path, operator, "approve", approve_key,
                                                  task_id=recovery, review=review["review"]), range(2)))
    assert approved[0]["delivery_id"] == approved[1]["delivery_id"]
    assert sorted(row["replayed"] for row in approved) == [False, True]
    tomorrow = clock[0] + timedelta(days=1)
    booking = command(api, path, operator, "schedule", when=tomorrow.isoformat())
    changed = command(api, path, operator, "reschedule", when=(tomorrow + timedelta(days=1)).isoformat())
    cancelled = command(api, path, operator, "cancel", reason="horario")
    assert booking["exam_id"] == changed["exam_id"] == cancelled["exam_id"]
    assert booking["task_id"] == changed["task_id"] == cancelled["task_id"]
    context = api.get(path, headers=operator).json()
    assert context["reservation_day"] is None
    assert context["lead"]["status_funil"] == "CANCELADO"
    with Session(database) as db:
        assert db.get(SpirometryExam, booking["exam_id"]).status == "Cancelado"
        assert db.get(Followup, changed["task_id"]).status == "cancelado"
        assert db.get(Lead, lead_id).primeira_resposta_em
        events = set(db.scalars(select(FunnelEvent.event_type).where(FunnelEvent.lead_id == lead_id)))
        assert {"NOVO_CONTATO", "PRIMEIRA_RESPOSTA", "AGENDADO", "REMARCADO", "CANCELADO"} <= events
        interactions = db.scalars(select(Interaction).where(Interaction.followup_id == recovery)).all()
        assert [(i.canal, i.resultado) for i in interactions] == [("instagram", "connect_simulado")]
    today = clock[0].astimezone(TZ).date().isoformat()
    received_day = (clock[0] - timedelta(hours=3)).astimezone(TZ).date().isoformat()
    metric = api.get(BASE + "/commercial/soprolife/metrics", headers=admin,
                     params={"start": received_day, "end": today}).json()
    assert any(group["canal"] == "instagram" and group["unidade"] == "barra"
               and group["agendados"] >= 1 and group["cancelados"] >= 1 for group in metric["grupos"])
    assert api.get(path.replace("soprolife", "eeglife"), headers=operator).status_code == 403
    assert api.get(path.replace("soprolife", "eeglife"), headers=admin).status_code == 404


def test_eeg_uses_its_own_reservation_and_metrics_scope(lab):
    database, inbox, api, operator, admin, patient, clock, _ = lab
    direct(inbox, clock, "eeglife")
    path, cid = conversation(inbox, "eeglife", admin, "instagram")
    command(api, path, operator, "confirm", person_id=patient, status=403)
    command(api, path, admin, "confirm", person_id=patient)
    lead = command(api, path, admin, "open_lead", unit="outra")["lead_id"]
    tomorrow = clock[0] + timedelta(days=1)
    command(api, path, admin, "schedule", when=tomorrow.isoformat(), modality="invalida", status=422)
    booking = command(api, path, admin, "schedule", when=tomorrow.isoformat(), modality="vigilia")
    moved = command(api, path, admin, "reschedule", when=(tomorrow + timedelta(hours=2)).isoformat())
    assert booking["exam_id"] == moved["exam_id"]
    with Session(database) as db:
        assert db.get(EegExam, booking["exam_id"]).status == "agendado"
        assert db.get(CommercialLink, cid).eeg_exam_id == booking["exam_id"]
        assert not db.scalar(select(SpirometryExam.id).where(SpirometryExam.lead_id == lead))
    day = clock[0].astimezone(TZ).date().isoformat()
    received_day = (clock[0] - timedelta(hours=3)).astimezone(TZ).date().isoformat()
    groups = api.get(BASE + "/commercial/eeglife/metrics", headers=admin,
                     params={"start": received_day, "end": day}).json()["grupos"]
    assert [(group["canal"], group["unidade"]) for group in groups] == [("instagram", "outra")]
    command(api, path, admin, "cancel", reason="horario")
    with Session(database) as db:
        assert db.get(EegExam, booking["exam_id"]).status == "cancelado"


def test_chat_rechecks_session_and_window_after_review(lab):
    database, inbox, api, operator, _, patient, clock, _ = lab
    origin = {"Origin": ORIGIN}
    open_chat = inbox.post(BASE + "/lab/open", headers=origin, json={"consent": True})
    visitor = {**origin, "X-Chat-CSRF": open_chat.json()["csrf"]}
    posted = inbox.post(BASE + "/lab/message", headers=visitor, json={"id": uuid4().hex, "text": "Oi"})
    assert posted.json() == {"processed": 1}
    path, cid = conversation(inbox, "soprolife", operator, "webchat")
    command(api, path, operator, "confirm", person_id=patient)
    clock[0] = datetime.now(timezone.utc)
    command(api, path, operator, "open_lead", unit="barra")
    today = clock[0].astimezone(TZ).date()
    task = command(api, path, operator, "plan_followup", due=today.isoformat())["task_id"]
    review = api.get(path + f"/review/{task}", headers=operator).json()["review"]
    clock[0] += timedelta(hours=24)
    command(api, path, operator, "approve", task_id=task, review=review, status=409)
    clock[0] -= timedelta(hours=24)
    assert inbox.post(BASE + "/lab/close", headers=visitor, json={}).status_code == 200
    command(api, path, operator, "approve", task_id=task, review=review, status=409)
    with Session(database) as db:
        assert not db.scalar(select(ConnectOutbox.id).where(ConnectOutbox.conversation_id == cid))
        assert db.get(Followup, task).status == "pendente"


def test_existing_lead_and_whatsapp_consent_rechecked_before_approval(lab):
    from app.connect.adapters import SimulatedAdapter

    database, inbox, api, operator, admin, patient, clock, phone = lab
    account = "sim-soprolife-wa"
    payload = {"object": "connect.sim.v1", "account_id": account, "events": [{
        "id": uuid4().hex, "from": "+" + phone, "type": "text", "text": "Oi",
        "timestamp": int((clock[0] - timedelta(hours=3)).timestamp()),
    }]}
    body = json.dumps(payload).encode()
    sent = inbox.post(f"{BASE}/sim/whatsapp/{account}/inbound", content=body, headers={
        **admin, "X-Connect-Signature": SimulatedAdapter(SECRET, KEY).sign(body),
    })
    assert sent.status_code == 200, sent.text
    path, cid = conversation(inbox, "soprolife", operator, "whatsapp")
    candidates = api.post(path + "/patients/search", headers=operator, json={}).json()["items"]
    assert [candidate["id"] for candidate in candidates] == [patient]
    existing = inbox.post("/api/v1/funil/contatos", headers=operator, json={
        "person_id": patient, "idempotency_key": str(uuid4()), "canal_entrada": "whatsapp",
        "unidade_pretendida": "ipanema",
    })
    assert existing.status_code == 201, existing.text
    clock[0] = datetime.now(timezone.utc)
    command(api, path, operator, "confirm", person_id=patient)
    linked = command(api, path, operator, "open_lead", lead_id=existing.json()["id"])
    assert linked["lead_id"] == existing.json()["id"]
    booked = command(api, path, operator, "schedule", when=(clock[0] + timedelta(days=1)).isoformat())
    task = booked["task_id"]
    approval = api.get(path + f"/review/{task}", headers=operator)
    assert approval.status_code == 200, approval.text
    with Session(database) as db:
        db.add(Consent(person_id=patient, canal="whatsapp", status="revogado"))
        db.commit()
    result = command(api, path, operator, "approve", task_id=task,
                     review=approval.json()["review"], status=409)
    assert "contact_blocked" in str(result)
    with Session(database) as db:
        assert db.scalar(select(func.count()).select_from(Lead).where(Lead.person_id == patient)) == 1
        assert db.get(Followup, task).status == "pendente"
        assert not db.scalar(select(ConnectOutbox.id).where(ConnectOutbox.conversation_id == cid))
    with Session(database) as db:
        db.add(Consent(person_id=patient, canal="whatsapp", status="concedido"))
        db.commit()
    retried_review = api.get(path + f"/review/{task}", headers=operator).json()
    command(api, path, operator, "approve", task_id=task, review=retried_review["review"])
    with Session(database) as db:
        assert db.get(Followup, task).status == "concluido"
        interaction = db.scalar(select(Interaction).where(Interaction.followup_id == task))
        assert (interaction.canal, interaction.resultado) == ("whatsapp", "connect_simulado")
