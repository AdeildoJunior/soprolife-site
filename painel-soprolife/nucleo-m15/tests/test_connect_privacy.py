"""CONNECT-PRIVACY-ONBOARDING — primeiro atendimento com política e Central de Privacidade.
Tudo SINTÉTICO: remetentes `sim-*`, referências HMAC, nenhum telefone real."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from app.config import get_settings
from app.connect import privacy as pv
from tests.test_connect import enabled  # noqa: F401

BASE = "/api/v1/connect/privacy"
REF = "ab" * 16


@pytest.fixture
def cat():
    return pv.PolicyCatalog.load()


@pytest.fixture
def ob(cat):
    return pv.Onboarding(cat, pv.MemoryLedger())


def ver(cat, tenant="soprolife"):
    return cat.current(tenant).version


def go(ob, *inputs, ref=REF, tenant="soprolife", channel="whatsapp", **kw):
    out = None
    for i in inputs:
        inb = pv.Inbound(button_id=i) if i.startswith("prv|") else pv.Inbound(text=i)
        out = ob.handle(tenant, channel, ref, inb, **kw)
    return out


def full(ob, cat, ref=REF, role="titular", answers=("concedido", "recusado", "recusado"), **kw):
    v = ver(cat, kw.get("tenant", "soprolife"))
    steps = [f"prv|welcome|ciente|{v}", f"prv|perfil|{role}|{v}"]
    purposes = pv.OPTIONAL if role == "titular" else ("lembretes",)
    steps += [f"prv|{p}|{a}|1" for p, a in zip(purposes, answers)]
    return go(ob, *steps, ref=ref, **kw)


# ------------------------------------------------------------------ primeiro atendimento

def test_first_message_is_held_and_answered_with_policy_and_three_buttons(ob):
    out = go(ob, "Oi, quero agendar espirometria")
    assert out.step == "welcome" and out.held_message and not out.automation_allowed
    assert out.recorded == []      # escrever não é aceitar
    payload = pv.render(out.prompts[0], "whatsapp")
    buttons = payload["interactive"]["action"]["buttons"]
    assert payload["interactive"]["type"] == "button" and len(buttons) == 3
    assert all(len(b["reply"]["title"]) <= 20 for b in buttons)
    assert "não faz diagnóstico" in out.prompts[0].text


def test_ack_then_separate_purposes_each_with_its_own_answer(ob, cat):
    out = full(ob, cat)
    assert out.step == "pronto" and out.automation_allowed
    snap = pv.snapshot(ob.ledger.events("soprolife", REF), cat.current("soprolife"))
    assert snap.ack == "ciente"
    assert pv.allows(snap, "lembretes") == (True, "consentimento_vigente")
    assert pv.allows(snap, "marketing")[0] is False
    assert pv.allows(snap, "aprendizado_ia")[0] is False


def test_policy_ack_is_not_consent_for_anything_optional(ob, cat):
    go(ob, f"prv|welcome|ciente|{ver(cat)}")
    snap = pv.snapshot(ob.ledger.events("soprolife", REF), cat.current("soprolife"))
    for p in pv.OPTIONAL:
        assert pv.allows(snap, p) == (False, "consentimento_pendente")


def test_refusing_policy_keeps_human_care_and_turns_automation_off(ob, cat):
    out = go(ob, f"prv|welcome|nao_concorda|{ver(cat)}")
    assert out.handoff and not out.automation_allowed
    snap = pv.snapshot(ob.ledger.events("soprolife", REF), cat.current("soprolife"))
    assert pv.allows(snap, "atendimento_humano")[0] is True
    assert pv.allows(snap, "automacao") == (False, "ciencia_nao_concorda")
    # nenhuma pergunta opcional é feita depois da recusa
    assert go(ob, "olá").prompts == []


def test_view_full_policy_then_accept(ob, cat):
    out = go(ob, f"prv|welcome|politica|{ver(cat)}")
    assert "Seus direitos" in out.prompts[0].text and out.recorded == []
    assert go(ob, "concordo").step == "perfil"


def test_human_handoff_any_time_by_button_or_word(ob, cat):
    assert go(ob, "atendente").handoff
    other = "cd" * 16
    full(ob, cat, ref=other)
    out = go(ob, f"prv|menu|atendente|{ver(cat)}", ref=other)
    assert out.handoff and "atendimento:humano_solicitado" in out.recorded


def test_menu_lists_choices_and_revocation_is_a_new_event(ob, cat):
    full(ob, cat)
    menu = go(ob, "PRIVACIDADE").prompts[0]
    assert any(o.id == "prv|lembretes|revogado|1" for o in menu.options)
    assert pv.render(menu, "whatsapp")["interactive"]["type"] == "list"   # >3 opções vira lista
    go(ob, "prv|lembretes|revogado|1")
    events = ob.ledger.events("soprolife", REF)
    assert [e.decision for e in events if e.purpose == "lembretes"] == ["concedido", "revogado"]
    snap = pv.snapshot(events, ob.catalog.current("soprolife"))
    assert pv.allows(snap, "lembretes") == (False, "consentimento_revogado")


def test_sair_revokes_reminders_and_marketing_but_not_care(ob, cat):
    full(ob, cat, answers=("concedido", "concedido", "concedido"))
    out = go(ob, "SAIR")
    assert set(out.recorded) == {"lembretes:revogado", "marketing:revogado"}
    snap = pv.snapshot(ob.ledger.events("soprolife", REF), cat.current("soprolife"))
    assert pv.allows(snap, "aprendizado_ia")[0] is True     # finalidade separada
    assert pv.allows(snap, "atendimento_humano")[0] is True


# ------------------------------------------------------------------ versionamento

def test_new_policy_version_reopens_onboarding_and_old_buttons_are_stale(ob, cat):
    full(ob, cat, answers=("concedido", "concedido", "concedido"))
    old = cat.current("soprolife")
    new = replace(old, version="2027-01-10.v2", purposes={**old.purposes, "marketing": {"version": "2", "basis": "consentimento"}})
    ob.catalog = cat2 = pv.PolicyCatalog([old, new, cat.current("eeglife")])
    out = go(ob, "oi")
    assert out.step == "welcome" and "Atualizamos" in out.prompts[0].text
    stale = go(ob, f"prv|welcome|ciente|{old.version}")
    assert stale.recorded == [] and "versão anterior" in stale.prompts[0].text
    go(ob, f"prv|welcome|ciente|{new.version}")
    snap = pv.snapshot(ob.ledger.events("soprolife", REF), cat2.current("soprolife"))
    assert snap.purposes["marketing"]["status"] == "reconsentir"
    assert pv.allows(snap, "marketing") == (False, "consentimento_reconsentir")
    assert pv.allows(snap, "lembretes")[0] is True          # finalidade sem mudança segue válida
    assert go(ob, "prv|marketing|concedido|1").recorded == []   # botão da versão 1 não vale
    assert go(ob, "prv|marketing|concedido|2").recorded == ["marketing:concedido"]


def test_activation_gate_requires_approved_policy(cat):
    with pytest.raises(pv.PrivacyError, match="policy_not_approved"):
        cat.assert_activatable("soprolife")
    ok = replace(cat.current("soprolife"), status="aprovada", approved_by="juridico", policy_url="https://x.example/p")
    pv.PolicyCatalog([ok]).assert_activatable("soprolife")


# ------------------------------------------------------------------ menores e telefone compartilhado

def test_guardian_flow_never_offers_marketing_or_ai(ob, cat):
    out = full(ob, cat, role="responsavel", answers=("concedido",))
    assert out.step == "pronto"
    snap = pv.snapshot(ob.ledger.events("soprolife", REF), cat.current("soprolife"))
    assert snap.minor and snap.role == "responsavel"
    assert pv.allows(snap, "lembretes")[0] is True
    assert pv.allows(snap, "marketing") == (False, "menor_de_idade")
    assert go(ob, "prv|marketing|concedido|1").recorded == []
    menu = go(ob, "privacidade").prompts[0]
    assert not any("novidades" in o.title or "IA" in o.title for o in menu.options)
    evs = ob.ledger.events("soprolife", REF)
    after = evs[[e.purpose for e in evs].index("perfil"):]
    assert all(e.actor == "responsavel" and e.minor for e in after)


def test_minor_hint_from_registry_blocks_even_if_titular(ob, cat):
    out = full(ob, cat, answers=("concedido",), minor_hint=True)
    assert out.step == "pronto"
    snap = pv.snapshot(ob.ledger.events("soprolife", REF), cat.current("soprolife"), minor_hint=True)
    assert pv.allows(snap, "aprendizado_ia") == (False, "menor_de_idade")


def test_shared_phone_needs_human_link_for_marketing_and_ai(ob, cat):
    full(ob, cat, answers=("concedido", "concedido", "concedido"), shared_hint=True)
    center = pv.PrivacyCenter(cat, ob.ledger)
    snap = pv.snapshot(ob.ledger.events("soprolife", REF), cat.current("soprolife"))
    assert snap.shared_contact
    assert pv.allows(snap, "marketing") == (False, "contato_compartilhado_sem_vinculo")
    assert pv.allows(snap, "lembretes")[0] is True
    center.link_person("soprolife", REF, "p" * 36, user_id="u1", minor=False)
    snap = pv.snapshot(ob.ledger.events("soprolife", REF), cat.current("soprolife"))
    assert pv.allows(snap, "marketing")[0] is True


# ------------------------------------------------------------------ canais e segurança

@pytest.mark.parametrize("channel", ["whatsapp", "instagram", "webchat"])
def test_every_prompt_renders_in_every_channel(ob, cat, channel):
    p = cat.current("soprolife")
    snap = pv.snapshot([], p)
    for prompt in (ob.welcome(p), ob.full_policy(p), ob.role(p), ob.menu(p, snap),
                   *(ob.question(p, x) for x in pv.OPTIONAL)):
        out = pv.render(prompt, channel)
        if channel == "instagram":
            assert len(out["text"]) <= 1000 and all(len(q["title"]) <= 20 for q in out.get("quick_replies", []))
        if channel == "webchat":
            assert all(b["id"].startswith("prv|") for b in out["buttons"])


def test_forged_or_malformed_buttons_record_nothing(ob, cat):
    v = ver(cat)
    for bad in ("prv|welcome|ciente", f"prv|welcome|admin|{v}", "prv|lembretes|concedido|1;drop",
                f"prv|perfil|ciente|{v}", "x|welcome|ciente|" + v, "prv|marketing|revogado|1\n"):
        assert go(ob, bad).recorded == []
    assert ob.ledger.events("soprolife", REF) == []


def test_ledger_rejects_raw_phone_and_staff_grant(cat):
    led = pv.MemoryLedger()
    with pytest.raises(pv.PrivacyError, match="subject_ref_invalid"):
        led.append(pv.Event("soprolife", "+5521999990000", "whatsapp", "marketing", "concedido", "titular", "v"))
    with pytest.raises(pv.PrivacyError, match="staff_cannot_grant"):
        led.append(pv.Event("soprolife", REF, "whatsapp", "marketing", "concedido", "equipe", "v"))


def test_staff_records_revocation_with_reason_and_cannot_grant(ob, cat):
    full(ob, cat, answers=("concedido", "concedido", "concedido"))
    center = pv.PrivacyCenter(cat, ob.ledger)
    out = center.staff_record("soprolife", REF, "aprendizado_ia", "revogado", user_id="u1",
                              reason="pedido_por_telefone")
    assert out["gates"]["aprendizado_ia"] == {"allowed": False, "reason": "consentimento_revogado"}
    assert out["history"][-1]["actor"] == "equipe" and out["history"][-1]["staff"] is True
    with pytest.raises(pv.PrivacyError):
        center.staff_record("soprolife", REF, "marketing", "concedido", user_id="u1", reason="outro")


def test_overview_has_no_phone_name_or_content(ob, cat):
    go(ob, "Meu nome é Fulano, telefone 21 99999-0000")
    full(ob, cat, ref="cd" * 16)
    ov = pv.PrivacyCenter(cat, ob.ledger).overview("soprolife")
    blob = repr(ov)
    assert "Fulano" not in blob and "99999" not in blob
    assert ov["counts"]["total"] == 1      # quem só escreveu não entra no livro
    assert ov["policy"]["approved"] is False


def test_tenants_are_isolated(ob, cat):
    full(ob, cat)
    assert ob.ledger.events("eeglife", REF) == []
    assert go(ob, "oi", tenant="eeglife").step == "welcome"


# ------------------------------------------------------------------ API (SQLite, livro SQL)

def lab(client, auth, role="admin", **body):
    return client.post(f"{BASE}/lab/message", json={"sender": "sim-ana", **body}, headers=auth(role))


def test_router_absent_when_connect_disabled(client, auth):
    assert get_settings().connect_enabled is False
    assert client.get(f"{BASE}/overview", headers=auth()).status_code == 404


def test_api_lab_flow_center_and_rbac(enabled, client, auth):  # noqa: F811
    r = lab(client, auth, text="oi")
    assert r.status_code == 200 and r.json()["step"] == "welcome" and r.json()["simulated"]
    v = client.get(f"{BASE}/policies", headers=auth("operacional")).json()["version"]
    lab(client, auth, button_id=f"prv|welcome|ciente|{v}")
    lab(client, auth, button_id=f"prv|perfil|titular|{v}")
    for p in pv.OPTIONAL:
        last = lab(client, auth, channel="whatsapp", button_id=f"prv|{p}|concedido|1")
    assert last.json()["automation_allowed"] is True
    ref = last.json()["ref"]
    assert lab(client, auth, role="operacional", text="oi").status_code == 403   # laboratório = admin
    ov = client.get(f"{BASE}/overview", headers=auth("operacional")).json()
    assert ov["counts"]["ciente"] == 1 and ov["purposes"]["marketing"]["concedido"] == 1
    r = client.post(f"{BASE}/subjects/{ref}/record", headers=auth("operacional"),
                    json={"purpose": "marketing", "decision": "revogado", "reason": "pedido_por_telefone"})
    assert r.status_code == 200 and r.json()["gates"]["marketing"]["allowed"] is False
    bad = client.post(f"{BASE}/subjects/{ref}/record", headers=auth("operacional"),
                      json={"purpose": "marketing", "decision": "concedido", "reason": "outro"})
    assert bad.status_code == 422
    assert client.get(f"{BASE}/subjects/{ref}", headers=auth("leitura")).status_code == 403
    assert client.get(f"{BASE}/overview?tenant=eeglife", headers=auth("operacional")).status_code == 403
    assert client.get(f"{BASE}/subjects/{'0' * 32}", headers=auth()).status_code == 404
    link = client.post(f"{BASE}/subjects/{ref}/link", headers=auth("operacional"),
                       json={"person_id": "x" * 36})
    assert link.status_code == 403                                             # vínculo = gestor
    assert client.post(f"{BASE}/subjects/{ref}/link", headers=auth("gestor"),
                       json={"person_id": "x" * 36}).status_code == 404       # cadastro inexistente


def test_api_instagram_and_webchat_payloads(enabled, client, auth):  # noqa: F811
    ig = lab(client, auth, channel="instagram", sender="sim-ig-1", text="oi").json()
    assert "quick_replies" in ig["messages"][0]["payload"]
    web = lab(client, auth, channel="webchat", sender="sim-web-1", text="oi").json()
    assert len(web["messages"][0]["payload"]["buttons"]) == 3
    assert ig["ref"] != web["ref"]


def test_sql_ledger_is_append_only_in_code(enabled, client, auth, db):  # noqa: F811
    lab(client, auth, text="atendente")
    led = pv.SqlLedger(db)
    assert not hasattr(led, "update") and not hasattr(led, "delete")
    refs = led.subjects("soprolife")
    assert len(refs) == 1 and led.events("soprolife", refs[0])[0].decision == "humano_solicitado"


def test_refused_in_prod():
    with pytest.raises(pv.PrivacyError, match="refused_in_prod"):
        pv.SqlLedger.setup(None, env="prod")
