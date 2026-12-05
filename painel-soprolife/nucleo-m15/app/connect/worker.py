"""CONNECT-02-C — despachante do outbox do Connect (somente simulação, nunca prod).

Cada passada abre uma sessão própria, roda `engine.dispatch_due` e fecha.
Toda decisão é refeita sob a trava da conversa, então vários despachantes
(threads, processos, a própria requisição de resposta) podem coexistir sem
enviar o mesmo item duas vezes. Nada é logado além de contagens por estado.
"""
from __future__ import annotations

from datetime import timedelta
import logging
import threading

log = logging.getLogger("m15.connect.outbox")


def make_engine(settings, *, template=None):
    """Motor ligado ao repositório SQL, reutilizando o modelo (contas/adaptadores) quando houver."""
    from . import build_simulation
    from .crypto import keyring_from_settings
    from .store import SqlStore
    if settings.env == "prod" or not settings.connect_enabled:
        raise PermissionError("connect_outbox_refused")
    keys = tuple(v.get_secret_value().encode() for v in (settings.connect_sim_secret, settings.connect_identity_key))
    engine = template or build_simulation(*keys,
                                          retention=timedelta(hours=settings.connect_content_retention_hours),
                                          cloud_stage=settings.connect_whatsapp_cloud_stage, env=settings.env,
                                          settings=settings)
    receiver = settings.whatsapp_identity_key.get_secret_value().encode() if settings.whatsapp_identity_key else b""
    cipher = keyring_from_settings(settings, other_secrets=(*keys, receiver))

    def bind(session):
        bound = engine.with_store(SqlStore(
            session, cipher, receipt_retention=timedelta(days=settings.connect_receipt_retention_days),
            metadata_retention=timedelta(days=settings.connect_metadata_retention_days)))
        if settings.connect_soprana_kb_source == "published":
            # CONNECT-05-C — o despachante confere a base antes de cada tentativa.
            from .learning import PublishedKnowledge
            bound = bound.with_knowledge(PublishedKnowledge(session))
        from .omnichannel_lab.database import bind_lab
        from .channel_controls import bind_controls
        from .autonomy import bind as bind_autonomy
        from .privacy_engine import bind as bind_privacy   # CONNECT-PRIVACY-02
        return bind_privacy(bind_autonomy(bind_controls(bind_lab(bound, settings, session), settings, session),
                                          settings, session), settings)
    return engine, bind


def run_once(bind, session_factory, *, limit: int = 20) -> dict[str, int]:
    from .directory import CoreDirectory
    session = session_factory()
    try:
        return bind(session).dispatch_due(CoreDirectory(session), limit=limit)
    finally:
        session.close()


class OutboxWorker(threading.Thread):
    def __init__(self, bind, session_factory, interval: float):
        super().__init__(name="connect-outbox", daemon=True)
        self._bind, self._factory, self._interval = bind, session_factory, interval
        self._stop = threading.Event()

    def run(self):
        while not self._stop.is_set():
            try:
                counts = run_once(self._bind, self._factory)
                if counts:
                    log.info("connect outbox: %s", counts)   # só contagens por estado
            except Exception as exc:                         # noqa: BLE001 — nunca derruba a API
                log.warning("connect outbox: passada falhou (%s)", type(exc).__name__)
            self._stop.wait(self._interval)

    def stop(self):
        self._stop.set()
