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

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .adapters import SIM_PHONE
from .contracts import ContactPolicy, IdentityLookup, IdentityStatus, TransientIdentity


class ContactDirectory(Protocol):
    def lookup(self, tenant: str, identity: TransientIdentity) -> IdentityLookup: ...
    def policy(self, tenant: str, person_id: str) -> ContactPolicy: ...
    def exists(self, tenant: str, person_id: str) -> bool: ...
    # CONNECT-02-B — rótulo para o atendente conferir: só cadastros elegíveis.
    def describe(self, tenant: str, person_ids: list[str], limit: int = 10) -> list[dict]: ...
    # CONNECT-02-C — busca por nome/código, só entre cadastros elegíveis da marca.
    def search(self, tenant: str, term: str, limit: int = 50) -> list[str]: ...


def _classify(ids: list[str]) -> IdentityLookup:
    if not ids:
        return IdentityLookup(IdentityStatus.UNKNOWN)
    if len(ids) == 1:
        return IdentityLookup(IdentityStatus.SUGGESTED, ids[0], 1, tuple(ids))
    return IdentityLookup(IdentityStatus.AMBIGUOUS, candidates=2, candidate_ids=tuple(ids))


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
        from ..models import EegEnrollment
        enrolled = set(self.db.scalars(select(EegEnrollment.person_id).where(
            EegEnrollment.person_id.in_(ids), EegEnrollment.status == "ativo")))
        return [i for i in ids if i in enrolled]

    def lookup(self, tenant: str, identity: TransientIdentity) -> IdentityLookup:
        self._scope(tenant, [])
        if identity.kind != "phone":
            # IGSID/sessão de chat não existem no cadastro: identificação humana.
            return IdentityLookup(IdentityStatus.UNKNOWN)
        from ..normalize import normalize_phone
        from ..models import Person, PersonContact
        from ..services.whatsapp import exact_people
        phone = normalize_phone("+" + identity.raw.lstrip("+"))
        ids = [p.id for p in exact_people(self.db, phone)]
        matching = select(Person.id).join(PersonContact).where(
            PersonContact.valor_normalizado == phone, PersonContact.ativo.is_(True),
            PersonContact.tipo.in_(("telefone", "whatsapp")),
        ).distinct()
        if len(ids) > 1:
            # Compartilhado no cadastro corporativo continua ambíguo em
            # qualquer marca. O receptor retorna até dois, mas a seleção
            # humana pode usar qualquer candidato ativo da marca.
            active = self.db.scalars(matching.where(
                Person.arquivado.is_(False), Person.arquivado_em.is_(None),
            )).all()
            return IdentityLookup(IdentityStatus.AMBIGUOUS, candidates=2,
                                  candidate_ids=tuple(self._scope(tenant, list(active))))
        scoped = self._scope(tenant, ids)
        if not scoped:
            archived = self.db.scalars(matching.where(
                or_(Person.arquivado.is_(True), Person.arquivado_em.is_not(None)),
            )).all()
            if self._scope(tenant, list(archived)):
                return IdentityLookup(IdentityStatus.UNKNOWN, archived_match=True)
        return _classify(scoped)

    def lock_policy(self, tenant: str, person_id: str) -> None:
        """SECURITY-01 — trava para LEITURA (FOR SHARE) o que decide a política de contato: a pessoa
        (arquivamento, não contatar e — por convenção — novo consentimento, cujo gravador trava a pessoa
        FOR UPDATE) e, na EEGLife, o vínculo ativo (consentimento do vínculo). Segura até o fim do envio."""
        from ..models import EegEnrollment, Person
        self.db.execute(select(Person.id).where(Person.id == person_id).with_for_update(read=True)).first()
        if tenant == "eeglife":
            self.db.execute(select(EegEnrollment.id).where(EegEnrollment.person_id == person_id)
                            .with_for_update(read=True)).all()

    def policy(self, tenant: str, person_id: str) -> ContactPolicy:
        from ..models import EegEnrollment, Person
        from ..services.followup import whatsapp_consent_status
        self._scope(tenant, [])
        person = self.db.get(Person, person_id)
        if person is None:
            return ContactPolicy(do_not_contact=True, archived=True)
        if tenant == "eeglife":
            enrollment = self.db.scalar(select(EegEnrollment).where(
                EegEnrollment.person_id == person_id, EegEnrollment.status == "ativo",
            ))
            if enrollment is None:
                return ContactPolicy(do_not_contact=True, archived=True)
            consent = enrollment.consentimento_whatsapp
        else:
            consent = whatsapp_consent_status(self.db, person_id)
        return ContactPolicy(consent,
                             bool(person.nao_contatar), bool(person.arquivado or person.arquivado_em))

    def is_minor(self, tenant: str, person_id: str) -> bool:
        """Menor pela FICHA: nascimento há menos de 18 anos ou vínculo ativo de menor com responsável.
        Sem nascimento e sem vínculo = adulto presumido (marketing ainda exige identidade confirmada)."""
        from datetime import date
        from ..models import Person, PersonRelationship
        person = self.db.get(Person, person_id)
        if person is None:
            return False
        born = person.data_nascimento
        if born is not None:
            today = date.today()
            if (today.year - born.year - ((today.month, today.day) < (born.month, born.day))) < 18:
                return True
        return self.db.scalar(select(PersonRelationship.id).where(
            PersonRelationship.minor_person_id == person_id, PersonRelationship.active.is_(True)).limit(1)) is not None

    def exists(self, tenant: str, person_id: str) -> bool:
        from ..models import Person, PersonContact
        person = self.db.get(Person, person_id) if self._scope(tenant, [person_id]) else None
        if not person or person.arquivado or person.arquivado_em:
            return False
        # A confirmação manual da API simulada também exige cadastro de teste.
        phones = self.db.scalars(select(PersonContact.valor_normalizado).where(
            PersonContact.person_id == person_id, PersonContact.ativo.is_(True),
            PersonContact.tipo.in_(("telefone", "whatsapp")),
        ))
        return any(value and SIM_PHONE.fullmatch(value) for value in phones)


    def describe(self, tenant: str, person_ids: list[str], limit: int = 10) -> list[dict]:
        from ..models import Person
        out = []
        for person_id in person_ids[:limit]:
            if not self.exists(tenant, person_id):
                continue
            p = self.db.get(Person, person_id)
            out.append({"id": p.id, "public_code": p.public_code, "nome": p.nome_completo})
        return out


    def search(self, tenant: str, term: str, limit: int = 50) -> list[str]:
        """IDs de cadastros ELEGÍVEIS (mesma regra de `exists`) por código público ou nome.

        Nome compara com `nome_normalizado` (sem acento, minúsculo); código é
        prefixo. Nada é registrado: o termo não vai para log nem trilha.
        """
        from ..models import Person
        self._scope(tenant, [])
        folded = _fold(term)
        if len(folded) < 2:
            return []
        like = "%" + folded.replace("\\", "").replace("%", "").replace("_", "") + "%"
        rows = self.db.scalars(select(Person.id).where(
            Person.arquivado.is_(False), Person.arquivado_em.is_(None),
            or_(Person.nome_normalizado.like(like), Person.public_code.ilike(term.strip().upper() + "%")),
        ).limit(limit * 2)).all()
        return [i for i in rows if self.exists(tenant, i)][:limit]


def _fold(text: str) -> str:
    from ..normalize import normalize_name   # mesma regra que grava `nome_normalizado`
    return normalize_name(text)


class FixtureDirectory:
    """Diretório fictício: {tenant: {identificador: [person_id]}} + políticas."""

    def __init__(self, contacts: dict[str, dict[str, list[str]]],
                 policies: dict[str, ContactPolicy] | None = None, minors: set[str] | None = None):
        self._contacts = contacts
        self._policies = policies or {}
        self._minors = minors or set()

    def is_minor(self, tenant: str, person_id: str) -> bool:
        return person_id in self._minors

    def lookup(self, tenant: str, identity: TransientIdentity) -> IdentityLookup:
        return _classify(list(self._contacts.get(tenant, {}).get(identity.raw, [])))

    def policy(self, tenant: str, person_id: str) -> ContactPolicy:
        return self._policies.get(person_id, ContactPolicy())

    def exists(self, tenant: str, person_id: str) -> bool:
        return any(person_id in ids for ids in self._contacts.get(tenant, {}).values())

    def describe(self, tenant: str, person_ids: list[str], limit: int = 10) -> list[dict]:
        return [{"id": i, "public_code": i, "nome": i} for i in person_ids[:limit] if self.exists(tenant, i)]

    def search(self, tenant: str, term: str, limit: int = 50) -> list[str]:
        folded = _fold(term)
        ids = sorted({i for ids in self._contacts.get(tenant, {}).values() for i in ids})
        return [i for i in ids if folded and folded in _fold(i)][:limit]
