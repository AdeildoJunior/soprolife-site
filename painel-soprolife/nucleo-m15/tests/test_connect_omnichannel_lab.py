from datetime import datetime, timedelta, timezone
from dataclasses import replace
import hmac
import json

import pytest

from app.connect.contracts import HandoffReason, OutboundMessage
from app.connect.omnichannel_lab import Lab, PROFILES, Refused, SITES
from app.connect.soprana import KnowledgeBase, triage


@pytest.fixture
def setup():
    time = [datetime(2026, 11, 27, 12, tzinfo=timezone.utc)]
    return Lab(b'i'*32, b'a'*32, lambda: time[0]), time


def ig(lab, time, account, texts, *, signature=None, recipient=None):
    body = json.dumps({"object": "instagram", "entry": [{"id": account, "messaging": [
        {"timestamp": int(time.timestamp()*1000), "sender": {"id": "fixture-user"},
         "recipient": {"id": recipient or account}, "message": {"mid": mid, "text": text}}
        for mid, text in texts]}]}).encode()
    return lab.instagram(body, signature or "sha256=" + hmac.digest(b'a'*32, body, "sha256").hex())


def reply(event):
    return OutboundMessage(event.tenant, event.channel, event.account_id, event.sender_ref,
                           "Resposta de teste", "operador", "conversa", "item")


def test_instagram_scope_and_window(setup):
    lab, time = setup
    a, b = PROFILES
    texts = [("fixture-mid", "Quero falar com um atendente")]
    for kwargs in ({"signature": "bad"}, {"recipient": b}):
        with pytest.raises(Refused):
            ig(lab, time[0], a, texts, **kwargs)
    first, = ig(lab, time[0], a, texts)
    second, = ig(lab, time[0], b, texts)
    assert first.event.sender_ref != second.event.sender_ref
    assert first.event.event_key != second.event.event_key
    assert ig(lab, time[0], a, texts) == []
    assert triage(first.event.text, first.event.tenant, KnowledgeBase([])).handoff == HandoffReason.REQUESTED
    out = reply(first.event)
    assert not lab.send(replace(out, tenant=second.event.tenant)).ok
    assert not lab.send(replace(out, approved_by="")).ok
    assert lab.send(out).ok and lab.send(out) == lab.send(out)
    time[0] += timedelta(hours=24)
    assert not lab.send(replace(out, idempotency_key="second")).ok


def test_batch_atomic_and_optout(setup):
    lab, time = setup
    account = next(iter(PROFILES))
    with pytest.raises(Refused):
        ig(lab, time[0], account, [(str(i), "fixture") for i in range(9)])
    first, = ig(lab, time[0], account, [("0", "fixture")])
    ig(lab, time[0], account, [("stop", "parar")])
    assert not lab.send(reply(first.event)).ok


def test_site_sessions(setup):
    lab, time = setup
    a, b = SITES
    with pytest.raises(Refused):
        lab.open_chat(a, "fixture", consent=False)
    token, csrf = lab.open_chat(a, "fixture", consent=True)
    for origin, proof in ((b, csrf), (a, "wrong")):
        with pytest.raises(Refused):
            lab.chat(origin, token, proof, "m", "teste")
    event = lab.chat(a, token, csrf, "m", "teste").event
    assert lab.chat(a, token, csrf, "m", "teste") is None
    assert lab.send(reply(event)).ok
    assert lab.send(reply(event)).ok
    assert lab.poll(a, token, csrf) == (1, ("Resposta de teste",))
    assert lab.poll(a, token, csrf, 1) == (1, ())
    with pytest.raises(Refused):
        lab.poll(b, token, csrf)
    lab.close_chat(a, token, csrf)
    assert not lab.send(replace(reply(event), idempotency_key="new")).ok
    token, csrf = lab.open_chat(b, "fixture", consent=True)
    time[0] += timedelta(minutes=30)
    with pytest.raises(Refused):
        lab.chat(b, token, csrf, "m", "teste")


def test_spam_limits_session_creation(setup):
    lab, _ = setup
    origin = next(iter(SITES))
    for _ in range(4):
        lab.open_chat(origin, "fixture", consent=True)
    with pytest.raises(Refused, match="rate_limited"):
        lab.open_chat(origin, "fixture", consent=True)
