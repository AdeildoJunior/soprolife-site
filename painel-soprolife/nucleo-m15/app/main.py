"""Aplicação FastAPI do Núcleo Operacional Nativo M15.

Execução local oficial (nunca expor publicamente):
  python -m app.serve
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import __version__
from .config import get_settings
from .errors import install_error_handling
from .routers import (
    admin_users,
    command_center,
    partnership_center,
    attendances,
    auth,
    crm,
    funnel,
    whatsapp,
    connect,
    soprana,
    eeg,
    finance,
    fiscal,
    followups,
    health,
    imports_audit,
    marketing,
    operations,
    partners,
    partner_shares,
    pastore,
    patient_results,
    people,
    reports,
    profit,
)


def create_app() -> FastAPI:
    settings = get_settings()
    # fail-closed: valida o segredo já na subida em prod
    settings.resolved_auth_secret()
    app = FastAPI(
        title="SoproLife Núcleo Operacional M15",
        version=__version__,
        docs_url="/docs" if settings.env == "dev" else None,
        redoc_url=None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    )
    install_error_handling(app)
    prefix = "/api/v1"
    app.include_router(health.router, prefix=prefix)
    app.include_router(auth.router, prefix=prefix)
    app.include_router(command_center.router, prefix=prefix)
    app.include_router(partnership_center.router, prefix=prefix)
    app.include_router(people.router, prefix=prefix)
    app.include_router(operations.router, prefix=prefix)
    app.include_router(attendances.router, prefix=prefix)
    app.include_router(partners.router, prefix=prefix)
    app.include_router(pastore.router, prefix=prefix)
    app.include_router(followups.router, prefix=prefix)
    app.include_router(crm.router, prefix=prefix)
    app.include_router(funnel.router, prefix=prefix)
    app.include_router(whatsapp.router, prefix=prefix)
    app.include_router(connect.router, prefix=prefix)  # CONNECT-01: 404 até M15_CONNECT_ENABLED
    app.include_router(connect.callback_router, prefix=prefix)  # portões externos, fechados neste build
    if (settings.connect_enabled and settings.connect_omnichannel_lab and settings.env != "prod"
            and settings.connect_persistence == "database" and settings.connect_cloud_transport != "graph_http"):
        from .routers import omnichannel_lab
        app.include_router(omnichannel_lab.router, prefix=prefix)
    app.include_router(soprana.router, prefix=prefix)  # CONNECT-05-A: mesmos portões do Connect
    if settings.connect_enabled and settings.env != "prod":
        from .routers import connect_privacy  # CONNECT-PRIVACY-ONBOARDING: laboratório, nada ativado
        app.include_router(connect_privacy.router, prefix=prefix)
    if settings.connect_enabled and settings.connect_pix_lab and settings.env != "prod":
        from .routers import pix_lab_panel  # CONNECT-INTEGRATION-03: laboratório Pix, banco próprio
        app.include_router(pix_lab_panel.router, prefix=prefix)
    app.include_router(marketing.router, prefix=prefix)
    app.include_router(finance.router, prefix=prefix)
    app.include_router(profit.router, prefix=prefix)
    app.include_router(partner_shares.router, prefix=prefix)
    app.include_router(fiscal.router, prefix=prefix)
    app.include_router(imports_audit.router, prefix=prefix)
    app.include_router(admin_users.router, prefix=prefix)
    # M26.4 — registrado ANTES de `reports` de propósito. Os dois usam o
    # prefixo /laudos; deixar o específico primeiro remove qualquer dúvida
    # sobre quem casa `/laudos/{id}/acesso-resultado`.
    app.include_router(patient_results.router, prefix=prefix)
    app.include_router(reports.router, prefix=prefix)
    # EEGLife (Fase 2A). Todas as rotas exigem require_eeg_access no servidor.
    from .routers import eeg_fiscal, eeg_operations
    app.include_router(eeg.router, prefix=prefix)
    app.include_router(eeg_fiscal.router, prefix=prefix)
    app.include_router(eeg_operations.router, prefix=prefix)
    _connect_outbox_worker(app, settings)
    return app


def _connect_outbox_worker(app: FastAPI, settings) -> None:
    """CONNECT-02-C — despachante opcional do outbox (simulação; recusado em prod)."""
    if not (settings.connect_outbox_worker and settings.connect_enabled and settings.env != "prod"
            and settings.connect_persistence == "database"):
        return

    def start():
        from .connect.worker import OutboxWorker, make_engine
        from .db import get_sessionmaker
        template, bind = make_engine(settings)
        app.state.connect_engine = template      # o mesmo adaptador simulado da API
        app.state.connect_outbox_worker = OutboxWorker(bind, get_sessionmaker(),
                                                       settings.connect_outbox_poll_seconds)
        app.state.connect_outbox_worker.start()

    def stop():
        worker = getattr(app.state, "connect_outbox_worker", None)
        if worker:
            worker.stop()
    app.add_event_handler("startup", start)
    app.add_event_handler("shutdown", stop)


app = create_app()
