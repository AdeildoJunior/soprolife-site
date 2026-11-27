import os

import psycopg
import pytest

from app.connect.crypto import ContentCipher
from app.connect import history_lab as lab
from tests._pg_isolation import isolated_database
from tests.test_connect_persistence import _alembic_upgrade


@pytest.mark.skipif(not os.getenv("M15_TEST_POSTGRES_URL"), reason="PostgreSQL efêmero")
def test_offline_replay():
    cipher = ContentCipher({"v1": b"k" * 32}, "v1")
    args = cipher, b"s" * 32, "soprolife", "00001"
    change = {"field": "history", "value": {"metadata": {"phone_number_id": "00001"}, "history": [{
        "metadata": {"phase": 2, "chunk_order": 2, "progress": 100},
        "threads": [{"context": {"user_id": "SIM.01"}, "messages": [
            {"id": "wamid.synthetic", "text": {"body": "fixture"}}]}]}]}}
    with isolated_database(os.environ["M15_TEST_POSTGRES_URL"], "history") as url:
        _alembic_upgrade(url)
        dsn = url.replace("postgresql+psycopg:", "postgresql:")
        with psycopg.connect(dsn) as conn:
            lab.setup(conn)
            lab.capture(conn, *args, change)
        with psycopg.connect(dsn) as conn:
            assert lab.drain_one(conn, *args)
            change["value"]["history"][0]["metadata"].update(chunk_order=1, progress=50)
            lab.capture(conn, *args, change)
            assert lab.drain_one(conn, *args)
            assert lab.progress(conn, *args[-2:]) == (0, 2, 100, 1)
            assert lab.progress(conn, "eeglife", "00001") == (0, 0, 0, 0)
            item = {"type": "contact", "contact": {"user_id": "SIM.01"}, "action": "remove",
                    "metadata": {"timestamp": "21"}}
            sync = {"field": "smb_app_state_sync", "value": {
                "metadata": {"phone_number_id": "00001"}, "state_sync": [item]}}
            lab.capture(conn, *args, sync)
            assert lab.drain_one(conn, *args)
            item.update(action="add", metadata={"timestamp": "20"})
            lab.capture(conn, *args, sync)
            assert lab.drain_one(conn, *args)
            assert conn.execute("SELECT sequence FROM connect_lab_history WHERE kind='contact'").fetchall() == [(43,)]

            msg = change["value"]["history"][0]["threads"][0]["messages"][0]
            media = {"field": "history", "value": {"metadata": {"phone_number_id": "00001"},
                     "messages": [{"id": msg["id"], "type": "image", "image": {"id": "synthetic"},
                                   "from_user_id": "SIM.01"}]}}
            lab.capture(conn, *args, media)
            lab.drain_one(conn, *args)
            assert conn.execute("SELECT sequence FROM connect_lab_history WHERE kind='message'").fetchone() == (1,)
            event_key = lab.keyed_digest(args[1], "connect-event-v1", "soprolife:whatsapp:00001:" + msg["id"])
            conn.execute("""INSERT INTO connect_event_receipts VALUES
                ('soprolife','whatsapp','00001',%s,'message',now(),now()+interval '30 days')""", (event_key,))
            lab.capture(conn, *args, change)
            lab.drain_one(conn, *args)
            assert lab.admin_status(conn, *args[-2:])["messages"] == 0

            bad = {"field": "history", "value": {"metadata": {"phone_number_id": "00001"}, "history": [{}]}}
            lab.capture(conn, *args, bad)
            lab.drain_one(conn, *args)
            assert lab.admin_status(conn, *args[-2:])["failed"] == 1
            rotated = ContentCipher({"v1": b"k"*32, "v2": b"z"*32}, "v2")
            assert lab.maintain(conn, rotated, *args[-2:]) > 0
            assert conn.execute("SELECT DISTINCT version FROM connect_lab_history").fetchall() == [("v2",)]
            assert lab.resume(conn, *args[-2:]) == 1
            ref = lab.keyed_digest(args[1], "connect-sender-v1", "soprolife:whatsapp:00001:bsuid:SIM.01")
            conn.execute("""INSERT INTO connect_suppressions VALUES
                ('soprolife','whatsapp','00001',%s,'opt_out_requested',now())""", (ref,))
            assert conn.execute("SELECT count(*) FROM connect_lab_history WHERE kind IN ('queue','contact')").fetchone() == (0,)
            lab.capture(conn, *args, sync)
            lab.drain_one(conn, *args)
            assert conn.execute("SELECT count(*) FROM connect_lab_history WHERE kind='contact'").fetchone() == (0,)
            bad["value"]["history"] = [{"errors": [{"code": 2593109}]}]
            lab.capture(conn, *args, bad)
            lab.capture(conn, *args, change)
            assert lab.admin_status(conn, *args[-2:])["refused"]
            assert not lab.drain_one(conn, *args)
            assert conn.execute("SELECT count(*) FROM connect_lab_history").fetchone() == (0,)
            other = (*args[:2], "eeglife", "00001")
            lab.capture(conn, *other, change)
            conn.execute("UPDATE connect_lab_session SET deadline=now() WHERE tenant='eeglife'")
            assert lab.maintain(conn, cipher, *other[-2:]) == 1
            lab.capture(conn, *other, change)
            assert not lab.drain_one(conn, *other)


@pytest.mark.skipif(not os.getenv("M15_TEST_POSTGRES_URL"), reason="PostgreSQL efêmero")
def test_signed_live_traffic_and_erasure():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from tests.test_connect_cloud import BSUID, SL, engine_sql, inbound, wamid
    from tests.test_connect_persistence import Clock, KEY

    args = (ContentCipher({"v1": b"k" * 32}, "v1"), KEY, SL.tenant, SL.phone_number_id)
    first, second = wamid(), wamid()
    thread = {"context": {"user_id": BSUID}, "messages": [{"id": first, "type": "text"}]}
    change = {"field": "history", "value": {"metadata": {"phone_number_id": SL.phone_number_id},
              "history": [{"metadata": {"phase": 0, "chunk_order": 1, "progress": 10}, "threads": [thread]}]}}
    with isolated_database(os.environ["M15_TEST_POSTGRES_URL"], "history_live") as url:
        _alembic_upgrade(url)
        engine = create_engine(url)
        try:
            with psycopg.connect(url.replace("postgresql+psycopg:", "postgresql:"), autocommit=True) as conn, Session(engine) as session:
                lab.setup(conn)
                lab.capture(conn, *args, change)
                assert lab.drain_one(conn, *args)
                ce = engine_sql(session, Clock())
                inbound(ce, mid=first)
                inbound(ce, mid=second)
                thread["messages"].append({"id": second, "type": "text"})
                lab.capture(conn, *args, change)
                lab.drain_one(conn, *args)
                assert lab.progress(conn, *args[-2:])[-1] == 0
                thread["messages"] = [{"id": wamid(), "type": "text"}]
                lab.capture(conn, *args, change)
                lab.drain_one(conn, *args)
                assert lab.progress(conn, *args[-2:])[-1] == 1
                conn.execute("""INSERT INTO connect_erasures (tenant,channel,account_id,sender_ref,erased_at)
                    SELECT tenant,channel,account_id,sender_ref,now() FROM connect_conversations""")
                lab.capture(conn, *args, change)
                lab.drain_one(conn, *args)
                assert lab.progress(conn, *args[-2:])[-1] == 0
        finally:
            engine.dispose()
