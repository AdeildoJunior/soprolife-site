"""Entradas HTTP exclusivas da simulação local CONNECT-08-B."""
from pathlib import Path
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .connect import ConnectRoute, _engine, _read_body
from ..config import get_settings
from ..db import get_db
from ..connect.adapters import keyed_digest
from ..connect.contracts import Channel
from ..connect.engine import ConnectError
from ..connect.omnichannel_lab import Refused, SITES
from ..connect.omnichannel_lab.database import query, quota
from ..connect.crypto import Sealed

router = APIRouter(prefix="/connect/lab", route_class=ConnectRoute)
COOKIE = "__Host-connect08"
WIDGET = Path(__file__).resolve().parents[1] / "connect/omnichannel_lab/widget.html"


@router.get("/widget")
def widget():
    return FileResponse(WIDGET, media_type="text/html")


def process(request, action, raw, db):
    settings = get_settings()
    if not settings.connect_omnichannel_lab or db.get_bind().dialect.name != "postgresql":
        raise HTTPException(404, "lab_disabled")
    with db.begin(), Session(bind=db.connection(), join_transaction_mode="create_savepoint") as session:
        engine = _engine(request, session)
        lab = engine.adapters["omnichannel_lab"]
        if action == "instagram":
            items = lab.instagram_items(raw, request.headers.get("x-hub-signature-256"))
            processed = lab.ingest(engine, items)
            session.commit()
            return {"processed": processed}
        origin = request.headers.get("origin")
        if origin not in SITES or origin != str(request.base_url).rstrip("/"):
            raise Refused("invalid_origin")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise Refused("invalid_body")
        if action == "open":
            if engine.channel_controls is not None:
                account = engine.account("webchat", origin)
                if engine.channel_controls.mode(session, account, lock=True) == "paused":
                    raise HTTPException(503, "connect_channel_paused")
            token, csrf = lab.open_chat(origin, request.client.host, consent=data.get("consent"))
            response = JSONResponse({"csrf": csrf})
            response.set_cookie(COOKIE, token, secure=True, httponly=True, samesite="strict", max_age=1800)
        else:
            token = request.cookies.get(COOKIE, "")
            subject = lab.session(origin, token, request.headers.get("x-chat-csrf", ""))
            if action == "close":
                query(session, "UPDATE omni_session SET closed_at=now() WHERE subject=:subject", subject=subject)
                response = JSONResponse({"closed": True})
                response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict")
            elif action == "message":
                event = (Channel.WEBCHAT, origin, SITES[origin], subject, data.get("id"),
                         data.get("text"), engine.clock(), data.get("reply_id"))
                response = {"processed": lab.ingest(engine, [event])}
            elif action == "poll":
                after = data.get("after", 0)
                if type(after) is not int or not 0 <= after < 2**63:
                    raise Refused("invalid_cursor")
                sender = lab._digest("sender", SITES[origin], "webchat", origin, subject)
                quota(session, lab._digest("poll", sender), 30)
                rows = query(session, """SELECT a.seq,m.* FROM omni_accept a
                    JOIN connect_outbox o ON o.id=a.delivery
                    JOIN connect_conversations c ON c.id=o.conversation_id AND c.tenant=o.tenant
                    JOIN connect_messages m ON m.id=o.message_id AND m.tenant=c.tenant
                    WHERE c.tenant=:tenant AND c.account_id=:origin AND c.channel='webchat'
                    AND c.sender_ref=:sender AND m.content_state='present' AND m.expires_at>now()
                    AND a.seq>:after ORDER BY a.seq LIMIT 20""",
                    tenant=SITES[origin], origin=origin, sender=sender, after=after).all()
                response = {"after": rows[-1].seq if rows else after, "messages": [
                    engine.store.cipher.open(Sealed(r.content_key_version, bytes(r.content_nonce),
                                                    bytes(r.content_ct)), tenant=r.tenant,
                                             kind="message", object_id=r.id) for r in rows]}
            else:
                raise HTTPException(404)
        session.commit()
        return response


def limit_requests(request, db):
    # Transação independente: erros de assinatura, CSRF e corpo também consomem cota.
    if db.get_bind().dialect.name != "postgresql":
        raise HTTPException(503, "lab_requires_postgres")
    origin = str(request.base_url).rstrip("/")
    scope = origin if origin in SITES else "direct"
    key = request.state.connect_keys[1]
    with db.begin():
        quota(db, keyed_digest(key, "omni-request-site", scope), 1200)
        quota(db, keyed_digest(key, "omni-request-peer", scope + "|" + request.client.host), 180)


@router.post("/{action}")
async def ingress(action: str, request: Request, db: Session = Depends(get_db)):
    if action not in {"instagram", "open", "message", "poll", "close"}:
        raise HTTPException(404)
    try:
        await run_in_threadpool(limit_requests, request, db)
        raw = await _read_body(request, 65536)
        return await run_in_threadpool(process, request, action, raw, db)
    except ConnectError as exc:
        raise HTTPException(exc.status, exc.code) from None
    except Refused as exc:
        raise HTTPException(429 if str(exc) == "rate_limited" else 403, str(exc)) from None
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError, OSError, RecursionError):
        raise HTTPException(400, "invalid_envelope") from None
