"""PILOT-FINAL-01 — adaptadores de Instagram Messaging e chat do site.

Tudo sintético: IG_IDs inventados, IGSIDs na faixa fictícia 9000000xxxxxx,
sessões de widget geradas no teste. Nenhum socket é aberto.
"""
from __future__ import annotations

from datetime import timedelta
import json
import uuid

import pytest

from app.connect import IG_ACCOUNTS, build_simulation
from app.connect.adapters import AdapterError
from app.connect.meta_channels import (CHANNEL_AUTHORIZED_UP_TO, ChannelStageRefused, IgAccount, InstagramAdapter,
                                       SimulatedInstagramGraph, WebchatAdapter, WebchatSite, assert_channel_stage,
                                       ig_inbound, ig_read)
from app.connect.store import InMemoryStore
from tests.test_connect_cloud import EMPTY, T0
from tests.test_connect_persistence import KEY, SECRET, Clock

SL_IG, EEG_IG = IG_ACCOUNTS[0][1], IG_ACCOUNTS[1][1]
IGSID = "9000000009411"
ORIGIN = "https://soprolife.com.br"


@pytest.fixture
def ce():
    return build_simulation(SECRET, KEY, clock=Clock(T0), store=InMemoryStore())


def ig(ce) -> InstagramAdapter:
    return ce.adapters["instagram_graph"]


def web(ce) -> WebchatAdapter:
    return ce.adapters["webchat"]


def ms(ce, minutes=1):
    return int((ce.clock() - timedelta(minutes=minutes)).timestamp() * 1000)


def ig_hook(ce, payload, account=SL_IG, sign=True):
    body = json.dumps(payload).encode()
    headers = {"X-Hub-Signature-256": ig(ce).sign(body) if sign else "sha256=" + "0" * 64}
    return ce.receive("instagram", account, body, headers, EMPTY)


def web_hook(ce, session, token, events, origin=ORIGIN, account="web-soprolife"):
    body = json.dumps({"object": "connect.webchat.v1", "account_id": account, "session": session,
                       "events": events}).encode()
    return ce.receive("webchat", account, body, {"Origin": origin, "X-Connect-Session": token}, EMPTY)


# ------------------------------------------------------------------ Instagram
def test_instagram_inbound_duplicate_and_reply(ce):
    mid = "aWdfZAG1test0000000001"
    r = ig_hook(ce, ig_inbound(SL_IG, IGSID, mid, ms(ce), text="Vocês fazem espirometria?"))
    assert r["processed"] == 1
    again = ig_hook(ce, ig_inbound(SL_IG, IGSID, mid, ms(ce), text="Vocês fazem espirometria?"))
    assert again["duplicates"] == 1 and again["processed"] == 0
    cid, = r["conversations"]
    c = ce.get("soprolife", cid)
    assert c.channel == "instagram" and IGSID not in c.sender_hint and c.sender_hint.endswith("9411")
    ce.assign("soprolife", cid, "u-1")
    ce.reply("soprolife", cid, "Fazemos sim.", "u-1", EMPTY, reply_key=uuid.uuid4())
    d = ce.get("soprolife", cid).deliveries[-1]
    assert d.state == "sent" and d.provider_ref.startswith("aWdfZAG1sim")
    # recibo de leitura casa com a entrega
    rr = ig_hook(ce, ig_read(SL_IG, IGSID, d.provider_ref, ms(ce, 0)))
    assert rr["statuses"] == 1
    assert ce.get("soprolife", cid).deliveries[-1].provider_status == "read"


def test_instagram_signature_brand_isolation_and_fictitious_guard(ce):
    with pytest.raises(AdapterError) as e:
        ig_hook(ce, ig_inbound(SL_IG, IGSID, "aWdfZAG1test0000000002", ms(ce)), sign=False)
    assert e.value.code == "signature_invalid"
    # entrada de outra marca no caminho da SoproLife
    with pytest.raises(AdapterError) as e:
        ig_hook(ce, ig_inbound(EEG_IG, IGSID, "aWdfZAG1test0000000003", ms(ce)), account=SL_IG)
    assert e.value.code == "account_not_allowed"
    # IGSID real (fora da faixa fictícia) nunca entra na simulação
    with pytest.raises(AdapterError) as e:
        ig_hook(ce, ig_inbound(SL_IG, "1234567890123", "aWdfZAG1test0000000004", ms(ce)))
    assert e.value.code == "simulation_requires_fictitious_identifier"


def test_instagram_echo_attachments_and_ignored_fields(ce):
    r = ig_hook(ce, ig_inbound(SL_IG, IGSID, "aWdfZAG1test0000000010", ms(ce), text=None, attachment="image"))
    cid, = r["conversations"]
    assert ce.get("soprolife", cid).messages[-1].content_type == "image"
    e = ig_hook(ce, ig_inbound(SL_IG, IGSID, "aWdfZAG1test0000000011", ms(ce, 0), text="Resposta pelo app",
                               echo=True))
    assert e["echoes"] == 1
    other = {"object": "instagram", "entry": [{"id": SL_IG, "time": ms(ce), "changes": [{"field": "comments"}]}]}
    assert ig_hook(ce, other)["processed"] == 0


def test_instagram_subscription_and_stage_lock(ce):
    with pytest.raises(AdapterError):
        ig(ce).verify_subscription("subscribe", "errado-errado-errado", "123")
    assert CHANNEL_AUTHORIZED_UP_TO == {"instagram": "homologation", "webchat": "homologation"}
    with pytest.raises(ChannelStageRefused):
        assert_channel_stage("instagram", "production", env="dev")
    with pytest.raises(ChannelStageRefused):
        assert_channel_stage("instagram", "homologation", env="prod")
    import app.connect.meta_channels as mc
    mc.CHANNEL_AUTHORIZED_UP_TO["instagram"] = "simulated"          # build congelado recusa
    try:
        with pytest.raises(AdapterError) as e:
            InstagramAdapter(app_secret=b"x" * 32, verify_token="v" * 16, identity_key=KEY,
                             accounts=[IgAccount("soprolife", SL_IG, "homologation")],
                             transport=SimulatedInstagramGraph("t"), access_token="t", testers=frozenset({IGSID}))
    finally:
        mc.CHANNEL_AUTHORIZED_UP_TO["instagram"] = "homologation"
    assert e.value.code == "channel_stage_not_authorized"


def test_instagram_rate_limit_is_retryable(ce):
    r = ig_hook(ce, ig_inbound(SL_IG, IGSID, "aWdfZAG1test0000000020", ms(ce)))
    cid, = r["conversations"]
    ce.assign("soprolife", cid, "u-1")
    ig(ce).transport.inject_faults(["rate_limit"])
    ce.reply("soprolife", cid, "Teste", "u-1", EMPTY, reply_key=uuid.uuid4())
    d = ce.get("soprolife", cid).deliveries[-1]
    assert d.state == "retry_wait" and d.next_attempt_at is not None


# ------------------------------------------------------------------ chat do site
def test_webchat_session_message_reply_and_pull(ce):
    s = web(ce).issue_session("web-soprolife", ORIGIN)
    r = web_hook(ce, s["session"], s["token"], [{"id": "evt-00000001", "type": "text", "text": "Qual o horário?",
                                                "timestamp": int(ce.clock().timestamp())}])
    assert r["processed"] == 1
    dup = web_hook(ce, s["session"], s["token"], [{"id": "evt-00000001", "type": "text", "text": "Qual o horário?",
                                                  "timestamp": int(ce.clock().timestamp())}])
    assert dup["duplicates"] == 1
    cid, = r["conversations"]
    ce.assign("soprolife", cid, "u-1")
    ce.reply("soprolife", cid, "Das 8h às 18h.", "u-1", EMPTY, reply_key=uuid.uuid4())
    box = ce.webchat_mailbox("web-soprolife", web(ce).authorize_pull("web-soprolife", s["token"], ORIGIN))
    assert [m["text"] for m in box] == ["Das 8h às 18h."]
    # outra sessão não lê a caixa desta
    other = web(ce).issue_session("web-soprolife", ORIGIN)
    assert ce.webchat_mailbox("web-soprolife", web(ce).authorize_pull("web-soprolife", other["token"], ORIGIN)) == []


def test_webchat_rejects_bad_origin_forged_token_and_cross_brand(ce):
    s = web(ce).issue_session("web-soprolife", ORIGIN)
    ev = [{"id": "evt-00000002", "type": "text", "text": "Oi", "timestamp": int(ce.clock().timestamp())}]
    with pytest.raises(AdapterError) as e:
        web_hook(ce, s["session"], s["token"], ev, origin="https://evil.example")
    assert e.value.code == "webchat_origin_not_allowed"
    with pytest.raises(AdapterError) as e:
        web_hook(ce, s["session"], s["token"][:-4] + "0000", ev)
    assert e.value.code == "webchat_session_invalid"
    other = web(ce).issue_session("web-soprolife", ORIGIN)
    with pytest.raises(AdapterError) as e:
        web_hook(ce, s["session"], other["token"], ev)
    assert e.value.code == "webchat_session_mismatch"
    # token da SoproLife não vale na EEGLife
    with pytest.raises(AdapterError):
        web_hook(ce, s["session"], s["token"], ev, origin="https://eeglife.com.br", account="web-eeglife")


def test_webchat_session_expires(ce):
    s = web(ce).issue_session("web-soprolife", ORIGIN)
    ce.clock.at += timedelta(hours=13)
    with pytest.raises(AdapterError) as e:
        ce.webchat_mailbox("web-soprolife", web(ce).authorize_pull("web-soprolife", s["token"], ORIGIN))
    assert e.value.code == "webchat_session_expired"


def test_webchat_production_origin_must_be_https():
    with pytest.raises(AdapterError):
        WebchatAdapter(session_key=b"k" * 32, identity_key=KEY,
                       sites=[WebchatSite("soprolife", ("http://soprolife.com.br",), "homologation")],
                       testers=frozenset({"convite-1"}))


# ------------------------------------------------------------------ API
from app.config import get_settings  # noqa: E402
from tests.test_connect import BASE, enabled  # noqa: E402,F401 — fixture


@pytest.fixture
def widget(enabled, monkeypatch):
    monkeypatch.setattr(get_settings(), "connect_webchat_widget", True)
    yield


def test_api_webchat_widget_flow(widget, client, auth):
    h = {"Origin": ORIGIN}
    s = client.post(f"{BASE}/callback/webchat/web-soprolife/session", json={}, headers=h)
    assert s.status_code == 200 and s.headers["access-control-allow-origin"] == ORIGIN
    tok = s.json()["token"]
    body = {"object": "connect.webchat.v1", "account_id": "web-soprolife", "session": s.json()["session"],
            "events": [{"id": "evt-api-0001", "type": "text", "text": "Quero agendar", "timestamp": 1}]}
    r = client.post(f"{BASE}/callback/webchat/web-soprolife/messages", json=body,
                    headers={**h, "X-Connect-Session": tok})
    assert r.status_code == 200 and r.json() == {"accepted": 1, "duplicates": 0}
    bad = client.post(f"{BASE}/callback/webchat/web-soprolife/messages", json=body,
                      headers={"Origin": "https://evil.example", "X-Connect-Session": tok})
    assert bad.status_code == 403
    inbox = client.post(f"{BASE}/callback/webchat/web-soprolife/inbox", json={}, headers={**h, "X-Connect-Session": tok})
    assert inbox.status_code == 200 and inbox.json() == {"messages": []}
    bad_ack = client.post(f"{BASE}/callback/webchat/web-soprolife/inbox", json={"ack": ["web-out-000001"]},
                          headers={**h, "X-Connect-Session": tok})
    assert bad_ack.status_code == 422                     # só refs da outbox (web-<24 hex>)


def test_api_webchat_closed_without_flag_and_in_prod(enabled, client, monkeypatch):
    assert client.post(f"{BASE}/callback/webchat/web-soprolife/session", json={},
                       headers={"Origin": ORIGIN}).status_code == 404
    monkeypatch.setattr(get_settings(), "connect_webchat_widget", True)
    monkeypatch.setattr(get_settings(), "env", "prod")
    assert client.post(f"{BASE}/callback/webchat/web-soprolife/session", json={},
                       headers={"Origin": ORIGIN}).status_code == 404


def test_api_instagram_external_callback_closed_in_this_build(enabled, client):
    for method in ("GET", "POST"):
        r = client.request(method, f"{BASE}/callback/instagram/{SL_IG}", content=b"{}",
                           headers={"Content-Type": "application/json"})
        assert r.status_code == 404


def test_api_instagram_fixture_demo(enabled, client, auth):
    r = client.post(f"{BASE}/sim/instagram/{SL_IG}/fixture", json={"text": "Atendem sábado?", "contact": "0042"},
                    headers=auth())
    assert r.status_code == 200, r.text
    assert r.json()["processed"] == 1


# ------------------------------------------------------------------ persistência (SQLite e PostgreSQL)
from tests.test_connect_persistence import backend, pg_engine  # noqa: E402,F401


def test_instagram_and_webchat_addresses_persist(backend):  # noqa: F811
    from sqlalchemy import select
    from app.connect.store import SqlStore
    from app.models import ConnectChannelAddress
    from tests import test_connect_persistence as tp
    _, _, Session = backend
    s = Session()
    ce2 = build_simulation(SECRET, KEY, clock=Clock(T0)).with_store(SqlStore(s, tp.cipher()))
    r = ig_hook(ce2, ig_inbound(SL_IG, IGSID, "aWdfZAG1test0000000099", ms(ce2)))
    cid, = r["conversations"]
    uid, = tp.users(s, 1)
    ce2.assign("soprolife", cid, uid)
    ce2.reply("soprolife", cid, "Resposta sintética", uid, EMPTY, reply_key=uuid.uuid4())
    assert ce2.get("soprolife", cid).deliveries[-1].state == "sent"
    sess = web(ce2).issue_session("web-soprolife", ORIGIN)
    web_hook(ce2, sess["session"], sess["token"], [{"id": "evt-pg-00001", "type": "text", "text": "Oi",
                                                   "timestamp": int(ce2.clock().timestamp())}])
    kinds = sorted(k for k in s.scalars(select(ConnectChannelAddress.kind)))
    assert kinds == ["igsid", "session"]
    raw = b"".join(s.scalars(select(ConnectChannelAddress.ciphertext)))
    assert IGSID.encode() not in raw and sess["session"].encode() not in raw     # cifrado
