"""CONNECT-UX-FINAL — prévia autorizada da fila, autoria, pergunta neutra e vínculo ao CRM.

Somente identificadores fictícios. Engine em memória + API com o banco de teste.
"""
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import pytest

from app.config import get_settings
from app.connect.contracts import ContactPolicy, ConversationState as S, IdentityStatus
from app.connect.directory import FixtureDirectory
from app.connect.engine import IDENTITY_QUESTION, ConnectError, preview_text
from tests.conftest import SYNTH_PHONE_NORM
from tests.test_connect import (BASE, PHONE_A, PHONE_SHARED, T0, api_post, ce, clock, deliver,  # noqa: F401
                                directory, enabled, payload)

USER = "atendente-1"


def _open(ce, directory, **kw):
    deliver(ce, directory, **kw)
    return ce.inbox_page("soprolife")["rows"][0]


# ------------------------------------------------------------------ prévia (engine)

def test_preview_masks_digits_and_limits_one_line():
    assert preview_text("Meu CPF é 123.456.789-00\ne telefone 21 99999-0000") == "Meu CPF é ••• e telefone •••"
    long = preview_text("palavra " * 30)
    assert len(long) == 80 and long.endswith("…") and "\n" not in long


def test_preview_shows_author_and_hides_sensitive_or_blocked(ce, directory):
    c = _open(ce, directory, text="Queria saber os horários")
    prev = ce.inbox_previews("soprolife", [c])[c.id]
    assert prev == {"direction": "in", "by": "contact", "at": prev["at"], "text": "Queria saber os horários",
                    "hidden": None}
    ce.assign("soprolife", c.id, USER)
    ce.reply("soprolife", c.id, "Atendemos das 8h às 18h.", USER, directory, reply_key=uuid4())
    c = ce.get("soprolife", c.id)
    prev = ce.inbox_previews("soprolife", [c])[c.id]
    assert prev["by"] == "human" and prev["direction"] == "out" and prev["text"] == "Atendemos das 8h às 18h."

    urgent = _open(ce, directory, frm="+552100009150", ext="u-1", text="Estou com falta de ar forte agora")
    urgent = ce.get("soprolife", urgent.id)
    assert urgent.handoff_reason is not None
    hidden = ce.inbox_previews("soprolife", [urgent])[urgent.id]
    assert hidden["hidden"] == "sensitive" and hidden["text"] is None

    media = _open(ce, directory, frm="+552100009151", ext="m-1", kind="image")
    assert ce.inbox_previews("soprolife", [ce.get("soprolife", media.id)])[media.id]["hidden"] in ("media", "sensitive")

    blocked = _open(ce, directory, frm="+552100009152", ext="s-1", text="Olá")
    blocked = ce.get("soprolife", blocked.id)
    blocked.state = S.BLOCKED                              # memória: o mesmo objeto da loja
    assert ce.inbox_previews("soprolife", [blocked])[blocked.id] ["hidden"] == "blocked"


def test_preview_marks_soprana_drafts_approved_by_human(ce, directory):
    c = _open(ce, directory, text="Quais os horários?")
    c = ce.get("soprolife", c.id)
    draft = next((d for d in c.drafts if d.status.value == "pending_approval"), None)
    if draft is None:
        pytest.skip("base fictícia sem sugestão para esta pergunta")
    ce.assign("soprolife", c.id, USER)
    ce.reply("soprolife", c.id, None, USER, directory, draft_id=draft.id, reply_key=uuid4())
    c = ce.get("soprolife", c.id)
    assert ce.inbox_previews("soprolife", [c])[c.id]["by"] == "soprana"


# ------------------------------------------------------------------ pergunta neutra (engine)

def test_identity_question_is_the_only_exit_for_shared_phone(ce, directory):
    c = _open(ce, directory, frm=PHONE_SHARED, text="Oi, quero agendar")
    assert ce.get("soprolife", c.id).identity.status is IdentityStatus.AMBIGUOUS
    with pytest.raises(ConnectError) as e:
        ce.ask_identity("soprolife", c.id, USER, directory, uuid4())
    assert e.value.code == "assign_before_reply"
    ce.assign("soprolife", c.id, USER)
    with pytest.raises(ConnectError) as e:                 # texto livre continua bloqueado
        ce.reply("soprolife", c.id, "Olá, Maria!", USER, directory, reply_key=uuid4())
    assert e.value.code == "identity_required"
    key = uuid4()
    msg = ce.ask_identity("soprolife", c.id, USER, directory, key)
    assert msg.text == IDENTITY_QUESTION
    assert ce.ask_identity("soprolife", c.id, USER, directory, key).id == msg.id      # idempotente
    d = ce.delivery("soprolife", c.id, msg.id)
    assert (d.state, d.last_error) == ("sent", None)        # o despacho respeita a mesma exceção
    # O texto não revela nada: sem nomes, sem códigos, sem quantidade de pessoas.
    for leak in ("pessoa-002", "pessoa-003", "duas", "2 pessoas", "Maria"):
        assert leak not in IDENTITY_QUESTION


def test_identity_question_refused_when_not_needed_or_candidate_blocked(ce, clock):
    ok_dir = FixtureDirectory({"soprolife": {PHONE_A.lstrip("+"): ["pessoa-001"],
                                             PHONE_SHARED.lstrip("+"): ["pessoa-002", "pessoa-004"]},
                               "eeglife": {}},
                              {"pessoa-004": ContactPolicy(do_not_contact=True)})
    single = _open(ce, ok_dir, text="Olá")
    ce.assign("soprolife", single.id, USER)
    with pytest.raises(ConnectError) as e:
        ce.ask_identity("soprolife", single.id, USER, ok_dir, uuid4())
    assert e.value.code == "identity_question_not_needed"
    shared = _open(ce, ok_dir, frm=PHONE_SHARED, ext="sh-2", text="Olá")
    ce.assign("soprolife", shared.id, USER)
    with pytest.raises(ConnectError) as e:
        ce.ask_identity("soprolife", shared.id, USER, ok_dir, uuid4())
    assert e.value.code == "do_not_contact"
    with pytest.raises(ConnectError) as e:
        ce.ask_identity("soprolife", shared.id, USER, ok_dir, None)
    assert e.value.code == "idempotency_key_required"


def test_identity_question_respects_service_window(ce, directory, clock):
    c = _open(ce, directory, frm=PHONE_SHARED, text="Olá")
    ce.assign("soprolife", c.id, USER)
    clock.at = T0 + timedelta(hours=25)
    with pytest.raises(ConnectError) as e:
        ce.ask_identity("soprolife", c.id, USER, directory, uuid4())
    assert e.value.code == "service_window_closed_template_required"


# ------------------------------------------------------------------ API

def _inbound(client, auth, frm, text, ext):
    now = datetime.now(timezone.utc)
    ev = {"id": ext, "from": frm, "type": "text", "text": text, "timestamp": int(now.timestamp()) - 5}
    r = api_post(client, auth, "sim-soprolife-wa", {"object": "connect.sim.v1", "account_id": "sim-soprolife-wa",
                                                     "events": [ev]})
    assert r.status_code == 200, r.text


def test_api_preview_off_by_default_and_on_by_decision(enabled, client, auth, monkeypatch):
    _inbound(client, auth, "+552100009160", "Bom dia, CPF 12345678900", "ux-1")
    h = auth("operacional")
    page = client.get(BASE + "/inbox", headers=h).json()
    assert page["preview_enabled"] is False and all("preview" not in i for i in page["itens"])
    monkeypatch.setenv("M15_AUTH_SECRET", get_settings().resolved_auth_secret())
    monkeypatch.setenv("M15_CONNECT_INBOX_PREVIEW", "true")
    get_settings.cache_clear()
    page = client.post(BASE + "/inbox/search", json={}, headers=h).json()
    item = page["itens"][0]
    assert page["preview_enabled"] is True
    assert item["preview"]["by"] == "contact" and item["preview"]["text"] == "Bom dia, CPF •••"
    assert "12345678900" not in json.dumps(page)


def test_api_author_name_link_search_and_identity_question(enabled, client, auth, person):
    _inbound(client, auth, "+552100009170", "Olá, gostaria de atendimento", "ux-2")
    h = auth("operacional")
    cid = client.get(BASE + "/inbox", headers=h).json()["itens"][0]["id"]
    assert client.post(f"{BASE}/conversations/{cid}/assign", headers=h).status_code == 200
    r = client.post(f"{BASE}/conversations/{cid}/reply", json={"text": "Olá! Como podemos ajudar?"},
                    headers={**h, "Idempotency-Key": str(uuid4())})
    assert r.status_code == 200, r.text
    detail = client.get(f"{BASE}/conversations/{cid}", headers=h).json()
    out = [m for m in detail["messages"] if m["direction"] == "out"][-1]
    assert out["by"] == "human" and out["author_name"]
    assert [m["by"] for m in detail["messages"] if m["direction"] == "in"] == ["contact"]
    # Telefone desconhecido: procurar cadastro existente e vincular (ato humano).
    found = client.post(f"{BASE}/conversations/{cid}/people", json={"q": "Pessoa Teste"}, headers=h).json()
    assert found["restricted_to_candidates"] is False
    assert [p["id"] for p in found["itens"]] == [person["id"]]
    assert set(found["itens"][0]) == {"id", "public_code", "nome"}
    assert client.post(f"{BASE}/conversations/{cid}/people", json={"q": "x"}, headers=h).status_code == 422
    linked = client.post(f"{BASE}/conversations/{cid}/identity", json={"person_id": person["id"]}, headers=h)
    assert linked.status_code == 200 and linked.json()["identity"] == "confirmed"
    # Pergunta neutra só existe para telefone compartilhado.
    q = client.post(f"{BASE}/conversations/{cid}/identity-question", headers={**h, "Idempotency-Key": str(uuid4())})
    assert q.status_code == 409 and "identity_question_not_needed" in q.text
    assert client.post(f"{BASE}/conversations/{cid}/identity-question", headers=h).status_code == 428
    assert client.post(f"{BASE}/conversations/{cid}/people", json={"q": "Pessoa"},
                       headers=auth("leitura")).status_code == 403


def test_api_new_routes_closed_when_connect_disabled(client, auth):
    for path, body in (("/conversations/x/people", {"q": "ab"}), ("/conversations/x/identity-question", {})):
        assert client.post(BASE + path, json=body, headers=auth()).status_code == 404


def test_autonomous_delivery_is_authored_by_soprana_auto():
    from app.connect.engine import _author_kind
    from app.connect.store import Message
    out = Message("m1", "out", "text", T0, "ok", T0, None)
    assert _author_kind(out, True) == "soprana_auto"
    assert _author_kind(out) == "business_app"          # sem autonomia: eco do app Business
