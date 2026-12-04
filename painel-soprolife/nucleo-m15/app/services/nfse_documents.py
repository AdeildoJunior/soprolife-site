"""Authorized NFS-e evidence. Access always starts at a local fiscal document."""
from __future__ import annotations

import gzip
import json
import re
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zlib import error as ZlibError

from lxml import etree
from sqlalchemy import select

from ..models import AuditLog, FiscalArtifact, FiscalAttempt, FiscalDocument, FiscalIssuanceRequest
from .nfse_national.artifacts import FiscalArtifactStorageError, read_artifact
from .nfse_national.wire import decode_b64_gzip_xml
from .nfse_national.identifiers import (
    MAX_XML_BYTES, NFSE_XML_NS, InvalidIdentifierError, assert_nfse_access_key,
    nfse_access_key_id, parse_nfse_info,
)

PUBLIC_URL = "https://www.nfse.gov.br/ConsultaPublica/?tpc=1&chave="
PORTAL_OBSERVATION = "fiscal.portal_observed"
SEFIN_EVENT = "fiscal.nfse_event_confirmed"
PORTAL_EVENT_CODES = {
    "cancelada": "101101", "substituida": "105102", "cancelada_deferida": "105104",
    "cancelada_oficio": "305101", "rejeicao_prestador": "202205",
    "rejeicao_vinculada": "203206", "rejeicao_intermediario": "204207",
}
CANCELLATION_CODES = {"101101", "105102", "105104", "305101"}
TERMINAL_STATES = {"issued", "failed", "cancelled", "uncertain", "issuing", "reconciling"}
NS = {"n": NFSE_XML_NS}


class DocumentError(ValueError):
    """Fixed diagnostic code safe for the API and the worker audit."""


def xml_text(node, path):
    if node is None:
        return ""
    namespaced = "/".join(f"n:{part}" for part in path.split("/"))
    return (node.findtext(namespaced, namespaces=NS) or "").strip()


def parse_xml(data: bytes):
    try:
        node = parse_nfse_info(data)
        key = assert_nfse_access_key(node.get("Id"))
    except InvalidIdentifierError as exc:
        raise DocumentError("fiscal_xml_invalid") from exc
    return node, key


def authorized_xml(data: bytes, key: str, *, require_environment: bool = False):
    node, actual = parse_xml(data)
    if actual != nfse_access_key_id(key):
        raise DocumentError("fiscal_xml_key_conflict")
    environment = node.findtext("n:DPS/n:infDPS/n:tpAmb", namespaces=NS)
    if environment != "1" and (environment is not None or require_environment):
        raise DocumentError("fiscal_xml_environment_conflict")
    return node


def attempts(document_id: str):
    return select(FiscalAttempt).where(FiscalAttempt.document_id == document_id)


def authorized_attempt(db, document_id: str):
    rows = db.scalars(attempts(document_id).where(
        FiscalAttempt.phase == "completed", FiscalAttempt.environment == "production",
        FiscalAttempt.operation.in_(("issue", "reconcile", "import")),
        FiscalAttempt.outcome == "issued", FiscalAttempt.reconciliation_required.is_(False),
        FiscalAttempt.provider.in_(("production", "external_manual")),
        FiscalAttempt.external_id.is_not(None),
    ).order_by(FiscalAttempt.number.desc())).all()
    try:
        keys = {nfse_access_key_id(row.external_id) for row in rows}
    except InvalidIdentifierError:
        return None
    return rows[0] if len(keys) == 1 else None


def xml_rows(db, document_id: str):
    return db.scalars(select(FiscalArtifact).where(
        FiscalArtifact.document_id == document_id, FiscalArtifact.kind == "nfse_xml",
    ).order_by(FiscalArtifact.xml_gzip.is_not(None).desc(), FiscalArtifact.created_at.desc())).all()


def verified_bytes(settings, artifact: FiscalArtifact) -> bytes:
    try:
        if artifact.xml_gzip is not None:
            with gzip.GzipFile(fileobj=BytesIO(artifact.xml_gzip)) as stream:
                data = stream.read(MAX_XML_BYTES + 1)
            if len(data) > MAX_XML_BYTES:
                raise DocumentError("fiscal_artifact_integrity_failed")
        else:
            data = read_artifact(settings.resolved_fiscal_artifacts_storage_dir(create=False),
                                 Path(artifact.storage_relative_path),
                                 max_bytes=MAX_XML_BYTES if artifact.kind == "nfse_xml" else None)
    except (FiscalArtifactStorageError, OSError, EOFError, ZlibError) as exc:
        raise DocumentError("fiscal_artifact_unavailable") from exc
    except ValueError as exc:
        if isinstance(exc, DocumentError):
            raise
        raise DocumentError("fiscal_artifact_unavailable") from exc
    if len(data) != artifact.size_bytes or sha256(data).hexdigest() != artifact.sha256:
        raise DocumentError("fiscal_artifact_integrity_failed")
    return data


def legacy_original(settings, rows, key: str) -> bytes:
    """Read the indexed legacy file at its canonical location and validate it."""
    if not rows:
        raise DocumentError("fiscal_xml_not_indexed")
    data = verified_bytes(settings, rows[0])
    authorized_xml(data, key, require_environment=True)
    if any(row.sha256 != rows[0].sha256 for row in rows):
        raise DocumentError("fiscal_xml_digest_conflict")
    return data


def store_original(db, doc, attempt, data: bytes, key: str, actor: str):
    """Caller holds the document row lock. Preserve legacy evidence on conflict."""
    authorized_xml(data, key)
    digest = sha256(data).hexdigest()
    rows = xml_rows(db, doc.id)
    if any(row.sha256 != digest for row in rows):
        raise DocumentError("fiscal_xml_digest_conflict")
    existing = next((row for row in rows if row.xml_gzip is not None), None)
    if existing:
        verified_bytes(None, existing)
        return existing
    row = FiscalArtifact(document_id=doc.id, attempt_id=attempt.id, kind="nfse_xml",
                         storage_relative_path="", sha256=digest, size_bytes=len(data),
                         xml_gzip=gzip.compress(data, compresslevel=9, mtime=0), created_by=actor)
    db.add(row)
    return row


def find_by_key(db, supplied: str):
    key = nfse_access_key_id(supplied)
    ids = db.scalars(select(FiscalAttempt.document_id).join(
        FiscalDocument, FiscalDocument.id == FiscalAttempt.document_id).where(
        FiscalDocument.environment == "production", FiscalAttempt.environment == "production",
        FiscalDocument.state.in_(TERMINAL_STATES), FiscalAttempt.phase == "completed",
        FiscalAttempt.external_id.in_((key, key.removeprefix("NFS"))),
    ).distinct().limit(2)).all()
    return ids[0] if len(ids) == 1 else None


def decode_event(body: bytes, key: str, code: str) -> bytes:
    """Registered event at the official key/type/sequence endpoint."""
    try:
        payload = json.loads(body)
        if not isinstance(payload, dict) or payload.get("tipoAmbiente") != 1:
            raise DocumentError("fiscal_authority_event_invalid")
        raw = decode_b64_gzip_xml(payload.get("eventoXmlGZipB64"))
        root = etree.fromstring(raw, etree.XMLParser(
            resolve_entities=False, load_dtd=False, no_network=True, huge_tree=False))
    except (ValueError, etree.XMLSyntaxError) as exc:
        raise DocumentError("fiscal_authority_event_invalid") from exc
    event = root.find("n:infEvento", NS)
    if root.getroottree().docinfo.doctype or root.tag != f"{{{NFSE_XML_NS}}}evento" or event is None:
        raise DocumentError("fiscal_authority_event_invalid")
    petition = event.find("n:pedRegEvento/n:infPedReg", NS)
    signature = root.find("{http://www.w3.org/2000/09/xmldsig#}Signature")
    if (petition is None or signature is None or event.get("Id") != f"EVT{key}{code}001"
            or event.findtext("n:nSeqEvento", namespaces=NS) != "001"
            or petition.findtext("n:tpAmb", namespaces=NS) != "1"
            or petition.findtext("n:chNFSe", namespaces=NS) != key
            or petition.find(f"n:e{code}", NS) is None):
        raise DocumentError("fiscal_authority_event_invalid")
    return raw


def confirmed_event(db, document_id: str, *, cancellation_only: bool = False):
    rows = db.scalars(select(AuditLog).where(
        AuditLog.entidade == "fiscal_document", AuditLog.entidade_id == document_id,
        AuditLog.acao == SEFIN_EVENT,
    ).order_by(AuditLog.id.desc())).all()
    catalog = CANCELLATION_CODES if cancellation_only else PORTAL_EVENT_CODES.values()
    return next((row for row in rows if (row.detalhes or {}).get("codigo") in catalog), None)


def latest_observation(db, document_id: str):
    log = db.scalars(select(AuditLog).where(
        AuditLog.entidade == "fiscal_document", AuditLog.entidade_id == document_id,
        AuditLog.acao == PORTAL_OBSERVATION,
    ).order_by(AuditLog.id.desc()).limit(1)).first()
    return ((log.detalhes or {}).get("status"), log.ts_utc) if log else (None, None)


def status(db, doc):
    attempt = authorized_attempt(db, doc.id)
    current = db.scalars(attempts(doc.id).where(FiscalAttempt.phase == "completed")
                         .order_by(FiscalAttempt.number.desc()).limit(1)).first()
    portal, observed_at = latest_observation(db, doc.id)
    last_issue = db.scalars(select(AuditLog).where(
        AuditLog.entidade == "fiscal_document", AuditLog.entidade_id == doc.id,
        AuditLog.acao == "fiscal.issue_completed",
    ).order_by(AuditLog.id.desc()).limit(1)).first()
    issue_detail = (last_issue.detalhes or {}) if last_issue else {}
    issue_codes = issue_detail.get("sefin_erro_codigos") or []
    key = nfse_access_key_id(attempt.external_id).removeprefix("NFS") if attempt else None
    event = confirmed_event(db, doc.id)
    cancellation = event if event and event.detalhes["codigo"] in CANCELLATION_CODES else (
        confirmed_event(db, doc.id, cancellation_only=True) if event else None)
    effective_state = "cancelled" if cancellation else doc.state
    lookup = db.scalars(select(FiscalIssuanceRequest).where(
        FiscalIssuanceRequest.document_id == doc.id, FiscalIssuanceRequest.kind == "reconcile",
        FiscalIssuanceRequest.finished_at.is_not(None),
    ).order_by(FiscalIssuanceRequest.finished_at.desc()).limit(1)).first()
    if portal in PORTAL_EVENT_CODES:
        comparison = ("evento_confirmado" if event and event.detalhes["codigo"] == PORTAL_EVENT_CODES[portal]
                      else "conferir_evento_vinculado")
    elif portal in {"indisponivel", "nao_localizada"}:
        comparison = "visibilidade_pendente"
    elif portal == "autorizada":
        comparison = "conferir_divergencia" if effective_state != "issued" else "coincidente"
    elif portal == "rejeicao_dps":
        comparison = "coincidente" if doc.state == "failed" else "conferir_divergencia"
    else:
        comparison = None
    return {
        "id": doc.id, "state": effective_state, "public_url": PUBLIC_URL + key if key else None,
        "authorization_at": attempt.completed_at if attempt else None,
        "last_attempt_at": current.completed_at if current else None,
        "last_outcome": current.outcome if current else None,
        "last_error": current.error_code if current else None,
        "issue_codes": [code for code in issue_codes
                        if isinstance(code, str) and re.fullmatch(r"[A-Z][0-9]{3,6}", code)],
        "portal_observation": portal, "portal_observed_at": observed_at,
        "comparison": comparison,
        "sefin_event": event.detalhes["codigo"] if event else None,
        "sefin_event_at": event.ts_utc if event else None,
        "lookup_status": lookup.status if lookup else None,
        "lookup_result": lookup.result_code if lookup else None,
    }
