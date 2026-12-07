"""LIFE-SOPRANA-CLOSURE-01 — caixa do chat do site persistida na outbox.

Reinício, vários processos, duplicidade, confirmação de recebimento, isolamento por sessão e
marca, retenção/eliminação e ausência de conteúdo nos logs. SQLite sempre; PostgreSQL com
`M15_TEST_POSTGRES_URL` (fixtures de `test_connect_persistence`).
"""
from __future__ import annotations

from datetime import timedelta
import json
import logging
import uuid

from app.connect.meta_channels import WebchatAdapter
from app.connect.store import SqlStore
from app.models import ConnectOutbox
from tests.test_connect_cloud import EMPTY
from tests.test_connect_persistence import (T0, Clock, _parallel, backend, cipher, count, engine_for,  # noqa: F401
                                            needs_pg, pg, pg_engine, users)

ORIGIN = "https://soprolife.com.br"
SECRET_TEXT = "Resposta sigilosa 7781"


def _say(ce, account, s, ext, text="Quero agendar"):
    body = json.dumps({"object": "connect.webchat.v1", "account_id": account, "session": s["session"],
                       "events": [{"id": ext, "type": "text", "text": text,
                                   "timestamp": int(ce.clock().timestamp())}]}).encode()
    origin = ORIGIN if account == "web-soprolife" else "https://eeglife.com.br"
    return ce.receive("webchat", account, body, {"Origin": origin, "X-Connect-Session": s["token"]}, EMPTY)


def _setup(Session, clock):
    s = Session()
    ce = engine_for(s, clock)
    uid, = users(s, 1)
    web: WebchatAdapter = ce.adapters["webchat"]
    sess = web.issue_session("web-soprolife", ORIGIN)
    cid, = _say(ce, "web-soprolife", sess, "evt-mbx-0001")["conversations"]
    ce.assign("soprolife", cid, uid)
    return s, ce, uid, sess, cid


def test_reply_survives_restart_and_ack_is_persisted(backend):
    _, engine, Session = backend
    clock = Clock()
    s1, ce, uid, sess, cid = _setup(Session, clock)
    ce.reply("soprolife", cid, SECRET_TEXT, uid, EMPTY, reply_key=uuid.uuid4())
    s1.close()
    engine.dispose()                                    # reinício: pool, sessão e motor novos

    s2 = Session()
    ce2 = engine_for(s2, clock)
    session = ce2.adapters["webchat"].authorize_pull("web-soprolife", sess["token"], ORIGIN)
    box = ce2.webchat_mailbox("web-soprolife", session)
    assert [m["text"] for m in box] == [SECRET_TEXT] and box[0]["received"] is False
    ref = box[0]["id"]
    assert ref == WebchatAdapter.ref_for(s2.query(ConnectOutbox).one().id)
    acked = ce2.webchat_mailbox("web-soprolife", session, ack=(ref,))
    assert acked[0]["received"] is True
    assert ce2.webchat_mailbox("web-soprolife", session, after=ref) == []
    s2.close()

    s3 = Session()                                       # confirmação gravada, não só em memória
    assert s3.query(ConnectOutbox).one().provider_status == "delivered"
    s3.close()


def test_ack_from_other_session_or_brand_changes_nothing(backend):
    _, _, Session = backend
    clock = Clock()
    s, ce, uid, sess, cid = _setup(Session, clock)
    ce.reply("soprolife", cid, SECRET_TEXT, uid, EMPTY, reply_key=uuid.uuid4())
    web = ce.adapters["webchat"]
    mine = web.authorize_pull("web-soprolife", sess["token"], ORIGIN)
    ref = ce.webchat_mailbox("web-soprolife", mine)[0]["id"]
    other = web.issue_session("web-soprolife", ORIGIN)["session"]
    assert ce.webchat_mailbox("web-soprolife", other, ack=(ref,)) == []
    eeg = web.issue_session("web-eeglife", "https://eeglife.com.br")["session"]
    assert ce.webchat_mailbox("web-eeglife", eeg, ack=(ref,)) == []
    assert ce.webchat_mailbox("web-eeglife", mine) == []          # mesma sessão noutra marca: nada
    assert s.query(ConnectOutbox).one().provider_status == "accepted"
    s.close()


def test_duplicate_reply_key_and_redispatch_deliver_once(backend):
    _, _, Session = backend
    clock = Clock()
    s, ce, uid, sess, cid = _setup(Session, clock)
    key = uuid.uuid4()
    ce.reply("soprolife", cid, SECRET_TEXT, uid, EMPTY, reply_key=key)
    ce.reply("soprolife", cid, SECRET_TEXT, uid, EMPTY, reply_key=key)            # reenvio do operador
    d = ce.get("soprolife", cid).deliveries[-1]
    assert ce.dispatch("soprolife", cid, d.id, EMPTY) is None                      # já `sent`: nada
    session = ce.adapters["webchat"].authorize_pull("web-soprolife", sess["token"], ORIGIN)
    assert [m["text"] for m in ce.webchat_mailbox("web-soprolife", session)] == [SECRET_TEXT]
    assert count(s, ConnectOutbox) == 1
    s.close()


def test_erasure_and_retention_remove_reply_from_widget(backend):
    _, _, Session = backend
    clock = Clock()
    s, ce, uid, sess, cid = _setup(Session, clock)
    ce.reply("soprolife", cid, SECRET_TEXT, uid, EMPTY, reply_key=uuid.uuid4())
    session = ce.adapters["webchat"].authorize_pull("web-soprolife", sess["token"], ORIGIN)
    assert len(ce.webchat_mailbox("web-soprolife", session)) == 1
    clock.at = T0 + timedelta(hours=25)                                            # retenção do conteúdo
    ce.purge()
    assert ce.webchat_mailbox("web-soprolife", session) == []
    s.close()

    s2, ce2, uid2, sess2, cid2 = _setup(Session, Clock())
    ce2.reply("soprolife", cid2, SECRET_TEXT, uid2, EMPTY, reply_key=uuid.uuid4())
    ce2.erase_contact("soprolife", cid2, uid2)
    session2 = ce2.adapters["webchat"].authorize_pull("web-soprolife", sess2["token"], ORIGIN)
    assert ce2.webchat_mailbox("web-soprolife", session2) == []
    s2.close()


def test_mailbox_never_logs_content_or_session(backend, caplog):
    _, _, Session = backend
    caplog.set_level(logging.DEBUG)
    s, ce, uid, sess, cid = _setup(Session, Clock())
    ce.reply("soprolife", cid, SECRET_TEXT, uid, EMPTY, reply_key=uuid.uuid4())
    session = ce.adapters["webchat"].authorize_pull("web-soprolife", sess["token"], ORIGIN)
    ref = ce.webchat_mailbox("web-soprolife", session)[0]["id"]
    ce.webchat_mailbox("web-soprolife", session, ack=(ref,))
    assert SECRET_TEXT not in caplog.text and sess["session"] not in caplog.text
    s.close()


@needs_pg
def test_pg_two_processes_poll_and_ack_concurrently(pg):
    _, Session = pg
    clock = Clock()
    s, ce, uid, sess, cid = _setup(Session, clock)
    ce.reply("soprolife", cid, SECRET_TEXT, uid, EMPTY, reply_key=uuid.uuid4())
    session = ce.adapters["webchat"].authorize_pull("web-soprolife", sess["token"], ORIGIN)
    ref = ce.webchat_mailbox("web-soprolife", session)[0]["id"]

    def worker():                                        # outro processo: sessão e motor próprios
        ss = Session()
        try:
            return ce.with_store(SqlStore(ss, cipher())).webchat_mailbox("web-soprolife", session, ack=(ref,))
        finally:
            ss.close()
    results = _parallel([worker] * 4)
    assert all(isinstance(r, list) and [m["id"] for m in r] == [ref] for r in results), results
    s.rollback()
    assert s.query(ConnectOutbox).one().provider_status == "delivered"
    s.close()
