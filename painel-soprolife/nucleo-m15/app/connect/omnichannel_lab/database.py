"""Transportes de laboratório ligados à sessão SQL do Connect."""
import secrets

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from . import ChannelCodec, PROFILES, SITES, Refused
from ..adapters import AdapterError
from ..contracts import Channel, ChannelAccount, SendResult
from ..directory import CoreDirectory
from ..send_guard import require_send_lock


def query(db, sql, **params):
    return db.execute(text(sql), params)


def quota(db, bucket, maximum):
    query(db, """DELETE FROM omni_quota WHERE bucket IN
        (SELECT bucket FROM omni_quota WHERE expires <= now()
         ORDER BY expires, bucket LIMIT 32 FOR UPDATE SKIP LOCKED)""")
    row = query(db, """
        INSERT INTO omni_quota VALUES (:bucket, now() + interval '1 minute', 1)
        ON CONFLICT (bucket) DO UPDATE SET
          used = CASE WHEN omni_quota.expires <= now() THEN 1 ELSE omni_quota.used+1 END,
          expires = CASE WHEN omni_quota.expires <= now() THEN excluded.expires ELSE omni_quota.expires END
        WHERE omni_quota.expires <= now() OR omni_quota.used < :maximum RETURNING used
    """, bucket=bucket, maximum=maximum).first()
    if not row:
        raise Refused("rate_limited")


class Transport(ChannelCodec):
    can_send = True
    name = "omnichannel_lab"

    def __init__(self, db, key, secret, clock):
        super().__init__(key, secret, clock)
        self.db = db

    def verify(self, *args):
        raise AdapterError("dedicated_ingress_required", 403)

    def open_chat(self, origin, peer_key, *, consent):
        if origin not in SITES or consent is not True:
            raise Refused("session_denied")
        # Serializa apenas aberturas, para preservar o teto de 256 sessões ativas.
        query(self.db, "SELECT pg_advisory_xact_lock(8082711)")
        quota(self.db, self._digest("site", origin), 60)
        quota(self.db, self._digest("peer", origin, peer_key), 4)
        query(self.db, "DELETE FROM omni_session WHERE expires <= now()")
        if query(self.db, "SELECT count(*) FROM omni_session WHERE closed_at IS NULL").scalar() >= 256:
            raise Refused("lab_capacity")
        token, csrf, subject = (secrets.token_urlsafe(32) for _ in range(3))
        query(self.db, """INSERT INTO omni_session(cookie,csrf,origin,subject,sender,expires) VALUES
              (:cookie,:csrf,:origin,:subject,:sender,now()+interval '30 minutes')""",
              cookie=self._digest("cookie", token), csrf=self._digest("csrf", csrf),
              origin=origin, subject=subject, sender=self._digest("sender", SITES[origin], "webchat", origin, subject))
        return token, csrf

    def session(self, origin, token, csrf):
        subject = query(self.db, """SELECT subject FROM omni_session WHERE cookie=:cookie
            AND csrf=:csrf AND origin=:origin AND closed_at IS NULL AND expires>clock_timestamp() FOR UPDATE""",
            origin=origin, cookie=self._digest("cookie", token), csrf=self._digest("csrf", csrf)).scalar()
        if not subject:
            raise Refused("invalid_session")
        return subject

    def ingest(self, engine, items):
        # O motor e as cotas participam da mesma transação externa (savepoints).
        parsed = [self.canonical(*args) for args in items]
        # Lotes com vários perfis adquirem as travas na mesma ordem.
        for account in sorted({item.event.account_id for item in parsed}):
            query(self.db, "SELECT pg_advisory_xact_lock(8082712, hashtext(:account))", account=account)
        count = 0
        for item in sorted(parsed, key=lambda i: (i.event.account_id, i.event.sender_ref,
                                                  i.event.occurred_at, i.event.event_key)):
            event = item.event
            result = engine.ingest([item], CoreDirectory(self.db))
            if result["processed"]:
                quota(self.db, self._digest("inbox", event.tenant, event.account_id), 120)
                quota(self.db, self._digest("in", event.sender_ref), 8)
                count += 1
        return count

    def send(self, message):
        db = self.db
        with db.begin():
            active = None
            if message.channel == Channel.WEBCHAT:
                # O ingresso pode estar com a sessão de chat travada enquanto espera
                # a conversa que o despachante já travou. Adiar antes de aceitar.
                try:
                    with db.begin_nested():
                        active = query(db, """SELECT cookie FROM omni_session WHERE origin=:origin
                            AND sender=:sender AND closed_at IS NULL AND expires>clock_timestamp() FOR SHARE NOWAIT""",
                            origin=message.account_id, sender=message.sender_ref).first()
                except DBAPIError as exc:
                    if getattr(exc.orig, "sqlstate", None) != "55P03":
                        raise
                    return SendResult(False, blocked_reason="chat_session_busy", retryable=True)
            row = query(db, """SELECT o.state AS delivery_state, c.state, c.last_inbound_at FROM connect_conversations c
                JOIN connect_outbox o ON o.conversation_id=c.id AND o.tenant=c.tenant
                WHERE o.id=:delivery AND o.author_id IS NOT DISTINCT FROM :author
                AND (o.autonomy IS NOT NULL)=:autonomous AND c.id=:cid AND c.tenant=:tenant
                AND c.channel=:channel AND c.account_id=:account AND c.sender_ref=:sender""", delivery=message.idempotency_key, author=message.approved_by,
                autonomous=message.autonomous, cid=message.conversation_id, tenant=message.tenant,
                channel=message.channel.value,
                account=message.account_id, sender=message.sender_ref).first()
            if not row:
                return SendResult(False, blocked_reason="approval_required")
            ref = "sim-" + message.idempotency_key
            if self._accepted(message.idempotency_key):
                return SendResult(True, provider_ref=ref)
            if row.delivery_state != "sending":
                return SendResult(False, blocked_reason="approval_required")
            if row.state == "blocked" or (self.clock()-row.last_inbound_at).total_seconds() >= 86400:
                return SendResult(False, blocked_reason="reply_denied")
            if message.channel == Channel.WEBCHAT and not active:
                return SendResult(False, blocked_reason="session_closed")
            try:
                quota(db, self._digest("out", message.sender_ref), 8)
            except Refused:
                return SendResult(False, blocked_reason="rate_limited", retryable=True, retry_after=60)
            require_send_lock(required=True)  # a conversa continua travada pelo portão do motor
            query(db, "INSERT INTO omni_accept(delivery) VALUES (:id)", id=message.idempotency_key)
            return SendResult(True, provider_ref=ref)

    def _accepted(self, delivery):
        return query(self.db, "SELECT seq FROM omni_accept WHERE delivery=:id", id=delivery).scalar()

    def lookup(self, delivery):
        with self.db.begin():
            return ("sent", "sim-" + delivery) if self._accepted(delivery) else None


def bind_lab(engine, settings, db):
    if not settings.connect_omnichannel_lab:
        return engine
    if (settings.env == "prod" or settings.connect_cloud_transport == "graph_http"
            or db.get_bind().dialect.name != "postgresql"):
        raise PermissionError("omnichannel_lab_requires_simulated_postgres")
    transport = Transport(db, settings.connect_identity_key.get_secret_value().encode(),
                          settings.connect_sim_secret.get_secret_value().encode(), engine.clock)
    engine.adapters = {**engine.adapters, transport.name: transport}
    engine.accounts = engine.accounts.copy()
    for channel, accounts in ((Channel.WEBCHAT, SITES), (Channel.INSTAGRAM, PROFILES)):
        for account, tenant in accounts.items():
            engine.accounts[channel.value, account] = ChannelAccount(tenant, channel, account, transport.name)
    return engine
