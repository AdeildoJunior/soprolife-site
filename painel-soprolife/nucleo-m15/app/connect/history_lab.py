"""Arquivo de ensaio offline. Schema próprio, sem integração com o webhook."""
import hashlib
import hmac
import json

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


def process_change(conn, cipher, secret, tenant, number, change):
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

    def save(kind, identity, contact, payload, sequence=0, progress=0):
        ref = opaque(kind, identity)
        sealed = cipher.seal(json.dumps(payload), tenant=tenant, kind="history", object_id=ref)
        conn.execute("""INSERT INTO connect_lab_history VALUES
            (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (tenant,number,kind,ref) DO UPDATE SET
            sequence=excluded.sequence, version=excluded.version,
            nonce=excluded.nonce, ciphertext=excluded.ciphertext
            WHERE excluded.kind='contact' AND excluded.sequence > connect_lab_history.sequence""",
            (tenant, number, kind, ref, contact, sequence, progress,
             sealed.key_version, sealed.nonce, sealed.ciphertext))

    with conn.transaction():
        if change["field"] == "history":
            for block in value["history"]:
                meta = block["metadata"]
                phase, order, progress = (meta[k] for k in ("phase", "chunk_order", "progress"))
                if any(type(n) is not int for n in (phase, order, progress)) or phase not in range(3) or order < 0 or not 0 <= progress <= 100:
                    raise ValueError("history_chunk_invalid")
                for thread in block["threads"]:
                    context = thread.get("context", {})
                    bsuid = context.get("user_id")
                    contact = opaque("bsuid", bsuid) if bsuid else opaque("phone", thread.get("id"))
                    for message in thread["messages"]:
                        save("message", message["id"], contact, message)
                save("chunk", f"{phase}:{order}", "", {}, order, progress)
        elif change["field"] == "smb_app_state_sync":
            for item in value["state_sync"]:
                if item["type"] != "contact" or item["action"] not in {"add", "remove"}:
                    raise ValueError("history_contact_invalid")
                contact = item["contact"]
                bsuid = contact.get("user_id")
                ref = opaque("bsuid", bsuid) if bsuid else opaque("phone", contact.get("phone_number"))
                removed = item["action"] == "remove"
                save("contact", ref, ref, {} if removed else contact,
                     2 * int(item["metadata"]["timestamp"]) + int(removed))
        else:
            raise ValueError("history_field_invalid")


def capture(conn, cipher, secret, tenant, number, change):
    """Recebe somente fixtures locais. A fila pode sobreviver ao processo."""
    if get_settings().env == "prod":
        raise ActivationRefused("history_refused_in_prod")
    if tenant not in {"eeglife", "soprolife"} or number != change["value"]["metadata"]["phone_number_id"]:
        raise ValueError("history_scope_invalid")
    if change["field"] not in {"history", "smb_app_state_sync"} or len(secret) < 32 or cipher.uses_key(secret):
        raise ValueError("history_capture_invalid")
    payload = json.dumps(change, sort_keys=True, separators=(",", ":"))
    ref = hmac.new(secret, json.dumps([tenant, number, "queue", payload]).encode(), hashlib.sha256).hexdigest()
    sealed = cipher.seal(payload, tenant=tenant, kind="history", object_id=ref)
    conn.execute("""INSERT INTO connect_lab_history VALUES
        (%s,%s,'queue',%s,'',0,0,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (tenant, number, ref, sealed.key_version, sealed.nonce, sealed.ciphertext))


def drain_one(conn, cipher, secret, tenant, number):
    from .crypto import Sealed
    if get_settings().env == "prod":
        raise ActivationRefused("history_refused_in_prod")
    with conn.transaction():
        row = conn.execute("""SELECT ref,version,nonce,ciphertext FROM connect_lab_history
            WHERE tenant=%s AND number=%s AND kind='queue' LIMIT 1 FOR UPDATE SKIP LOCKED""",
            (tenant, number)).fetchone()
        if row is None:
            return False
        ref, version, nonce, ciphertext = row
        change = json.loads(cipher.open(Sealed(version, nonce, ciphertext),
                                        tenant=tenant, kind="history", object_id=ref))
        process_change(conn, cipher, secret, tenant, number, change)
        conn.execute("""DELETE FROM connect_lab_history WHERE tenant=%s AND number=%s
            AND kind='queue' AND ref=%s""", (tenant, number, ref))
        return True


def progress(conn, tenant, number):
    return conn.execute("""SELECT count(*) FILTER (WHERE kind='queue') AS pending,
        count(*) FILTER (WHERE kind='chunk') AS chunks,
        coalesce(max(progress) FILTER (WHERE kind='chunk'),0) AS reported_percent,
        count(*) FILTER (WHERE kind='message') AS messages FROM connect_lab_history
        WHERE tenant=%s AND number=%s""", (tenant, number)).fetchone()
