"""CONNECT-05-B — fatos VERIFICADOS da Soprana: preço, horário, unidade/endereço e pagamento.

Regra central: o valor operacional nunca é texto livre.

- preço: número (`amount`) + serviço de catálogo FECHADO (`service_ref`), que
  reaproveita as modalidades existentes (espirometria: `report_origin.
  MODALIDADE_PARA_ORIGEM`; EEG: `eeg_modalidades`);
- horário: grade estruturada (dias + abre/fecha), opcionalmente de uma unidade;
- unidade/endereço: referência ao cadastro EXISTENTE `partner_units` — nome e
  endereço são lidos AO VIVO na hora de responder, nunca copiados;
- pagamento: subconjunto do vocabulário do financeiro (`schemas.FormaPagamento`).

Cada fato passa pelo mesmo fluxo da base (rascunho → aprovado por OUTRA pessoa
→ publicado → arquivado), tem fonte obrigatória e validade. Só fato publicado e
válido aparece numa resposta, e o texto é RENDERIZADO pelo código a partir dos
campos verificados — por isso pode conter número sem violar a guarda dos artigos.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import re
import uuid

from .intelligence import CHANGE_REASONS, ORIENTATION, IntelError, _audit, _clean, _date, _fold, closed_choice, guard_text
from .soprana import CLINICAL

KINDS = {"preco": "Preço", "horario": "Horário", "unidade": "Unidade e endereço", "pagamento": "Pagamento"}
# Categoria do artigo → tipos de fato que ele pode ligar.
KIND_BY_CATEGORY = {"precos": {"preco"}, "horarios": {"horario"}, "unidades": {"unidade", "horario"},
                    "pagamentos": {"pagamento"}, "servicos": {"preco", "unidade"}, "exames": {"preco"},
                    "telemedicina": {"preco", "horario", "pagamento"}, "faq": set(KINDS), "preparo": set()}
DAYS = ("seg", "ter", "qua", "qui", "sex", "sab", "dom")
DAY_LABEL = {"seg": "seg", "ter": "ter", "qua": "qua", "qui": "qui", "sex": "sex", "sab": "sáb", "dom": "dom"}
_HHMM = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9\-]{1,58}[a-z0-9]$")


def payment_vocabulary() -> tuple[str, ...]:
    """O MESMO vocabulário do financeiro (`FormaPagamento`): nada de lista paralela."""
    import typing
    from ..schemas import FormaPagamento
    return typing.get_args(FormaPagamento)


PAYMENT_LABEL = {"Outro": "outras formas (a equipe confirma)"}
# CONNECT-05-C — a observação que aparece na resposta é de VOCABULÁRIO FECHADO:
# fato é dado operacional estruturado, sem orientação livre (que exigiria médico).
FACT_NOTES = {
    "equipe_confirma": "a equipe confirma antes do agendamento",
    "sujeito_agenda": "sujeito à disponibilidade da agenda",
    "por_exame": "valor por exame",
    "deslocamento": "deslocamento combinado com a equipe",
    "exceto_feriados": "exceto feriados",
}


def unit_authorized(db, tenant: str, unit_id: str) -> bool:
    from ..models import SopranaUnitAuthorization as UA
    return db.get(UA, (tenant, unit_id)) is not None


def services(tenant: str) -> dict[str, str]:
    """Serviços com preço: catálogos EXISTENTES, por marca."""
    if tenant == "soprolife":
        from ..services.report_origin import MODALIDADE_PARA_ORIGEM
        names = {"clinica_parceira": "Espirometria em clínica parceira", "cowork": "Espirometria em coworking",
                 "residencial": "Espirometria em domicílio"}
        return {f"espirometria:{k}": names.get(k, "Espirometria " + k) for k in MODALIDADE_PARA_ORIGEM}
    from ..services.eeg_modalidades import listar_ativas
    return {f"eeg:{m.codigo}": m.nome for m in listar_ativas()}


def _brl(value: Decimal) -> str:
    q = f"{value:,.2f}"
    return "R$ " + q.replace(",", "_").replace(".", ",").replace("_", ".")


def validate_fact(fields: dict, *, tenant: str, kind: str, db) -> dict:
    if kind not in KINDS:
        raise IntelError("soprana_fact_kind_invalid")
    from .learning import guard_personal
    label = _clean(fields.get("label"), lo=3, hi=80, code="soprana_fact_label_invalid")
    source = _clean(fields.get("source"), lo=3, hi=200, code="soprana_source_required")
    note = closed_choice(fields.get("note"), FACT_NOTES, "soprana_fact_note_invalid")
    change = closed_choice(fields.get("change_note"), CHANGE_REASONS, "soprana_note_invalid")
    for text, code in ((label, "soprana_fact_label"), (source, "soprana_source")):
        guard_text(text, code)           # rótulo e fonte também não carregam número/endereço solto
        guard_personal(text, code)
    if CLINICAL.search(_fold(label)) or ORIENTATION.search(_fold(label)):
        raise IntelError("soprana_fact_label_clinical")     # orientação clínica não é fato operacional
    out = {"label": label, "source": source, "note": note, "change_note": change, "service_ref": None,
           "amount": None, "partner_unit_id": None, "schedule": None, "payment_methods": None,
           "valid_from": _date(fields.get("valid_from")), "valid_until": _date(fields.get("valid_until"))}
    if out["valid_from"] and out["valid_until"] and out["valid_until"] < out["valid_from"]:
        raise IntelError("soprana_validity_invalid")
    if kind == "preco":
        ref = fields.get("service_ref")
        if ref not in services(tenant):
            raise IntelError("soprana_fact_service_invalid")
        try:
            amount = Decimal(str(fields.get("amount"))).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError, TypeError):
            raise IntelError("soprana_fact_amount_invalid") from None
        if not Decimal("0.01") <= amount <= Decimal("100000"):
            raise IntelError("soprana_fact_amount_invalid")
        out.update(service_ref=ref, amount=amount)
    if kind in ("unidade", "horario"):
        unit_id = fields.get("partner_unit_id") or None
        if kind == "unidade" and not unit_id:
            raise IntelError("soprana_fact_unit_required")
        if unit_id:
            from ..models import PartnerUnit
            unit = db.get(PartnerUnit, str(unit_id)[:36])
            if unit is None or not unit.ativo or not unit_authorized(db, tenant, unit.id):
                raise IntelError("soprana_fact_unit_invalid")     # inexistente, inativa ou não autorizada à marca
            out["partner_unit_id"] = unit.id
    if kind == "horario":
        sched = fields.get("schedule")
        if not isinstance(sched, list) or not 1 <= len(sched) <= 7:
            raise IntelError("soprana_fact_schedule_invalid")
        clean = []
        for row in sched:
            days = row.get("dias") if isinstance(row, dict) else None
            opens, closes = (row.get("abre"), row.get("fecha")) if isinstance(row, dict) else (None, None)
            if (not isinstance(days, list) or not days or any(d not in DAYS for d in days) or len(set(days)) != len(days)
                    or not (isinstance(opens, str) and _HHMM.fullmatch(opens))
                    or not (isinstance(closes, str) and _HHMM.fullmatch(closes)) or opens >= closes):
                raise IntelError("soprana_fact_schedule_invalid")
            clean.append({"dias": [d for d in DAYS if d in days], "abre": opens, "fecha": closes})
        out["schedule"] = clean
    if kind == "pagamento":
        methods = fields.get("payment_methods")
        vocab = payment_vocabulary()
        if (not isinstance(methods, list) or not methods or len(set(methods)) != len(methods)
                or any(m not in vocab for m in methods)):
            raise IntelError("soprana_fact_payment_invalid")
        out["payment_methods"] = [m for m in vocab if m in methods]
    return out


def _days(days: list[str]) -> str:
    idx = [DAYS.index(d) for d in days]
    if len(idx) > 2 and idx == list(range(idx[0], idx[-1] + 1)):
        return f"{DAY_LABEL[days[0]]} a {DAY_LABEL[days[-1]]}"
    return ", ".join(DAY_LABEL[d] for d in days)


def unit_line(unit) -> str:
    """Nome e endereço LIDOS do cadastro existente (nunca copiados para a base)."""
    parts = [p for p in (unit.logradouro, unit.bairro) if p]
    city = "/".join(p for p in (unit.cidade, unit.uf) if p)
    if city:
        parts.append(city)
    return unit.nome + (" — " + ", ".join(parts) if parts else " — endereço confirmado pela equipe")


def render(fact, db, tenant: str) -> str | None:
    """Linha de resposta a partir dos campos verificados; None se a referência viva sumiu."""
    from ..models import PartnerUnit
    unit = db.get(PartnerUnit, fact.partner_unit_id) if fact.partner_unit_id else None
    if fact.partner_unit_id and (unit is None or not unit.ativo or fact.tenant != tenant
                                 or not unit_authorized(db, tenant, unit.id)):
        return None              # unidade desativada ou sem autorização da marca: o fato some, nada é inventado
    if fact.kind == "preco":
        line = f"{fact.label}: {_brl(fact.amount)}"
    elif fact.kind == "horario":
        grade = "; ".join(f"{_days(r['dias'])}, {r['abre']} às {r['fecha']}" for r in fact.schedule)
        line = f"{fact.label}{' (' + unit.nome + ')' if unit else ''}: {grade}"
    elif fact.kind == "unidade":
        line = f"{fact.label}: {unit_line(unit)}"
    else:
        line = f"{fact.label}: " + ", ".join(PAYMENT_LABEL.get(m, m) for m in fact.payment_methods)
    if fact.note:
        line += f" ({fact.note})"
    return line


def _id() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class FactBook:
    db: object
    clock: object = _now

    def _get(self, tenant: str, fact_id: str, *, lock: bool = False):
        from sqlalchemy import select
        from ..models import SopranaFact as F
        q = select(F).where(F.id == fact_id, F.tenant == tenant)
        if lock:
            q = q.with_for_update()
        f = self.db.execute(q).scalar_one_or_none()
        if f is None:
            raise IntelError("soprana_fact_not_found", 404)
        return f

    def as_dict(self, f, tenant: str) -> dict:
        return {"id": f.id, "kind": f.kind, "slug": f.slug, "version": f.version, "state": f.state, "label": f.label,
                "service_ref": f.service_ref, "amount": str(f.amount) if f.amount is not None else None,
                "partner_unit_id": f.partner_unit_id, "schedule": f.schedule, "payment_methods": f.payment_methods,
                "note": f.note, "source": f.source,
                "valid_from": f.valid_from.isoformat() if f.valid_from else None,
                "valid_until": f.valid_until.isoformat() if f.valid_until else None,
                "author_id": f.author_id, "approved_by": f.approved_by, "published_by": f.published_by,
                "created_at": f.created_at.isoformat(), "preview": render(f, self.db, tenant)}

    def list(self, tenant: str) -> list[dict]:
        from sqlalchemy import select
        from ..models import SopranaFact as F
        rows = self.db.execute(select(F).where(F.tenant == tenant).order_by(F.kind, F.slug, F.version.desc())
                               ).scalars().all()
        return [self.as_dict(f, tenant) for f in rows]

    def create(self, tenant: str, kind: str, slug: str, fields: dict, user_id: str) -> dict:
        from sqlalchemy import func, select
        from ..models import SopranaFact as F
        if not isinstance(slug, str) or not _SLUG.fullmatch(slug):
            raise IntelError("soprana_slug_invalid")
        rows = self.db.execute(select(F).where(F.tenant == tenant, F.slug == slug)).scalars().all()
        if rows and rows[0].kind != kind:
            raise IntelError("soprana_slug_taken", 409)
        if any(r.state in ("draft", "approved") for r in rows):
            raise IntelError("soprana_review_already_open", 409)
        clean = validate_fact(fields, tenant=tenant, kind=kind, db=self.db)
        version = (self.db.scalar(select(func.max(F.version)).where(F.tenant == tenant, F.slug == slug)) or 0) + 1
        f = F(id=_id(), tenant=tenant, kind=kind, slug=slug, version=version, state="draft", author_id=user_id,
              created_at=self.clock(), **clean)
        self.db.add(f)
        self.db.flush()
        _audit(self.db, "fact.created", "soprana_fact", f.id, user_id, marca=tenant, contexto=kind, version=version)
        return self.as_dict(f, tenant)

    def transition(self, tenant: str, fact_id: str, action: str, user_id: str) -> dict:
        from sqlalchemy import select
        from ..models import SopranaFact as F
        f = self._get(tenant, fact_id, lock=True)
        now, today = self.clock(), self.clock().date()
        if action == "approve":
            if f.state != "draft":
                raise IntelError("soprana_not_draft", 409)
            if f.author_id == user_id:
                raise IntelError("soprana_four_eyes_required", 403)
            f.state, f.approved_by, f.approved_at = "approved", user_id, now
        elif action == "publish":
            if f.state != "approved":
                raise IntelError("soprana_not_approved", 409)
            if f.valid_until and f.valid_until < today:
                raise IntelError("soprana_version_expired", 409)
            for old in self.db.execute(select(F).where(F.tenant == tenant, F.slug == f.slug, F.state == "published")
                                       .with_for_update()).scalars():
                old.state, old.archived_by, old.archived_at = "archived", user_id, now
            self.db.flush()
            f.state, f.published_by, f.published_at = "published", user_id, now
        elif action == "archive":
            if f.state == "archived":
                raise IntelError("soprana_already_archived", 409)
            f.state, f.archived_by, f.archived_at = "archived", user_id, now
        else:
            raise IntelError("soprana_action_invalid")
        _audit(self.db, "fact." + action, "soprana_fact", f.id, user_id, marca=tenant, contexto=f.kind,
               version=f.version)
        return self.as_dict(f, tenant)

    def published(self, tenant: str, slugs) -> list:
        """Fatos publicados e válidos hoje, na ordem pedida."""
        from sqlalchemy import select
        from ..models import SopranaFact as F
        if not slugs:
            return []
        today = self.clock().date()
        rows = {f.slug: f for f in self.db.execute(select(F).where(
            F.tenant == tenant, F.slug.in_(list(slugs)), F.state == "published")).scalars()
            if (f.valid_from is None or f.valid_from <= today) and (f.valid_until is None or f.valid_until >= today)}
        return [rows[s] for s in slugs if s in rows]

    def latest(self, tenant: str, slugs) -> list:
        """Versão mais recente NÃO arquivada de cada fato (para decidir a rota de revisão)."""
        from sqlalchemy import select
        from ..models import SopranaFact as F
        if not slugs:
            return []
        rows = {}
        for f in self.db.execute(select(F).where(F.tenant == tenant, F.slug.in_(list(slugs)),
                                                 F.state != "archived").order_by(F.version)).scalars():
            rows[f.slug] = f
        return [rows[s] for s in slugs if s in rows]

    def check_links(self, tenant: str, category: str, slugs) -> list[str]:
        """Ligar fato a artigo: só fatos existentes da marca e de tipo compatível com a categoria."""
        from sqlalchemy import select
        from ..models import SopranaFact as F
        slugs = list(dict.fromkeys(slugs or []))
        if len(slugs) > 12:
            raise IntelError("soprana_fact_links_invalid")
        allowed = KIND_BY_CATEGORY.get(category, set())
        for s in slugs:
            kind = self.db.scalar(select(F.kind).where(F.tenant == tenant, F.slug == s).limit(1))
            if kind is None or kind not in allowed:
                raise IntelError("soprana_fact_links_invalid")
        return slugs

    def units(self, tenant: str) -> list[dict]:
        """Unidades ATIVAS do cadastro existente AUTORIZADAS para a marca (somente leitura)."""
        from sqlalchemy import select
        from ..models import PartnerUnit, SopranaUnitAuthorization as UA
        rows = self.db.execute(select(PartnerUnit).join(UA, (UA.partner_unit_id == PartnerUnit.id) & (UA.tenant == tenant))
                               .where(PartnerUnit.ativo.is_(True)).order_by(PartnerUnit.nome).limit(200)).scalars()
        return [{"id": u.id, "nome": u.nome, "linha": unit_line(u)} for u in rows]

    def available_units(self, tenant: str) -> list[dict]:
        """Para o ADMIN decidir: unidades ativas do cadastro e se já estão autorizadas à marca."""
        from sqlalchemy import select
        from ..models import PartnerUnit
        rows = self.db.execute(select(PartnerUnit).where(PartnerUnit.ativo.is_(True))
                               .order_by(PartnerUnit.nome).limit(200)).scalars()
        return [{"id": u.id, "nome": u.nome, "linha": unit_line(u), "authorized": unit_authorized(self.db, tenant, u.id)}
                for u in rows]

    def authorize_unit(self, tenant: str, unit_id: str, user_id: str, *, allow: bool) -> dict:
        from ..models import PartnerUnit, SopranaUnitAuthorization as UA
        unit = self.db.get(PartnerUnit, str(unit_id)[:36])
        if unit is None or not unit.ativo:
            raise IntelError("soprana_fact_unit_invalid", 404)
        row = self.db.get(UA, (tenant, unit.id))
        if allow and row is None:
            self.db.add(UA(tenant=tenant, partner_unit_id=unit.id, authorized_by=user_id, authorized_at=self.clock()))
        elif not allow and row is not None:
            self.db.delete(row)
        self.db.flush()
        _audit(self.db, "unit." + ("authorized" if allow else "revoked"), "partner_unit", unit.id, user_id,
               marca=tenant)
        return {"id": unit.id, "authorized": allow}
