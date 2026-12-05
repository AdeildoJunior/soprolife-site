"""CONNECT-PRIVACY-02 — primeiro atendimento ligado ao motor, ao outbox e aos portões de canal.

Somente SIMULAÇÃO: Cloud API simulada (números fictícios 55 21 0000-xxxx), PostgreSQL descartável
para o despacho (o portão de transporte exige a trava do PG) e SQLite para a entrada.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
import threading
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.config import Settings
from app.connect import privacy as pv
from app.connect.cloud_api import inbound_payload
from app.connect.contracts import ConversationState as S
from app.connect.directory import CoreDirectory, FixtureDirectory
from app.connect.engine import ConnectError
from app.connect.privacy_engine import PrivacyHook
from app.models import ConnectOutbox, ConnectPrivacyEvent, ConsentPurpose, Person, PersonRelationship
from tests import test_connect_cloud as cloud
from tests import test_connect_persistence as tp
from tests.test_connect_persistence import Clock, backend, pg, pg_engine  # noqa: F401 — fixtures

T0 = cloud.T0
SL, EEG = cloud.SL, cloud.EEG
CAT = pv.PolicyCatalog.load()
V = CAT.current("soprolife").version
EMPTY = cloud.EMPTY


def make(session, clock=None, catalog=CAT):
    clock = clock or Clock(T0)
    ce = cloud.engine_sql(session, clock)
    ce.privacy = PrivacyHook(catalog, clock=clock)
    return ce, clock


def msg(ce, text_=None, *, reply=None, phone=cloud.PHONE, bsuid=cloud.BSUID, num=SL, directory=EMPTY):
    ts = int((ce.clock() - timedelta(seconds=30)).timestamp())
    p = inbound_payload(num, cloud.wamid(), ts, phone=phone, bsuid=bsuid, text=text_ or "x")
    if reply:
        m = p["entry"][0]["changes"][0]["value"]["messages"][0]
        m.pop("text", None)
        m["type"] = "interactive"
        m["interactive"] = {"type": "button_reply", "button_reply": {"id": reply, "title": "botão"}}
    return cloud.hook(ce, p, num, directory)


def privacy_deliveries(c):
    return [d for d in c.deliveries if (d.autonomy or {}).get("privacy")]


def steps(c, state=None):
    return [d.autonomy["step"] for d in privacy_deliveries(c) if state is None or d.state == state]


def events(session, tenant="soprolife"):
    return session.scalars(select(ConnectPrivacyEvent).where(ConnectPrivacyEvent.tenant == tenant)
                           .order_by(ConnectPrivacyEvent.seq)).all()


def conv(ce, r, tenant="soprolife"):
    cid, = r["conversations"]
    return ce.get(tenant, cid)


def person(session, **kw):
    return session.get(Person, tp.person(session, **kw))


# ------------------------------------------------------------------ flag

@pytest.mark.parametrize("wrong", [{"env": "prod"}, {"connect_enabled": False},
                                   {"connect_cloud_transport": "graph_http"},
                                   {"connect_whatsapp_cloud_stage": "meta_test_number"}])
def test_flag_is_simulation_only(wrong):
    assert Settings(_env_file=None).connect_privacy_onboarding is False
    with pytest.raises(ValueError, match="Privacidade"):
        Settings(_env_file=None, connect_privacy_onboarding=True, **{"env": "dev", "connect_enabled": True, **wrong})


def test_without_hook_engine_behaves_as_before(backend):
    _, _, sessions = backend
    ce = cloud.engine_sql(sessions(), Clock(T0))
    c = conv(ce, msg(ce, "Quero marcar espirometria"))
    assert not privacy_deliveries(c) and "privacidade_pendente" not in c.flags


# ------------------------------------------------------------------ entrada

def test_first_message_is_held_and_welcome_goes_to_outbox(backend):
    _, _, sessions = backend
    s = sessions()
    ce, _ = make(s)
    c = conv(ce, msg(ce, "Quero marcar espirometria"))
    assert steps(c, "queued") == ["welcome"]
    assert c.state is S.TRIAGE and "privacidade_pendente" in c.flags
    assert not c.drafts                          # base não sugere nada antes da ciência
    assert events(s) == []                       # escrever não é aceitar
    out = next(m for m in c.messages if m.direction == "out")
    assert "1. Concordo e sigo" in out.text and "192" in out.text
    assert privacy_deliveries(c)[0].author is None


def test_buttons_walk_to_ready_then_triage_resumes(backend):
    _, _, sessions = backend
    s = sessions()
    ce, _ = make(s)
    msg(ce, "oi")
    c = conv(ce, msg(ce, reply=f"prv|welcome|ciente|{V}"))
    assert "lembretes" in steps(c, "queued")
    c = conv(ce, msg(ce, reply="prv|lembretes|concedido|1"))
    assert "pronto" in steps(c, "queued") and "privacidade_pendente" not in c.flags
    assert [(e.purpose, e.decision) for e in events(s)] == [
        ("ciencia_politica", "ciente"), ("atendimento", "base_legal"), ("lembretes", "concedido")]
    before = len(privacy_deliveries(c))
    c = conv(ce, msg(ce, "Quanto custa a espirometria?"))
    assert len(privacy_deliveries(c)) == before    # agora é a triagem normal que responde


def test_urgency_gets_guidance_and_human_without_any_acceptance(backend):
    _, _, sessions = backend
    s = sessions()
    ce, _ = make(s)
    c = conv(ce, msg(ce, "Estou com muita falta de ar e dor no peito agora"))
    assert c.priority == "urgent" and c.state is S.AWAITING_HUMAN
    assert not privacy_deliveries(c) and events(s) == []
    assert any(d.text for d in c.drafts)         # orientação de urgência da triagem de segurança


def test_human_request_and_refusal_never_block_care(backend):
    _, _, sessions = backend
    s = sessions()
    ce, _ = make(s)
    c = conv(ce, msg(ce, "atendente"))
    assert c.state is S.AWAITING_HUMAN
    c2 = conv(ce, msg(ce, reply=f"prv|welcome|nao_concorda|{V}", phone="552100009412", bsuid="SIM.000000009412"))
    assert c2.state is S.AWAITING_HUMAN and "recusa" in steps(c2)
    snap = pv.snapshot(pv.SqlLedger(s).events("soprolife", c2.sender_ref), CAT.current("soprolife"))
    assert pv.allows(snap, "atendimento_humano")[0] and not pv.allows(snap, "automacao")[0]


def test_human_active_conversation_gets_no_bot_prompts(backend):
    _, _, sessions = backend
    s = sessions()
    ce, _ = make(s)
    c = conv(ce, msg(ce, "oi"))
    uid, = tp.users(s, 1)
    ce.assign("soprolife", c.id, uid)
    c = conv(ce, msg(ce, "e então?"))
    assert steps(c) == ["welcome"]               # nada novo enquanto o humano conversa


def test_forged_reply_id_is_dropped_by_the_adapter(backend):
    _, _, sessions = backend
    s = sessions()
    ce, _ = make(s)
    msg(ce, "oi")
    for bad in ("prv|welcome|ciente|" + V + "\n", "prv|welcome|admin|" + V, "javascript:alert(1)",
                "prv|aprendizado_ia|concedido|1", "prv|marketing|concedido|1"):
        msg(ce, reply=bad)
    assert [e.decision for e in events(s)] == []


def test_ai_learning_disabled_and_marketing_needs_confirmed_adult(backend):
    _, _, sessions = backend
    s = sessions()
    ce, _ = make(s)
    for r in (f"prv|welcome|ciente|{V}", "prv|lembretes|recusado|1"):
        msg(ce, reply=r)
    c = conv(ce, msg(ce, "PRIVACIDADE"))
    menu = next(m for m in c.messages if m.direction == "out" and "Suas escolhas" in (m.text or ""))
    assert "uso p/ IA" not in menu.text and "Ligar novidades" not in menu.text
    with pytest.raises(pv.PrivacyError, match="purpose_disabled"):
        pv.SqlLedger(s).append(pv.Event("soprolife", c.sender_ref, "whatsapp", "aprendizado_ia", "concedido",
                                        "titular", V, "1"))


# ------------------------------------------------------------------ menores e identidade compartilhada

def test_minor_from_registry_never_gets_marketing(backend):
    _, _, sessions = backend
    s = sessions()
    ce, _ = make(s)
    kid = person(s, data_nascimento=date(2015, 3, 1))
    d = CoreDirectory(s)
    assert d.is_minor("soprolife", kid.id)
    c = conv(ce, msg(ce, "oi"))
    uid, = tp.users(s, 1)
    ce.assign("soprolife", c.id, uid)
    with pytest.raises(ConnectError):
        ce.confirm_identity("soprolife", c.id, kid.id, uid, d)   # não é candidato (diretório vazio)
    center = pv.PrivacyCenter(CAT, pv.SqlLedger(s))
    center.link_person("soprolife", c.sender_ref, kid.id, user_id=uid, minor=d.is_minor("soprolife", kid.id),
                       channel="whatsapp")
    s.commit()
    snap = ce.privacy.onboarding(type("T", (), {"s": s})()).state(
        "soprolife", c.sender_ref, person_id=kid.id, minor_hint=True)
    assert pv.allows(snap, "marketing") == (False, "menor_de_idade")
    with pytest.raises(pv.PrivacyError, match="purpose_adult_only"):
        pv.SqlLedger(s).append(pv.Event("soprolife", c.sender_ref, "whatsapp", "marketing", "concedido",
                                        "titular", V, "1", minor=True, person_id=kid.id))


def test_guardian_relationship_marks_minor(backend):
    _, _, sessions = backend
    s = sessions()
    kid, mom = person(s), person(s)
    s.add(PersonRelationship(minor_person_id=kid.id, guardian_person_id=mom.id, relationship_type="mae",
                             is_legal_guardian=True))
    s.commit()
    assert CoreDirectory(s).is_minor("soprolife", kid.id) and not CoreDirectory(s).is_minor("soprolife", mom.id)


def test_shared_phone_still_gets_the_neutral_welcome_but_not_marketing(backend):
    _, _, sessions = backend
    s = sessions()
    ce, _ = make(s)
    shared = FixtureDirectory({"soprolife": {cloud.PHONE: ["p-1", "p-2"]}, "eeglife": {}})
    c = conv(ce, msg(ce, "oi", directory=shared))
    assert c.identity.status.value == "ambiguous" and steps(c, "queued") == ["welcome"]
    msg(ce, reply=f"prv|welcome|ciente|{V}", directory=shared)
    snap = ce.privacy.onboarding(type("T", (), {"s": s})()).state("soprolife", c.sender_ref, shared_hint=True)
    assert pv.allows(snap, "marketing") == (False, "contato_compartilhado_sem_vinculo")
    assert all(e.shared_contact for e in events(s))


# ------------------------------------------------------------------ versões e marcas

def test_new_policy_version_reopens_and_purpose_bump_requires_reconsent(backend):
    _, _, sessions = backend
    s = sessions()
    ce, clock = make(s)
    for r in ("oi", f"prv|welcome|ciente|{V}", "prv|lembretes|concedido|1"):
        msg(ce, reply=r) if r.startswith("prv") else msg(ce, r)
    old = CAT.current("soprolife")
    new = replace(old, version="2027-01-10.v2", purposes={**old.purposes,
                                                         "lembretes": {"version": "2", "basis": "consentimento"}})
    cat2 = pv.PolicyCatalog([old, new, CAT.current("eeglife")])
    ce.privacy = PrivacyHook(cat2, clock=clock)
    c = conv(ce, msg(ce, "oi de novo"))
    assert "welcome" in steps(c, "queued")
    assert any("Atualizamos" in (m.text or "") for m in c.messages if m.direction == "out")
    msg(ce, reply=f"prv|welcome|ciente|{old.version}")              # botão velho: nada gravado
    assert len(events(s)) == 3
    c = conv(ce, msg(ce, reply=f"prv|welcome|ciente|{new.version}"))
    assert "lembretes" in steps(c, "queued")                         # reconsentir
    snap = ce.privacy.onboarding(type("T", (), {"s": s})()).state("soprolife", c.sender_ref)
    assert pv.allows(snap, "lembretes") == (False, "consentimento_reconsentir")


def test_brands_are_isolated(backend):
    _, _, sessions = backend
    s = sessions()
    ce, _ = make(s)
    msg(ce, "oi")
    msg(ce, reply=f"prv|welcome|ciente|{V}")
    c = conv(ce, msg(ce, "oi", num=EEG), tenant="eeglife")
    assert steps(c, "queued") == ["welcome"]                         # ciência SoproLife não vale na EEGLife
    assert events(s, "eeglife") == []
    assert any("EEGLife" in (m.text or "") for m in c.messages if m.direction == "out")


# ------------------------------------------------------------------ outbox e portões (PostgreSQL)

def dispatch(ce, session, directory=EMPTY):
    session.commit()
    return ce.dispatch_due(directory)


def test_prompts_leave_as_interactive_buttons_through_the_outbox(pg):
    engine, sessions = pg
    s = sessions()
    ce, _ = make(s)
    c = conv(ce, msg(ce, "oi"))
    dispatch(ce, s)
    d = privacy_deliveries(ce.get("soprolife", c.id))[0]
    assert d.state == "sent" and cloud.graph(ce).last_type == "interactive"


def test_policy_change_between_queue_and_dispatch_cancels_the_prompt(pg):
    engine, sessions = pg
    s = sessions()
    ce, clock = make(s)
    c = conv(ce, msg(ce, "oi"))
    old = CAT.current("soprolife")
    ce.privacy = PrivacyHook(pv.PolicyCatalog([old, replace(old, version="2027.v3"), CAT.current("eeglife")]),
                             clock=clock)
    dispatch(ce, s)
    d = privacy_deliveries(ce.get("soprolife", c.id))[0]
    assert (d.state, d.last_error) == ("cancelled", "privacy_policy_changed")


def test_human_takeover_cancels_pending_bot_prompt(pg):
    engine, sessions = pg
    s = sessions()
    ce, _ = make(s)
    c = conv(ce, msg(ce, "oi"))
    uid, = tp.users(s, 1)
    ce.assign("soprolife", c.id, uid)
    dispatch(ce, s)
    d = privacy_deliveries(ce.get("soprolife", c.id))[0]
    assert (d.state, d.last_error) == ("cancelled", "privacy_human_active")


def test_revocation_in_one_channel_blocks_reminders_in_all(pg):
    engine, sessions = pg
    s = sessions()
    ce, clock = make(s)
    p = person(s)
    d = FixtureDirectory({"soprolife": {cloud.PHONE: [p.id], "552100009499": [p.id]}, "eeglife": {}})
    uid, = tp.users(s, 1)
    # Canal A: aceita lembretes e é confirmado por humano → vale para a pessoa
    for r in ("oi", f"prv|welcome|ciente|{V}", "prv|lembretes|concedido|1"):
        c = conv(ce, msg(ce, reply=r, directory=d) if r.startswith("prv") else msg(ce, r, directory=d))
    ce.assign("soprolife", c.id, uid)
    ce.confirm_identity("soprolife", c.id, p.id, uid, d)
    s.commit()
    assert s.get(ConsentPurpose, (p.id, "soprolife", "lembretes")).status == "concedido"
    cloud.graph(ce).inject_faults(["service_unavailable"])     # 1ª tentativa falha: fica na fila
    first = ce.reply_template("soprolife", c.id, "sl_lembrete_exame", "pt_BR", ["10/12"], uid, d,
                              reply_key=uuid.uuid4())
    # Canal B (outro número da MESMA pessoa): revoga pelo menu
    b = conv(ce, msg(ce, "oi", phone="552100009499", bsuid="SIM.000000009499", directory=d))
    ce.assign("soprolife", b.id, uid)
    ce.confirm_identity("soprolife", b.id, p.id, uid, d)
    s.commit()
    pv.SqlLedger(s).append(pv.Event("soprolife", b.sender_ref, "whatsapp", "lembretes", "revogado", "titular",
                                    V, "1", person_id=p.id, reason="pedido_no_canal"))
    s.commit()
    assert s.get(ConsentPurpose, (p.id, "soprolife", "lembretes")).status == "revogado"
    queued = next(x for x in ce.get("soprolife", c.id).deliveries if x.message_id == first.id)
    assert queued.state == "retry_wait"
    clock.at += timedelta(minutes=10)
    dispatch(ce, s, d)
    sent = next(x for x in ce.get("soprolife", c.id).deliveries if x.message_id == first.id)
    assert (sent.state, sent.last_error) == ("cancelled", "privacy_lembretes_consentimento_revogado")
    with pytest.raises(ConnectError, match="privacy_lembretes"):
        ce.reply_template("soprolife", c.id, "sl_lembrete_exame", "pt_BR", ["11/12"], uid, d,
                          reply_key=uuid.uuid4())
    ce.reply_template("soprolife", c.id, "sl_retorno_contato", "pt_BR", ["Paciente"], uid, d,
                      reply_key=uuid.uuid4())   # atendimento continua possível


def test_opt_out_records_revocation_and_blocks_everything(pg):
    engine, sessions = pg
    s = sessions()
    ce, _ = make(s)
    for r in ("oi", f"prv|welcome|ciente|{V}", "prv|lembretes|concedido|1"):
        msg(ce, reply=r) if r.startswith("prv") else msg(ce, r)
    c = conv(ce, msg(ce, "SAIR"))
    assert c.state is S.BLOCKED
    assert ("lembretes", "revogado") in [(e.purpose, e.decision) for e in events(s)]
    dispatch(ce, s)
    assert all(d.state in ("sent", "cancelled") for d in ce.get("soprolife", c.id).deliveries)


# ------------------------------------------------------------------ concorrência (PostgreSQL)

def test_concurrent_first_messages_leave_one_pending_welcome(pg):
    engine, sessions = pg
    barrier = threading.Barrier(4)

    def go(i):
        s = sessions()
        ce, _ = make(s)
        barrier.wait()
        return msg(ce, f"oi {i}")

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(go, range(4)))
    cid = results[0]["conversations"][0]
    assert all(r["conversations"] == [cid] for r in results)
    s = sessions()
    rows = s.scalars(select(ConnectOutbox).where(ConnectOutbox.conversation_id == cid,
                                                 ConnectOutbox.autonomy.is_not(None))).all()
    assert sum(r.state == "queued" for r in rows) == 1
    assert {r.last_error for r in rows if r.state == "cancelled"} <= {"privacy_superseded"}


def test_concurrent_channels_of_one_person_serialize_the_canonical_row(pg):
    engine, sessions = pg
    s = sessions()
    p = person(s)
    refs = [uuid.uuid4().hex for _ in range(6)]
    barrier = threading.Barrier(6)

    def go(i):
        o = sessions()
        barrier.wait()
        pv.SqlLedger(o).append(pv.Event("soprolife", refs[i], "whatsapp", "lembretes",
                                        "concedido" if i % 2 else "revogado", "titular", V, "1", person_id=p.id))
        o.commit()

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(go, range(6)))
    s.expire_all()
    last = s.scalars(select(ConnectPrivacyEvent).where(ConnectPrivacyEvent.person_id == p.id)
                     .order_by(ConnectPrivacyEvent.seq.desc())).first()
    row = s.get(ConsentPurpose, (p.id, "soprolife", "lembretes"))
    assert row.source_event_id == last.id and row.status == last.decision


def test_ledger_is_append_only_in_postgres(pg):
    engine, sessions = pg
    s = sessions()
    pv.SqlLedger(s).append(pv.Event("soprolife", "ab" * 16, "whatsapp", "atendimento", "base_legal", "titular", V))
    s.commit()
    for sql in ("UPDATE connect_privacy_events SET decision='humano_solicitado'", "DELETE FROM connect_privacy_events"):
        with pytest.raises(DBAPIError, match="append_only"):
            with engine.begin() as conn:
                conn.execute(text(sql))


@pytest.mark.parametrize("channel,account,sender,key", [
    ("instagram", "sim-soprolife-ig", "sim-ig-0001", "quick_replies"),
    ("webchat", "sim-soprolife-web", "sim-web-0001", "buttons")])
def test_direct_and_site_chat_get_native_buttons_through_the_outbox(pg, channel, account, sender, key):
    engine, sessions = pg
    s = sessions()
    ce, _ = make(s)
    r = tp.deliver(ce, EMPTY, frm=sender, text_="oi", account=account, channel=channel)
    c = conv(ce, r)
    assert steps(c, "queued") == ["welcome"]
    d = privacy_deliveries(c)[0]
    _, permit = ce.privacy.authorize(ce, type("T", (), {"s": s})(), c, d,
                                     next(m for m in c.messages if m.id == d.message_id), EMPTY)
    assert key in ce.privacy.interactive(c, permit)
    dispatch(ce, s)
    assert privacy_deliveries(ce.get("soprolife", c.id))[0].state == "sent"
