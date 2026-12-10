"""Release-candidate regression with synthetic Graph traffic and disposable PostgreSQL."""

import asyncio
from contextlib import contextmanager
import hashlib
import hmac
import json
import multiprocessing
import os
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.connect import activation, cloud_config
from app.connect.channel_controls import ChannelControls, QuotaExceeded
from app.connect.cloud_api import (TransportUncertain, echo_payload, inbound_payload)
from app.connect.contracts import Channel, ChannelAccount
from app.connect.engine import OUTBOX_LEASE, ConnectError
from app.connect.graph_http import HttpGraphTransport
from app.connect.llm import Budget
from app.connect.send_guard import hold
from app.db import get_db
from app.main import create_app
from app.models import AuditLog, ConnectPendingStatus, SopranaArticleVersion
from app.security import issue_token
from tests import test_connect_cloud as cloud_test
from tests import test_connect_cloud_real as graph_test
from tests import test_soprana_llm as llm_test
from tests.conftest import _make_user
from tests.test_connect_cloud_real import test_stage  # noqa: F401
from tests.test_connect import enabled  # noqa: F401
from tests.test_connect_persistence import KEY, Clock, pg, pg_engine  # noqa: F401

T0 = cloud_test.T0
ACCOUNT = ChannelAccount("soprolife", Channel.WHATSAPP, cloud_test.SL.phone_number_id, "whatsapp_cloud")
OTHER = ChannelAccount("eeglife", Channel.WHATSAPP, cloud_test.EEG.phone_number_id, "whatsapp_cloud")
PATH = "/v27.0/400000000000001/messages"


class DrippingResponse(httpx.AsyncByteStream):
    async def __aiter__(self):
        for _ in range(20):
            await asyncio.sleep(0.03)
            yield b" "


def test_graph_deadline_cancels_a_response_that_keeps_making_progress():
    async def respond(_):
        return httpx.Response(200, stream=DrippingResponse())

    client = HttpGraphTransport(transport=httpx.MockTransport(respond), read=0.1, total=0.16)
    started = time.monotonic()
    with pytest.raises(TransportUncertain, match="graph_total_timeout"):
        client.post_json(PATH, {"text": "synthetic"}, token=graph_test.TOKEN)
    assert time.monotonic() - started < 0.55


def test_graph_deadline_does_not_wait_for_a_blocked_resolver():
    async def respond(_):
        await asyncio.get_running_loop().run_in_executor(None, time.sleep, 0.8)
        return httpx.Response(200)

    client = HttpGraphTransport(transport=httpx.MockTransport(respond), total=0.12)
    started = time.monotonic()
    with pytest.raises(TransportUncertain, match="graph_total_timeout"):
        client.post_json(PATH, {"text": "synthetic"}, token=graph_test.TOKEN)
    assert time.monotonic() - started < 0.55


def test_graph_cancels_an_in_flight_request_when_postgres_connection_is_lost(pg_engine):
    cancelled = False
    with pg_engine.begin() as guarded:
        pid = guarded.scalar(text("SELECT pg_backend_pid()"))

        async def respond(_):
            nonlocal cancelled
            with pg_engine.begin() as admin:
                assert admin.scalar(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
            try:
                await asyncio.sleep(2)
            except asyncio.CancelledError:
                cancelled = True
                raise
            return httpx.Response(200)

        client = HttpGraphTransport(transport=httpx.MockTransport(respond), total=3)
        with hold(guarded), pytest.raises(TransportUncertain, match="send_guard_lost"):
            client.post_json(PATH, {"text": "synthetic"}, token=graph_test.TOKEN)
        assert guarded.invalidated and cancelled
        guarded.rollback()


def _park_before_reply(url, timestamp, conversation, delivery):
    database = create_engine(url)
    with Session(database) as db:
        engine = cloud_test.engine_sql(db, Clock(timestamp))
        fake = cloud_test.graph(engine)
        post = fake.post_json

        def send(*args, **kwargs):
            post(*args, **kwargs)
            with Session(database) as callback_db:
                receiver = cloud_test.engine_sql(callback_db, Clock(timestamp))
                for account, body, headers in cloud_test.cloud(engine).simulated_status_webhooks(upto="delivered"):
                    result = receiver.receive("whatsapp", account, body, headers, cloud_test.EMPTY)
                    assert result["parked"] == 1
            os._exit(23)

        fake.post_json = send
        engine.dispatch("soprolife", conversation, delivery, cloud_test.EMPTY)


def test_parked_status_survives_process_death_and_restarts_without_graph_lookup(pg, monkeypatch):
    database, sessions = pg
    clock = Clock(T0)
    db = sessions()
    engine = cloud_test.engine_sql(db, clock)
    cid, operator = cloud_test.ready(engine, db)
    with monkeypatch.context() as patch:
        patch.setattr(engine, "dispatch", lambda *a: None)
        msg = cloud_test.reply(engine, cid, operator)
    delivery = engine.delivery("soprolife", cid, msg.id)
    url = database.url.render_as_string(hide_password=False)
    with _process(_park_before_reply, url, T0, cid, delivery.id) as child:
        child.join(12)
        assert child.exitcode == 23
    clock.at += OUTBOX_LEASE + timedelta(seconds=1)
    restarted = cloud_test.engine_sql(sessions(), clock)
    restarted.dispatch_due(cloud_test.EMPTY)
    final = restarted.delivery("soprolife", cid, msg.id)
    assert (final.state, final.provider_status, final.attempts) == ("sent", "delivered", 1)
    assert cloud_test.graph(restarted).requests == 0
    assert db.scalar(select(func.count()).select_from(ConnectPendingStatus)) == 0


def test_correlated_status_is_applied_when_http_response_is_lost(pg):
    _, sessions = pg
    db = sessions()
    clock = Clock(T0)
    engine = cloud_test.engine_sql(db, clock)
    cid, operator = cloud_test.ready(engine, db)
    fake = cloud_test.graph(engine)

    def recv_then_timeout(post):
        def send(*args, **kwargs):
            post(*args, **kwargs)
            receiver = cloud_test.engine_sql(sessions(), clock)
            for account, body, headers in cloud_test.cloud(engine).simulated_status_webhooks(upto="read"):
                assert receiver.receive("whatsapp", account, body, headers, cloud_test.EMPTY)["parked"] == 1
            raise TransportUncertain("response_lost")
        return send

    fake.post_json = recv_then_timeout(fake.post_json)
    msg = cloud_test.reply(engine, cid, operator)
    final = engine.delivery("soprolife", cid, msg.id)
    assert (final.state, final.provider_status, final.attempts) == ("sent", "read", 1)
    with pytest.raises(ConnectError, match="delivery_not_retryable"):
        engine.retry_delivery("soprolife", cid, final.id, operator, cloud_test.EMPTY)
    assert fake.requests == 1


def test_editorial_row_timeout_can_retry_without_false_uncertainty(pg, monkeypatch):
    database, sessions = pg
    db = sessions()
    clock = Clock(llm_test.T0)
    author, reviewer, _, oper = llm_test.team(db)
    article = llm_test.priced(db, author, reviewer, clock=clock)
    engine, _ = llm_test.assisted(db, clock, llm_test.MockLLMProvider())
    cid, msg = llm_test._queued(oper, "+552100009971", engine)
    clock.at += timedelta(minutes=10)
    from app.connect import engine as engine_module
    monkeypatch.setattr(engine_module, "SEND_LOCK_TIMEOUT_MS", 100)
    with database.begin() as writer:
        writer.execute(select(SopranaArticleVersion.id).where(
            SopranaArticleVersion.article_id == article).with_for_update()).one()
        engine.dispatch_due(llm_test.EMPTY)
    delivery = engine.delivery("soprolife", cid, msg.id)
    assert (delivery.state, delivery.last_error) == ("retry_wait", "send_guard_busy")
    assert engine.adapters["simulated"].sent_count == 0
    clock.at += timedelta(minutes=10)
    engine.dispatch_due(llm_test.EMPTY)
    assert engine.delivery("soprolife", cid, msg.id).state == "sent"


def _refund_after_close(url, day, reserved, closed, outcomes):
    database = create_engine(url)
    with Session(database) as db:
        budget = Budget(db, 1000)
        assert budget.reserve("soprolife", day, 200)
        reserved.set()
        assert closed.wait(10)
        budget.refund("soprolife", day, 200)
        outcomes.put(budget.reserve("soprolife", day, 1))


def test_budget_closure_survives_another_process_refund_and_new_worker(pg):
    database, sessions = pg
    day = T0.date()
    url = database.url.render_as_string(hide_password=False)
    ctx = multiprocessing.get_context("spawn")
    reserved, closed, outcomes = ctx.Event(), ctx.Event(), ctx.Queue()
    with _process(_refund_after_close, url, day, reserved, closed, outcomes) as child:
        assert reserved.wait(10)
        budget = Budget(sessions(), 1000)
        assert budget.reserve("soprolife", day, 200)
        budget.close_day("soprolife", day)
        closed.set()
        assert outcomes.get(timeout=10) is False
        child.join(10)
        assert child.exitcode == 0

    restarted = Budget(sessions(), 2000)
    assert restarted.reserve("soprolife", day, 1) is False
    assert restarted.status("soprolife", day)["overruns"] == 1
    assert restarted.reserve("eeglife", day, 10)
    assert restarted.reserve("soprolife", day + timedelta(days=1), 10)


def _use_quota(url, account, ready, start, counts):
    control = ChannelControls(create_engine(url), KEY)
    ready.put(True)
    assert start.wait(10)
    passed = 0
    for _ in range(4):
        try:
            control.take_send(account, "synthetic-recipient")
        except QuotaExceeded:
            continue
        passed += 1
    counts.put(passed)


def test_channel_quota_limits_two_processes_and_isolates_brands(pg_engine):
    url = pg_engine.url.render_as_string(hide_password=False)
    ctx = multiprocessing.get_context("spawn")
    ready, start, counts = ctx.Queue(), ctx.Event(), ctx.Queue()
    with _process(_use_quota, url, ACCOUNT, ready, start, counts) as first:
        with _process(_use_quota, url, ACCOUNT, ready, start, counts) as second:
            assert ready.get(timeout=10) and ready.get(timeout=10)
            start.set()
            assert counts.get(timeout=10) + counts.get(timeout=10) == 3
            for worker in (first, second):
                worker.join(10)
                assert worker.exitcode == 0
    restarted = ChannelControls(pg_engine, KEY)
    with pytest.raises(QuotaExceeded):
        restarted.take_send(ACCOUNT, "synthetic-recipient")
    restarted.take_send(OTHER, "synthetic-recipient")


@contextmanager
def _process(target, *args):
    child = multiprocessing.get_context("spawn").Process(target=target, args=args)
    child.start()
    try:
        yield child
    finally:
        if child.is_alive():
            child.terminate()
            child.join(5)
        child.close()


def test_pilot_gates_signed_callback_and_human_continuity(enabled, pg_engine, monkeypatch, tmp_path):
    display = "5521998901775"              # número oficial institucional (público)
    waba, number = "310000000000001", "410000000000001"
    allowed = "552100009601"
    templates = tmp_path / "synthetic-templates.json"
    templates.write_text(json.dumps({"format": "connect.templates.v1", "templates": [{
        "tenant": "soprolife", "name": "pilot_synthetic", "language": "pt_BR", "category": "utility",
        "status": "APPROVED", "body": "Mensagem sintética.", "params": 0,
    }]}))
    settings = graph_test.settings_with(
        monkeypatch, M15_CONNECT_WHATSAPP_CLOUD_STAGE="official_homologation_1775", M15_CONNECT_RC_CONTROLS="true",
        M15_CONNECT_RC_EXTERNAL_CALLBACKS="true", M15_CONNECT_CLOUD_PROD_WABA_ID=waba,
        M15_CONNECT_CLOUD_PROD_PHONE_NUMBER_ID=number, M15_CONNECT_CLOUD_PROD_DISPLAY_PHONE=display,
        M15_CONNECT_CLOUD_OFFICIAL_TESTERS=allowed, M15_CONNECT_FUNNEL_BRIDGE="true", M15_WHATSAPP_WABA_ID=waba,
        M15_WHATSAPP_PHONE_NUMBER_ID=number, M15_WHATSAPP_IDENTITY_KEY="legacy-synthetic-only-key-abc001-xy",
        M15_CONNECT_CLOUD_TEMPLATE_REGISTRY=str(templates),
    )
    assert settings.connect_rc_external_callbacks
    confirmed = []

    def never_send(request):
        confirmed.append(request)
        raise AssertionError("a rehearsal must keep the Graph POST closed")

    original = cloud_config.build_cloud_real
    monkeypatch.setattr(cloud_config, "build_cloud_real", lambda *a, **kw: original(
        *a, **kw, transport=HttpGraphTransport(transport=httpx.MockTransport(never_send))))
    app = create_app()

    def session():
        with Session(pg_engine) as db:
            yield db

    with Session(pg_engine) as db:
        admin = _make_user(db, "adminrc@teste.local", "admin")
        oper = _make_user(db, "operrc@teste.local", "operacional")
        headers = {"Authorization": f"Bearer {issue_token(admin.id, admin.password_hash)}"}
        operator = {"Authorization": f"Bearer {issue_token(oper.id, oper.password_hash)}"}
    app.dependency_overrides[get_db] = session
    endpoint = f"/api/v1/connect/callback/whatsapp/{number}"
    control = f"/api/v1/connect/rc/channels/whatsapp/{number}"
    preflight = "/api/v1/connect/rc/official-1775"
    query = {"hub.mode": "subscribe", "hub.verify_token": graph_test.VERIFY, "hub.challenge": "1234"}

    def callback(client, payload, *, authentic=True):
        body = json.dumps(payload).encode()
        signature = hmac.new(graph_test.APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
        return client.post(endpoint, content=body, headers={
            "Content-Type": "application/json", "X-Hub-Signature-256": "sha256=" + (signature if authentic else "0"*64),
        })

    with TestClient(app, base_url="https://testserver") as client:
        assert client.get(endpoint, params=query).status_code == 404
        checklist = client.get(preflight, headers=headers).json()
        assert "cloud_stage_not_authorized" in checklist["blocks"]
        assert client.get(preflight, headers=operator).status_code == 403
        monkeypatch.setattr(activation, "AUTHORIZED_UP_TO", "official_homologation_1775")
        assert client.get("http://testserver" + endpoint, params=query).status_code == 404
        assert client.get(endpoint, params=query).status_code == 503
        assert client.post(control, headers=operator, json={"mode": "inbound_only"}).status_code == 403
        assert client.post(control, headers=headers, json={"mode": "inbound_only"}).status_code == 200
        assert client.get(endpoint, params={**query, "hub.verify_token": "invalid"}).status_code == 403
        assert client.get(endpoint, params=query).text == "1234"
        cloud_number = cloud_config.official_config(settings)
        num = cloud_test.CloudNumber(cloud_number.tenant, waba, number, display, "official_homologation_1775")
        stamp = int(datetime.now(timezone.utc).timestamp())
        inbound = inbound_payload(num, cloud_test.wamid(), stamp, phone=allowed, text="Sintético")
        assert callback(client, inbound, authentic=False).status_code == 403
        wrong = cloud_test.CloudNumber("soprolife", "310000000000009", number, display, "official_homologation_1775")
        assert callback(client, inbound_payload(wrong, cloud_test.wamid(), stamp, phone=allowed)).status_code == 403
        assert callback(client, inbound).status_code == callback(client, inbound).status_code == 200
        assert callback(client, echo_payload(num, cloud_test.wamid(), stamp, to=allowed, text="Humano")).status_code == 200
        checklist = client.get(preflight, headers=headers).json()
        assert "pilot_outbound_closed" in checklist["blocks"] and not checklist["pilot_released"]
        assert client.post(control, headers=headers, json={"mode": "active"}).status_code == 200
        checklist = client.get(preflight, headers=headers).json()
        assert checklist["technical_ready"] and checklist["manual_signoff_required"] and not checklist["pilot_released"]
        assert list(checklist["channels"].values()) == ["active", "simulated_only", "simulated_only"]
        assert client.post(control, headers=headers, json={"mode": "paused"}).status_code == 200
        assert callback(client, inbound).status_code == 503
        assert not confirmed
    with Session(pg_engine) as db:
        from app.models import ConnectMessage, WhatsAppIntake
        assert db.scalar(select(func.count()).select_from(ConnectMessage)) == 2
        assert db.scalar(select(func.count()).select_from(WhatsAppIntake)) == 1
        assert db.scalar(select(func.count()).select_from(AuditLog).where(
            AuditLog.acao.in_(("connect.channel.active", "connect.channel.inbound_only", "connect.channel.paused")))) == 3


def test_channel_pause_keeps_queued_delivery_and_other_channel_available(pg):
    database, sessions = pg
    clock = Clock(T0)
    engine = cloud_test.engine_sql(sessions(), clock)
    db = sessions()
    cid, operator = cloud_test.ready(engine, db)
    engine.channel_controls = control = ChannelControls(database, KEY)
    with database.begin() as conn:
        control.set_mode(conn, ACCOUNT, "inbound_only")
        control.set_mode(conn, OTHER, "active")
    msg = cloud_test.reply(engine, cid, operator)
    paused = engine.delivery("soprolife", cid, msg.id)
    assert (paused.state, paused.attempts) == ("queued", 0)
    cloud_test.inbound(engine, num=cloud_test.EEG)
    with database.begin() as conn:
        control.set_mode(conn, ACCOUNT, "paused")
    with pytest.raises(ConnectError, match="connect_channel_paused"):
        cloud_test.inbound(engine)
    assert cloud_test.graph(engine).requests == 0

    with database.begin() as conn:
        control.set_mode(conn, ACCOUNT, "active")
    clock.at += timedelta(minutes=2)
    engine.dispatch_due(cloud_test.EMPTY)
    assert engine.delivery("soprolife", cid, msg.id).state == "sent"
    assert cloud_test.graph(engine).requests == 1


def test_downgrade_cannot_remove_persisted_channel_shutdown(pg_engine):
    from alembic import command
    from tests.test_nfse_migrations import config

    url = pg_engine.url.render_as_string(hide_password=False)
    control = ChannelControls(pg_engine, KEY)
    with pg_engine.begin() as conn:
        control.set_mode(conn, ACCOUNT, "paused")
    with pytest.raises(RuntimeError, match="preserve channel controls"):
        command.downgrade(config(url), "c271127llm")
    with pg_engine.connect() as conn:
        assert control.mode(conn, ACCOUNT) == "paused"
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "x261209ext"


def test_graph_uncertainty_holds_manual_retry_without_provider_confirmation(test_stage):
    import uuid
    from app.connect.cloud_api import CloudNumber

    clock = Clock(T0)

    def lost_response(_):
        raise httpx.ReadTimeout("synthetic deadline")

    adapter = graph_test.real_adapter(lost_response, clock=clock)
    graph_account = ChannelAccount("soprolife", Channel.WHATSAPP, graph_test.TEST_NUMBER.phone_number_id,
                                   "whatsapp_cloud")
    engine = cloud_test.build_simulation(cloud_test.SECRET, KEY, clock=clock)
    engine.accounts[("whatsapp", graph_account.account_id)] = graph_account
    engine.adapters["whatsapp_cloud"] = adapter
    num = CloudNumber(graph_account.tenant, graph_test.TEST_NUMBER.waba_id, graph_account.account_id,
                      graph_test.TEST_NUMBER.display_phone_number, "meta_test_number")
    payload = inbound_payload(num, cloud_test.wamid(), int(T0.timestamp()), phone="552100009601")
    raw = json.dumps(payload).encode()
    sig = hmac.new(graph_test.APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    result = engine.receive("whatsapp", graph_account.account_id, raw, {"X-Hub-Signature-256": "sha256=" + sig},
                            cloud_test.EMPTY)
    cid, = result["conversations"]
    engine.assign("soprolife", cid, "synthetic-operator")
    msg = engine.reply("soprolife", cid, "Resposta sintética", "synthetic-operator", cloud_test.EMPTY,
                       reply_key=uuid.uuid4())
    delivery = engine.delivery("soprolife", cid, msg.id)
    assert delivery.state == "uncertain"
    with pytest.raises(ConnectError, match="delivery_requires_provider_confirmation"):
        engine.retry_delivery("soprolife", cid, delivery.id, "synthetic-operator", cloud_test.EMPTY)
    assert engine.delivery("soprolife", cid, msg.id).attempts == 1
