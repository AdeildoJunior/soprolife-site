import os

import psycopg
import pytest

from app.connect.crypto import ContentCipher
from app.connect import history_lab as lab
from tests._pg_isolation import isolated_database


@pytest.mark.skipif(not os.getenv("M15_TEST_POSTGRES_URL"), reason="PostgreSQL efêmero")
def test_offline_replay():
    cipher = ContentCipher({"v1": b"k" * 32}, "v1")
    args = cipher, b"s" * 32, "soprolife", "00001"
    change = {"field": "history", "value": {"metadata": {"phone_number_id": "00001"}, "history": [{
        "metadata": {"phase": 2, "chunk_order": 2, "progress": 100},
        "threads": [{"context": {"user_id": "SIM.01"}, "messages": [
            {"id": "wamid.synthetic", "text": {"body": "fixture"}}]}]}]}}
    with isolated_database(os.environ["M15_TEST_POSTGRES_URL"], "history") as url:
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
