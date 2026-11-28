"""Aplicação opcional, montada explicitamente com um banco de laboratório."""
from datetime import date
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from .. import build_simulation
from ..contracts import Channel, ChannelAccount
from ..directory import CoreDirectory
from ..engine import ConnectError
from ..omnichannel_lab.database import Transport
from ..store import SqlStore
from ...config import get_settings
from ...db import get_db
from ...errors import install_error_handling
from ...security import ROLE_GESTOR, ROLE_OPERACIONAL, can_access_eeg, get_current_user, user_effective_roles
from . import metrics, outreach, workflow
from .contracts import Command, PatientSearch, Tenant


def authorize(tenant, user, *, metrics_only=False):
    roles = user_effective_roles(user)
    if tenant == "eeglife" and not can_access_eeg(user):
        raise HTTPException(403, "brand_access_required")
    if metrics_only:
        allowed = ROLE_GESTOR in roles
    elif tenant == "eeglife":
        allowed = bool(roles & {"admin", "eeg_operador"})
    else:
        allowed = ROLE_OPERACIONAL in roles
    if not allowed:
        raise HTTPException(403, "role_required")


def create_app(database, *, identity_key, signature_key, cipher, clock=None):
    """Recebe o engine local descartável. Usa somente o adaptador SQL simulado."""
    if get_settings().env == "prod" or database.dialect.name != "postgresql":
        raise PermissionError("commercial_requires_simulated_postgresql")
    if min(len(identity_key), len(signature_key)) < 32 or identity_key == signature_key:
        raise ValueError("invalid_simulation_keys")
    if cipher.uses_key(identity_key) or cipher.uses_key(signature_key):
        raise ValueError("simulation_keys_must_be_independent")
    template = build_simulation(signature_key, identity_key, clock=clock)
    app = FastAPI(title="Connect CRM · laboratório", docs_url=None, redoc_url=None, openapi_url=None)
    install_error_handling(app)

    @app.exception_handler(ConnectError)
    async def connect_error(request, exc):
        return JSONResponse({"detail": exc.code}, status_code=exc.status)

    def auth_db():
        with Session(database) as db:
            yield db

    app.dependency_overrides[get_db] = auth_db

    def connect(db):
        engine = template.with_store(SqlStore(db, cipher))
        transport = Transport(db, identity_key, signature_key, engine.clock)
        engine.adapters = {transport.name: transport}
        engine.accounts = {
            (channel, account): ChannelAccount(tenant, Channel(channel), account, transport.name)
            for (channel, account), tenant in workflow.ACCOUNTS.items()
        }
        return engine

    base = "/api/v1/connect/commercial/{tenant}"

    @app.get(base + "/metrics")
    def conversion_metrics(tenant: Tenant, start: date, end: date, user=Depends(get_current_user)):
        authorize(tenant, user, metrics_only=True)
        with Session(database) as db:
            return metrics.conversions(db, tenant, start, end, template.clock())

    @app.get(base + "/leads")
    def lead_queue(tenant: Tenant, offset: int = Query(default=0, ge=0), user=Depends(get_current_user)):
        authorize(tenant, user)
        with Session(database) as db:
            return workflow.lead_queue(db, tenant, user, template.clock(), offset)

    @app.get(base + "/conversations/{cid}")
    def state(tenant: Tenant, cid: UUID, user=Depends(get_current_user)):
        authorize(tenant, user)
        with Session(database) as db:
            conversation, _ = workflow.locked_conversation(db, tenant, str(cid), user)
            return workflow.context(db, conversation, CoreDirectory(db))

    @app.post(base + "/conversations/{cid}/patients/search")
    def patients(tenant: Tenant, cid: UUID, payload: PatientSearch, user=Depends(get_current_user)):
        authorize(tenant, user)
        with Session(database) as db:
            conversation, _ = workflow.locked_conversation(db, tenant, str(cid), user)
            return {"items": workflow.patient_matches(db, conversation, payload.term)}

    @app.get(base + "/conversations/{cid}/review/{task_id}")
    def review(tenant: Tenant, cid: UUID, task_id: UUID, user=Depends(get_current_user)):
        authorize(tenant, user)
        with Session(database) as db:
            now = template.clock()
            conversation, active = workflow.locked_conversation(db, tenant, str(cid), user)
            directory = CoreDirectory(db)
            person = workflow.require_person(db, conversation, directory)
            link, lead = workflow.linked_lead(db, conversation, person)
            outreach.check_policy(db, conversation, directory, active, now)
            task, preview, proof = outreach.review(db, conversation, lead, link, str(task_id),
                                                   user, identity_key, now)
            return {"task_id": task.id, "preview": preview, "review": proof, "simulated": True}

    @app.post(base + "/conversations/{cid}/commands")
    def command(tenant: Tenant, cid: UUID, payload: Command, request: Request,
                user=Depends(get_current_user)):
        authorize(tenant, user)
        # A transação externa inclui os commits intermediários das operações canônicas.
        with database.begin() as connection, Session(
            connection, join_transaction_mode="create_savepoint", expire_on_commit=False
        ) as db:
            conversation, active = workflow.locked_conversation(db, tenant, str(cid), user)
            return workflow.execute(db, connect(db), conversation, active, payload, request,
                                    user, identity_key, template.clock())

    @app.middleware("http")
    async def no_store(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    return app
