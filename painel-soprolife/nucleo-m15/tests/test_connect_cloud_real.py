"""CONNECT-03-B — preparação do transporte real (sem rede, sem Meta).

O cliente HTTP oficial é exercitado só com `httpx.MockTransport`; a etapa
`meta_test_number` é liberada APENAS dentro do teste (monkeypatch), provando
que o caminho real funciona e que, sem a liberação, tudo é recusado.
Identificadores sintéticos: telefones 55 21 0000-xxxx e da faixa fictícia
555-01xx; segredos inventados.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import uuid

import httpx
import pytest
from sqlalchemy import select

from app.config import get_settings
from app.connect import activation, build_simulation
from app.connect.activation import ActivationRefused, plan
from app.connect.adapters import AdapterError
from app.connect.bsuid_crm import crm_bsuid_ref, propose_link
from app.connect.cloud_api import (HALT_FOR, TOTAL_TIMEOUT_S, CloudApiAdapter, CloudNumber, SimulatedGraph,
                                   inbound_payload, status_payload)
from app.connect.cloud_config import CloudConfigError, build_cloud_real, cloud_test_config, describe
from app.connect.contracts import DeliveryUncertain, OutboundMessage, Channel, TransientIdentity
from app.connect.directory import FixtureDirectory
from app.connect.engine import OUTBOX_LEASE, STATUS_PARK_TTL
from app.connect.graph_http import HttpGraphTransport
from app.connect.store import InMemoryStore, SqlStore
from app.models import ConnectPendingStatus, Lead, Person, WhatsAppEvent, WhatsAppIntake
from tests import test_connect_persistence as tp
from tests.test_connect_persistence import KEY, SECRET, Clock, backend, pg, pg_engine  # noqa: F401
from tests.test_connect_cloud import (API, SL, _post_cloud, _rows, cloud, cloud_api, graph, hook,  # noqa: F401
                                      inbound, last, ready, reply, wamid)

T0 = datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc)
EMPTY = FixtureDirectory({"soprolife": {}, "eeglife": {}})
TOKEN = "EAAsynthetic" + "x" * 40                    # inventado; nunca um token real
APP_SECRET = "synthetic-app-secret-0123456789abcdef"
VERIFY = "synthetic-verify-token-0123456789"
TEST_NUMBER = CloudNumber("soprolife", "300000000000001", "400000000000001", "15550100100", "meta_test_number")
ALLOWED = frozenset({"552100009601", "SIM.000000009602"})


# ------------------------------------------------------------------ cliente HTTP (MockTransport)

def client_with(handler) -> HttpGraphTransport:
    return HttpGraphTransport(transport=httpx.MockTransport(handler))


def ok_handler(seen):
    def handler(request: httpx.Request):
        seen.append(request)
        return httpx.Response(200, json={"messaging_product": "whatsapp", "contacts": [{"input": "x"}],
                                         "messages": [{"id": "wamid.REALSHAPE000000001AA="}]})
    return handler


def test_http_client_targets_only_graph_https_with_bearer_and_no_redirect():
    seen = []
    t = client_with(ok_handler(seen))
    r = t.post_json("/v27.0/400000000000001/messages", {"messaging_product": "whatsapp", "to": "+552100009601"},
                    token=TOKEN)
    assert r.status == 200 and r.body["messages"][0]["id"].startswith("wamid.")
    req, = seen
    assert str(req.url) == "https://graph.facebook.com/v27.0/400000000000001/messages"
    assert req.headers["authorization"] == "Bearer " + TOKEN and TOKEN not in str(req.url)
    assert json.loads(req.content)["to"] == "+552100009601"
    for bad in ("/v27.0/400000000000001/messages?x=1", "/v27.0/abc/messages", "https://evil.example/v27.0/1/messages",
                "/v27.0/400000000000001/media"):
        with pytest.raises(ValueError, match="graph_path_invalid"):
            t.post_json(bad, {}, token=TOKEN)
    redirect = client_with(lambda r: httpx.Response(302, headers={"location": "https://evil.example/"}))
    assert redirect.post_json("/v27.0/1/messages", {}, token=TOKEN).status == 302    # não seguiu
    assert "TOKEN" not in repr(t) and TOKEN not in repr(t)


@pytest.mark.parametrize("exc,kind", [
    (httpx.ConnectError("recusado"), "not_sent"),
    (httpx.ConnectTimeout("lento"), "not_sent"),
    (httpx.PoolTimeout("pool"), "not_sent"),
    (httpx.WriteTimeout("escrita"), "uncertain"),
    (httpx.ReadTimeout("leitura"), "uncertain"),
    (httpx.RemoteProtocolError("caiu"), "uncertain"),
    (httpx.ReadError("reset"), "uncertain"),
])
def test_http_client_separates_not_sent_from_uncertain(exc, kind):
    from app.connect.cloud_api import TransportNotSent, TransportUncertain

    def handler(request):
        raise exc
    t = client_with(handler)
    expected = TransportNotSent if kind == "not_sent" else TransportUncertain
    with pytest.raises(expected) as info:
        t.post_json("/v27.0/1/messages", {"x": 1}, token=TOKEN)
    assert info.value.__cause__ is None and TOKEN not in str(info.value) and TOKEN not in repr(info.value)


def test_http_client_bounds_response_and_tolerates_non_json():
    from app.connect.cloud_api import TransportUncertain
    big = client_with(lambda r: httpx.Response(200, content=b"x" * (300 * 1024)))
    with pytest.raises(TransportUncertain, match="too_large"):
        big.post_json("/v27.0/1/messages", {}, token=TOKEN)
    html = client_with(lambda r: httpx.Response(502, content=b"<html>bad gateway</html>"))
    r = html.post_json("/v27.0/1/messages", {}, token=TOKEN)
    assert r.status == 502 and r.body is None
    limited = client_with(lambda r: httpx.Response(429, headers={"Retry-After": "12"}, json={
        "error": {"code": 130429, "message": "(#130429) Rate limit hit"}}))
    assert limited.post_json("/v27.0/1/messages", {}, token=TOKEN).headers == {"retry-after": "12"}
    with pytest.raises(Exception):
        client_with(lambda r: httpx.Response(200)).post_json("/v27.0/1/messages", {}, token="com espaço")


def test_lease_covers_the_worst_transport_time():
    t = HttpGraphTransport(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    worst = t.timeout.connect + t.timeout.write + t.timeout.read + t.timeout.pool
    assert worst <= TOTAL_TIMEOUT_S + 10 and OUTBOX_LEASE.total_seconds() >= 3 * (TOTAL_TIMEOUT_S + 5)


# ------------------------------------------------------------------ etapa e configuração

def real_adapter(handler, *, clock=None, allowed=ALLOWED):
    return CloudApiAdapter(app_secret=APP_SECRET.encode(), verify_token=VERIFY, identity_key=KEY,
                           numbers=[TEST_NUMBER], transport=client_with(handler), access_token=TOKEN,
                           clock=clock, allowed_recipients=allowed)


@pytest.fixture
def test_stage(monkeypatch):
    """Etapa `meta_test_number` (a homologação libera exatamente esta)."""
    assert activation.AUTHORIZED_UP_TO == "meta_test_number"
    monkeypatch.setattr(activation, "AUTHORIZED_UP_TO", "meta_test_number")
    yield


def test_real_transport_is_refused_while_the_stage_is_not_authorized(monkeypatch):
    monkeypatch.setattr(activation, "AUTHORIZED_UP_TO", "simulated")      # build congelado (6fbd5c8)
    with pytest.raises(ActivationRefused, match="cloud_stage_not_authorized"):
        real_adapter(ok_handler([]))
    # Transporte e etapa precisam combinar: real com etapa simulada e vice-versa recusam.
    sim_num = CloudNumber("soprolife", "300000000000001", "400000000000001", "552100000101")
    with pytest.raises(AdapterError, match="cloud_transport_not_authorized"):
        CloudApiAdapter(app_secret=APP_SECRET.encode(), verify_token=VERIFY, identity_key=KEY, numbers=[sim_num],
                        transport=client_with(ok_handler([])), access_token=TOKEN)
    assert [p["authorized"] for p in plan()] == [True, False, False, False]
    assert all(p["rollback"] for p in plan())


def test_test_stage_needs_one_to_five_allowed_recipients(test_stage):
    for bad in (frozenset(), frozenset({"552100009601", "1", "2", "3", "4", "5"}), frozenset({"abc"})):
        with pytest.raises(AdapterError, match="cloud_test_recipients_invalid"):
            real_adapter(ok_handler([]), allowed=bad)
    with pytest.raises(AdapterError, match="cloud_transport_not_authorized"):
        CloudApiAdapter(app_secret=APP_SECRET.encode(), verify_token=VERIFY, identity_key=KEY,
                        numbers=[TEST_NUMBER], transport=SimulatedGraph(TOKEN), access_token=TOKEN,
                        allowed_recipients=ALLOWED)
    with pytest.raises(ActivationRefused, match="cloud_refused_in_prod"):
        CloudApiAdapter(app_secret=APP_SECRET.encode(), verify_token=VERIFY, identity_key=KEY,
                        numbers=[TEST_NUMBER], transport=client_with(ok_handler([])), access_token=TOKEN,
                        env="prod", allowed_recipients=ALLOWED)


def out(recipient, kind="phone", text="Olá"):
    return OutboundMessage("soprolife", Channel.WHATSAPP, TEST_NUMBER.phone_number_id, "ref", text, "u-1", "c-1",
                           idempotency_key="d-1", recipient=TransientIdentity(recipient, kind), correlation=str(uuid.uuid4()))


def test_test_stage_sends_only_to_authorized_recipients(test_stage):
    seen = []
    ad = real_adapter(ok_handler(seen))
    assert ad.send(out("552100009601")).ok
    assert ad.send(out("SIM.000000009602", "bsuid")).ok
    for other in (out("552100009699"), out("15550100123"), out("SIM.000000009699", "bsuid")):
        r = ad.send(other)
        assert not r.ok and r.blocked_reason == "recipient_not_authorized" and not r.retryable
    assert len(seen) == 2
    body = json.loads(seen[0].content)
    assert body["to"] == "+552100009601" and body["biz_opaque_callback_data"] and body["text"]["preview_url"] is False
    with pytest.raises(AdapterError, match="simulation_only"):
        ad.simulated_status_webhooks()


def test_test_stage_drops_inbound_from_unlisted_numbers_without_storing(test_stage):
    import hashlib
    import hmac
    ad = real_adapter(ok_handler([]))
    clock = Clock(T0)
    ce = build_simulation(SECRET, KEY, clock=clock, store=InMemoryStore())
    ce.adapters["whatsapp_cloud"] = ad
    from app.connect.contracts import ChannelAccount
    ce.accounts[("whatsapp", TEST_NUMBER.phone_number_id)] = ChannelAccount(
        "soprolife", Channel.WHATSAPP, TEST_NUMBER.phone_number_id, "whatsapp_cloud")
    ts = int(T0.timestamp()) - 60

    def post(phone, bsuid):
        body = json.dumps(inbound_payload(TEST_NUMBER, wamid(), ts, phone=phone, bsuid=bsuid, text="oi")).encode()
        sig = "sha256=" + hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
        return ce.receive("whatsapp", TEST_NUMBER.phone_number_id, body, {"X-Hub-Signature-256": sig}, EMPTY)
    assert post("552100009699", None)["processed"] == 0 and ce.store.conversations == {}
    assert post("552100009601", None)["processed"] == 1
    assert post(None, "SIM.000000009602")["processed"] == 1


def test_auth_failure_halts_sending_for_a_while(test_stage):
    calls = []
    clock = Clock(T0)

    def handler(request):
        calls.append(1)
        return httpx.Response(401, json={"error": {"code": 190, "message": "(#190) expired"}})
    ad = real_adapter(handler, clock=clock)
    first = ad.send(out("552100009601"))
    assert first.blocked_reason == "graph_auth_failed" and not first.retryable
    again = ad.send(out("552100009601"))
    assert again.blocked_reason == "graph_halted" and again.retryable and len(calls) == 1
    assert 0 < again.retry_after <= HALT_FOR.total_seconds()
    clock.at = T0 + HALT_FOR + timedelta(seconds=1)
    assert ad.send(out("552100009601")).blocked_reason == "graph_auth_failed" and len(calls) == 2


def test_real_transport_timeout_is_uncertain_never_retried(test_stage):
    ad = real_adapter(lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("t")))
    with pytest.raises(DeliveryUncertain, match="graph_timeout"):
        ad.send(out("552100009601"))
    assert ad.lookup("d-1") is None


# ------------------------------------------------------------------ configuração segura

def settings_with(monkeypatch, **over):
    env = {"M15_CONNECT_CLOUD_TRANSPORT": "graph_http", "M15_CONNECT_WHATSAPP_CLOUD_STAGE": "meta_test_number",
           "M15_CONNECT_CLOUD_TEST_WABA_ID": "300000000000001",
           "M15_CONNECT_CLOUD_TEST_PHONE_NUMBER_ID": "400000000000001",
           "M15_CONNECT_CLOUD_TEST_DISPLAY_PHONE": "+15550100100",
           "M15_CONNECT_CLOUD_APP_SECRET": APP_SECRET, "M15_CONNECT_CLOUD_VERIFY_TOKEN": VERIFY,
           "M15_CONNECT_CLOUD_ACCESS_TOKEN": TOKEN,
           "M15_CONNECT_CLOUD_TEST_RECIPIENTS": "+552100009601, SIM.000000009602",
           "M15_CONNECT_SIM_SECRET": SECRET.decode(), "M15_CONNECT_IDENTITY_KEY": KEY.decode()}
    env.update(over)
    for k, v in env.items():
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    return get_settings()


def test_config_validation_fails_closed_without_leaking(monkeypatch):
    s = settings_with(monkeypatch)
    cfg = cloud_test_config(s)
    assert cfg.recipients == ALLOWED and cfg.display_phone == "15550100100"
    assert TOKEN not in repr(cfg) and APP_SECRET not in repr(cfg) and "9601" not in repr(cfg)
    cases = {
        "cloud_test_config_incomplete": {"M15_CONNECT_CLOUD_ACCESS_TOKEN": None},
        "cloud_test_ids_invalid": {"M15_CONNECT_CLOUD_TEST_WABA_ID": "abc"},
        "cloud_test_secret_weak": {"M15_CONNECT_CLOUD_VERIFY_TOKEN": "curto-demais"},
        "cloud_test_secret_reused": {"M15_CONNECT_CLOUD_APP_SECRET": TOKEN},
        "cloud_test_recipients_invalid": {"M15_CONNECT_CLOUD_TEST_RECIPIENTS": "1,2,3,4,5,6"},
    }
    for code, over in cases.items():
        s = settings_with(monkeypatch, **over)
        with pytest.raises(CloudConfigError, match=code) as info:
            cloud_test_config(s)
        assert TOKEN not in str(info.value)
        d = describe(s)
        assert d["test_number_configured"] is False and d["test_config_problem"] == code
    s = settings_with(monkeypatch, M15_CONNECT_CLOUD_APP_SECRET=SECRET.decode() + "-mais-texto-para-ter-32")
    with pytest.raises(CloudConfigError, match="cloud_test_secret_reused"):
        cloud_test_config(s)
    s = settings_with(monkeypatch)
    assert json.dumps(describe(s)) == json.dumps({"transport": "graph_http", "test_number_configured": True,
                                                   "test_config_problem": None, "test_recipients": 2})
    get_settings.cache_clear()


def test_real_build_is_refused_in_this_build_and_by_stage_mismatch(monkeypatch):
    monkeypatch.setattr(activation, "AUTHORIZED_UP_TO", "simulated")
    s = settings_with(monkeypatch)
    with pytest.raises(ActivationRefused, match="cloud_stage_not_authorized"):
        build_cloud_real(s, KEY)
    with pytest.raises(ActivationRefused):
        build_simulation(SECRET, KEY, settings=s)
    s = settings_with(monkeypatch, M15_CONNECT_WHATSAPP_CLOUD_STAGE="simulated")
    with pytest.raises(CloudConfigError, match="cloud_transport_stage_mismatch"):
        build_cloud_real(s, KEY)
    get_settings.cache_clear()


def test_real_build_works_only_when_the_stage_is_released(monkeypatch, test_stage):
    s = settings_with(monkeypatch)
    ce = build_simulation(SECRET, KEY, settings=s)
    ad = ce.adapters["whatsapp_cloud"]
    assert not ad.simulated and isinstance(ad.transport, HttpGraphTransport)
    assert ("whatsapp", "400000000000001") in ce.accounts and ("whatsapp", SL.phone_number_id) not in ce.accounts
    get_settings.cache_clear()


def test_api_status_never_shows_secrets_and_real_stage_is_503(cloud_api, client, auth, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    for k, v in {"M15_CONNECT_CLOUD_APP_SECRET": APP_SECRET, "M15_CONNECT_CLOUD_VERIFY_TOKEN": VERIFY,
                 "M15_CONNECT_CLOUD_ACCESS_TOKEN": TOKEN,
                 "M15_CONNECT_CLOUD_TEST_RECIPIENTS": "+552100009601"}.items():
        monkeypatch.setattr(get_settings(), k[4:].lower(), __import__("pydantic").SecretStr(v))
    for k, v in {"connect_cloud_test_waba_id": "300000000000001",
                 "connect_cloud_test_phone_number_id": "400000000000001",
                 "connect_cloud_test_display_phone": "15550100100"}.items():
        monkeypatch.setattr(get_settings(), k, v)
    r = client.get(f"{API}/status", headers=auth())
    assert r.status_code == 200
    text = r.text
    assert TOKEN not in text and APP_SECRET not in text and VERIFY not in text and "9601" not in text
    assert r.json()["whatsapp_cloud"]["real_transport"]["test_number_configured"] is True
    monkeypatch.setattr(get_settings(), "connect_cloud_transport", "graph_http")
    monkeypatch.setattr(get_settings(), "connect_whatsapp_cloud_stage", "meta_test_number")
    client.app.state.connect_engine = None
    assert client.get(f"{API}/status", headers=auth()).status_code == 503
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert TOKEN not in logged and APP_SECRET not in logged and VERIFY not in logged


# ------------------------------------------------------------------ status antecipados

def test_status_without_correlation_arriving_before_the_wamid_is_parked_then_applied(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    template = build_simulation(SECRET, KEY, clock=clock)
    ce = template.with_store(SqlStore(s, tp.cipher()))
    cid, uid = ready(ce, s)
    g = graph(ce)
    original = g.post_json
    parked = {}

    def racing(path, payload, **kw):
        resp = original(path, payload, **kw)
        wid = resp.body["messages"][0]["id"]
        other = Session()
        try:
            bound = template.with_store(SqlStore(other, tp.cipher()))
            for st in ("sent", "delivered"):        # Meta antes da resposta HTTP, SEM correlação
                body = json.dumps(status_payload(SL, wid, st, int(T0.timestamp()), to="+552100009411")).encode()
                r = bound.receive("whatsapp", SL.phone_number_id, body,
                                  {"X-Hub-Signature-256": cloud(ce).sign(body)}, EMPTY)
                parked[st] = r.get("parked", 0)
        finally:
            other.close()
        return resp
    g.post_json = racing
    reply(ce, cid, uid)
    s.expire_all()
    d = last(ce, cid)
    assert parked == {"sent": 1, "delivered": 1}
    assert d.state == "sent" and d.provider_status == "delivered"       # aplicados ao ganhar o WAMID
    assert tp.count(s, ConnectPendingStatus) == 0
    actions = {e for (e,) in s.execute(select(__import__("app.models", fromlist=["AuditLog"]).AuditLog.acao))}
    assert "connect.outbox.status_replayed" in actions


def test_parked_status_for_unknown_message_expires_and_duplicates_park_once(backend):
    from app.connect.maintenance import purge_expired
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    ce = build_simulation(SECRET, KEY, clock=clock).with_store(SqlStore(s, tp.cipher()))
    p = status_payload(SL, wamid(), "read", int(T0.timestamp()) - 10)
    assert hook(ce, p).get("parked") == 1
    assert hook(ce, p)["duplicates"] == 1
    assert tp.count(s, ConnectPendingStatus) == 1
    row = s.execute(select(ConnectPendingStatus)).scalar_one()
    assert row.correlation is None and row.status == "read" and len(row.provider_ref) < 255
    counts = purge_expired(SqlStore(s, tp.cipher()), T0 + STATUS_PARK_TTL + timedelta(seconds=1))
    assert counts["pending_statuses"] == 1 and tp.count(s, ConnectPendingStatus) == 0


def test_long_wamid_fits_the_widened_columns(backend):
    _, _, Session = backend
    s = Session()
    ce = build_simulation(SECRET, KEY, clock=Clock(T0)).with_store(SqlStore(s, tp.cipher()))
    long_id = "wamid." + "A" * 200
    r = inbound(ce, mid=long_id)
    c = ce.get("soprolife", r["conversations"][0])
    assert c.messages[0].provider_ref == long_id


# ------------------------------------------------------------------ BSUID no CRM (sem identidade fictícia)

def test_bsuid_only_contact_never_creates_person_lead_or_intake(cloud_api, client, auth, db):
    ad = cloud_api
    ts = int((datetime.now(timezone.utc) - timedelta(minutes=2)).timestamp())
    r = _post_cloud(client, auth, ad, inbound_payload(SL, wamid(), ts, bsuid="SIM.000000009700", text="Oi"))
    assert r.status_code == 200 and r.json()["processed"] == 1
    assert r.json()["bridge"] == {"bridged": 0, "skipped": None, "bsuid_only": 1}
    for model in (Person, Lead, WhatsAppIntake, WhatsAppEvent):
        assert _rows(db, model) == []
    cid = r.json()["conversations"][0]
    assert client.get(f"{API}/conversations/{cid}", headers=auth("operacional")).json()["identity"] == "unknown"


def test_bsuid_crm_reference_is_opaque_and_needs_a_human():
    key = b"k" * 32
    ref = crm_bsuid_ref(key, "300000000000001", "SIM.000000009700")
    assert len(ref) == 64 and "9700" not in ref
    assert ref != crm_bsuid_ref(key, "300000000000002", "SIM.000000009700")      # escopo por conta
    with pytest.raises(ValueError):
        crm_bsuid_ref(b"short", "1", "SIM.000000009700")
    with pytest.raises(ValueError, match="requires_human"):
        propose_link(key, "300000000000001", "SIM.000000009700", "", "u-1")
    assert propose_link(key, "300000000000001", "SIM.000000009700", "p-1", "u-1").bsuid_ref == ref


def test_direct_network_transport_requires_authorized_stage(monkeypatch):
    monkeypatch.setattr(activation, "AUTHORIZED_UP_TO", "simulated")
    with pytest.raises(ActivationRefused):
        HttpGraphTransport()
    with pytest.raises(ActivationRefused):                   # homologação assistida do 1775 continua fechada
        HttpGraphTransport(stage="official_homologation_1775")
