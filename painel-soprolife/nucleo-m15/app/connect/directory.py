"""Diretório de contatos: a ÚNICA porta do Connect para pessoas e consentimentos.

O Connect não tem tabela de pacientes, contatos ou consentimentos. Ele
consulta as entidades existentes (`people`, `person_contacts`, `consents`)
por esta interface, em modo somente leitura, e nunca cria pessoa a partir de
uma mensagem.

- `CoreDirectory` reutiliza literalmente a regra do receptor WhatsApp
  (`services.whatsapp.exact_people`: igualdade estrita do telefone
  normalizado, contatos ativos, pessoas não arquivadas, sem fuzzy match) e a
  leitura de consentimento do CRM (`services.followup.whatsapp_consent_status`).
- `FixtureDirectory` serve a demonstração e os testes de unidade com dados
  fictícios em memória.

Uma correspondência única vira `SUGGESTED`, nunca `CONFIRMED`: telefone
compartilhado (casal, responsável, cuidador) não identifica paciente.
"""
from __future__ import annotations

from typing import Protocol

from sqlalchemy.orm import Session

from .contracts import ContactPolicy, IdentityLookup, IdentityStatus, TransientIdentity


class ContactDirectory(Protocol):
    def lookup(self, tenant: str, identity: TransientIdentity) -> IdentityLookup: ...
    def policy(self, tenant: str, person_id: str) -> ContactPolicy: ...
    def exists(self, tenant: str, person_id: str) -> bool: ...


def _classify(ids: list[str]) -> IdentityLookup:
    if not ids:
        return IdentityLookup(IdentityStatus.UNKNOWN)
    if len(ids) == 1:
        return IdentityLookup(IdentityStatus.SUGGESTED, ids[0], 1)
    return IdentityLookup(IdentityStatus.AMBIGUOUS, None, len(ids))


class CoreDirectory:
    """Leitura sobre o banco do Núcleo M15.

    A pessoa é corporativa (uma só para SoproLife e EEGLife). O recorte por
    marca segue o padrão já adotado na EEGLife: para `eeglife`, só existe
    quem tem vínculo `eeg_enrollments` ativo. Outros tenants (ex.: Medicaralia)
    não usam este banco e são recusados aqui.
    """

    TENANTS = frozenset({"soprolife", "eeglife"})

    def __init__(self, db: Session):
        self.db = db

    def _scope(self, tenant: str, ids: list[str]) -> list[str]:
        if tenant not in self.TENANTS:
            raise PermissionError("tenant_not_served_by_core_directory")
        if tenant != "eeglife" or not ids:
            return ids
        from sqlalchemy import select
        from ..models import EegEnrollment
        enrolled = set(self.db.scalars(select(EegEnrollment.person_id).where(
            EegEnrollment.person_id.in_(ids), EegEnrollment.status == "ativo")))
        return [i for i in ids if i in enrolled]

    def lookup(self, tenant: str, identity: TransientIdentity) -> IdentityLookup:
        if identity.kind != "phone":
            # IGSID/sessão de chat não existem no cadastro: identificação humana.
            return IdentityLookup(IdentityStatus.UNKNOWN)
        from ..normalize import normalize_phone
        from ..services.whatsapp import exact_people
        phone = normalize_phone("+" + identity.raw.lstrip("+"))
        ids = [p.id for p in exact_people(self.db, phone)]
        if len(ids) > 1:
            # Compartilhado no cadastro corporativo continua ambíguo em
            # qualquer marca: o recorte por vínculo não desfaz a dúvida.
            self._scope(tenant, [])
            return _classify(ids)
        return _classify(self._scope(tenant, ids))

    def policy(self, tenant: str, person_id: str) -> ContactPolicy:
        from ..models import Person
        from ..services.followup import whatsapp_consent_status
        person = self.db.get(Person, person_id) if self._scope(tenant, [person_id]) else None
        if person is None:
            return ContactPolicy(do_not_contact=True, archived=True)
        return ContactPolicy(whatsapp_consent_status(self.db, person_id),
                             bool(person.nao_contatar), bool(person.arquivado or person.arquivado_em))

    def exists(self, tenant: str, person_id: str) -> bool:
        from ..models import Person
        person = self.db.get(Person, person_id) if self._scope(tenant, [person_id]) else None
        return bool(person and not person.arquivado and not person.arquivado_em)


class FixtureDirectory:
    """Diretório fictício: {tenant: {identificador: [person_id]}} + políticas."""

    def __init__(self, contacts: dict[str, dict[str, list[str]]],
                 policies: dict[str, ContactPolicy] | None = None):
        self._contacts = contacts
        self._policies = policies or {}

    def lookup(self, tenant: str, identity: TransientIdentity) -> IdentityLookup:
        return _classify(list(self._contacts.get(tenant, {}).get(identity.raw, [])))

    def policy(self, tenant: str, person_id: str) -> ContactPolicy:
        return self._policies.get(person_id, ContactPolicy())

    def exists(self, tenant: str, person_id: str) -> bool:
        return any(person_id in ids for ids in self._contacts.get(tenant, {}).values())
