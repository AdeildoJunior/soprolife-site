"""Arquivo de ensaio offline. Schema próprio, sem integração com o webhook."""
from copy import deepcopy
import hashlib
import hmac
import json

from pathlib import Path

from .adapters import keyed_digest
from .crypto import ContentUnavailable, Sealed
from .activation import ActivationRefused
from app.config import get_settings


def setup(conn):
    if get_settings().env == "prod":
        raise ActivationRefused("history_refused_in_prod")
    conn.execute("""CREATE TABLE IF NOT EXISTS connect_lab_history (
        tenant text NOT NULL, number text NOT NULL, kind text NOT NULL,
        ref text NOT NULL, contact_ref text NOT NULL, sequence bigint NOT NULL,
        progress int NOT NULL, version text NOT NULL, nonce bytea NOT NULL,
        ciphertext bytea NOT NULL, PRIMARY KEY (tenant, number, kind, ref))""")

    if conn.execute("SELECT to_regclass('connect_lab_session') IS NULL").fetchone()[0]:
        if conn.execute("SELECT EXISTS (SELECT 1 FROM connect_lab_history)").fetchone()[0]:
            raise ValueError("history_legacy_fixture_requires_fresh_database")
    conn.execute(Path(__file__).with_suffix(".sql").read_text())


def _lock(conn, tenant, number):
    if get_settings().env == "prod":
        raise ActivationRefused("history_refused_in_prod")
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{tenant}:{number}",))


def _active(conn, tenant, number):
    _lock(conn, tenant, number)
    return conn.execute("""SELECT 1 FROM connect_lab_session WHERE tenant=%s AND number=%s
        AND NOT refused AND deadline > clock_timestamp()""", (tenant, number)).fetchone()


def _blocked(conn, tenant, number, refs):
    return conn.execute("""SELECT 1 FROM (
        SELECT tenant, account_id, channel, sender_ref FROM connect_erasures
        UNION ALL SELECT tenant, account_id, channel, sender_ref FROM connect_suppressions
        ) b WHERE tenant=%s AND account_id=%s AND channel='whatsapp' AND sender_ref=ANY(%s)
        LIMIT 1""", (tenant, number, refs)).fetchone()


def _identity(secret, tenant, number, bsuid, phone):
    bases = []
    if bsuid:
        bases.append("bsuid:" + bsuid)
    if phone:
        bases.append(phone.lstrip("+"))
    if not bases:
        raise ValueError("history_identity_missing")
    return [keyed_digest(secret, "connect-sender-v1", f"{tenant}:whatsapp:{number}:{basis}") for basis in bases]


def _process_change(conn, cipher, secret, tenant, number, change):
    """Uma transação por change. O chamador pode reapresentar após rollback."""
    if get_settings().env == "prod":
        raise ActivationRefused("history_refused_in_prod")
    value = change["value"]
    if tenant not in {"eeglife", "soprolife"} or value["metadata"]["phone_number_id"] != number:
        raise ValueError("history_scope_invalid")
    if len(secret) < 32 or cipher.uses_key(secret):
        raise ValueError("history_secret_invalid")

    def opaque(kind, identity):
        if not isinstance(identity, str) or not identity:
            raise ValueError("history_identity_missing")
        data = json.dumps([tenant, number, kind, identity]).encode()
        return hmac.new(secret, data, hashlib.sha256).hexdigest()

    def save(kind, identity, contact, payload, sequence=0, progress=0, phone=None):
        ref = opaque(kind, identity)
        echo = digest = None
        if kind == "message":
            prefix = f"{tenant}:whatsapp:{number}:"
            ref = keyed_digest(secret, "connect-event-v1", prefix + identity)
            echo = keyed_digest(secret, "connect-event-v1", prefix + "echo:" + identity)
            digest = hashlib.sha256(f"{tenant}:{number}:{identity}".encode()).digest()
            if conn.execute("""SELECT 1 FROM (
                    SELECT tenant,conversation_id FROM connect_messages WHERE provider_ref=%s
                    UNION ALL SELECT tenant,conversation_id FROM connect_outbox WHERE provider_ref=%s
                ) m JOIN connect_conversations c ON c.id=m.conversation_id AND c.tenant=m.tenant
                WHERE c.tenant=%s AND c.account_id=%s AND c.channel='whatsapp' LIMIT 1""",
                (identity, identity, tenant, number)).fetchone():
                return
            if conn.execute("""SELECT 1 FROM connect_event_receipts WHERE tenant=%s AND channel='whatsapp'
                    AND account_id=%s AND event_key IN (%s,%s)""", (tenant, number, ref, echo)).fetchone():
                return
        sealed = cipher.seal(json.dumps(payload), tenant=tenant, kind="history", object_id=ref)
        conn.execute("""INSERT INTO connect_lab_history VALUES
            (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,%s)
            ON CONFLICT (tenant,number,kind,ref) DO UPDATE SET
            sequence=excluded.sequence, version=excluded.version,
            nonce=excluded.nonce, ciphertext=excluded.ciphertext
            WHERE excluded.kind IN ('contact','message') AND excluded.contact_ref=connect_lab_history.contact_ref AND excluded.sequence > connect_lab_history.sequence""",
            (tenant, number, kind, ref, contact, sequence, progress,
             sealed.key_version, sealed.nonce, sealed.ciphertext, echo, phone, digest))

    with conn.transaction():
        if not _active(conn, tenant, number):
            return
        if change["field"] == "history":
            for field in ("messages", "message_echoes"):
                for msg in value.get(field, []):
                    side = "from" if field == "messages" else "to"
                    refs = _identity(secret, tenant, number, msg.get(side + "_user_id"), msg.get(side))
                    if not _blocked(conn, tenant, number, refs):
                        save("message", msg["id"], refs[0], msg, 1, phone=refs[-1])
            for block in value.get("history", []):
                meta = block["metadata"]
                phase, order, progress = (meta[k] for k in ("phase", "chunk_order", "progress"))
                if any(type(n) is not int for n in (phase, order, progress)) or phase not in range(3) or not 0 <= order < 2**63 or not 0 <= progress <= 100:
                    raise ValueError("history_chunk_invalid")
                for thread in block["threads"]:
                    context = thread.get("context", {})
                    bsuid = context.get("user_id")
                    refs = _identity(secret, tenant, number, bsuid, context.get("wa_id") or thread.get("id"))
                    if _blocked(conn, tenant, number, refs):
                        continue
                    for message in thread["messages"]:
                        save("message", message["id"], refs[0], message, phone=refs[-1])
                save("chunk", f"{phase}:{order}", "", {}, order, progress)
        elif change["field"] == "smb_app_state_sync":
            for item in value["state_sync"]:
                if item["type"] != "contact" or item["action"] not in {"add", "remove"}:
                    raise ValueError("history_contact_invalid")
                contact = item["contact"]
                bsuid = contact.get("user_id")
                refs = _identity(secret, tenant, number, bsuid, contact.get("phone_number"))
                if _blocked(conn, tenant, number, refs):
                    continue
                ref = refs[0]
                removed = item["action"] == "remove"
                stamp = int(item["metadata"]["timestamp"])
                if not 0 <= stamp < 2**62:
                    raise ValueError("history_timestamp_invalid")
                save("contact", ref, ref, {} if removed else contact,
                     2 * stamp + int(removed), phone=refs[-1])
        else:
            raise ValueError("history_field_invalid")


def capture(conn, cipher, secret, tenant, number, change):
    """Recebe somente fixtures locais. A fila pode sobreviver ao processo."""
    with conn.transaction():
        _capture(conn, cipher, secret, tenant, number, change)


def _capture(conn, cipher, secret, tenant, number, change):
    if get_settings().env == "prod":
        raise ActivationRefused("history_refused_in_prod")
    if tenant not in {"eeglife", "soprolife"} or number != change["value"]["metadata"]["phone_number_id"]:
        raise ValueError("history_scope_invalid")
    if change["field"] not in {"history", "smb_app_state_sync"} or len(secret) < 32 or cipher.uses_key(secret):
        raise ValueError("history_capture_invalid")
    _lock(conn, tenant, number)
    conn.execute("""INSERT INTO connect_lab_session (tenant,number,deadline)
        VALUES (%s,%s,now()+make_interval(hours => %s)) ON CONFLICT DO NOTHING""",
        (tenant, number, get_settings().connect_content_retention_hours))
    if any(error.get("code") == 2593109 for block in change["value"].get("history", [])
           for error in block.get("errors", [])):
        conn.execute("UPDATE connect_lab_session SET refused=true WHERE tenant=%s AND number=%s", (tenant, number))
        conn.execute("DELETE FROM connect_lab_history WHERE tenant=%s AND number=%s", (tenant, number))
        return
    if not _active(conn, tenant, number):
        return
    # Filtrar antes de persistir o próprio bloco, inclusive em redelivery.
    change = deepcopy(change)
    value = change["value"]

    def allowed(bsuid, phone):
        return not _blocked(conn, tenant, number, _identity(secret, tenant, number, bsuid, phone))

    for block in value.get("history", []):
        if "threads" in block:
            block["threads"] = [t for t in block["threads"] if allowed(
                t.get("context", {}).get("user_id"), t.get("context", {}).get("wa_id") or t.get("id"))]
    for field, side in (("messages", "from"), ("message_echoes", "to")):
        if field in value:
            value[field] = [m for m in value[field] if allowed(m.get(side+"_user_id"), m.get(side))]
    if "state_sync" in value:
        value["state_sync"] = [item for item in value["state_sync"] if allowed(
            item["contact"].get("user_id"), item["contact"].get("phone_number"))]
    payload = json.dumps(change, sort_keys=True, separators=(",", ":"))
    ref = hmac.new(secret, json.dumps([tenant, number, "queue", payload]).encode(), hashlib.sha256).hexdigest()
    sealed = cipher.seal(payload, tenant=tenant, kind="history", object_id=ref)
    conn.execute("""INSERT INTO connect_lab_history VALUES
        (%s,%s,'queue',%s,'',0,0,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (tenant, number, ref, sealed.key_version, sealed.nonce, sealed.ciphertext))


def drain_one(conn, cipher, secret, tenant, number):
    if get_settings().env == "prod":
        raise ActivationRefused("history_refused_in_prod")
    with conn.transaction():
        if not _active(conn, tenant, number):
            return False
        row = conn.execute("""SELECT ref,version,nonce,ciphertext FROM connect_lab_history
            WHERE tenant=%s AND number=%s AND kind='queue' AND NOT failed LIMIT 1 FOR UPDATE SKIP LOCKED""",
            (tenant, number)).fetchone()
        if row is None:
            return False
        ref, version, nonce, ciphertext = row
        try:
            change = json.loads(cipher.open(Sealed(version, nonce, ciphertext),
                                            tenant=tenant, kind="history", object_id=ref))
            _process_change(conn, cipher, secret, tenant, number, change)
        except (ContentUnavailable, KeyError, TypeError, ValueError, AttributeError):
            conn.execute("""UPDATE connect_lab_history SET failed=true WHERE tenant=%s AND number=%s
                AND kind='queue' AND ref=%s""", (tenant, number, ref))
            return True
        conn.execute("""DELETE FROM connect_lab_history WHERE tenant=%s AND number=%s
            AND kind='queue' AND ref=%s""", (tenant, number, ref))
        return True


def progress(conn, tenant, number):
    _lock(conn, tenant, number)
    return conn.execute("""SELECT count(*) FILTER (WHERE kind='queue') AS pending,
        count(*) FILTER (WHERE kind='chunk') AS chunks,
        coalesce(max(progress) FILTER (WHERE kind='chunk'),0) AS reported_percent,
        count(*) FILTER (WHERE kind='message') AS messages FROM connect_lab_history
        WHERE tenant=%s AND number=%s""", (tenant, number)).fetchone()


def maintain(conn, cipher, tenant, number):
    """Expurga sessão vencida ou recifra todas as linhas em uma transação."""
    with conn.transaction():
        if not _active(conn, tenant, number):
            return conn.execute("DELETE FROM connect_lab_history WHERE tenant=%s AND number=%s",
                                (tenant, number)).rowcount
        rows = conn.execute("""SELECT kind,ref,version,nonce,ciphertext FROM connect_lab_history
            WHERE tenant=%s AND number=%s AND version<>%s FOR UPDATE""", (tenant, number, cipher.active))
        for kind, ref, version, nonce, ciphertext in rows:
            aad = dict(tenant=tenant, kind="history", object_id=ref)
            sealed = cipher.seal(cipher.open(Sealed(version, nonce, ciphertext), **aad), **aad)
            conn.execute("""UPDATE connect_lab_history SET version=%s,nonce=%s,ciphertext=%s
                WHERE tenant=%s AND number=%s AND kind=%s AND ref=%s""",
                (sealed.key_version, sealed.nonce, sealed.ciphertext, tenant, number, kind, ref))
        return rows.rowcount


def resume(conn, tenant, number):
    if _active(conn, tenant, number):
        return conn.execute("""UPDATE connect_lab_history SET failed=false WHERE tenant=%s
            AND number=%s AND kind='queue' AND failed""", (tenant, number)).rowcount
    return 0


def admin_status(conn, tenant, number):
    _lock(conn, tenant, number)
    pending, chunks, percent, messages = progress(conn, tenant, number)
    failed, = conn.execute("""SELECT count(*) FROM connect_lab_history WHERE tenant=%s
        AND number=%s AND failed""", (tenant, number)).fetchone()
    session = conn.execute("""SELECT refused,deadline<=now() FROM connect_lab_session
        WHERE tenant=%s AND number=%s""", (tenant, number)).fetchone()
    return dict(pending=pending-failed, failed=failed, chunks=chunks, reported_percent=percent,
                messages=messages, refused=bool(session and session[0]), expired=bool(session and session[1]))
