"""CONNECT-02-A — persistência do Connect. Somente dados e chaves SINTÉTICOS.

Cada teste de repositório roda em SQLite (sempre) e em PostgreSQL 16 real
quando `M15_TEST_POSTGRES_URL` aponta para um banco DESCARTÁVEL (o schema
`public` é recriado). Concorrência, triggers, dump e restauração exigem
PostgreSQL; `M15_TEST_PG_CONTAINER` (podman/docker) habilita os testes que
usam `pg_dump`/`pg_restore` dentro do contêiner efêmero.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
import pathlib
import shutil
import subprocess
import threading
import time
import uuid

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import sessionmaker

from app.connect import build_simulation
from app.connect.contracts import ConversationState as S, ContactPolicy, HandoffReason, IdentityStatus
from app.connect.crypto import (ContentCipher, ContentUnavailable, KeyringError, Sealed, keyring_from_settings,
                                parse_keys)
from app.connect.directory import FixtureDirectory
from app.connect.engine import ConnectError, serialize
from app.connect.maintenance import (export_erasure_ledger, reapply_erasures,
                                     rotate_content_keys)
from app.connect.store import SqlStore
from app.db import Base, build_engine
from app.models import (AuditLog, Consent, ConnectConversation, ConnectDraft, ConnectErasure,
                        ConnectEventReceipt, ConnectMessage, ConnectPreference, ConnectSuppression, Person, User)

PG_URL = os.environ.get("M15_TEST_POSTGRES_URL")
PG_CONTAINER = os.environ.get("M15_TEST_PG_CONTAINER")
ROOT = pathlib.Path(__file__).resolve().parents[1]
needs_pg = pytest.mark.skipif(not PG_URL, reason="PostgreSQL descartável: defina M15_TEST_POSTGRES_URL")

SECRET = b"synthetic-connect-sim-secret"
KEY = b"synthetic-connect-identity-key-0123456789abcdef"
K1 = b"synthetic-connect-content-key-01"
K2 = b"synthetic-connect-content-key-02"
T0 = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
PHONE_A, PHONE_B = "+552100009301", "+552100009302"
MARK = "SYNTHETIC_CONNECT02_BODY"
CONNECT_TABLES = ("connect_erasures", "connect_suppressions", "connect_preferences", "connect_drafts",
                  "connect_messages", "connect_event_receipts", "connect_conversations",
                  "connect_channel_addresses", "connect_autonomy_policy", "connect_channel_quota",
                  # CONNECT-05-A/B — a base da Soprana também é limpa entre testes PostgreSQL.
                  "soprana_proposals", "soprana_feedback", "soprana_facts", "soprana_personas", "soprana_llm_usage",
                  "soprana_article_versions", "soprana_articles",
                  # CONNECT-PRIVACY-02 — livro e consentimento por finalidade.
                  "connect_privacy_events", "consent_purposes")


class Clock:
    def __init__(self, at=T0):
        self.at = at

    def __call__(self):
        return self.at


# ------------------------------------------------------------------ infraestrutura

def _alembic_upgrade(url: str):
    from alembic import command
    from alembic.config import Config
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    return cfg


@pytest.fixture(scope="module")
def pg_engine():
    if not PG_URL:
        pytest.skip("PostgreSQL descartável indisponível")
    os.environ.pop("M15_DATABASE_URL", None)
    from tests._pg_isolation import isolated_database
    # Banco próprio do módulo: a evidência do Connect (que o downgrade recusa
    # apagar) nunca vaza para os testes de migration de outros módulos.
    with isolated_database(PG_URL, "m15_connect") as url:
        engine = create_engine(url)
        _alembic_upgrade(url)
        yield engine
        engine.dispose()


class Sessions:
    """sessionmaker que fecha toda sessão no fim do teste (nada fica 'idle in transaction')."""

    def __init__(self, engine):
        self._make = sessionmaker(bind=engine, expire_on_commit=False)
        self._open = []

    def __call__(self):
        s = self._make()
        self._open.append(s)
        return s

    def close_all(self):
        for s in self._open:
            s.close()


def _truncate(engine):
    with engine.begin() as conn:
        conn.execute(text("SET lock_timeout = '10s'"))
        conn.execute(text("TRUNCATE " + ", ".join(CONNECT_TABLES) + " CASCADE"))


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=needs_pg)])
def backend(request, tmp_path):
    if request.param == "sqlite":
        engine = build_engine(f"sqlite:///{tmp_path}/connect.db")
        Base.metadata.create_all(engine)
    else:
        engine = request.getfixturevalue("pg_engine")
        _truncate(engine)
    sessions = Sessions(engine)
    yield request.param, engine, sessions
    sessions.close_all()
    if request.param == "sqlite":
        engine.dispose()


@pytest.fixture
def pg(pg_engine):
    _truncate(pg_engine)
    sessions = Sessions(pg_engine)
    yield pg_engine, sessions
    sessions.close_all()


def cipher(*versions, active="v1"):
    keys = {"v1": K1, "v2": K2}
    return ContentCipher({v: keys[v] for v in (versions or ("v1",))}, active)


def engine_for(session, clock, c=None):
    return build_simulation(SECRET, KEY, clock=clock).with_store(SqlStore(session, c or cipher()))


def deliver(ce, directory, frm=PHONE_A, text_=f"Olá {MARK}", ext=None, stamp=None, account="sim-soprolife-wa",
            channel="whatsapp"):
    item = {"id": ext or f"ev-{uuid.uuid4().hex[:12]}", "from": frm, "type": "text", "text": text_,
            "timestamp": int((stamp or ce.clock() - timedelta(minutes=1)).timestamp())}
    body = json.dumps({"object": "connect.sim.v1", "account_id": account, "events": [item]}).encode()
    return ce.receive(channel, account, body, {"X-Connect-Signature": ce.adapters["simulated"].sign(body)},
                      directory)


def users(session, n=2):
    out = []
    for i in range(n):
        u = User(email=f"connect-{uuid.uuid4().hex[:8]}-{i}@teste.local", nome=f"Atendente {i}",
                 password_hash="x")
        session.add(u)
        out.append(u)
    session.commit()
    return [u.id for u in out]


def person(session, **kw):
    code = "C" + uuid.uuid4().hex[:10].upper()
    p = Person(public_code=code, nome_completo="Pessoa Sintética 001", nome_normalizado="pessoa sintetica 001", **kw)
    session.add(p)
    session.commit()
    return p.id


def count(session, model, *where):
    session.rollback()
    return session.scalar(select(func.count()).select_from(model).where(*where))


EMPTY = FixtureDirectory({"soprolife": {}, "eeglife": {}})


# ------------------------------------------------------------------ cifra

def test_cipher_aad_binds_tenant_kind_and_object():
    c = cipher()
    sealed = c.seal(MARK, tenant="soprolife", kind="message", object_id="m1")
    assert MARK.encode() not in sealed.ciphertext and MARK not in repr(sealed)
    assert c.open(sealed, tenant="soprolife", kind="message", object_id="m1") == MARK
    for tenant, kind, oid in (("eeglife", "message", "m1"), ("soprolife", "draft", "m1"),
                              ("soprolife", "message", "m2")):
        with pytest.raises(ContentUnavailable):
            c.open(sealed, tenant=tenant, kind=kind, object_id=oid)
    with pytest.raises(ContentUnavailable):
        cipher("v2", active="v2").open(sealed, tenant="soprolife", kind="message", object_id="m1")
    tampered = Sealed(sealed.key_version, sealed.nonce, sealed.ciphertext[:-1] + bytes([sealed.ciphertext[-1] ^ 1]))
    with pytest.raises(ContentUnavailable):
        c.open(tampered, tenant="soprolife", kind="message", object_id="m1")
    assert c.seal(MARK, tenant="soprolife", kind="message", object_id="m1").nonce != sealed.nonce


def test_keyring_validation_fails_closed_without_leaking_material():
    good = "v1:" + base64.b64encode(K1).decode()
    assert parse_keys(good + ",v2:" + base64.b64encode(K2).decode()) == {"v1": K1, "v2": K2}
    for spec in ("v1", "v1:***", "v1:" + base64.b64encode(b"short").decode(), good + "," + good):
        with pytest.raises(KeyringError) as e:
            ContentCipher(parse_keys(spec), "v1")
        assert base64.b64encode(K1).decode() not in str(e.value)
    with pytest.raises(KeyringError):
        ContentCipher({"v1": K1, "v2": K1}, "v1")       # mesma chave em duas versões
    with pytest.raises(KeyringError):
        ContentCipher({"v1": K1}, "v2")

    class S_:
        connect_content_keys = type("Secret", (), {"get_secret_value": lambda self: good})()
        connect_content_key_active = "v1"
    with pytest.raises(KeyringError, match="not_independent"):
        keyring_from_settings(S_(), other_secrets=(K1,))
    assert keyring_from_settings(S_(), other_secrets=(SECRET, KEY)).active == "v1"


# ------------------------------------------------------------------ repositório (SQLite e PostgreSQL)

def test_restart_recovers_state_dedup_and_suppression(backend):
    _, engine, Session = backend
    clock = Clock()
    s1 = Session()
    ce = engine_for(s1, clock)
    first = deliver(ce, EMPTY, ext="restart-1")
    cid, = first["conversations"]
    deliver(ce, EMPTY, frm=PHONE_B, ext="restart-2", text_="Não quero mais receber mensagens")
    s1.close()
    engine.dispose()                                   # "reinício": pool, sessão e motor novos

    s2 = Session()
    ce2 = engine_for(s2, clock)
    assert deliver(ce2, EMPTY, ext="restart-1")["duplicates"] == 1
    inbox = {c.id: c for c in ce2.inbox("soprolife")}
    assert inbox[cid].state is S.TRIAGE
    c, _ = ce2.open("soprolife", cid, None)
    assert c.messages[0].text.value == f"Olá {MARK}" and c.drafts[0].text
    blocked = next(c for c in inbox.values() if c.id != cid)
    assert blocked.state is S.BLOCKED
    assert count(s2, ConnectSuppression) == 1
    s2.close()


def test_rollback_then_redelivery_applies_once(backend):
    _, _, Session = backend
    s = Session()
    ce = engine_for(s, Clock())
    directory = FixtureDirectory({"soprolife": {PHONE_A.lstrip("+"): [person(s)]}})

    def outage(*_):
        raise RuntimeError("synthetic directory outage")
    real = directory.policy
    trail_before = count(s, AuditLog, AuditLog.acao.like("connect.%"))
    directory.policy = outage
    with pytest.raises(RuntimeError):
        deliver(ce, directory, ext="rb-1")
    assert count(s, ConnectEventReceipt) == count(s, ConnectConversation) == count(s, ConnectMessage) == 0
    assert count(s, AuditLog, AuditLog.acao.like("connect.%")) == trail_before
    directory.policy = real
    assert deliver(ce, directory, ext="rb-1")["processed"] == 1
    assert deliver(ce, directory, ext="rb-1")["duplicates"] == 1
    assert count(s, ConnectMessage) == 1 and count(s, ConnectEventReceipt) == 1


def test_content_is_only_ciphertext_and_trail_has_no_content(backend):
    _, _, Session = backend
    s = Session()
    ce = engine_for(s, Clock())
    uid, = users(s, 1)
    cid, = deliver(ce, EMPTY, text_=f"Queria agendar {MARK}")["conversations"]
    ce.assign("soprolife", cid, uid)
    c = ce.get("soprolife", cid)
    ce.reply("soprolife", cid, None, uid, EMPTY, draft_id=c.drafts[0].id, reply_key=uuid.uuid4())
    ce.remember("soprolife", cid, "melhor_horario", "tarde", uid)
    s.rollback()
    blobs = [r.content_ct for r in s.scalars(select(ConnectMessage))] + \
            [r.content_ct for r in s.scalars(select(ConnectDraft))] + [r.value_ct for r in s.scalars(select(ConnectPreference))]
    assert len(blobs) == 4 and all(b and MARK.encode() not in b and b"tarde" not in b for b in blobs)
    trail = s.scalars(select(AuditLog).where(AuditLog.acao.like("connect.%"), AuditLog.entidade_id == cid)).all()
    dump = json.dumps([(a.acao, a.detalhes, a.entidade_id) for a in trail], ensure_ascii=False)
    assert MARK not in dump and "552100009301" not in dump and "tarde" not in dump
    actions = {a.acao for a in trail}
    assert {"connect.conversation.opened", "connect.message.in", "connect.draft.suggested",
            "connect.conversation.assigned", "connect.message.out", "connect.memory.set"} <= actions
    assert all(a.detalhes["marca"] == "soprolife" for a in trail)
    assert ce.recall("soprolife", cid) == {"melhor_horario": "tarde"}


def test_wrong_key_makes_content_unavailable_not_visible(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock()
    cid, = deliver(engine_for(s, clock), EMPTY)["conversations"]
    other = engine_for(s, clock, cipher("v2", active="v2"))
    c, _ = other.open("soprolife", cid, None)
    out = serialize(c, detail=True)
    assert out["messages"][0]["text"] is None and out["messages"][0]["content"] == "unavailable"
    assert out["drafts"][0]["content"] == "unavailable"
    uid, = users(s, 1)
    other.assign("soprolife", cid, uid)
    with pytest.raises(ConnectError, match="draft_content_unavailable"):
        other.reply("soprolife", cid, None, uid, EMPTY, draft_id=c.drafts[0].id, reply_key=uuid.uuid4())
    # A chave certa continua lendo: nada foi sobrescrito pela leitura falha.
    c, _ = engine_for(s, clock).open("soprolife", cid, None)
    assert c.messages[0].text.value == f"Olá {MARK}"


def test_ciphertext_moved_between_rows_or_tenants_fails_verification(backend):
    _, _, Session = backend
    s = Session()
    ce = engine_for(s, Clock())
    a, = deliver(ce, EMPTY, frm=PHONE_A, text_="primeira")["conversations"]
    b, = deliver(ce, EMPTY, frm="+552100009399", text_="segunda", account="sim-eeglife-wa")["conversations"]
    s.rollback()
    ma = s.scalar(select(ConnectMessage).where(ConnectMessage.conversation_id == a))
    mb = s.scalar(select(ConnectMessage).where(ConnectMessage.conversation_id == b))
    ma.content_key_version, ma.content_nonce, ma.content_ct = mb.content_key_version, mb.content_nonce, mb.content_ct
    s.commit()
    c, _ = ce.open("soprolife", a, None)
    assert c.messages[0].text is None and c.messages[0].unreadable


def test_key_rotation_reencrypts_then_old_key_can_leave(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock()
    ce = engine_for(s, clock)
    cid, = deliver(ce, EMPTY)["conversations"]
    ce.remember("soprolife", cid, "idioma", "pt", None)
    rotated_before = count(s, AuditLog, AuditLog.acao == "connect.keys.rotated")
    both = SqlStore(s, cipher("v1", "v2", active="v2"))
    counts = rotate_content_keys(both)
    assert counts == {"messages": 1, "drafts": 1, "preferences": 1, "addresses": 0, "unreadable": 0}
    assert rotate_content_keys(both)["messages"] == 0                # idempotente
    assert {r.content_key_version for r in s.scalars(select(ConnectMessage))} == {"v2"}
    only_v2 = engine_for(s, clock, cipher("v2", active="v2"))
    c, memory = only_v2.open("soprolife", cid, None)
    assert c.messages[0].text.value == f"Olá {MARK}" and memory == {"idioma": "pt"}
    assert count(s, AuditLog, AuditLog.acao == "connect.keys.rotated") - rotated_before == 2


def test_tenant_isolation_in_queries_and_schema(backend):
    _, _, Session = backend
    s = Session()
    ce = engine_for(s, Clock())
    eeg, = deliver(ce, EMPTY, account="sim-eeglife-wa")["conversations"]
    sop, = deliver(ce, EMPTY)["conversations"]
    with pytest.raises(ConnectError) as e:
        ce.get("soprolife", eeg)
    assert e.value.status == 404
    assert [c.id for c in ce.inbox("eeglife")] == [eeg] and [c.id for c in ce.inbox("soprolife")] == [sop]
    s.rollback()
    s.add(ConnectMessage(id=str(uuid.uuid4()), conversation_id=eeg, tenant="soprolife", direction="in",
                         content_type="text", at=T0, expires_at=T0, content_state="absent"))
    with pytest.raises(IntegrityError):
        s.commit()                                     # FK composta (conversation_id, tenant)
    s.rollback()


def test_erasure_tombstone_blocks_delayed_redelivery_and_keeps_block(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock()
    ce = engine_for(s, clock)
    gestor, = users(s, 1)
    cid, = deliver(ce, EMPTY, ext="er-1")["conversations"]
    ce.remember("soprolife", cid, "melhor_horario", "tarde", gestor)
    deliver(ce, EMPTY, ext="er-2", text_="Não quero mais receber mensagens")
    clock.at = T0 + timedelta(minutes=5)
    ce.erase_contact("soprolife", cid, gestor)
    s.rollback()
    assert {r.content_state for r in s.scalars(select(ConnectMessage))} == {"erased"}
    assert count(s, ConnectPreference) == 0 and count(s, ConnectErasure) == 1
    # Reentrega do evento já visto: duplicada. Evento novo, mas anterior à
    # eliminação (atrasado): entra sem conteúdo.
    assert deliver(ce, EMPTY, ext="er-1")["duplicates"] == 1
    deliver(ce, EMPTY, ext="er-late", text_=f"atrasada {MARK}", stamp=T0 + timedelta(minutes=2))
    c, _ = ce.open("soprolife", cid, None)
    assert all(m.text is None for m in c.messages) and c.state is S.BLOCKED
    assert count(s, ConnectSuppression) == 1                       # bloqueio sobrevive à eliminação
    clock.at = T0 + timedelta(minutes=7)
    deliver(ce, EMPTY, ext="er-new", text_="nova depois", stamp=T0 + timedelta(minutes=6))
    c, _ = ce.open("soprolife", cid, None)
    assert c.messages[-1].text.value == "nova depois" and c.state is S.BLOCKED


def test_purge_is_batched_idempotent_and_keeps_suppression(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock()
    ce = engine_for(s, clock)
    uid, = users(s, 1)
    for i in range(5):
        deliver(ce, EMPTY, frm=f"+55210000940{i}")
    blocked, = deliver(ce, EMPTY, frm=PHONE_B, text_="Não quero mais receber mensagens")["conversations"]
    resolved, = deliver(ce, EMPTY, frm=PHONE_A)["conversations"]
    ce.remember("soprolife", resolved, "idioma", "pt", uid)
    ce.assign("soprolife", resolved, uid)
    ce.resolve("soprolife", resolved, uid)
    purged_before = count(s, AuditLog, AuditLog.acao == "connect.retention.purged")
    clock.at = T0 + timedelta(hours=25)
    first = ce.purge(batch_size=2)
    assert first["messages"] == 7 and first["preferences"] == 1 and first["conversations"] == 0
    assert ce.purge(batch_size=2) == {k: 0 for k in first}              # idempotente
    clock.at = T0 + timedelta(days=31)
    late = ce.purge()
    assert late["conversations"] == 1 and late["receipts"] == 7
    s.rollback()
    assert s.get(ConnectConversation, resolved) is None and s.get(ConnectConversation, blocked) is not None
    assert count(s, ConnectSuppression) == 1 and count(s, ConnectMessage, ConnectMessage.content_ct.is_not(None)) == 0
    assert count(s, AuditLog, AuditLog.acao == "connect.retention.purged") - purged_before == 3


def test_old_events_are_ignored_so_purged_receipts_cannot_replay(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0 + timedelta(days=8))
    ce = engine_for(s, clock)
    r = deliver(ce, EMPTY, stamp=T0)
    assert r["ignored"] == 1 and r["processed"] == 0 and count(s, ConnectEventReceipt) == 0


def test_blocks_and_consents_are_read_at_reply_time_and_never_written(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock()
    ce = engine_for(s, clock)
    pid = person(s)
    uid, = users(s, 1)
    s.add(Consent(person_id=pid, canal="whatsapp", status="concedido", origem="teste"))
    s.commit()
    before = (count(s, Consent), count(s, Person))
    policies = {"outra-pessoa": ContactPolicy()}
    directory = FixtureDirectory({"soprolife": {PHONE_A.lstrip("+"): [pid]}}, policies)
    cid, = deliver(ce, directory)["conversations"]
    ce.confirm_identity("soprolife", cid, pid, uid, directory)
    ce.assign("soprolife", cid, uid)
    policies[pid] = ContactPolicy(do_not_contact=True)
    with pytest.raises(ConnectError, match="do_not_contact"):
        ce.reply("soprolife", cid, "Olá", uid, directory, reply_key=uuid.uuid4())
    assert count(s, AuditLog, AuditLog.acao == "connect.reply.blocked", AuditLog.entidade_id == cid) == 1
    assert (count(s, Consent), count(s, Person)) == before
    c = ce.get("soprolife", cid)
    assert c.identity.status is IdentityStatus.CONFIRMED and c.identity.person_id == pid


def test_sql_store_refused_in_prod(backend, monkeypatch):
    from app.config import get_settings
    _, _, Session = backend
    monkeypatch.setattr(get_settings(), "env", "prod")
    with pytest.raises(PermissionError):
        SqlStore(Session(), cipher())


# ------------------------------------------------------------------ só PostgreSQL

def _parallel(fns, timeout=20):
    barrier = threading.Barrier(len(fns))

    def run(fn):
        barrier.wait(timeout=5)
        try:
            return fn()
        except Exception as exc:        # o teste inspeciona o resultado
            return exc
    with ThreadPoolExecutor(max_workers=len(fns)) as pool:
        return [f.result(timeout=timeout) for f in [pool.submit(run, fn) for fn in fns]]


class SlowDirectory(FixtureDirectory):
    """Segura a transação aberta depois de reservar o evento."""

    def lookup(self, tenant, identity):
        time.sleep(0.3)
        return super().lookup(tenant, identity)


@needs_pg
def test_pg_concurrent_same_event_is_applied_once(pg):
    _, Session = pg
    clock = Clock()
    directory = SlowDirectory({"soprolife": {}})
    base = build_simulation(SECRET, KEY, clock=clock)

    def one():
        s = Session()
        try:
            return deliver(base.with_store(SqlStore(s, cipher())), directory, ext="same-event")
        finally:
            s.close()
    results = _parallel([one, one, one])
    assert sorted(r["processed"] for r in results) == [0, 0, 1]
    assert sum(r["duplicates"] for r in results) == 2
    s = Session()
    assert count(s, ConnectMessage) == 1 and count(s, ConnectConversation) == 1
    assert count(s, AuditLog, AuditLog.acao == "connect.message.in") >= 1


@needs_pg
def test_pg_concurrent_first_messages_share_one_conversation(pg):
    _, Session = pg
    clock = Clock()
    directory = SlowDirectory({"soprolife": {}})
    base = build_simulation(SECRET, KEY, clock=clock)

    def one(i):
        def run():
            s = Session()
            try:
                return deliver(base.with_store(SqlStore(s, cipher())), directory, ext=f"first-{i}")
            finally:
                s.close()
        return run
    results = _parallel([one(i) for i in range(4)])
    assert all(r["processed"] == 1 for r in results), results
    assert len({r["conversations"][0] for r in results}) == 1
    s = Session()
    assert count(s, ConnectConversation) == 1 and count(s, ConnectMessage) == 4
    cid = results[0]["conversations"][0]
    assert count(s, AuditLog, AuditLog.acao == "connect.conversation.opened", AuditLog.entidade_id == cid) == 1
    assert count(s, AuditLog, AuditLog.acao == "connect.message.in", AuditLog.entidade_id == cid) == 4


@needs_pg
def test_pg_concurrent_assign_has_single_owner(pg):
    _, Session = pg
    s = Session()
    clock = Clock()
    cid, = deliver(engine_for(s, clock), EMPTY)["conversations"]
    u1, u2 = users(s, 2)
    base = build_simulation(SECRET, KEY, clock=clock)

    def take(uid):
        def run():
            ss = Session()
            try:
                return base.with_store(SqlStore(ss, cipher())).assign("soprolife", cid, uid).assigned_to
            finally:
                ss.close()
        return run
    results = _parallel([take(u1), take(u2)])
    winners = [r for r in results if isinstance(r, str)]
    losers = [r for r in results if isinstance(r, ConnectError)]
    assert len(winners) == 1 and len(losers) == 1 and losers[0].code == "conversation_already_assigned"
    s.rollback()
    row = s.get(ConnectConversation, cid)
    assert row.assigned_to == winners[0] and row.state == "human_active"


@needs_pg
def test_pg_concurrent_reply_retries_send_once(pg):
    _, Session = pg
    s = Session()
    clock = Clock()
    ce = engine_for(s, clock)
    cid, = deliver(ce, EMPTY, text_="Queria agendar")["conversations"]
    uid, = users(s, 1)
    ce.assign("soprolife", cid, uid)
    draft = ce.get("soprolife", cid).drafts[0].id
    key = uuid.uuid4()
    sim = ce.adapters["simulated"]

    def send():
        ss = Session()
        try:
            return ce.with_store(SqlStore(ss, cipher())).reply("soprolife", cid, None, uid, EMPTY,
                                                                draft_id=draft, reply_key=key).id
        finally:
            ss.close()
    results = _parallel([send, send, send])
    assert len(set(results)) == 1 and sim.sent_count == 1
    assert count(s, ConnectMessage, ConnectMessage.direction == "out") == 1


@needs_pg
def test_pg_stale_version_write_is_rejected_and_retried(pg):
    _, Session = pg
    s = Session()
    clock = Clock()
    ce = engine_for(s, clock)
    cid, = deliver(ce, EMPTY)["conversations"]
    calls = []
    store = SqlStore(Session(), cipher())
    real = store.transaction

    from contextlib import contextmanager

    @contextmanager
    def bumping(**kw):
        with real(**kw) as tx:
            if not calls:
                calls.append(1)
                with Session._make() as other:   # outra transação muda a versão antes do flush
                    other.execute(text("UPDATE connect_conversations SET version = version + 1 WHERE id = :i"),
                                  {"i": cid})
                    other.commit()
                tx.loaded.pop(cid, None)
                tx.get("soprolife", cid)      # snapshot fica com a versão nova; força a corrida abaixo
                tx.snap[cid]["version"] -= 1
            yield tx
    store.transaction = bumping
    c = ce.with_store(store).handoff("soprolife", cid, HandoffReason.OPERATOR, None)
    assert calls == [1] and c.state is S.AWAITING_HUMAN


@needs_pg
def test_pg_triggers_refuse_resurrection_unblock_and_scope_change(pg):
    _, Session = pg
    s = Session()
    ce = engine_for(s, Clock())
    cid, = deliver(ce, EMPTY, text_="Não quero mais receber mensagens")["conversations"]
    uid, = users(s, 1)
    ce.erase_contact("soprolife", cid, uid)
    s.rollback()
    for sql, expected in (
        ("UPDATE connect_messages SET content_state='present', content_key_version='v1', "
         "content_nonce='\\x00', content_ct='\\x00'", "não pode voltar"),
        (f"UPDATE connect_conversations SET state='new' WHERE id='{cid}'", "não é desbloqueada"),
        (f"UPDATE connect_conversations SET account_id='outra' WHERE id='{cid}'", "escopo da conversa"),
        ("UPDATE connect_messages SET tenant='eeglife'", "marca/conversa"),
        ("DELETE FROM connect_suppressions", "append-only"),
        ("UPDATE audit_logs SET acao='x' WHERE acao LIKE 'connect.%'", "append"),
    ):
        with pytest.raises(DBAPIError) as e:
            s.execute(text(sql))
            s.commit()
        assert expected in str(e.value.orig), sql
        s.rollback()


@needs_pg
def test_pg_migration_downgrade_refuses_evidence_and_roundtrips_empty(pg):
    from alembic import command
    from alembic.config import Config
    engine, Session = pg
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", engine.url.render_as_string(hide_password=False))
    s = Session()
    deliver(engine_for(s, Clock()), EMPTY)
    s.close()
    with pytest.raises(RuntimeError, match="evidência"):
        command.downgrade(cfg, "e231126msol")
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE " + ", ".join(CONNECT_TABLES) + " CASCADE"))
    command.downgrade(cfg, "e231126msol")
    with engine.connect() as conn:
        assert not conn.execute(text("SELECT to_regclass('connect_messages')")).scalar()
        assert conn.execute(text("SELECT to_regclass('whatsapp_events')")).scalar()
    command.upgrade(cfg, "head")


def _podman(*args, **kw):
    tool = shutil.which("podman") or shutil.which("docker")
    return subprocess.run([tool, "exec", PG_CONTAINER, *args], check=True, capture_output=True, **kw)


needs_container = pytest.mark.skipif(not (PG_URL and PG_CONTAINER and (shutil.which("podman") or shutil.which("docker"))),
                                     reason="contêiner PostgreSQL efêmero: defina M15_TEST_PG_CONTAINER")


@needs_container
def test_pg_dump_contains_no_plaintext(pg):
    _, Session = pg
    s = Session()
    ce = engine_for(s, Clock())
    uid, = users(s, 1)
    cid, = deliver(ce, EMPTY, text_=f"Queria agendar {MARK}")["conversations"]
    ce.remember("soprolife", cid, "unidade_preferida", "ipanema", uid)
    user = PG_URL.split("//", 1)[1].split(":", 1)[0]
    db = pg[0].url.database             # banco próprio do módulo (isolado)
    dump = _podman("pg_dump", "-U", user, "-d", db, "--data-only").stdout
    assert MARK.encode() not in dump and b"ipanema" not in dump and b"552100009301" not in dump
    assert b"connect_messages" in dump


@needs_container
def test_pg_restore_reapplies_erasures_before_access(pg):
    _, Session = pg
    s = Session()
    clock = Clock()
    ce = engine_for(s, clock)
    uid, = users(s, 1)
    cid, = deliver(ce, EMPTY, text_=f"antes do backup {MARK}")["conversations"]
    ce.remember("soprolife", cid, "idioma", "pt", uid)
    user = PG_URL.split("//", 1)[1].split(":", 1)[0]
    db = pg[0].url.database             # banco próprio do módulo (isolado)
    restored = f"connect_restore_{uuid.uuid4().hex[:8]}"
    _podman("pg_dump", "-U", user, "-d", db, "-Fc", "-f", "/tmp/connect02a.dump")   # backup
    clock.at = T0 + timedelta(minutes=10)
    ce.erase_contact("soprolife", cid, uid)                                       # eliminação pós-backup
    ledger = json.dumps(export_erasure_ledger(s))
    assert MARK not in ledger and "552100009301" not in ledger
    _podman("createdb", "-U", user, restored)
    try:
        _podman("pg_restore", "-U", user, "-d", restored, "--no-owner", "/tmp/connect02a.dump")
        url = PG_URL.rsplit("/", 1)[0] + "/" + restored
        r_engine = create_engine(url)
        rs = sessionmaker(bind=r_engine, expire_on_commit=False)()
        # O backup trouxe o conteúdo de volta: é por isso que o acesso só reabre
        # depois da reaplicação.
        assert count(rs, ConnectMessage, ConnectMessage.content_state == "present") == 1
        counts = reapply_erasures(SqlStore(rs, cipher()), ledger)
        assert counts == {"senders": 1, "messages": 1, "drafts": 1, "preferences": 1}
        assert reapply_erasures(SqlStore(rs, cipher()), ledger)["messages"] == 0       # idempotente
        c, memory = engine_for(rs, clock).open("soprolife", cid, None)
        assert all(m.text is None for m in c.messages) and memory == {}
        assert count(rs, AuditLog, AuditLog.acao == "connect.erasure.reapplied") == 2
        rs.close()
        r_engine.dispose()
    finally:
        _podman("dropdb", "-U", user, "--force", restored)
        _podman("rm", "-f", "/tmp/connect02a.dump")


# ------------------------------------------------------------------ CONNECT-02-B: fila e contexto

def _populate_queue(ce, clock):
    """12 remetentes fictícios: urgente aberto, urgente encerrado, opt-out e comuns."""
    uid = None
    for i in range(12):
        text_ = {0: "Estou com falta de ar forte, é urgente", 1: "Não quero mais receber mensagens",
                 2: "Socorro, falta de ar urgente"}.get(i, f"Bom dia {i}")
        deliver(ce, EMPTY, frm=f"+5521000096{i:02d}", text_=text_, ext=f"q-{i}",
                stamp=T0 - timedelta(minutes=60 - i * 3))
    return uid


def _hints(rows):
    return [c.sender_hint for c in rows]


def test_queue_cursor_pages_without_gaps_and_matches_memory_order(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock()
    ce = engine_for(s, clock)
    uid, = users(s, 1)
    _populate_queue(ce, clock)
    urgent_closed = next(c.id for c in ce.inbox("soprolife") if c.sender_hint.endswith("9602"))
    ce.assign("soprolife", urgent_closed, uid)
    ce.resolve("soprolife", urgent_closed, uid)

    seen, cursor, pages = [], None, 0
    while True:
        page = ce.inbox_page("soprolife", user_id=uid, cursor=cursor, limit=5)
        seen += page["rows"]
        pages += 1
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert pages == 3 and len({c.id for c in seen}) == len(seen) == 12
    assert seen[0].sender_hint.endswith("9600") and seen[0].priority == "urgent"   # urgente aberto primeiro
    assert seen[-1].sender_hint.endswith("9602")                                   # urgente encerrado no fim
    assert seen[-2].state is S.BLOCKED
    # Mesma ordem no repositório em memória e no SQL; atividade mais recente primeiro.
    memory = build_simulation(SECRET, KEY, clock=clock)
    _populate_queue(memory, clock)
    mid = next(c.id for c in memory.inbox("soprolife") if c.sender_hint.endswith("9602"))
    memory.assign("soprolife", mid, "u1")
    memory.resolve("soprolife", mid, "u1")
    mem_pages, cursor = [], None
    while True:
        page = memory.inbox_page("soprolife", cursor=cursor, limit=5)
        mem_pages += page["rows"]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert _hints(mem_pages) == _hints(seen) == _hints(ce.inbox("soprolife"))
    commons = [c for c in seen if c.state is S.TRIAGE]
    assert [c.last_inbound_at for c in commons] == sorted((c.last_inbound_at for c in commons), reverse=True)


def test_queue_cursor_is_stable_when_new_conversations_arrive(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock()
    ce = engine_for(s, clock)
    _populate_queue(ce, clock)
    first = ce.inbox_page("soprolife", limit=4)
    deliver(ce, EMPTY, frm="+552100009699", text_="chegou no meio", ext="q-late")   # mais recente que todas
    rest, cursor = [], first["next_cursor"]
    while cursor:
        page = ce.inbox_page("soprolife", cursor=cursor, limit=4)
        rest += page["rows"]
        cursor = page["next_cursor"]
    ids = [c.id for c in first["rows"] + rest]
    assert len(ids) == len(set(ids)) == 12          # nada repetido nem pulado; a nova entra no próximo refresh
    assert ce.inbox_page("soprolife", limit=50)["counts"]["total"] == 13


def test_queue_filters_counts_and_validation(backend):
    _, _, Session = backend
    s = Session()
    ce = engine_for(s, Clock())
    u1, u2 = users(s, 2)
    _populate_queue(ce, ce.clock)
    deliver(ce, EMPTY, frm="sim-ig-0007", text_="Oi pelo Instagram", account="sim-soprolife-ig", channel="instagram")
    target = next(c.id for c in ce.inbox("soprolife") if c.sender_hint.endswith("9605"))
    ce.assign("soprolife", target, u1)
    page = lambda **kw: ce.inbox_page("soprolife", user_id=u1, limit=50, **kw)
    assert {c.state for c in page(state="blocked")["rows"]} == {S.BLOCKED}
    assert [c.channel for c in page(channel="instagram")["rows"]] == ["instagram"]
    assert [c.id for c in page(assigned="me")["rows"]] == [target]
    assert target not in {c.id for c in page(assigned="none")["rows"]}
    assert {c.priority for c in page(priority="urgent")["rows"]} == {"urgent"}
    counts = page()["counts"]
    assert counts["total"] == 13 and counts["mine_active"] == 1 and counts["urgent_open"] == 2
    assert counts["by_state"]["blocked"] == 1 and counts["by_channel"] == {"whatsapp": 12, "instagram": 1}
    assert ce.inbox_page("soprolife", user_id=u2, limit=50)["counts"]["mine_active"] == 0
    assert ce.inbox_page("eeglife", limit=50)["counts"]["total"] == 0               # marca isolada
    for bad in ({"state": "x"}, {"channel": "sms"}, {"assigned": "outro"}, {"cursor": "%%%"},
                {"cursor": base64.urlsafe_b64encode(b'[0,1,"2026-11-26T12:00:00+00:00","nao-uuid"]').decode()}):
        with pytest.raises(ConnectError) as e:
            ce.inbox_page("soprolife", **bad)
        assert e.value.status in (400, 422)


def test_contact_context_shows_consent_blocks_and_only_eligible_candidates(backend):
    _, _, Session = backend
    s = Session()
    ce = engine_for(s, Clock())
    pa, pb, pc = person(s), person(s), person(s)
    policies = {pa: ContactPolicy("concedido"), pb: ContactPolicy("revogado")}
    directory = FixtureDirectory({"soprolife": {PHONE_A.lstrip("+"): [pa], PHONE_B.lstrip("+"): [pb, pc]}}, policies)
    a, = deliver(ce, directory, frm=PHONE_A)["conversations"]
    ctx = ce.contact_context("soprolife", ce.get("soprolife", a), directory)
    assert ctx["identity"] == "suggested" and ctx["person"]["id"] == pa
    assert ctx["policy"] == {"consent_whatsapp": "concedido", "do_not_contact": False, "archived": False}
    assert ctx["reply_allowed"] and ctx["service_window_closes_at"]
    b, = deliver(ce, directory, frm=PHONE_B)["conversations"]
    ctx = ce.contact_context("soprolife", ce.get("soprolife", b), directory)
    assert ctx["identity"] == "ambiguous" and {p["id"] for p in ctx["candidates"]} == {pb, pc}
    assert ctx["reply_block"] == "identity_required" and ctx["policy"] is None
    hidden = ce.contact_context("soprolife", ce.get("soprolife", a), directory, identity_visible=False)
    assert hidden["person"] is None and hidden["policy"] is None
    o, = deliver(ce, directory, frm="+552100009698", text_="Não quero mais receber mensagens")["conversations"]
    ctx = ce.contact_context("soprolife", ce.get("soprolife", o), directory)
    assert ctx["suppressed"] and ctx["reply_block"] == "conversation_blocked"
