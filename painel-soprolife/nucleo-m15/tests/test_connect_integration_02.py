"""CONNECT-INTEGRATION-02 — 05-D (LLM) × 07-A (comercial) × 08-A/08-B (Direct e chat).

Só dados sintéticos e transporte simulado. Cobre o que a integração acrescenta
ou precisa provar junto:
- LLM nos canais novos (Direct), com base e consumo isolados por marca;
- pendência da 05-C-AUD: base arquivada sem substituta e concorrência editorial;
- orçamento LLM sob concorrência (reserva atômica);
- agendamentos concorrentes na mesma conversa;
- provedores reais, histórico, disparos e produção seguem bloqueados.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
import threading

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.connect.intelligence import OPERATIONAL_TEMPLATES, Brain, IntelError
from app.connect.learning import Learning
from app.connect.llm import BUDGET_ROW, Budget
from app.models import SopranaArticleVersion, SopranaLLMUsage, SpirometryExam
from app.security import user_effective_roles
from tests.test_connect_commercial_lab import BASE, command, conversation, direct, lab  # noqa: F401
from tests.test_connect import enabled  # noqa: F401
from tests.test_connect_persistence import Clock, backend, pg, pg_engine  # noqa: F401
from tests.test_soprana_learning import FONTE, T0, priced, publish_article, team

APP = Path(__file__).resolve().parents[1] / "app"


# ------------------------------------------------------------------ pendência 05-C-AUD: base retirada

def test_archived_base_without_replacement_is_withdrawn_not_reused(backend):
    _, _, Session_ = backend
    s = Session_()
    clock = Clock(T0)
    author, reviewer, _, _ = team(s)
    aid = priced(s, author, reviewer, clock=clock)
    learn = Learning(s, clock=clock)
    p = learn.propose("soprolife", {"origin": "manual", "attest_institutional": True, "origin_ref": "kb:valores@1", "title": "Valores",
                                    "body": OPERATIONAL_TEMPLATES["precos"]["valor_equipe"]}, author.id)
    v1 = s.scalar(select(SopranaArticleVersion).where(SopranaArticleVersion.article_id == aid))
    Brain(s, clock=clock).archive("soprolife", v1.id, reviewer.id)      # retirada SEM substituta
    s.commit()
    # Antes: `published or versions[-1]` devolvia a própria v1 arquivada e a comparação passava.
    with pytest.raises(IntelError, match="soprana_proposal_base_withdrawn"):
        learn.review("soprolife", p["id"], "approved", reviewer.id, user_effective_roles(reviewer))
    with pytest.raises(IntelError, match="soprana_proposal_base_not_published"):
        learn.propose("soprolife", {"origin": "manual", "attest_institutional": True, "article_id": aid, "title": "Valores",
                                    "body": OPERATIONAL_TEMPLATES["precos"]["valor_equipe"]}, author.id)


def _review_in_thread(engine, proposal_id, reviewer_id, roles, barrier, **kw):
    with Session(engine) as s:
        barrier.wait()
        try:
            out = Learning(s).review("soprolife", proposal_id, "approved", reviewer_id, roles, **kw)
            s.commit()
            return ("ok", out["resulting_version_id"])
        except IntelError as exc:
            s.rollback()
            return ("refused", exc.code)


def test_concurrent_editorial_decisions_serialize_on_the_article(pg):
    engine, Sessions = pg
    s = Sessions()
    author, reviewer, _, _ = team(s)
    aid = priced(s, author, reviewer)
    roles = user_effective_roles(reviewer)
    learn = Learning(s)
    body = OPERATIONAL_TEMPLATES["precos"]["valor_equipe"]
    a = learn.propose("soprolife", {"origin": "manual", "attest_institutional": True, "origin_ref": "kb:valores@1", "title": "Valores dos exames",
                                    "body": body}, author.id)
    b = learn.propose("soprolife", {"origin": "manual", "attest_institutional": True, "origin_ref": "kb:valores@1", "title": "Valores",
                                    "body": body}, author.id)
    s.commit()
    barrier = threading.Barrier(2)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda pid: _review_in_thread(engine, pid, reviewer.id, roles, barrier), (a["id"], b["id"])))
    assert sorted(r[0] for r in results) == ["ok", "refused"]
    assert [r[1] for r in results if r[0] == "refused"] == ["soprana_review_already_open"]   # nunca conflito de banco
    with Session(engine) as fresh:
        versions = fresh.scalars(select(SopranaArticleVersion.version).where(
            SopranaArticleVersion.article_id == aid)).all()
        assert sorted(versions) == [1, 2]


def test_concurrent_archive_and_review_never_build_on_a_withdrawn_base(pg):
    engine, Sessions = pg
    s = Sessions()
    author, reviewer, _, _ = team(s)
    aid = priced(s, author, reviewer)
    p = Learning(s).propose("soprolife", {"origin": "manual", "attest_institutional": True, "origin_ref": "kb:valores@1", "title": "Valores",
                                          "body": OPERATIONAL_TEMPLATES["precos"]["valor_equipe"]}, author.id)
    v1 = s.scalar(select(SopranaArticleVersion.id).where(SopranaArticleVersion.article_id == aid))
    s.commit()
    barrier = threading.Barrier(2)

    def archive():
        with Session(engine) as t:
            barrier.wait()
            Brain(t).archive("soprolife", v1, reviewer.id)
            t.commit()
            return ("archived", None)

    with ThreadPoolExecutor(2) as pool:
        f1 = pool.submit(archive)
        f2 = pool.submit(_review_in_thread, engine, p["id"], reviewer.id, user_effective_roles(reviewer), barrier)
        outcomes = [f1.result(), f2.result()]
    review = outcomes[1]
    # Serializado pelo artigo: ou a revisão viu a base viva (v2 aprovada, depois v1 arquivada),
    # ou viu a base retirada e recusou. Nunca as duas coisas misturadas.
    assert review in (("refused", "soprana_proposal_base_withdrawn"),) or review[0] == "ok"
    with Session(engine) as fresh:
        rows = {v.version: v.state for v in fresh.scalars(select(SopranaArticleVersion).where(
            SopranaArticleVersion.article_id == aid))}
    assert rows[1] == "archived" and (rows == {1: "archived"} if review[0] == "refused" else rows[2] == "approved")


# ------------------------------------------------------------------ orçamento LLM concorrente

def test_llm_budget_reservation_is_atomic_under_concurrency(pg):
    engine, _ = pg
    day = date(2026, 11, 28)
    barrier = threading.Barrier(10)

    def worker(_):
        with Session(engine) as s:
            barrier.wait()
            ok = Budget(s, daily=500).reserve("soprolife", day, 100)
            s.commit()
            return ok

    with ThreadPoolExecutor(10) as pool:
        granted = list(pool.map(worker, range(10)))
    assert granted.count(True) == 5                               # exatamente o limite, nunca acima
    with Session(engine) as s:
        assert Budget(s, 500).used("soprolife", day) == 500
        assert Budget(s, 500).used("eeglife", day) == 0             # isolado por marca
        Budget(s, 500).adjust("soprolife", day, -100)               # devolução (falha antes do consumo)
        s.commit()
        assert Budget(s, 500).used("soprolife", day) == 400
        assert s.get(SopranaLLMUsage, ("soprolife", day, BUDGET_ROW)) is not None


# ------------------------------------------------------------------ LLM nos canais novos (Direct), por marca

def test_direct_message_gets_grounded_assisted_draft_isolated_by_brand(lab, monkeypatch):
    from app.config import get_settings
    database, inbox, api, operator, admin, patient, clock, _ = lab
    with Session(database) as db:
        author, reviewer, medico, _ = team(db)
        priced(db, author, reviewer)
        publish_article(db, author, medico, "faq", "eeg-cabelo", "Cabelo no EEG", "Para o EEG, os cabelos devem "
                        "estar limpos e secos; a equipe confirma os detalhes.", ["cabelo", "eeg"], tenant="eeglife")
    s = get_settings()
    monkeypatch.setattr(s, "connect_soprana_kb_source", "published")
    monkeypatch.setattr(s, "connect_soprana_llm_provider", "mock")
    direct(inbox, clock, "soprolife", content="Quanto custa a espirometria em casa?")
    rows = inbox.get(BASE + "/inbox", headers=admin, params={"tenant": "soprolife", "channel": "instagram"}).json()
    cid = rows["itens"][0]["id"]
    d = inbox.get(BASE + f"/conversations/{cid}", headers=admin, params={"tenant": "soprolife"}).json()["drafts"][-1]
    assert d["assisted"] == "mock" and "R$ 220,00" in d["text"] and d["status"] == "pending_approval"
    direct(inbox, clock, "eeglife", content="Quanto custa a espirometria em casa?")
    rows = inbox.get(BASE + "/inbox", headers=admin, params={"tenant": "eeglife", "channel": "instagram"}).json()
    eid = rows["itens"][0]["id"]
    drafts = inbox.get(BASE + f"/conversations/{eid}", headers=admin, params={"tenant": "eeglife"}).json()["drafts"]
    assert all("R$ 220" not in (x["text"] or "") for x in drafts)    # base da SoproLife nunca na EEGLife
    with Session(database) as db:
        assert db.scalar(select(func.coalesce(func.sum(SopranaLLMUsage.requests), 0)).where(
            SopranaLLMUsage.tenant == "eeglife", SopranaLLMUsage.provider == "mock")) == 0


# ------------------------------------------------------------------ agendamentos concorrentes

def test_concurrent_schedules_on_one_conversation_create_one_reservation(lab):
    database, inbox, api, operator, admin, patient, clock, _ = lab
    direct(inbox, clock, "soprolife")
    path, cid = conversation(inbox, "soprolife", operator, "instagram")
    command(api, path, operator, "confirm", person_id=patient)
    command(api, path, operator, "open_lead", unit="barra")
    days = [clock[0] + timedelta(days=n) for n in (1, 2)]

    def schedule(when):
        r = api.post(path + "/commands", headers=operator,
                     json={"key": str(__import__("uuid").uuid4()), "action": "schedule", "when": when.isoformat()})
        return r.status_code

    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(schedule, days))
    assert codes == [200, 409]
    with Session(database) as db:
        person_exams = db.scalar(select(func.count()).select_from(SpirometryExam).where(
            SpirometryExam.person_id == patient, SpirometryExam.status.in_(("Agendado", "Aguardando", "Remarcado"))))
        assert person_exams == 1


# ------------------------------------------------------------------ bloqueios mantidos

def test_real_providers_history_dispatch_and_production_stay_blocked(monkeypatch):
    from app.config import Settings, get_settings
    from app.connect.activation import AUTHORIZED_UP_TO
    from app.connect.llm import LLM_AUTHORIZED
    assert LLM_AUTHORIZED == frozenset({"mock"}) and AUTHORIZED_UP_TO == "meta_test_number"
    s = get_settings()
    assert (s.connect_enabled, s.connect_omnichannel_lab, s.connect_soprana_llm_provider) == (False, False, "off")
    with pytest.raises(ValueError):                                   # laboratório omnicanal recusa prod
        Settings(env="prod", connect_omnichannel_lab=True)
    for path in APP.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        # history_import.py (extrator supervisionado) entrega ao history_lab por desenho; ele
        # recusa prod e nenhum outro módulo do app o importa (verificado logo abaixo).
        if path.name not in {"history_lab.py", "history_import.py"}:
            assert "history_lab" not in text and "connect_lab_" not in text, path
            assert "history_import" not in text.replace("coexistence_history_import_not_authorized", ""), path
        if "commercial_lab" in str(path):
            assert "BackgroundScheduler" not in text and "while True" not in text, path   # sem disparo periódico
