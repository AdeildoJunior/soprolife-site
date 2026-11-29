"""PostgreSQL coordination for channel admission and one-minute quota windows."""

from sqlalchemy import text
from sqlalchemy.engine import Connection

from .adapters import keyed_digest

MODES = frozenset({"active", "inbound_only", "paused"})
CALLBACKS_PER_MINUTE = 120
PEER_REQUESTS_PER_MINUTE = 180
SENDS_PER_MINUTE = 20
PAIR_SENDS_PER_MINUTE = 3

_SCOPE = "tenant = :tenant AND channel = :channel AND account_id = :account_id"
_SELECT_MODE = text("SELECT mode FROM connect_channel_controls WHERE " + _SCOPE)
_LOCK_MODE = text(_SELECT_MODE.text + " FOR SHARE")
_SET_MODE = text("""
    INSERT INTO connect_channel_controls (tenant, channel, account_id, mode)
    VALUES (:tenant, :channel, :account_id, :mode)
    ON CONFLICT (tenant, channel, account_id) DO UPDATE SET mode = EXCLUDED.mode
""")
_PRUNE = text("""
    DELETE FROM connect_channel_quota WHERE bucket IN (
        SELECT bucket FROM connect_channel_quota WHERE expires <= statement_timestamp()
        ORDER BY expires, bucket LIMIT 32 FOR UPDATE SKIP LOCKED
    )
""")
_TAKE = text("""
    INSERT INTO connect_channel_quota AS q (bucket, expires, used)
    VALUES (:bucket, statement_timestamp() + INTERVAL '1 minute', 1)
    ON CONFLICT (bucket) DO UPDATE SET
        used = CASE WHEN q.expires <= statement_timestamp() THEN 1 ELSE q.used + 1 END,
        expires = CASE WHEN q.expires <= statement_timestamp() THEN EXCLUDED.expires ELSE q.expires END
    WHERE q.expires <= statement_timestamp() OR q.used < :maximum
    RETURNING used
""")


class ChannelClosed(Exception):
    pass


class QuotaExceeded(Exception):
    pass


def _scope(account):
    return {"tenant": account.tenant, "channel": account.channel.value, "account_id": account.account_id}


class ChannelControls:
    def __init__(self, bind, key):
        self.engine = bind.engine if isinstance(bind, Connection) else bind
        if self.engine.dialect.name != "postgresql":
            raise PermissionError("connect_controls_require_postgres")
        self.key = key

    def mode(self, db, account, *, lock=False):
        return db.execute(_LOCK_MODE if lock else _SELECT_MODE, _scope(account)).scalar_one_or_none() or "paused"

    def set_mode(self, db, account, mode):
        if mode not in MODES:
            raise ValueError("connect_channel_mode_invalid")
        db.execute(_SET_MODE, {**_scope(account), "mode": mode})

    def verify_callback(self, db, account, peer):
        if self.mode(db, account) == "paused":
            raise ChannelClosed
        self._take("|".join(_scope(account).values()), (("peer", peer, PEER_REQUESTS_PER_MINUTE),))

    def take_verified_callback(self, account):
        self._take("|".join(_scope(account).values()), (("callback", "", CALLBACKS_PER_MINUTE),))

    def take_send(self, account, sender_ref):
        self._take("|".join(_scope(account).values()),
                   (("send", "", SENDS_PER_MINUTE), ("pair", sender_ref, PAIR_SENDS_PER_MINUTE)))

    def take_autonomy(self, tenant, channel, maximum, urgent):
        kind = "autonomy_urgent" if urgent else "autonomy"
        self._take(f"{tenant}|{channel}|soprana", ((kind, "", maximum),))

    def _take(self, scope, limits):
        # Reserva independente para que um 403, retry ou queda não devolva a cota.
        with self.engine.begin() as db:
            db.execute(text("SET LOCAL lock_timeout = '3s'"))
            db.execute(_PRUNE)
            for kind, subject, maximum in limits:
                bucket = keyed_digest(self.key, "connect-rc-quota-v1", "|".join((scope, kind, subject)))
                if db.execute(_TAKE, {"bucket": bucket, "maximum": maximum}).scalar_one_or_none() is None:
                    raise QuotaExceeded


def bind_controls(engine, settings, db):
    if not settings.connect_rc_controls and settings.connect_cloud_transport != "graph_http":
        return engine
    try:
        engine.channel_controls = ChannelControls(db.get_bind(), settings.connect_identity_key.get_secret_value().encode())
    except (AttributeError, PermissionError):
        from .engine import ConnectError
        raise ConnectError("connect_controls_require_postgres", 503) from None
    return engine
