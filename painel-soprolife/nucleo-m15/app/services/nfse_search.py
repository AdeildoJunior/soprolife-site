"""Search the verified local archive without persisting a duplicate index."""
from datetime import datetime

from sqlalchemy import or_, select

from ..models import EegEnrollment, EegExam, FiscalArtifact, FiscalDocument, FiscalDocumentItem, Person, SpirometryExam
from ..normalize import normalize_name
from . import nfse_documents as evidence
from .nfse_national.identifiers import nfse_access_key_id

PAGE_SIZE = 25
SCAN_SIZE = 250


def _patient_matches(name):
    term = normalize_name(name)
    if len(term) < 3:
        raise evidence.DocumentError("fiscal_search_invalid_patient")
    matches = Person.nome_normalizado.contains(term, autoescape=True)
    exams = select(SpirometryExam.id).join(Person, Person.id == SpirometryExam.person_id).where(matches)
    grouped = select(FiscalDocumentItem.id).where(
        FiscalDocumentItem.document_id == FiscalDocument.id, FiscalDocumentItem.spirometry_exam_id.in_(exams),
    ).exists()
    eeg = select(EegExam.id).join(EegEnrollment, EegEnrollment.id == EegExam.enrollment_id).join(
        Person, Person.id == EegEnrollment.person_id,
    ).where(matches)
    return or_(FiscalDocument.spirometry_exam_id.in_(exams), grouped, FiscalDocument.eeg_exam_id.in_(eeg))


def search(db, settings, filters, *, allow_eeg):
    key = nfse_access_key_id(filters.chave) if filters.chave else None
    if key:
        document_id = evidence.find_by_key(db, key)
        if document_id is None:
            return {"itens": [], "proximo": None}
    query = select(FiscalDocument, FiscalArtifact).join(
        FiscalArtifact, FiscalArtifact.document_id == FiscalDocument.id,
    ).where(
        FiscalDocument.environment == "production", FiscalDocument.state.in_(("issued", "cancelled")),
        FiscalArtifact.kind == "nfse_xml", FiscalArtifact.xml_gzip.is_not(None),
    )
    if key:
        query = query.where(FiscalDocument.id == document_id)
    if not allow_eeg:
        query = query.where(FiscalDocument.kind != "eeg")
    if filters.paciente:
        query = query.where(_patient_matches(filters.paciente))
    if filters.cursor:
        query = query.where(FiscalDocument.id > str(filters.cursor))

    results = []
    last = None
    # Read the real dhProc and nNFSe, including externally imported notes.
    # A cursor bounds the work even if most candidates fail the XML filters.
    rows = db.execute(query.order_by(FiscalDocument.id).limit(SCAN_SIZE + 1).execution_options(yield_per=10))
    try:
        for index, (doc, artifact) in enumerate(rows):
            if index == SCAN_SIZE or len(results) == PAGE_SIZE:
                return {"itens": results, "proximo": last}
            last = doc.id
            attempt = evidence.authorized_attempt(db, doc.id)
            if not attempt:
                continue
            try:
                node = evidence.authorized_xml(evidence.verified_bytes(settings, artifact), attempt.external_id,
                                               require_environment=True)
            except evidence.DocumentError:
                continue
            number = evidence.xml_text(node, "nNFSe")
            raw_time = evidence.xml_text(node, "dhProc")
            try:
                issued = datetime.fromisoformat(raw_time).date()
            except ValueError:
                issued = None
            if filters.numero is not None and (not number or number.lstrip("0") != filters.numero.lstrip("0")):
                continue
            if filters.de and (issued is None or issued < filters.de):
                continue
            if filters.ate and (issued is None or issued > filters.ate):
                continue
            cancellation = evidence.confirmed_event(db, doc.id, cancellation_only=True)
            state = ("substituted" if cancellation and cancellation.detalhes["codigo"] == "105102"
                     else "cancelled" if cancellation else doc.state)
            results.append({"id": doc.id, "numero": number or None, "emissao": issued,
                            "chave": node.get("Id").removeprefix("NFS"), "situacao": state})
    finally:
        rows.close()
    return {"itens": results, "proximo": None}
