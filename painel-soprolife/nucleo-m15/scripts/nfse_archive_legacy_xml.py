"""Inventory and archive indexed NFS-e originals with zero calls to SEFIN."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from app.config import get_settings
from app.db import get_sessionmaker
from app.models import FiscalDocument, User
from app.security import ROLE_ADMIN, user_has_explicit_role
from app.services import nfse, nfse_documents as documents


def inventory(sessionmaker, settings, *, actor_id=None, include_pending_ids=False):
    """Actor authorizes the local archive. A missing actor selects read-only."""
    where = (FiscalDocument.environment == "production",
             FiscalDocument.state.in_(("issued", "cancelled")))
    with sessionmaker() as db:
        if actor_id:
            actor = db.get(User, actor_id)
            if not actor or not actor.ativo or not user_has_explicit_role(actor, ROLE_ADMIN):
                raise ValueError("O arquivamento exige um administrador ativo.")
        ids = db.scalars(select(FiscalDocument.id).where(*where).order_by(FiscalDocument.id)).all()

    counts = Counter()
    pending = []
    for doc_id in ids:
        with sessionmaker() as db:
            if not actor_id and db.get_bind().dialect.name == "postgresql":
                db.execute(text("SET TRANSACTION READ ONLY"))
            query = select(FiscalDocument).where(FiscalDocument.id == doc_id, *where)
            doc = db.scalar(query.with_for_update() if actor_id else query)
            if doc is None:
                counts["state_changed"] += 1
                continue
            attempt = documents.authorized_attempt(db, doc.id)
            rows = documents.xml_rows(db, doc.id)
            try:
                if attempt is None:
                    raise documents.DocumentError("fiscal_access_key_unavailable")
                data = documents.legacy_original(settings, rows, attempt.external_id)
            except documents.DocumentError as exc:
                reason = str(exc)
                counts[reason] += 1
                if include_pending_ids:
                    pending.append({"document_id": doc.id, "reason": reason})
                continue
            if rows[0].xml_gzip is not None:
                counts["already_archived"] += 1
                continue
            if actor_id:
                artifact = documents.store_original(db, doc, attempt, data, attempt.external_id, actor_id)
                nfse.record(db, "nfse_legacy_xml_archived", "fiscal_document", doc.id, actor_id,
                            evidencia_nfse_recebida_sha256=artifact.sha256)
                db.commit()
            counts["archived" if actor_id else "ready_to_archive"] += 1
    report = {"mode": "apply" if actor_id else "plan", "counts": dict(counts)}
    if include_pending_ids:
        report["pending"] = pending
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="grava os XMLs locais íntegros no PostgreSQL")
    parser.add_argument("--actor-id", type=UUID, help="UUID do administrador responsável pelo apply")
    parser.add_argument("--list-pending", action="store_true", help="inclui UUIDs técnicos em relatório privado")
    args = parser.parse_args(argv)
    if args.apply != bool(args.actor_id):
        parser.error("--apply e --actor-id devem ser informados juntos")
    settings = get_settings()
    if settings.nfse_environment != "production" or make_url(settings.database_url).get_backend_name() != "postgresql":
        parser.error("Configure o ambiente fiscal production e uma conexão PostgreSQL explícita.")
    try:
        report = inventory(get_sessionmaker(), settings, actor_id=str(args.actor_id) if args.apply else None,
                           include_pending_ids=args.list_pending)
    except ValueError:
        parser.error("Operação recusada. Confira o administrador e o ambiente fiscal.")
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
