"""CONNECT-HISTORY-EXTRACTOR — banco ChatStorage SINTÉTICO, export minimizado, revisão e history_lab."""
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import time

import pytest

from app.connect import history_import as hi

TOOL = Path(__file__).resolve().parents[2] / "tools" / "whatsapp-history-extractor" / "extract.py"
spec = importlib.util.spec_from_file_location("wa_extract", TOOL)
ex = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ex)

NOW = int(time.time())
A, B = "5521000000101", "5521000000102"


def apple(ts):
    return ts - ex.APPLE_EPOCH


@pytest.fixture
def chatstorage(tmp_path):
    db = tmp_path / "ChatStorage.sqlite"
    con = sqlite3.connect(db)
    con.executescript("""CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, ZPARTNERNAME TEXT);
        CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INT, ZSTANZAID TEXT, ZISFROMME INT,
                                 ZMESSAGEDATE REAL, ZTEXT TEXT, ZMESSAGETYPE INT);""")
    con.executemany("INSERT INTO ZWACHATSESSION VALUES (?,?,?)", [
        (1, A + "@s.whatsapp.net", "Clínica Exemplo"), (2, B + "@s.whatsapp.net", "Paciente 001"),
        (3, "120363000000000000@g.us", "Grupo da família"), (4, "status@broadcast", None)])
    rows = [(1, "S1", 0, NOW - 3600, "Quero orçamento de espirometria, CPF 123.456.789-00", 0),
            (1, "S1", 0, NOW - 3600, "Quero orçamento de espirometria, CPF 123.456.789-00", 0),   # duplicata
            (1, "S2", 1, NOW - 3000, "Claro! Ligue 21 99999-0000", 0),
            (1, "S3", 0, NOW - 2000, None, 1),                                                    # imagem
            (1, "S4", 0, NOW - 200 * 86400, "mensagem antiga", 0),                                # fora da janela
            (1, "S5", 0, NOW - 40 * 86400, "Vocês atendem sábado?", 0),
            (2, "P1", 0, NOW - 100, "Oi", 0),
            (3, "G1", 0, NOW - 100, "mensagem do grupo", 0)]
    con.executemany("INSERT INTO ZWAMESSAGE (ZCHATSESSION,ZSTANZAID,ZISFROMME,ZMESSAGEDATE,ZTEXT,ZMESSAGETYPE)"
                    " VALUES (?,?,?,?,?,?)", [(c, s, me, apple(t), x, ty) for c, s, me, t, x, ty in rows])
    con.commit()
    con.close()
    return db


def test_extract_selects_individual_chats_minimizes_and_dedups(chatstorage, tmp_path):
    chats = ex.read_chats(chatstorage)
    assert [c["wa_id"] for c in chats] == [B, A]                       # grupo e status fora
    out = tmp_path / "h.json"
    assert ex.main(["--chatstorage", str(chatstorage), "--saida", str(out), "--selecao", "2"]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert oct(out.stat().st_mode & 0o777) == "0o600"
    assert data["format"] == hi.FORMAT and [c["wa_id"] for c in data["chats"]] == [A]
    texts = [m["text"] for m in data["chats"][0]["messages"]]
    assert texts == ["Vocês atendem sábado?", "Quero orçamento de espirometria, CPF •••", "Claro! Ligue •••"]
    assert data["stats"] == {"dropped_non_text": 1, "dropped_old": 1, "duplicates": 1}
    assert "display_name" not in data["chats"][0] and "Clínica" not in out.read_text(encoding="utf-8")
    assert chatstorage.read_bytes()[:16] == b"SQLite format 3\x00"         # origem intacta


def test_extract_refuses_writing_inside_backup_and_empty_selection(chatstorage, tmp_path):
    backup = tmp_path / "backup"
    backup.mkdir()
    with pytest.raises(SystemExit):
        ex.write_private(backup / "x.json", {}, backup)
    assert ex.main(["--chatstorage", str(chatstorage), "--saida", str(tmp_path / "n.json"), "--selecao", ""]) == 1
    assert not (tmp_path / "n.json").exists()
    with pytest.raises(SystemExit):
        ex.choose(ex.read_chats(chatstorage), "1;drop")


def _export(chatstorage, tmp_path):
    out = tmp_path / "h.json"
    ex.main(["--chatstorage", str(chatstorage), "--saida", str(out), "--selecao", "1-2"])
    return hi.load(out)


def test_review_plan_has_no_text_and_import_needs_approval(chatstorage, tmp_path):
    export = _export(chatstorage, tmp_path)
    plan = hi.plan(export)
    assert {p["masked"] for p in plan} == {"+55 •••• 0101", "+55 •••• 0102"}
    assert "orçamento" not in json.dumps(plan) and A not in json.dumps([p["masked"] for p in plan])
    with pytest.raises(hi.ExportInvalid):
        hi.to_changes(export, hi.Review(frozenset(), "gestor"), "00001", now=NOW)
    with pytest.raises(hi.ExportInvalid):
        hi.to_changes(export, hi.Review(frozenset({A}), ""), "00001", now=NOW)
    with pytest.raises(hi.ExportInvalid):
        hi.to_changes(export, hi.Review(frozenset({"5521999999999"}), "gestor"), "00001", now=NOW)
    changes = hi.to_changes(export, hi.Review(frozenset({A}), "gestor"), "00001", now=NOW)
    threads = [t for c in changes for b in c["value"]["history"] for t in b["threads"]]
    assert {t["id"] for t in threads} == {A}                             # só a aprovada
    phases = [c["value"]["history"][0]["metadata"]["phase"] for c in changes]
    assert phases == [0, 1] and changes[-1]["value"]["history"][0]["metadata"]["progress"] == 100
    bad = json.loads(json.dumps(export))
    bad["chats"][0]["messages"][0]["id"] = "wamid.<script>"
    with pytest.raises(hi.ExportInvalid):
        hi.validate(bad)


@pytest.mark.skipif(not os.environ.get("M15_TEST_POSTGRES_URL"), reason="PostgreSQL descartável indisponível")
def test_import_into_history_lab_is_idempotent(chatstorage, tmp_path):
    import psycopg
    from app.connect import history_lab as lab
    from app.connect.crypto import ContentCipher
    from tests._pg_isolation import isolated_database
    from tests.test_connect_persistence import _alembic_upgrade
    export = _export(chatstorage, tmp_path)
    cipher, secret = ContentCipher({"v1": b"k" * 32}, "v1"), b"s" * 32
    review = hi.Review(frozenset({A}), "gestor")
    with isolated_database(os.environ["M15_TEST_POSTGRES_URL"], "histimp") as url:
        _alembic_upgrade(url)
        with psycopg.connect(url.replace("postgresql+psycopg:", "postgresql:")) as conn:
            lab.setup(conn)
            res = hi.import_export(conn, cipher, secret, "soprolife", "00001", export, review, now=NOW)
            assert res == {"chunks": 2, "chats": 1, "reviewer": "gestor"}
            hi.import_export(conn, cipher, secret, "soprolife", "00001", export, review, now=NOW)  # reenvio
            while lab.drain_one(conn, cipher, secret, "soprolife", "00001"):
                pass
            n = conn.execute("SELECT count(*) FROM connect_lab_history WHERE kind='message'").fetchone()[0]
            assert n == 3                                                # sem duplicar no reenvio
            raw = conn.execute("SELECT string_agg(encode(ciphertext,'escape'),'') FROM connect_lab_history").fetchone()[0]
            assert "espirometria" not in (raw or "")                     # cifrado em repouso
