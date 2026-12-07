"""CONNECT-03-A — adaptador WhatsApp Cloud API com transporte HTTP SIMULADO.

Tudo sintético: telefones na faixa não discável 55 21 0000-xxxx, BSUID
`SIM.<dígitos>`, IDs de número/conta inventados e um "Meta" em memória
(`SimulatedGraph`) que nunca abre socket. Repositório em SQLite e, com
`M15_TEST_POSTGRES_URL`, em PostgreSQL 16 descartável (concorrência).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import time
import uuid

import pytest
from sqlalchemy import select, text

from app.config import get_settings
from app.connect import CLOUD_NUMBERS, build_cloud_simulation, build_simulation
from app.connect.activation import ORDER, ActivationRefused, assert_stage, plan
from app.connect.adapters import AdapterError
from app.connect.cloud_api import (CloudApiAdapter, CloudNumber, SimulatedGraph, classify_error, echo_payload,
                                   history_payload, inbound_payload, status_payload)
from app.connect.coexistence import HistoryImportRefused, assert_import_allowed, chunk_key
from app.connect.directory import FixtureDirectory
from app.connect.engine import OUTBOX_MAX_ATTEMPTS, RECONCILE_MAX, ConnectError, backoff, serialize
from app.connect.store import InMemoryStore, SqlStore
from app.connect.templates import TemplateError, TemplateRegistry, check_param
from app.models import (AuditLog, ConnectChannelAddress, ConnectMessage, ConnectOutbox, FunnelEvent, Lead,
                        WhatsAppEvent, WhatsAppIntake)
from tests import test_connect_persistence as tp
from tests.test_connect_persistence import KEY, SECRET, Clock, backend, pg, pg_engine  # noqa: F401 — fixtures
from tests.conftest import SYNTH_PHONE_NORM
from tests.test_nfse_migrations import postgres_url  # noqa: F401 — banco PostgreSQL próprio por teste

T0 = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
SL = CLOUD_NUMBERS[0]            # SoproLife (fictício)
EEG = CLOUD_NUMBERS[1]           # EEGLife (fictício)
PHONE = "552100009411"
BSUID = "SIM.000000009411"
EMPTY = FixtureDirectory({"soprolife": {}, "eeglife": {}})
_seq = iter(range(1, 10 ** 6))


def wamid() -> str:
    return f"wamid.TEST{next(_seq):010d}{uuid.uuid4().hex[:8]}"


def cloud(ce) -> CloudApiAdapter:
    return ce.adapters["whatsapp_cloud"]


def graph(ce) -> SimulatedGraph:
    return cloud(ce).transport


def hook(ce, payload, num=SL, directory=EMPTY, sign=True):
    body = json.dumps(payload, ensure_ascii=False).encode()
    headers = {"X-Hub-Signature-256": cloud(ce).sign(body) if sign else "sha256=" + "0" * 64}
    return ce.receive("whatsapp", num.phone_number_id, body, headers, directory)


def inbound(ce, *, phone=PHONE, bsuid=BSUID, text_="Quero marcar espirometria", at=None, mid=None, num=SL):
    ts = int((at or ce.clock() - timedelta(minutes=1)).timestamp())
    return hook(ce, inbound_payload(num, mid or wamid(), ts, phone=phone, bsuid=bsuid, text=text_), num)


def statuses(ce, upto="read"):
    out = {"statuses": 0, "unmatched": 0, "duplicates": 0}
    for pnid, body, headers in cloud(ce).simulated_status_webhooks(upto=upto):
        r = ce.receive("whatsapp", pnid, body, headers, EMPTY)
        for k in out:
            out[k] += r.get(k, 0)
    return out


def engine_sql(session, clock):
    return build_simulation(SECRET, KEY, clock=clock).with_store(SqlStore(session, tp.cipher()))


def ready(ce, session, **kw):
    """Conversa Cloud assumida por um atendente sintético."""
    r = inbound(ce, **kw)
    cid, = r["conversations"]
    uid, = tp.users(session, 1)
    ce.assign("soprolife", cid, uid)
    return cid, uid


def reply(ce, cid, uid, text_="Resposta sintética", key=None):
    return ce.reply("soprolife", cid, text_, uid, EMPTY, reply_key=key or uuid.uuid4())


def last(ce, cid):
    return ce.get("soprolife", cid).deliveries[-1]


@pytest.fixture
def mem():
    clock = Clock(T0)
    return build_simulation(SECRET, KEY, clock=clock, store=InMemoryStore()), clock


# ------------------------------------------------------------------ webhook: autenticação e escopo

def test_signature_object_waba_and_number_are_checked_before_anything(mem):
    ce, _ = mem
    good = inbound_payload(SL, wamid(), int(T0.timestamp()) - 60, phone=PHONE, bsuid=BSUID, text="oi")
    with pytest.raises(AdapterError, match="signature_invalid"):
        hook(ce, good, sign=False)
    for mutate, code in ((lambda p: p.update(object="page"), "invalid_object"),
                         (lambda p: p["entry"][0].update(id="299999999999999"), "account_not_allowed"),
                         (lambda p: p["entry"][0]["changes"][0]["value"]["metadata"].update(
                             phone_number_id=EEG.phone_number_id), "account_not_allowed")):
        bad = json.loads(json.dumps(good))
        mutate(bad)
        with pytest.raises(AdapterError, match=code):
            hook(ce, bad)
    # Número da EEGLife não aceita payload assinado para a conta da SoproLife.
    with pytest.raises(AdapterError, match="account_not_allowed"):
        hook(ce, good, num=EEG)
    assert ce.store.conversations == {}
    assert hook(ce, good)["processed"] == 1


def test_only_fictitious_identifiers_are_accepted(mem):
    ce, _ = mem
    ts = int(T0.timestamp()) - 60
    for phone, bsuid in (("15550100123", None), (PHONE, "BR.13491208655302741918"), (None, "US.1349120865")):
        with pytest.raises(AdapterError, match="simulation_requires_fictitious_identifier"):
            hook(ce, inbound_payload(SL, wamid(), ts, phone=phone, bsuid=bsuid, text="oi"))
    assert ce.store.conversations == {}


def test_subscription_verification_challenge():
    ad = build_cloud_simulation(SECRET, KEY)
    token = ad._verify_token
    assert ad.verify_subscription("subscribe", token, "1158201444") == "1158201444"
    for args in (("subscribe", "errado-errado-errado", "1"), ("unsubscribe", token, "1"),
                 ("subscribe", token, "<script>"), ("subscribe", token, None)):
        with pytest.raises(AdapterError, match="subscription_verification_failed"):
            ad.verify_subscription(*args)


# ------------------------------------------------------------------ entrada

def test_inbound_identifies_by_bsuid_and_keeps_one_conversation_when_phone_is_omitted(backend):
    _, _, Session = backend
    s = Session()
    ce = engine_sql(s, Clock(T0))
    first = inbound(ce)
    again = inbound(ce, phone=None, text_="Sou eu de novo, sem telefone")    # usuário adotou username
    assert first["conversations"] == again["conversations"]
    c = ce.get("soprolife", first["conversations"][0])
    assert [m.direction for m in c.messages] == ["in", "in"] and c.sender_hint == "•••• 9411"
    assert all(m.provider_ref.startswith("wamid.") for m in c.messages)
    # Endereço de resposta só cifrado: nem BSUID nem telefone em claro.
    row = s.execute(select(ConnectChannelAddress)).scalar_one()
    assert row.kind == "bsuid" and BSUID.encode() not in row.ciphertext and PHONE.encode() not in row.ciphertext
    dump = " ".join(str(v) for (v,) in s.execute(text("SELECT detalhes FROM audit_logs")))
    assert PHONE not in dump and BSUID not in dump and "espirometria" not in dump


def test_duplicate_webhook_redelivery_is_processed_once(mem):
    ce, _ = mem
    mid = wamid()
    assert inbound(ce, mid=mid)["processed"] == 1
    for _ in range(3):                         # a Meta reentrega por até 7 dias
        r = inbound(ce, mid=mid)
        assert r["processed"] == 0 and r["duplicates"] == 1
    c, = ce.store.conversations.values()
    assert len(c.messages) == 1


def test_unsupported_group_reply_and_history_shapes(mem):
    ce, _ = mem
    ts = int(T0.timestamp()) - 60
    p = inbound_payload(SL, wamid(), ts, phone=PHONE, bsuid=BSUID, kind="location")
    assert hook(ce, p)["processed"] == 1
    p = inbound_payload(SL, wamid(), ts, phone=PHONE, bsuid=BSUID, kind="button")
    p["entry"][0]["changes"][0]["value"]["messages"][0]["button"] = {"text": "Quero agendar", "payload": "x"}
    hook(ce, p)
    group = inbound_payload(SL, wamid(), ts, phone="552100009412", bsuid="SIM.000000009412", text="grupo")
    group["entry"][0]["changes"][0]["value"]["messages"][0]["group_id"] = "Y2FwaV9ncm91cDox"
    assert hook(ce, group)["processed"] == 0
    # Coexistência: histórico e contatos do app são reconhecidos e DESCARTADOS (nada importado).
    assert hook(ce, history_payload(SL))["processed"] == 0
    c, = ce.store.conversations.values()
    assert [m.content_type for m in c.messages] == ["unsupported", "text"]
    assert c.messages[1].text.value == "Quero agendar"
    with pytest.raises(HistoryImportRefused):
        assert_import_allowed()
    assert chunk_key(SL.phone_number_id, 1, 3) == f"{SL.phone_number_id}:1:3"


# ------------------------------------------------------------------ envio

def test_reply_goes_to_bsuid_with_correlation_and_is_only_accepted(backend):
    _, _, Session = backend
    s = Session()
    ce = engine_sql(s, Clock(T0))
    cid, uid = ready(ce, s)
    reply(ce, cid, uid)
    d = last(ce, cid)
    acc = graph(ce).accepted[d.provider_ref]
    assert d.state == "sent" and d.provider_status == "accepted" and d.attempts == 1
    assert acc.recipient == BSUID and acc.to is None and acc.correlation == d.id
    out = serialize(ce.get("soprolife", cid), detail=True)["messages"][-1]
    assert out["delivery"]["provider_status"] == "accepted" and out["origin"] == "connect"
    row = s.execute(select(ConnectOutbox)).scalar_one()
    assert row.provider_status == "accepted" and row.provider_ref == d.provider_ref


def test_phone_only_contact_is_addressed_with_explicit_country_code(mem):
    ce, _ = mem
    r = inbound(ce, bsuid=None)
    cid, = r["conversations"]
    ce.assign("soprolife", cid, "u-1")
    reply(ce, cid, "u-1")
    d = last(ce, cid)
    payload = cloud(ce).build_payload(type("M", (), {"recipient": type("R", (), {"kind": "phone", "raw": PHONE})(),
                                                     "template": None, "text": "x", "correlation": d.id})())
    assert payload["to"] == "+" + PHONE and graph(ce).accepted[d.provider_ref].to == "+" + PHONE
    assert payload["text"] == {"preview_url": False, "body": "x"}


def test_status_lifecycle_out_of_order_duplicates_and_late_failure(backend):
    _, _, Session = backend
    s = Session()
    ce = engine_sql(s, Clock(T0))
    cid, uid = ready(ce, s)
    reply(ce, cid, uid)
    d = last(ce, cid)
    ts = int(T0.timestamp())

    def st(status, **kw):
        return hook(ce, status_payload(SL, d.provider_ref, status, ts, recipient=BSUID, correlation=d.id, **kw))

    assert st("read")["statuses"] == 1                  # "read" sem "delivered" (a Meta pode omitir)
    assert last(ce, cid).provider_status == "read"
    for status in ("sent", "delivered"):                # chegam depois: não regridem
        st(status)
        assert last(ce, cid).provider_status == "read"
    assert st("read")["duplicates"] == 1                # reentrega idêntica
    st("failed", error_code=131026)                     # falha atrasada não desmente leitura
    assert last(ce, cid).provider_status == "read" and last(ce, cid).provider_error is None
    actions = [a for (a,) in s.execute(select(AuditLog.acao).where(AuditLog.entidade_id == cid))]
    assert actions.count("connect.outbox.status") == 1


def test_provider_failure_after_acceptance_asks_for_a_human(backend):
    _, _, Session = backend
    s = Session()
    ce = engine_sql(s, Clock(T0))
    cid, uid = ready(ce, s)
    graph(ce).inject_faults(["accepted_then_failed"])
    reply(ce, cid, uid)
    assert statuses(ce)["statuses"] == 1
    d = last(ce, cid)
    assert d.state == "sent" and d.provider_status == "failed" and d.provider_error == "recipient_unreachable"
    out = serialize(ce.get("soprolife", cid), detail=True)["messages"][-1]["delivery"]
    assert out["needs_human"] is True and out["retryable"] is False      # nada é reenviado sozinho
    assert ce.inbox_page("soprolife")["counts"]["delivery_attention"] == 1


def test_timeout_after_acceptance_is_resolved_by_status_correlation_never_resent(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    ce = engine_sql(s, clock)
    cid, uid = ready(ce, s)
    graph(ce).inject_faults(["timeout_after"])
    reply(ce, cid, uid)
    assert last(ce, cid).state == "uncertain" and last(ce, cid).provider_ref is None
    for _ in range(RECONCILE_MAX + 1):                  # a Cloud API não consulta pela nossa chave
        clock.at += backoff(OUTBOX_MAX_ATTEMPTS)
        ce.dispatch_due(EMPTY)
    d = last(ce, cid)
    assert d.state == "uncertain" and d.next_attempt_at is None and graph(ce).requests == 1
    # A Meta manda o status com `biz_opaque_callback_data` = id da entrega: prova de envio.
    assert statuses(ce, upto="sent")["statuses"] == 1
    d = last(ce, cid)
    assert d.state == "sent" and d.provider_ref in graph(ce).accepted and graph(ce).requests == 1
    assert ce.get("soprolife", cid).messages[-1].provider_ref == d.provider_ref
    actions = {a for (a,) in s.execute(select(AuditLog.acao).where(AuditLog.entidade_id == cid))}
    assert "connect.outbox.confirmed_by_status" in actions


def test_timeout_before_acceptance_waits_for_human_and_human_resend_is_new_request(mem):
    ce, clock = mem
    r = inbound(ce)
    cid, = r["conversations"]
    ce.assign("soprolife", cid, "u-1")
    graph(ce).inject_faults(["timeout_before"])
    reply(ce, cid, "u-1")
    for _ in range(RECONCILE_MAX + 1):
        clock.at += backoff(OUTBOX_MAX_ATTEMPTS)
        ce.dispatch_due(EMPTY)
    d = last(ce, cid)
    assert d.state == "uncertain" and d.next_attempt_at is None and graph(ce).requests == 1
    assert statuses(ce) == {"statuses": 0, "unmatched": 0, "duplicates": 0}    # a Meta nunca recebeu
    assert ce.retry_delivery("soprolife", cid, d.id, "u-1", EMPTY) == "sent"
    assert graph(ce).requests == 2 and graph(ce).accepted[last(ce, cid).provider_ref].correlation == d.id


def test_human_resend_after_a_hidden_success_is_detected_as_duplicate(mem):
    ce, clock = mem
    r = inbound(ce)
    cid, = r["conversations"]
    ce.assign("soprolife", cid, "u-1")
    graph(ce).inject_faults(["timeout_after"])
    reply(ce, cid, "u-1")
    d = last(ce, cid)
    ce.retry_delivery("soprolife", cid, d.id, "u-1", EMPTY)     # humano assumiu o risco
    statuses(ce, upto="sent")
    assert any(e.action == "outbox.duplicate_detected" for e in ce.store.trail)


@pytest.mark.parametrize("fault,state,error,retry_after", [
    ("rate_limit", "retry_wait", "graph_throughput_limited", 30),
    ("pair_rate_limit", "retry_wait", "graph_pair_rate_limited", None),
    ("service_unavailable", "retry_wait", "graph_service_unavailable", None),
    ("connection_refused", "retry_wait", "graph_unreachable", None),
    ("bad_gateway", "uncertain", "graph_gateway_error", None),
    ("window_closed", "failed", "service_window_closed_template_required", None),
    ("auth_expired", "failed", "graph_auth_failed", None),
    ("invalid_param", "failed", "graph_request_invalid", None),
])
def test_graph_errors_map_to_retry_fail_or_uncertain(mem, fault, state, error, retry_after):
    ce, _ = mem
    r = inbound(ce)
    cid, = r["conversations"]
    ce.assign("soprolife", cid, "u-1")
    graph(ce).inject_faults([fault])
    reply(ce, cid, "u-1")
    d = last(ce, cid)
    assert d.state == state and d.last_error == error and graph(ce).requests == 1
    if state == "retry_wait":
        wait = (d.next_attempt_at - T0).total_seconds()
        assert wait >= (retry_after or backoff(1).total_seconds())


def test_error_table_uses_codes_not_titles():
    assert classify_error(131047, http_status=400) == ("service_window_closed_template_required", False)
    assert classify_error(130429, http_status=400) == ("graph_throughput_limited", True)
    assert classify_error(250, http_status=403) == ("graph_auth_failed", False)
    assert classify_error(999999, http_status=400) == ("graph_error_unknown", False)
    assert classify_error(999999, http_status=500, transient=True) == ("graph_transient_error", True)
    assert classify_error(None, http_status=429) == ("graph_throughput_limited", True)
    assert cloud_lookup_is_never_claimed()


def cloud_lookup_is_never_claimed():
    ad = build_cloud_simulation(SECRET, KEY)
    return ad.lookup(str(uuid.uuid4())) is None


# ------------------------------------------------------------------ janela e modelos

def test_window_closed_needs_an_approved_template_of_the_same_brand(mem):
    ce, clock = mem
    r = inbound(ce)
    cid, = r["conversations"]
    ce.assign("soprolife", cid, "u-1")
    clock.at = T0 + timedelta(hours=25)
    with pytest.raises(ConnectError, match="service_window_closed_template_required"):
        reply(ce, cid, "u-1")
    ctx = ce.contact_context("soprolife", ce.get("soprolife", cid), EMPTY)
    assert {t["name"] for t in ctx["templates"]} == {"sl_retomar_atendimento", "sl_retorno_contato", "sl_lembrete_exame"}
    key = uuid.uuid4()
    for name, params, code in (("eeg_retomar_atendimento", [], "template_not_found"),
                               ("sl_promocao_marco", [], "template_not_approved"),
                               ("sl_lembrete_pendente", [], "template_not_approved"),
                               ("sl_retorno_contato", [], "template_params_mismatch"),
                               ("sl_retorno_contato", ["ligue 21 0000 9411"], "template_param_invalid")):
        with pytest.raises(ConnectError, match=code):
            ce.reply_template("soprolife", cid, name, "pt_BR", params, "u-1", EMPTY, reply_key=key)
    msg = ce.reply_template("soprolife", cid, "sl_retorno_contato", "pt_BR", ["Paciente 001"], "u-1", EMPTY,
                            reply_key=key)
    again = ce.reply_template("soprolife", cid, "sl_retorno_contato", "pt_BR", ["Paciente 001"], "u-1", EMPTY,
                              reply_key=key)
    assert msg.id == again.id and graph(ce).requests == 1
    with pytest.raises(ConnectError, match="reply_key_conflict"):
        ce.reply_template("soprolife", cid, "sl_retomar_atendimento", "pt_BR", [], "u-1", EMPTY, reply_key=key)
    d = last(ce, cid)
    assert d.state == "sent" and d.template_ref == "sl_retorno_contato"
    view = serialize(ce.get("soprolife", cid), detail=True, templates=ce.templates)["messages"][-1]
    assert view["text"].startswith("Olá, Paciente 001!") and view["delivery"]["template"] == "sl_retorno_contato"


def test_template_payload_and_still_blocked_by_opt_out(mem):
    ce, clock = mem
    r = inbound(ce)
    cid, = r["conversations"]
    ce.assign("soprolife", cid, "u-1")
    clock.at = T0 + timedelta(hours=30)
    ce.reply_template("soprolife", cid, "sl_retorno_contato", "pt_BR", ["Paciente 001"], "u-1", EMPTY,
                      reply_key=uuid.uuid4())
    acc = list(graph(ce).accepted.values())[-1]
    assert acc.correlation == last(ce, cid).id
    clock.at = T0 + timedelta(hours=31)
    inbound(ce, text_="PARAR", at=clock.at - timedelta(minutes=1))       # opt-out
    with pytest.raises(ConnectError):
        ce.reply_template("soprolife", cid, "sl_retomar_atendimento", "pt_BR", [], "u-1", EMPTY,
                          reply_key=uuid.uuid4())
    assert graph(ce).requests == 1


def test_template_registry_validation():
    reg = TemplateRegistry.from_file()
    assert [t.name for t in reg.usable("eeglife")] == ["eeg_retomar_atendimento"]
    for bad in ("", "a" * 61, "linha\nnova", "CPF 12345678901", "x    y"):
        with pytest.raises(TemplateError):
            check_param(bad)
    assert check_param("  Paciente 001 ") == "Paciente 001"


# ------------------------------------------------------------------ ecos do app (coexistência)

def test_business_app_echo_is_mirrored_deduplicated_and_revocable(backend):
    _, _, Session = backend
    s = Session()
    ce = engine_sql(s, Clock(T0))
    cid, = inbound(ce)["conversations"]
    ts = int(T0.timestamp())
    mid = wamid()
    assert hook(ce, echo_payload(SL, mid, ts, to=PHONE, bsuid=BSUID, text="Respondi pelo celular"))["echoes"] == 1
    hook(ce, echo_payload(SL, mid, ts, to=PHONE, bsuid=BSUID, text="Respondi pelo celular"))   # reentrega
    c = ce.get("soprolife", cid)
    echo = c.messages[-1]
    assert len(c.messages) == 2 and echo.direction == "out" and echo.author is None and echo.text == "Respondi pelo celular"
    assert "respondido_no_app" in c.flags and c.first_human_reply_at is not None
    view = serialize(c, detail=True)["messages"][-1]
    assert view["origin"] == "business_app" and view["delivery"] is None
    hook(ce, echo_payload(SL, wamid(), ts, to=PHONE, bsuid=BSUID, kind="revoke", target=mid))
    assert ce.get("soprolife", cid).messages[-1].cleared == "erased"
    row = s.execute(select(ConnectMessage).where(ConnectMessage.provider_ref == mid)).scalar_one()
    assert row.content_state == "erased" and row.content_ct is None


def test_echo_never_opens_a_conversation_and_must_come_from_this_number(mem):
    ce, _ = mem
    ts = int(T0.timestamp()) - 30
    r = hook(ce, echo_payload(SL, wamid(), ts, to="552100009499", bsuid="SIM.000000009499", text="Oi"))
    assert r.get("unmatched") == 1 and ce.store.conversations == {}
    inbound(ce)
    forged = echo_payload(SL, wamid(), ts, to=PHONE, bsuid=BSUID, text="Não saiu deste número")
    forged["entry"][0]["changes"][0]["value"]["message_echoes"][0]["from"] = "552100000999"
    hook(ce, forged)
    c, = ce.store.conversations.values()
    assert [m.direction for m in c.messages] == ["in"]


# ------------------------------------------------------------------ eliminação e opt-out

def test_erasure_and_opt_out_delete_the_reply_address(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    ce = engine_sql(s, clock)
    old = T0 - timedelta(minutes=5)
    mid = wamid()
    cid, = inbound(ce, mid=mid, at=old)["conversations"]
    assert tp.count(s, ConnectChannelAddress) == 1
    uid, = tp.users(s, 1)
    ce.erase_contact("soprolife", cid, uid)
    assert tp.count(s, ConnectChannelAddress) == 0
    # Reentrega atrasada (anterior à eliminação) não ressuscita endereço.
    inbound(ce, mid=wamid(), at=old + timedelta(minutes=1))
    assert tp.count(s, ConnectChannelAddress) == 0
    inbound(ce, phone="552100009413", bsuid="SIM.000000009413")
    assert tp.count(s, ConnectChannelAddress) == 1
    inbound(ce, phone="552100009413", bsuid="SIM.000000009413", text_="PARAR")
    assert tp.count(s, ConnectChannelAddress) == 0


def test_missing_address_cancels_delivery_instead_of_guessing(mem):
    ce, _ = mem
    cid, = inbound(ce)["conversations"]
    ce.assign("soprolife", cid, "u-1")
    ce.store.addresses.clear()
    reply(ce, cid, "u-1")
    d = last(ce, cid)
    assert d.state == "cancelled" and d.last_error == "recipient_unavailable" and graph(ce).requests == 0


# ------------------------------------------------------------------ ativação e travas

def test_activation_sequence_is_fixed_and_only_simulation_is_authorized():
    assert ORDER == ("simulated", "meta_test_number", "official_homologation_1775", "production_1775")
    assert assert_stage("simulated", env="dev").name == "simulated"
    assert assert_stage("meta_test_number", env="dev").name == "meta_test_number"   # HOMOLOGATION-ACTIVATION-01
    with pytest.raises(ActivationRefused, match="cloud_refused_in_prod"):
        assert_stage("meta_test_number", env="prod")
    for stage in ORDER[2:]:
        with pytest.raises(ActivationRefused, match="cloud_stage_not_authorized"):
            assert_stage(stage, env="dev")
        with pytest.raises(ActivationRefused):
            build_cloud_simulation(SECRET, KEY, stage=stage)
    with pytest.raises(ActivationRefused, match="cloud_refused_in_prod"):
        assert_stage("simulated", env="prod")
    with pytest.raises(ActivationRefused, match="cloud_stage_unknown"):
        assert_stage("producao", env="dev")
    assert [p["authorized"] for p in plan()] == [True, True, False, False]


def test_adapter_refuses_real_transport_and_real_numbers():
    class FakeHttp:
        simulated = True

        def post_json(self, *a, **k):     # pragma: no cover — nunca chamado
            raise AssertionError("rede")

    kw = dict(app_secret=b"x" * 32, verify_token="v" * 16, identity_key=KEY, access_token="t")
    with pytest.raises(AdapterError, match="cloud_transport_not_authorized"):
        CloudApiAdapter(numbers=list(CLOUD_NUMBERS), transport=FakeHttp(), **kw)
    real = CloudNumber("soprolife", "200000000000009", "100000000000009", "15550100199")
    with pytest.raises(AdapterError, match="cloud_number_not_fictitious"):
        CloudApiAdapter(numbers=[real], transport=SimulatedGraph("t"), **kw)


# ------------------------------------------------------------------ concorrência (PostgreSQL)

@tp.needs_pg
def test_concurrent_status_webhooks_and_dispatch_converge(pg):
    engine, Session = pg
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE connect_channel_addresses"))
    s = Session()
    clock = Clock(T0)
    template = build_simulation(SECRET, KEY, clock=clock)
    ce = template.with_store(SqlStore(s, tp.cipher()))
    uid, = tp.users(s, 1)
    cids = []
    for i in range(6):
        cid, = inbound(ce, phone=f"55210000950{i}", bsuid=f"SIM.00000000950{i}")["conversations"]
        ce.assign("soprolife", cid, uid)
        reply(ce, cid, uid)
        cids.append(cid)
    hooks = cloud(ce).simulated_status_webhooks(upto="read")
    assert len(hooks) == 18
    s.close()

    def deliver_all(batch):
        def run():
            sess = Session()
            try:
                bound = template.with_store(SqlStore(sess, tp.cipher()))
                for pnid, body, headers in batch:
                    bound.receive("whatsapp", pnid, body, headers, EMPTY)
                return True
            finally:
                sess.close()
        return run
    # Quatro "entregas" concorrentes da Meta: ordem invertida, embaralhada e duplicada.
    results = tp._parallel([deliver_all(hooks), deliver_all(list(reversed(hooks))),
                            deliver_all(hooks[::2] + hooks[1::2]), deliver_all(hooks)])
    assert all(r is True for r in results), results
    s = Session()
    rows = s.execute(select(ConnectOutbox.provider_status, ConnectOutbox.state)).all()
    assert sorted(rows) == [("read", "sent")] * 6
    assert s.execute(select(ConnectMessage).where(ConnectMessage.direction == "out")).scalars().all().__len__() == 6


# ------------------------------------------------------------------ API + funil/CRM existentes

API = "/api/v1/connect"
LEGACY = "/api/v1/integrations/whatsapp/webhook"
LEGACY_SECRET = "synthetic-legacy-app-secret-not-real"


@pytest.fixture
def cloud_api(monkeypatch):
    from tests.test_connect import CONTENT_KEYS
    env = {"M15_CONNECT_ENABLED": "true", "M15_CONNECT_SIM_SECRET": SECRET.decode(),
           "M15_CONNECT_IDENTITY_KEY": KEY.decode(), "M15_CONNECT_CONTENT_KEYS": CONTENT_KEYS,
           "M15_CONNECT_CONTENT_KEY_ACTIVE": "v1", "M15_CONNECT_FUNNEL_BRIDGE": "true",
           # Receptor legado configurado com o MESMO número fictício da conta Cloud.
           "WHATSAPP_INTEGRATION_ENABLED": "true", "WHATSAPP_VERIFY_TOKEN": "synthetic-verify",
           "WHATSAPP_APP_SECRET": LEGACY_SECRET, "WHATSAPP_PHONE_NUMBER_ID": SL.phone_number_id,
           "WHATSAPP_WABA_ID": SL.waba_id,
           "WHATSAPP_IDENTITY_KEY": "synthetic-legacy-identity-key-0123456789abcdef"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    yield build_cloud_simulation(SECRET, KEY)
    get_settings.cache_clear()


def _post_cloud(client, auth, ad, payload, num=SL, role="admin"):
    body = json.dumps(payload).encode()
    return client.post(f"{API}/sim/cloud/{num.phone_number_id}/webhook", content=body,
                       headers={**auth(role), "Content-Type": "application/json",
                                "X-Hub-Signature-256": ad.sign(body)})


def _post_legacy(client, payload):
    import hashlib
    import hmac
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(LEGACY_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return client.post(LEGACY, content=body, headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig})


def _rows(db, model):
    db.expire_all()
    out = db.scalars(select(model)).all()
    db.commit()
    return out


def test_api_cloud_webhook_feeds_inbox_and_existing_funnel_once(cloud_api, client, auth, db, person):
    ad = cloud_api
    ts = int((datetime.now(timezone.utc) - timedelta(minutes=2)).timestamp())
    mid = wamid()
    p = inbound_payload(SL, mid, ts, phone=SYNTH_PHONE_NORM, bsuid="SIM.000000009001", text="Quero agendar")
    r = _post_cloud(client, auth, ad, p)
    assert r.status_code == 200 and r.json()["processed"] == 1 and r.json()["bridge"]["bridged"] == 1
    # Mesma entrega pela Meta de novo E pelo receptor legado: nada duplica.
    assert _post_cloud(client, auth, ad, p).json()["duplicates"] == 1
    assert _post_legacy(client, p).status_code == 200
    intake, = _rows(db, WhatsAppIntake)
    assert len(_rows(db, WhatsAppEvent)) == 1 and intake.lead_id
    lead, = _rows(db, Lead)
    assert lead.status_funil == "NOVO_CONTATO" and lead.person_id == person["id"]

    cid = r.json()["conversations"][0]
    oper = auth("operacional")
    assert client.post(f"{API}/conversations/{cid}/assign", headers=oper).status_code == 200
    rr = client.post(f"{API}/conversations/{cid}/reply", json={"text": "Olá! Vamos agendar."},
                     headers={**oper, "Idempotency-Key": str(uuid.uuid4())})
    assert rr.status_code == 200 and rr.json()["delivery"] == "sent"
    for upto in ("sent", "read"):                      # vários status do mesmo WAMID
        assert client.post(f"{API}/sim/cloud/statuses", json={"upto": upto}, headers=auth()).status_code == 200
    events = _rows(db, WhatsAppEvent)
    assert sorted(e.direction for e in events) == ["in", "out"]
    lead, = _rows(db, Lead)
    assert lead.status_funil == "PRIMEIRA_RESPOSTA" and lead.primeira_resposta_em is not None
    marks = [e.event_type for e in _rows(db, FunnelEvent) if e.lead_id == lead.id]
    assert marks.count("PRIMEIRA_RESPOSTA") == 1 and marks.count("NOVO_CONTATO") == 1
    # Mais status do mesmo WAMID (reentrega) não geram outro marco.
    assert client.post(f"{API}/sim/cloud/statuses", json={"upto": "read"}, headers=auth()).status_code == 200
    assert len(_rows(db, WhatsAppEvent)) == 2
    detail = client.get(f"{API}/conversations/{cid}", headers=oper).json()
    assert detail["messages"][-1]["delivery"]["provider_status"] == "read"


def test_api_cloud_routes_are_admin_simulation_only_and_tenant_scoped(cloud_api, client, auth, monkeypatch):
    ad = cloud_api
    ts = int((datetime.now(timezone.utc) - timedelta(minutes=2)).timestamp())
    p = inbound_payload(SL, wamid(), ts, phone=PHONE, bsuid=BSUID, text="oi")
    assert _post_cloud(client, auth, ad, p, role="operacional").status_code == 403
    body = json.dumps(p).encode()
    bad = client.post(f"{API}/sim/cloud/{SL.phone_number_id}/webhook", content=body,
                      headers={**auth(), "Content-Type": "application/json", "X-Hub-Signature-256": "sha256=" + "0" * 64})
    assert bad.status_code == 403
    assert client.post(f"{API}/sim/cloud/sim-soprolife-wa/webhook", content=body,
                       headers={**auth(), "Content-Type": "application/json",
                                "X-Hub-Signature-256": ad.sign(body)}).status_code == 404
    st = client.get(f"{API}/status", headers=auth()).json()["whatsapp_cloud"]
    assert st["transport"] == "simulated" and st["provider_guarantees"]["idempotency_key"] is False
    assert st["numbers"][0]["display"] == "•••• 0101" and "552100000101" not in json.dumps(st)
    assert client.post(f"{API}/sim/cloud/faults", json={"faults": ["rate_limit"]},
                       headers=auth("gestor")).status_code == 403
    # Etapa não autorizada recusa o Connect inteiro (fail-closed).
    monkeypatch.setattr(get_settings(), "connect_whatsapp_cloud_stage", "official_homologation_1775")
    client.app.state.connect_engine = None
    assert client.get(f"{API}/status", headers=auth()).status_code == 503
    # Produção: tudo 404, como sempre.
    monkeypatch.setattr(get_settings(), "connect_whatsapp_cloud_stage", "simulated")
    monkeypatch.setattr(get_settings(), "env", "prod")
    assert _post_cloud(client, auth, ad, p).status_code == 404


def test_api_template_route_requires_key_owner_and_closed_window(cloud_api, client, auth, monkeypatch):
    ad = cloud_api
    ts = int((datetime.now(timezone.utc) - timedelta(minutes=2)).timestamp())
    r = _post_cloud(client, auth, ad, inbound_payload(SL, wamid(), ts, phone=PHONE, bsuid=BSUID, text="oi"))
    cid = r.json()["conversations"][0]
    oper = auth("operacional")
    client.post(f"{API}/conversations/{cid}/assign", headers=oper)
    body = {"name": "sl_retomar_atendimento", "language": "pt_BR", "params": []}
    assert client.post(f"{API}/conversations/{cid}/template", json=body, headers=oper).status_code == 428
    ok = client.post(f"{API}/conversations/{cid}/template", json=body,
                     headers={**oper, "Idempotency-Key": str(uuid.uuid4())})
    assert ok.status_code == 200 and ok.json()["delivery"] == "sent"
    gestor = client.post(f"{API}/conversations/{cid}/template", json=body,
                         headers={**auth("gestor"), "Idempotency-Key": str(uuid.uuid4())})
    assert gestor.status_code == 409     # não é o responsável pela conversa


def test_address_key_rotation_keeps_reply_possible(backend):
    from app.connect.maintenance import rotate_content_keys
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    ce = build_simulation(SECRET, KEY, clock=clock).with_store(SqlStore(s, tp.cipher("v1")))
    cid, uid = ready(ce, s)
    both = SqlStore(s, tp.cipher("v1", "v2", active="v2"))
    assert rotate_content_keys(both)["addresses"] == 1
    assert {r.key_version for r in s.scalars(select(ConnectChannelAddress))} == {"v2"}
    only_v2 = build_simulation(SECRET, KEY, clock=clock).with_store(SqlStore(s, tp.cipher("v2", active="v2")))
    only_v2.assign("soprolife", cid, uid)
    reply(only_v2, cid, uid)
    assert last(only_v2, cid).state == "sent"
    assert list(only_v2.adapters["whatsapp_cloud"].transport.accepted.values())[-1].recipient == BSUID


def test_status_webhook_arriving_before_the_http_response_is_not_lost(backend):
    """A Meta pode mandar `sent` antes de a resposta HTTP voltar: o envio corre FORA da transação."""
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    template = build_simulation(SECRET, KEY, clock=clock)
    ce = template.with_store(SqlStore(s, tp.cipher()))
    cid, uid = ready(ce, s)
    g = graph(ce)
    original = g.post_json
    seen = {}

    def racing(path, payload, **kw):
        resp = original(path, payload, **kw)
        other = Session()
        try:
            bound = template.with_store(SqlStore(other, tp.cipher()))
            for pnid, body, headers in cloud(ce).simulated_status_webhooks(upto="delivered"):
                t = time.monotonic()
                r = bound.receive("whatsapp", pnid, body, headers, EMPTY)
                seen["waited"] = max(seen.get("waited", 0), time.monotonic() - t)
                # INTEGRATION-04 — no PostgreSQL o portão de transporte segura a conversa: o status é
                # ESTACIONADO na hora (sem esperar) e reaplicado quando o envio é gravado.
                seen["statuses"] = seen.get("statuses", 0) + r.get("statuses", 0) + r.get("parked", 0)
        finally:
            other.close()
        return resp
    g.post_json = racing
    reply(ce, cid, uid)
    s.expire_all()
    d = last(ce, cid)
    assert seen.get("statuses") == 2
    assert d.state == "sent" and d.provider_status == "delivered" and g.requests == 1
    assert seen["waited"] < 2                          # o webhook não espera o transporte terminar


@pytest.mark.parametrize("db_backend", ["sqlite", "postgresql"])
def test_migration_is_additive_reversible_and_refuses_to_drop_evidence(tmp_path, monkeypatch, request, db_backend):
    from alembic import command
    from sqlalchemy import create_engine, inspect
    from tests.test_nfse_migrations import config
    monkeypatch.delenv("M15_DATABASE_URL", raising=False)
    url = (request.getfixturevalue("postgres_url") if db_backend == "postgresql"
           else f"sqlite:///{tmp_path}/cloud.db")
    cfg = config(url)
    command.upgrade(cfg, "c271127obx")
    eng = create_engine(url)
    before = {c["name"] for c in inspect(eng).get_columns("connect_outbox")}
    command.upgrade(cfg, "head")
    command.check(cfg)
    after = {c["name"] for c in inspect(eng).get_columns("connect_outbox")}
    assert after - before == {"provider_status", "provider_status_at", "provider_error", "template_ref", "autonomy"}
    command.downgrade(cfg, "c271127obx")
    assert {c["name"] for c in inspect(eng).get_columns("connect_outbox")} == before
    command.upgrade(cfg, "head")
    with eng.begin() as conn:
        conn.execute(text("INSERT INTO connect_channel_addresses (tenant, channel, account_id, sender_ref, kind, "
                          "key_version, nonce, ciphertext, updated_at, expires_at) VALUES ('soprolife','whatsapp',"
                          "'100000000000001','ref','bsuid','v1',:n,:c,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"),
                     {"n": b"0" * 12, "c": b"x" * 20})
    with pytest.raises(RuntimeError, match="evidência"):
        command.downgrade(cfg, "c271127obx")
    if db_backend == "postgresql":
        with eng.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM pg_constraint WHERE conname = "
                                     "'ck_connect_outbox_provider_status'")).scalar() == 1
            assert conn.execute(text("SELECT count(*) FROM pg_trigger WHERE tgname = "
                                     "'trg_connect_outbox_guard'")).scalar() == 1
    eng.dispose()
