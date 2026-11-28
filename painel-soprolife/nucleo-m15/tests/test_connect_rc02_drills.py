"""CONNECT-RC-02 — ensaios operacionais em ambiente DESCARTÁVEL (PostgreSQL de teste).

Cada ensaio segue o runbook (`docs/CONNECT_RUNBOOK_RC.md`) e confere o que o monitoramento
mostra em cada passo. Transporte só simulado; dados sintéticos.

1. Desligamento emergencial em degraus (D0: `inbound_only` → `paused` → reabrir) com
   CONTINUIDADE HUMANA: a entrada segue, o atendente assume e responde, a resposta espera na
   fila e sai uma única vez ao reabrir; com `paused` a entrada é recusada (reentrega depois).
2. Recuperação de filas: despachante parado acumula entregas (alerta), um processo cai depois
   do aceite (lease vencido), o despachante volta e drena tudo sem duplicar.
3. D1 por flag: com o Connect desligado tudo responde 404 e nada se perde; ao religar, os
   dados continuam lá.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from app.config import get_settings
from app.connect.channel_controls import ChannelControls
from app.connect.engine import OUTBOX_LEASE, ConnectEngine, ConnectError
from app.connect.monitoring import DEFAULTS, collect_core, evaluate
from tests import test_connect_cloud as cloud_test
from tests import test_connect_persistence as tp
from tests.test_connect import BASE, api_post, enabled, payload  # noqa: F401
from tests.test_connect_persistence import KEY, Clock, pg, pg_engine  # noqa: F401
from tests.test_connect_rc_security import ACCOUNT

T0 = cloud_test.T0


def codes(data):
    return {a.code for a in evaluate(data, limits=dict(DEFAULTS))}


def three_phones():
    return ["+552100009401", "+552100009402", "+552100009403"]


def open_conversations(engine, db, n=3):
    """n conversas Cloud distintas, assumidas pelo MESMO atendente sintético."""
    uid, = tp.users(db, 1)
    out = []
    for phone in three_phones()[:n]:
        cid, = cloud_test.inbound(engine, phone=phone, bsuid=None)["conversations"]
        engine.assign("soprolife", cid, uid)
        out.append(cid)
    return out, uid


def test_drill_emergency_shutdown_ladder_keeps_human_continuity(pg):
    database, sessions = pg
    clock = Clock(T0)
    engine = cloud_test.engine_sql(sessions(), clock)
    engine.channel_controls = control = ChannelControls(database, KEY)
    with database.begin() as conn:
        control.set_mode(conn, ACCOUNT, "active")
    cids, uid = open_conversations(engine, sessions())
    graph = cloud_test.graph(engine)

    # D0a — só entrada: respostas ficam na fila; entrada e atendimento humano seguem.
    with database.begin() as conn:
        control.set_mode(conn, ACCOUNT, "inbound_only")
    queued = [cloud_test.reply(engine, cid, uid) for cid in cids]
    assert graph.requests == 0
    assert [engine.delivery("soprolife", c, m.id).state for c, m in zip(cids, queued)] == ["queued"] * 3
    again = cloud_test.inbound(engine, phone=three_phones()[0], bsuid=None, text_="Ainda estou aguardando")
    assert again["processed"] == 1                                         # a entrada continua
    data = collect_core(sessions(), now=clock.at)
    assert data["tenants"]["soprolife"]["channels"]["whatsapp"] == {"inbound_only": 1}
    assert "channel_inbound_only" in codes(data)

    # D0b — pausa total: callbacks recusados (o provedor reentrega), atendente ainda lê e assume.
    with database.begin() as conn:
        control.set_mode(conn, ACCOUNT, "paused")
    with pytest.raises(ConnectError, match="connect_channel_paused"):
        cloud_test.inbound(engine, phone=three_phones()[1], bsuid=None)
    assert engine.get("soprolife", cids[1]).assigned_to == uid
    clock.at += timedelta(minutes=5)
    engine.dispatch_due(cloud_test.EMPTY)
    assert graph.requests == 0                                             # nada saiu pausado
    assert "channel_paused" in codes(collect_core(sessions(), now=clock.at))

    # Reabrir: cada resposta sai UMA vez, sem reenvio do que já estava na fila.
    with database.begin() as conn:
        control.set_mode(conn, ACCOUNT, "active")
    clock.at += timedelta(minutes=2)
    engine.dispatch_due(cloud_test.EMPTY)
    assert [engine.delivery("soprolife", c, m.id).state for c, m in zip(cids, queued)] == ["sent"] * 3
    assert graph.requests == 3
    engine.dispatch_due(cloud_test.EMPTY)
    assert graph.requests == 3
    after = codes(collect_core(sessions(), now=clock.at))
    assert not after & {"channel_paused", "channel_inbound_only", "outbox_stalled", "outbox_failed"}


def test_drill_queue_recovery_after_worker_stop_and_crash(pg, monkeypatch):
    database, sessions = pg
    clock = Clock(T0)
    engine = cloud_test.engine_sql(sessions(), clock)
    cids, uid = open_conversations(engine, sessions())
    graph = cloud_test.graph(engine)
    # Despachante parado: as respostas são gravadas, mas a 1ª tentativa falha de forma transitória
    # e nenhum ciclo roda depois disso.
    graph.inject_faults(["service_unavailable"] * 3)
    msgs = [cloud_test.reply(engine, cid, uid) for cid in cids]
    assert [engine.delivery("soprolife", c, m.id).state for c, m in zip(cids, msgs)] == ["retry_wait"] * 3
    clock.at += timedelta(minutes=15)
    data = collect_core(sessions(), now=clock.at)
    assert "outbox_stalled" in codes(data)
    assert data["tenants"]["soprolife"]["outbox"]["oldest_due_s"] >= 600

    # Um processo cai DEPOIS do aceite e antes de gravar (lease vence).
    real_settle = ConnectEngine._settle
    crashed = {"n": 0}

    def crash_once(self, tx, *a, **k):
        if not crashed["n"]:
            crashed["n"] += 1
            raise RuntimeError("synthetic_process_crash")
        return real_settle(self, tx, *a, **k)
    monkeypatch.setattr(ConnectEngine, "_settle", crash_once)
    engine.dispatch_due(cloud_test.EMPTY)
    monkeypatch.setattr(ConnectEngine, "_settle", real_settle)
    clock.at += OUTBOX_LEASE + timedelta(seconds=5)
    requests_after_crash = graph.requests
    assert crashed["n"] == 1
    assert "outbox_lease_expired" in codes(collect_core(sessions(), now=clock.at))

    # O despachante volta: drena o que faltava. A entrega interrompida NÃO é reenviada: a Graph não
    # tem consulta por chave, então fica incerta para decisão humana (alerta crítico).
    for _ in range(6):
        engine.dispatch_due(cloud_test.EMPTY)
        clock.at += timedelta(minutes=5)
    final = [engine.delivery("soprolife", c, m.id) for c, m in zip(cids, msgs)]
    assert sorted(d.state for d in final) == ["sent", "sent", "uncertain"], [(d.state, d.last_error) for d in final]
    assert graph.requests == requests_after_crash                         # nenhum POST a mais
    stuck = next(d for d in final if d.state == "uncertain")
    data = collect_core(sessions(), now=clock.at)
    assert data["tenants"]["soprolife"]["outbox"]["needs_human"] == 1
    assert "outbox_uncertain" in codes(data)
    # Continuidade humana: o atendente decide (confere no app Business e cancela no Connect).
    cid = next(c for c, m in zip(cids, msgs) if engine.delivery("soprolife", c, m.id).id == stuck.id)
    engine.cancel_delivery("soprolife", cid, stuck.id, uid)
    left = codes(collect_core(sessions(), now=clock.at))
    assert not left & {"outbox_stalled", "outbox_lease_expired", "outbox_failed", "outbox_uncertain"}


def test_drill_d1_flag_off_answers_404_and_keeps_data(enabled, client, auth, monkeypatch):  # noqa: F811
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    r = api_post(client, auth, "sim-soprolife-wa", payload("sim-soprolife-wa", "+552100009409", "Olá, ensaio D1",
                                                           ext="d1-1", stamp=now))
    assert r.status_code == 200
    before = client.get(BASE + "/inbox", headers=auth("operacional")).json()["itens"]
    assert len(before) == 1
    # Em produção o segredo de sessão é fixo no m15.env; no teste, fixar o atual para o token
    # continuar válido entre as releituras da configuração.
    monkeypatch.setenv("M15_AUTH_SECRET", get_settings().resolved_auth_secret())
    monkeypatch.setenv("M15_CONNECT_ENABLED", "false")
    get_settings.cache_clear()
    for path in ("/inbox", "/monitoring", "/monitoring/drills"):
        assert client.get(BASE + path, headers=auth("admin")).status_code == 404, path
    assert api_post(client, auth, "sim-soprolife-wa", payload("sim-soprolife-wa", "+552100009409", "x", ext="d1-2",
                                                              stamp=now)).status_code == 404
    monkeypatch.setenv("M15_CONNECT_ENABLED", "true")
    get_settings.cache_clear()
    resp = client.get(BASE + "/inbox", headers=auth("operacional"))
    assert resp.status_code == 200, (resp.status_code, resp.text[:200])
    after = resp.json()["itens"]
    assert [i["id"] for i in after] == [i["id"] for i in before]
