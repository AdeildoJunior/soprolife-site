"""PILOT-FINAL-01 — fluxo integrado do piloto, de ponta a ponta, em ambiente sintético.

canal (webhook oficial assinado) → marca pela conta → triagem/intenção → regras (clínico, opt-out)
→ base aprovada (rascunho) → IA desligada (literal) → confirmação humana → entrega pelo adaptador
→ recibo → transferência para atendente → métricas. Instagram e chat do site; marcas isoladas.
"""
from __future__ import annotations

from datetime import timedelta
import json
import uuid

import pytest

from app.connect import IG_ACCOUNTS, build_simulation
from app.connect.contracts import ConversationState as S, DraftStatus, HandoffReason
from app.connect.engine import ConnectError
from app.connect.meta_channels import ig_inbound, ig_read
from app.connect.store import InMemoryStore
from tests.test_connect_cloud import EMPTY, T0
from tests.test_connect_persistence import KEY, SECRET, Clock

SL_IG, EEG_IG = IG_ACCOUNTS[0][1], IG_ACCOUNTS[1][1]


@pytest.fixture
def ce():
    return build_simulation(SECRET, KEY, clock=Clock(T0), store=InMemoryStore())


def ig_msg(ce, text, mid, igsid="9000000001234", account=SL_IG):
    ms = int((ce.clock() - timedelta(minutes=1)).timestamp() * 1000)
    body = json.dumps(ig_inbound(account, igsid, mid, ms, text=text)).encode()
    return ce.receive("instagram", account, body, {"X-Hub-Signature-256": ce.adapters["instagram_graph"].sign(body)},
                      EMPTY)


def test_instagram_full_journey_with_human_confirmation(ce):
    r = ig_msg(ce, "Qual o preparo para a espirometria?", "aWdfZAG1e2e00000001")
    cid, = r["conversations"]
    c = ce.get("soprolife", cid)
    assert c.tenant == "soprolife" and c.state is S.TRIAGE
    draft = next(d for d in c.drafts if d.status is DraftStatus.PENDING)
    # nada sai sem humano: a conversa não tem entrega enquanto o rascunho só existe
    assert not c.deliveries
    with pytest.raises(ConnectError):
        ce.reply("soprolife", cid, None, "", EMPTY, draft_id=draft.id, reply_key=uuid.uuid4())
    ce.assign("soprolife", cid, "u-atendente")
    ce.reply("soprolife", cid, None, "u-atendente", EMPTY, draft_id=draft.id, reply_key=uuid.uuid4())
    d = ce.get("soprolife", cid).deliveries[-1]
    assert d.state == "sent" and d.author == "u-atendente"
    assert ig_msg_read(ce, d.provider_ref)["statuses"] == 1
    # pergunta clínica ⇒ transferência para atendente com motivo
    ig_msg(ce, "Meu resultado deu 70% do previsto, é grave?", "aWdfZAG1e2e00000002")
    c = ce.get("soprolife", cid)
    assert c.handoff_reason is HandoffReason.CLINICAL
    m = ce.metrics("soprolife")
    assert m["conversations"] == 1 and m["handoffs_by_reason"].get("clinical_question") == 1


def ig_msg_read(ce, mid):
    ms = int(ce.clock().timestamp() * 1000)
    body = json.dumps(ig_read(SL_IG, "9000000001234", mid, ms)).encode()
    return ce.receive("instagram", SL_IG, body, {"X-Hub-Signature-256": ce.adapters["instagram_graph"].sign(body)},
                      EMPTY)


def test_opt_out_blocks_everything(ce):
    r = ig_msg(ce, "Quero saber o valor", "aWdfZAG1e2e00000010", igsid="9000000005555")
    cid, = r["conversations"]
    ig_msg(ce, "parar", "aWdfZAG1e2e00000011", igsid="9000000005555")
    c = ce.get("soprolife", cid)
    assert c.state is S.BLOCKED or c.handoff_reason is HandoffReason.OPT_OUT


def test_brands_are_isolated_across_instagram_accounts(ce):
    a = ig_msg(ce, "Oi", "aWdfZAG1e2e00000020", account=SL_IG)
    b = ig_msg(ce, "Oi", "aWdfZAG1e2e00000021", account=EEG_IG)
    assert ce.get("soprolife", a["conversations"][0]).tenant == "soprolife"
    assert ce.get("eeglife", b["conversations"][0]).tenant == "eeglife"
    with pytest.raises(ConnectError):
        ce.get("soprolife", b["conversations"][0])
    # mesmo IGSID nas duas marcas ⇒ remetentes diferentes (HMAC por conta)
    assert ce.get("soprolife", a["conversations"][0]).sender_ref != ce.get("eeglife", b["conversations"][0]).sender_ref


def test_webchat_journey_reply_reaches_widget(ce):
    web = ce.adapters["webchat"]
    s = web.issue_session("web-soprolife", "https://soprolife.com.br")
    body = json.dumps({"object": "connect.webchat.v1", "account_id": "web-soprolife", "session": s["session"],
                       "events": [{"id": "evt-e2e-0001", "type": "text", "text": "Vocês atendem sábado?",
                                   "timestamp": int(ce.clock().timestamp())}]}).encode()
    r = ce.receive("webchat", "web-soprolife", body,
                   {"Origin": "https://soprolife.com.br", "X-Connect-Session": s["token"]}, EMPTY)
    cid, = r["conversations"]
    ce.assign("soprolife", cid, "u-atendente")
    ce.reply("soprolife", cid, "Atendemos de segunda a sexta.", "u-atendente", EMPTY, reply_key=uuid.uuid4())
    assert [m["text"] for m in ce.webchat_mailbox("web-soprolife", web.authorize_pull("web-soprolife", s["token"], "https://soprolife.com.br"))] == [
        "Atendemos de segunda a sexta."]
