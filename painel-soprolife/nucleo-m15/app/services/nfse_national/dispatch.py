"""M29 — resolves a fully-bound ``NationalNfseProvider`` for exactly one
document, called ONLY from ``nfse.operate()`` and ONLY once
``nfse_providers.get_provider()`` has already returned a
``RestrictedProviderPending`` marker (every STRUCTURAL/settings-only gate
already satisfied). This module never trusts that first check alone: every
gate is re-evaluated here against the database and the specific document
being issued, exactly like ``HttpxRestrictedTransport._assert_gate_open()``
re-checks the network gate on every call rather than trusting a caller.

Minimum required gates (mission section F), all fail-closed:
- environment == 'restricted' (re-checked, never assumed);
- real provider explicitly enabled (``nfse_real_enabled``);
- restricted network explicitly enabled (``nfse_restricted_network_enabled``);
- valid fiscal policy for this document's flow/environment;
- active NationalDpsConfiguration for this document's OWN competence date
  (never "today's", so a historical redo of a past competence always
  resolves the configuration that was actually active then);
- certificate path configured, credential secret present, certificate
  readable and not expired;
- private artifact storage configured;
- recipient identity (CPF) known;
- structured service description determinable (never guessed);
- structured, supported service LOCATION determinable from the immutable
  preparation snapshot (M31, never guessed/defaulted — see
  ``service_location.py``).

``M15_NFSE_RESTRICTED_NETWORK_ENABLED`` stays ``False`` by default (see
``app/config.py``), so in the M29 default configuration this module never
gets past the first re-check — which is exactly the point.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ...config import Settings
from ...models import FiscalDocument, FiscalPreparation, Person, SpirometryExam
from . import dps_numbering, fiscal_config
from .dps_builder import Recipient
from .identifiers import DpsIdComponents, InvalidIdentifierError
from .provider import NationalIssueContext, NationalNfseProvider
from .readiness import compute_provider_readiness
from .service_description import ServiceDescriptionUndetermined, spirometry_service_description
from .service_location import (
    ServiceLocationUndetermined,
    ServiceLocationUnsupported,
    spirometry_service_municipio_ibge,
)
from .signer import LoadedCertificate, SignatureError, load_pkcs12_certificate, private_key_pem
from .transport import (HttpxProductionTransport, HttpxRestrictedTransport,
                        NationalTransport)
from ..nfse_providers import REAL_ENVIRONMENTS
from .document_description import document_service_description
from .recipient_identity import RecipientIdentityError, assert_production_recipient

# The environment whose tomador identity is held to the stricter M60
# contract. Named rather than inlined so the two places that care —
# here and production_profile — cannot drift.
PRODUCTION_ENVIRONMENT = "production"


def fail(code: str, status: int = 503):
    raise HTTPException(status, detail={"codigo": code})


def _load_certificate(settings: Settings) -> LoadedCertificate:
    # M45 — closes two unhandled-exception gaps found while diagnosing a
    # local HTTP 500 on DPS #9 (2026-09-16): a path of ``None`` raises
    # ``TypeError`` from ``Path(None)`` (not ``OSError``), and a missing
    # password raises ``ValueError`` from
    # ``resolved_nfse_restricted_certificate_password()`` — neither was
    # caught here, so either would have escaped as an unhandled 500
    # instead of the same clean, fail-closed blocker every other
    # misconfiguration in this function already produces. `readiness`
    # (called by every real caller before this) is expected to catch both
    # first, but this function must degrade the same way on its own if it
    # is ever reached with either missing — never propagate a raw
    # exception past this boundary.
    if settings.nfse_restricted_certificate_path is None:
        fail("restricted_certificate_path_not_configured")
    try:
        raw = Path(settings.nfse_restricted_certificate_path).read_bytes()
    except OSError:
        fail("restricted_certificate_path_unreadable")
    try:
        password = settings.resolved_nfse_restricted_certificate_password()
    except ValueError:
        fail("restricted_certificate_password_missing")
    try:
        return load_pkcs12_certificate(raw, password)
    except SignatureError:
        fail("restricted_certificate_unreadable")


def production_transport(settings: Settings, certificate: LoadedCertificate | None = None):
    certificate = certificate or _load_certificate(settings)
    return HttpxProductionTransport(
        network_enabled=settings.nfse_production_network_enabled,
        environment=settings.nfse_environment,
        mtls_certificate_pem=certificate.certificate_pem,
        mtls_key_pem=private_key_pem(certificate),
    )


def _recipient(db: Session, preparation: FiscalPreparation, environment: str) -> Recipient:
    person = db.get(Person, preparation.recipient_person_id) if preparation.recipient_person_id else None
    if person is None or not person.cpf:
        fail("recipient_identity_not_supplied", 409)
    # M60 — production demands more of a tomador's identity than homologation
    # does. The shape check below (TSCPF, eleven digits) is the wire contract
    # and stays the rule for Produção Restrita, unchanged: that is the only
    # end-to-end evidence this system has, and tpAmb=2 exists so that made-up
    # data CAN be exercised there. Production adds check digits, rejects
    # repeated-digit CPFs (which satisfy módulo 11), and refuses a name that
    # is a placeholder or is not a full name.
    #
    # The failure code never carries the CPF or the name — see
    # recipient_identity's privacy note.
    if environment == PRODUCTION_ENVIRONMENT:
        try:
            assert_production_recipient(nome=person.nome_completo, cpf=person.cpf)
        except RecipientIdentityError as exc:
            fail(exc.code, 409)
    try:
        return Recipient(nome=person.nome_completo, cpf=person.cpf)
    except Exception:  # DpsBuildError/InvalidIdentifierError — malformed stored CPF
        fail("recipient_identity_invalid", 409)


def _service_description(db: Session, doc: FiscalDocument) -> str:
    # M26.34 — despacha por natureza do documento: um agrupado descreve N
    # exames e não tem `spirometry_exam_id` para ler.
    try:
        return document_service_description(db, doc)
    except ServiceDescriptionUndetermined:
        fail("service_description_undetermined", 409)


def _service_location(preparation: FiscalPreparation) -> str:
    # M31 — from the IMMUTABLE preparation snapshot, never a live re-read of
    # the exam: a service municipality changed after preparation is already
    # caught upstream by nfse.operate()'s own preparation-staleness check
    # (preparation.fingerprint vs. a fresh evaluate()), exactly like
    # amount/policy/flow.
    try:
        return spirometry_service_municipio_ibge(preparation.service_municipio_ibge)
    except ServiceLocationUndetermined:
        fail("service_location_missing", 409)
    except ServiceLocationUnsupported:
        fail("service_location_unsupported", 409)


def resolve_national_provider(db: Session, settings: Settings, doc: FiscalDocument,
                                preparation: FiscalPreparation, actor: str, *,
                                transport: NationalTransport | None = None) -> NationalNfseProvider:
    """Builds a ``NationalNfseProvider`` bound to exactly this document, in
    whichever real environment is configured, or fails closed with a specific
    blocker code.

    M59 — this used to hard-refuse anything but ``restricted``. It now also
    resolves ``production``, and the ONLY differences between the two are the
    environment name it binds, the network flag it requires, and which
    transport it constructs. Everything else — readiness, fiscal
    configuration, recipient, service location, certificate, durable DPS
    numbering — is the same code for both, because it is the same fiscal work.

    Resolving a production provider is NOT permission to send. The transport
    it returns re-checks its own gate on every call and refuses before any
    socket exists; the M56 activation gates (including the human
    authorization that no configuration can satisfy) are untouched and
    unbypassed by this function.

    ``transport`` is a test-only seam (a ``FakeTransport``); real callers
    never pass it.
    """
    environment = settings.nfse_environment
    if environment not in REAL_ENVIRONMENTS:
        fail("provider_environment_mismatch")
    if not settings.nfse_real_enabled:
        fail("real_provider_disabled")
    # Each environment's own network flag, never the other's: enabling
    # Produção Restrita must not enable production as a side effect.
    if environment == "production":
        if not settings.nfse_production_network_enabled:
            fail("production_network_gate_disabled")
    elif not settings.nfse_restricted_network_enabled:
        fail("restricted_network_gate_disabled")

    # M47 — the M46 diagnostic timing that used to bracket this call (and
    # `_load_certificate` below) has been removed: it was added to test
    # whether real certificate decryption was holding `operate()`'s
    # transaction open past the busy_timeout, and that hypothesis is now
    # refuted. The lock holder was never inside this process at all — it was
    # the orchestration script's own session, left open across the HTTP POST
    # (see scripts/nfse_m45_dps9_restricted_issue.py and
    # tests/test_nfse_orchestrator_self_lock.py). However long these calls
    # take is therefore irrelevant to that failure.
    readiness = compute_provider_readiness(db, settings, environment=environment)
    # `readiness.blockers` already covers: certificate presence/validity,
    # secret presence, base URL, network gate, fiscal policy completeness,
    # artifact storage, and whether ANY national configuration exists for
    # TODAY. It is the single source of truth for every gate it names; only
    # the per-document national-configuration-as-of-competence check below
    # is re-derived here, since a document's own competence date may differ
    # from today.
    if readiness.blockers:
        fail(sorted(readiness.blockers)[0])

    national_config = fiscal_config.resolve_document_configuration(db, doc, preparation)
    if national_config is None:
        fail("national_dps_configuration_not_defined_for_any_real_document")

    recipient = _recipient(db, preparation, environment)
    _service_description(db, doc)  # validated here too: fail closed before ever returning a provider
    municipio_prestacao_ibge = _service_location(preparation)
    certificate = _load_certificate(settings)

    # M36 — durable, globally-unique numero_dps, keyed by document_id alone:
    # the SAME call, for the SAME document, on any later attempt (retry,
    # reconcile #2/#3, ...) always returns the number already allocated on
    # the first — never a fresh one derived from this attempt's own
    # FiscalAttempt.number (that was the M36 root cause). See
    # dps_numbering.allocate_dps_number().
    dps_number = dps_numbering.allocate_dps_number(
        db, document_id=doc.id, codigo_municipio=national_config.issuer_municipio_ibge,
        tipo_inscricao_federal=2, inscricao_federal=national_config.issuer_cnpj,
        serie_dps="00001",
    )
    try:
        dps_id = DpsIdComponents(
            codigo_municipio=national_config.issuer_municipio_ibge, tipo_inscricao_federal=2,
            inscricao_federal=national_config.issuer_cnpj, serie_dps="00001",
            numero_dps=str(dps_number).rjust(15, "0"),
        )
    except InvalidIdentifierError:
        fail("national_dps_configuration_invalid")

    context = NationalIssueContext(
        config=national_config, dps_id=dps_id, recipient=recipient,
        ver_aplic="soprolife-m29-0.1", numero_dps_display=str(dps_number), serie_dps_display="1",
        certificate=certificate, municipio_prestacao_ibge=municipio_prestacao_ibge,
    )
    # M59 — the environment picks the transport, and each transport enforces
    # its OWN gate on every send. Production has no configurable base URL by
    # design: it is the allowlisted constant, so no environment variable can
    # aim a production issuance at another host.
    if transport is not None:
        live_transport = transport
    elif environment == "production":
        live_transport = production_transport(settings, certificate)
    else:
        live_transport = HttpxRestrictedTransport(
            base_url=settings.nfse_restricted_base_url,
            network_enabled=settings.nfse_restricted_network_enabled,
            environment=environment,
            mtls_certificate_pem=certificate.certificate_pem,
            mtls_key_pem=private_key_pem(certificate),
        )
    return NationalNfseProvider(transport=live_transport, context=context,
                                environment=environment)


def resolve_service_description(db: Session, doc: FiscalDocument) -> str:
    """Public wrapper so ``nfse.operate()`` can compute the real,
    structured service description for the outbound ``ProviderRequest``
    BEFORE calling ``resolve_national_provider`` (which needs it too, for
    its own fail-closed validation) — computed once, used for both.
    """
    return _service_description(db, doc)
