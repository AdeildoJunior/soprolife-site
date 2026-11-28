"""Carga sintética do Connect em PostgreSQL descartável, com sessões independentes."""
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.connect.engine import ConnectError
from app.models import ConnectEventReceipt, ConnectOutbox
from tests import test_connect_cloud as cloud
from tests.test_connect_persistence import Clock, pg, pg_engine, users  # noqa: F401


def test_concurrent_ingress_redelivery_and_outbox_recovery(pg, monkeypatch):
    database, _ = pg
    contacts = 24
    numbers = (cloud.SL, cloud.EEG)
    events = [(number, i) for i in range(contacts) for number in numbers]

    def receive(event):
        number, i = event
        started = perf_counter()
        with Session(database) as session:
            result = cloud.inbound(
                cloud.engine_sql(session, Clock(cloud.T0)), num=number,
                phone=f"552100009{i:03d}", bsuid=None, mid=f"wamid.TESTBATCH{i:06d}",
            )
        return number.tenant, result, perf_counter() - started

    # Entregas repetidas durante a mesma rajada, inclusive com o mesmo telefone
    # e ID externo em contas de marcas diferentes.
    with ThreadPoolExecutor(max_workers=8) as workers:
        arrivals = list(workers.map(receive, (event for event in events for _ in range(2))))
    assert sum(result["processed"] for _, result, _ in arrivals) == len(events)
    assert sum(result["duplicates"] for _, result, _ in arrivals) == len(events)
    by_tenant = {number.tenant: set() for number in numbers}
    for tenant, result, _ in arrivals:
        if result["processed"]:
            cid, = result["conversations"]
            by_tenant[tenant].add(cid)
    assert all(len(conversations) == contacts for conversations in by_tenant.values())
    assert by_tenant[cloud.SL.tenant].isdisjoint(by_tenant[cloud.EEG.tenant])

    with Session(database) as session:
        queued = cloud.engine_sql(session, Clock(cloud.T0))
        provider = cloud.graph(queued)
        receipts = session.execute(
            select(ConnectEventReceipt.tenant, func.count()).group_by(ConnectEventReceipt.tenant)
        )
        assert {tenant: count for tenant, count in receipts} == dict.fromkeys(by_tenant, contacts)
        wrong_tenant_cid = next(iter(by_tenant[cloud.EEG.tenant]))
        with pytest.raises(ConnectError, match="conversation_not_found"):
            queued.get(cloud.SL.tenant, wrong_tenant_cid)
        operator, = users(session, 1)
        # O pedido do atendente grava o outbox enquanto o transporte está parado.
        monkeypatch.setattr(queued, "dispatch", lambda *_: None)
        for tenant, conversations in by_tenant.items():
            for cid in sorted(conversations):
                queued.assign(tenant, cid, operator)
                queued.reply(tenant, cid, "Resposta sintética", operator, cloud.EMPTY, reply_key=uuid4())
        assert provider.requests == 0
        states = list(session.scalars(select(ConnectOutbox.state)))
        assert states == ["queued"] * len(events)

    def drain(_):
        with Session(database) as session:
            worker = cloud.engine_sql(session, Clock(cloud.T0))
            cloud.cloud(worker).transport = provider
            return worker.dispatch_due(cloud.EMPTY, limit=len(events))

    started = perf_counter()
    with ThreadPoolExecutor(max_workers=4) as workers:
        passes = list(workers.map(drain, range(4)))
    drain_seconds = perf_counter() - started
    assert not any(result.get("error") for result in passes), passes
    assert drain(None) == {}
    with Session(database) as session:
        deliveries = list(session.scalars(select(ConnectOutbox)))
        assert len(deliveries) == len(events)
        assert all(row.state == "sent" and row.attempts == 1 for row in deliveries)
        assert len({row.provider_ref for row in deliveries}) == provider.requests == len(events)
        assert all(row.conversation_id in by_tenant[row.tenant] for row in deliveries)

    timings = sorted(seconds for _, _, seconds in arrivals)
    p95 = timings[(95 * len(timings) - 1) // 100]
    print(f"callbacks={len(arrivals)} p95_ms={p95 * 1000:.1f} "
          f"deduplicados={len(events)} saídas={len(deliveries)} drenagem_s={drain_seconds:.2f}")
