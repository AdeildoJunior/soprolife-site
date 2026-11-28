"""Standalone ASGI interface for authenticated lab operators and simulated webhooks."""

import hashlib
import hmac
import json
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .lab import PixLabError
from .persistent import Operator, PersistentPixLab


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    financial_entry_id: str = Field(max_length=36)
    amount: str = Field(max_length=24)
    destination: str = Field(max_length=64)
    idempotency_key: str = Field(max_length=64)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot: str = Field(pattern=r"^[0-9a-f]{64}$")


def create_lab_app(lab: PersistentPixLab, credentials: dict[str, Operator]) -> FastAPI:
    """Pass synthetic bearer credentials explicitly, using separate tokens per operator."""
    if not credentials or any(len(key) < 32 for key in credentials):
        raise ValueError("explicit synthetic operator credentials required")
    grants = tuple((hashlib.sha256(key.encode()).digest(), actor) for key, actor in credentials.items())
    app = FastAPI(title="Connect Pix Lab", docs_url=None, redoc_url=None, openapi_url=None)

    def operator(request: Request) -> Operator:
        header = request.headers.get("Authorization", "")
        if header.startswith("Bearer ") and len(header) <= 512:
            token = hashlib.sha256(header[7:].encode()).digest()
            for expected, actor in grants:
                if hmac.compare_digest(expected, token):
                    return actor
        raise HTTPException(status_code=401, detail="lab_authentication_required")

    @app.exception_handler(PixLabError)
    async def pix_error(_request, exc):
        return JSONResponse({"detail": exc.code}, status_code=exc.status)

    @app.post("/charges", status_code=201)
    def prepare(proposal: Proposal, actor: Operator = Depends(operator)):
        charge_id = lab.prepare(actor, proposal.financial_entry_id, proposal.amount,
                                proposal.destination, proposal.idempotency_key)
        return lab.get(actor, charge_id)

    @app.get("/charges/{charge_id}")
    def get(charge_id: UUID, actor: Operator = Depends(operator)):
        return lab.get(actor, charge_id)

    @app.post("/charges/{charge_id}/approve")
    def approve(charge_id: UUID, decision: Decision, actor: Operator = Depends(operator)):
        lab.approve(actor, charge_id, decision.snapshot)
        return lab.get(actor, charge_id)

    @app.post("/charges/{charge_id}/reconcile")
    def reconcile(charge_id: UUID, actor: Operator = Depends(operator)):
        return lab.reconcile(actor, charge_id)

    @app.post("/webhook", status_code=202)
    async def webhook(request: Request):
        from starlette.concurrency import run_in_threadpool

        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                raise HTTPException(status_code=413, detail="webhook_payload_too_large")
            body.extend(chunk)
        try:
            event = json.loads(body)
        except (ValueError, RecursionError):
            raise HTTPException(status_code=400, detail="invalid_webhook_payload") from None
        outcome = await run_in_threadpool(
            lab.receive_webhook, event, request.headers.get("X-Pix-Lab-Signature", "")
        )
        return {"outcome": outcome}

    return app
