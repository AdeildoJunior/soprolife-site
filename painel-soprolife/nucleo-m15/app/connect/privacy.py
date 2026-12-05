"""CONNECT-PRIVACY-ONBOARDING — primeiro atendimento com política de privacidade e
Central de Privacidade (consentimentos por finalidade, versionados e revogáveis).

Princípios (ver docs/CONNECT_PRIVACY_ONBOARDING.md):

* Ciência da política ≠ consentimento. O atendimento humano tem base legal própria
  (tutela da saúde / contrato) e NUNCA depende do aceite: quem não concorda é
  atendido por uma pessoa, só a automação (Soprana) fica desligada.
* Finalidades opcionais separadas — ``lembretes``, ``marketing``, ``aprendizado_ia``
  — cada uma com pergunta, versão e revogação próprias; nada vem marcado.
* Livro append-only: cada escolha é um evento; o estado é derivado. Revogar é
  sempre um evento novo, nunca apagar.
* Versão: a política tem versão; cada finalidade tem a sua. Ciência de versão
  antiga reabre o primeiro atendimento; consentimento de versão antiga de
  finalidade não vale.
* Menores: responsável fala pelo paciente; marketing e aprendizado de IA nunca
  são oferecidos nem valem.
* Telefone compartilhado: escolhas ficam presas ao interlocutor do canal
  (``subject_ref``); marketing/IA só depois de vínculo humano a um cadastro.
* Nenhum telefone, nome ou conteúdo entra no livro: só o ``subject_ref``
  (HMAC do remetente, o mesmo do Connect) e códigos fechados.
* Botões são dado não confiável: ``prv|<passo>|<escolha>|<versão>`` validado por
  expressão estrita; versão velha reabre a pergunta em vez de registrar.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
import unicodedata
import uuid

TENANTS = ("soprolife", "eeglife")
CHANNELS = ("whatsapp", "instagram", "webchat")
OPTIONAL = ("lembretes", "marketing", "aprendizado_ia")
ADULT_ONLY = ("marketing", "aprendizado_ia")
NEEDS_LINK_WHEN_SHARED = ("marketing", "aprendizado_ia")
PURPOSES = ("ciencia_politica", "atendimento", "perfil", "vinculo") + OPTIONAL
DECISIONS = {
    "ciencia_politica": ("ciente", "nao_concorda"),
    "atendimento": ("base_legal", "humano_solicitado"),
    "perfil": ("titular", "responsavel"),
    "vinculo": ("confirmado", "desfeito"),
    **{p: ("concedido", "recusado", "revogado") for p in OPTIONAL},
}
ACTORS = ("titular", "responsavel", "equipe")
STAFF_DECISIONS = ("recusado", "revogado")   # equipe nunca CONCEDE em nome do titular
REASONS = ("pedido_no_canal", "pedido_por_telefone", "pedido_presencial", "pedido_por_email",
           "comando_sair", "menor_de_idade", "correcao_cadastral", "outro")

QUESTIONS = {
    "lembretes": ("Posso te mandar lembretes do exame, do preparo e do retorno por aqui?",
                  "Sim, quero", "Não, obrigado"),
    "marketing": ("Quer receber novidades e campanhas da {brand} (no máximo 2 por mês)?",
                  "Sim, quero", "Não, obrigado"),
    "aprendizado_ia": ("Podemos usar esta conversa, sem seu nome e telefone, para treinar e avaliar a "
                       "{assistant}? Isso não muda seu atendimento.", "Pode usar", "Prefiro não"),
}
LABEL = {"lembretes": "lembretes", "marketing": "novidades", "aprendizado_ia": "uso p/ IA"}
TITLE_MAX = 20   # Instagram quick reply e botão do WhatsApp

_PAYLOAD = re.compile(r"^prv\|(welcome|perfil|lembretes|marketing|aprendizado_ia|menu)\|([a-z_]{1,24})\|([0-9A-Za-z.\-]{1,40})$")
_WORDS = {
    "handoff": ("atendente", "humano", "pessoa", "falar com alguem", "falar com atendente"),
    "privacy": ("privacidade", "lgpd", "meus dados"),
    "optout": ("sair", "parar", "stop", "cancelar", "descadastrar"),
    "yes": ("sim", "aceito", "concordo", "pode", "pode usar", "quero", "ok", "1"),
    "no": ("nao", "nao concordo", "nao aceito", "prefiro nao", "nao obrigado", "2"),
}


class PrivacyError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _fold(text: str) -> str:
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()[:80]


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ políticas

@dataclass(frozen=True)
class Policy:
    tenant: str
    version: str
    status: str
    brand_name: str
    assistant_name: str
    summary: tuple[str, ...]
    full_text: tuple[str, ...]
    purposes: dict
    policy_url: str | None = None
    approved_by: str | None = None
    effective_from: str | None = None

    def purpose_version(self, purpose: str) -> str:
        return str(self.purposes.get(purpose, {}).get("version", "1"))

    @property
    def approved(self) -> bool:
        return self.status == "aprovada" and bool(self.approved_by) and bool(self.policy_url)


class PolicyCatalog:
    """Políticas versionadas por marca. Rascunho serve para laboratório; ativação real exige aprovada."""

    def __init__(self, policies: list[Policy]):
        self._by = {}
        for p in policies:
            if p.tenant not in TENANTS:
                raise PrivacyError("policy_tenant_invalid")
            if set(p.purposes) != {"atendimento", *OPTIONAL}:
                raise PrivacyError("policy_purposes_invalid")
            self._by.setdefault(p.tenant, []).append(p)

    @classmethod
    def load(cls, path: Path | None = None) -> "PolicyCatalog":
        path = path or Path(__file__).resolve().parents[2] / "fixtures" / "connect" / "privacy-policies.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls([Policy(tenant=p["tenant"], version=p["version"], status=p["status"],
                           brand_name=p["brand_name"], assistant_name=p["assistant_name"],
                           summary=tuple(p["summary"]), full_text=tuple(p["full_text"]),
                           purposes=p["purposes"], policy_url=p.get("policy_url"),
                           approved_by=p.get("approved_by"), effective_from=p.get("effective_from"))
                    for p in raw["policies"]])

    def current(self, tenant: str) -> Policy:
        if tenant not in self._by:
            raise PrivacyError("policy_missing")
        return self._by[tenant][-1]

    def versions(self, tenant: str) -> list[str]:
        return [p.version for p in self._by.get(tenant, [])]

    def assert_activatable(self, tenant: str) -> None:
        """Portão de ativação real: só política aprovada, com revisor e URL pública."""
        if not self.current(tenant).approved:
            raise PrivacyError("policy_not_approved")


# ------------------------------------------------------------------ livro

@dataclass(frozen=True)
class Event:
    tenant: str
    subject_ref: str
    channel: str
    purpose: str
    decision: str
    actor: str
    policy_version: str
    purpose_version: str = ""
    minor: bool = False
    shared_contact: bool = False
    person_id: str | None = None
    staff_user: str | None = None
    reason: str | None = None
    at: datetime = field(default_factory=_now)
    id: str = field(default_factory=lambda: str(uuid.uuid4()))

    def validate(self) -> "Event":
        if self.tenant not in TENANTS:
            raise PrivacyError("tenant_invalid")
        if self.channel not in CHANNELS:
            raise PrivacyError("channel_invalid")
        if self.decision not in DECISIONS.get(self.purpose, ()):
            raise PrivacyError("decision_invalid")
        if self.actor not in ACTORS:
            raise PrivacyError("actor_invalid")
        if self.actor == "equipe" and self.purpose in OPTIONAL and self.decision not in STAFF_DECISIONS:
            raise PrivacyError("staff_cannot_grant")
        if self.reason is not None and self.reason not in REASONS:
            raise PrivacyError("reason_invalid")
        if not re.fullmatch(r"[0-9a-f]{16,128}", self.subject_ref or ""):
            raise PrivacyError("subject_ref_invalid")   # nunca telefone/IGSID cru
        return self


class MemoryLedger:
    """Livro append-only em memória (laboratório/testes)."""

    def __init__(self):
        self._events: list[Event] = []
        self._lock = threading.Lock()

    def append(self, event: Event) -> Event:
        event.validate()
        with self._lock:
            self._events.append(event)
        return event

    def events(self, tenant: str, subject_ref: str) -> list[Event]:
        return [e for e in self._events if e.tenant == tenant and e.subject_ref == subject_ref]

    def subjects(self, tenant: str) -> list[str]:
        seen: dict[str, None] = {}
        for e in self._events:
            if e.tenant == tenant:
                seen[e.subject_ref] = None
        return list(seen)


class SqlLedger:
    """Livro em tabela própria ``connect_privacy_events`` (fora do head Alembic até a migração
    ser aprovada). Só INSERT/SELECT; no PostgreSQL um gatilho recusa UPDATE/DELETE."""

    def __init__(self, db):
        self.db = db

    @staticmethod
    def setup(bind, *, env: str) -> None:
        if env == "prod":
            raise PrivacyError("privacy_ledger_refused_in_prod")
        from sqlalchemy import text
        from .privacy_schema import TABLE, PG_GUARD
        TABLE.metadata.create_all(bind, tables=[TABLE])
        if bind.dialect.name == "postgresql":
            bind.execute(text(PG_GUARD))

    def append(self, event: Event) -> Event:
        from .privacy_schema import TABLE
        event.validate()
        row = asdict(event)
        self.db.execute(TABLE.insert().values(**row))
        self.db.flush()
        return event

    def _rows(self, where):
        from sqlalchemy import select
        from .privacy_schema import TABLE
        return self.db.execute(select(TABLE).where(*where(TABLE)).order_by(TABLE.c.at, TABLE.c.seq)).mappings().all()

    def events(self, tenant: str, subject_ref: str) -> list[Event]:
        rows = self._rows(lambda t: (t.c.tenant == tenant, t.c.subject_ref == subject_ref))
        out = []
        for r in rows:
            d = {k: r[k] for k in Event.__dataclass_fields__}
            if d["at"].tzinfo is None:
                d["at"] = d["at"].replace(tzinfo=timezone.utc)
            out.append(Event(**d))
        return out

    def subjects(self, tenant: str) -> list[str]:
        from sqlalchemy import select, func
        from .privacy_schema import TABLE
        rows = self.db.execute(select(TABLE.c.subject_ref, func.min(TABLE.c.seq).label("f"))
                               .where(TABLE.c.tenant == tenant)
                               .group_by(TABLE.c.subject_ref).order_by("f")).all()
        return [r[0] for r in rows]


# ------------------------------------------------------------------ estado

@dataclass
class Snapshot:
    ack: str                 # pendente | ciente | nao_concorda | desatualizada
    ack_version: str | None
    role: str | None         # titular | responsavel | None
    minor: bool
    shared_contact: bool
    person_id: str | None
    purposes: dict           # finalidade -> {status, version, current, at}
    handoff_requested: bool
    last_at: datetime | None

    def as_dict(self) -> dict:
        d = asdict(self)
        d["last_at"] = self.last_at.isoformat() if self.last_at else None
        for v in d["purposes"].values():
            v["at"] = v["at"].isoformat() if v["at"] else None
        return d


def snapshot(events: list[Event], policy: Policy, *, minor_hint: bool = False,
             shared_hint: bool = False) -> Snapshot:
    ack, ack_version, role, person_id, handoff = "pendente", None, None, None, False
    minor, shared = minor_hint, shared_hint
    purposes = {p: {"status": "pendente", "version": None, "current": False, "at": None} for p in OPTIONAL}
    last = None
    for e in events:
        last = e.at
        minor = minor or e.minor
        shared = shared or e.shared_contact
        if e.purpose == "ciencia_politica":
            ack, ack_version = ("ciente" if e.decision == "ciente" else "nao_concorda"), e.policy_version
        elif e.purpose == "perfil":
            role = e.decision
            minor = minor or e.decision == "responsavel"
        elif e.purpose == "vinculo":
            person_id = e.person_id if e.decision == "confirmado" else None
        elif e.purpose == "atendimento" and e.decision == "humano_solicitado":
            handoff = True
        elif e.purpose in OPTIONAL:
            purposes[e.purpose] = {"status": e.decision, "version": e.purpose_version,
                                   "current": e.purpose_version == policy.purpose_version(e.purpose), "at": e.at}
    if ack == "ciente" and ack_version != policy.version:
        ack = "desatualizada"
    for p, v in purposes.items():
        if v["status"] != "pendente" and not v["current"] and v["status"] == "concedido":
            v["status"] = "reconsentir"
    return Snapshot(ack, ack_version, role, minor, shared, person_id, purposes, handoff, last)


def allows(snap: Snapshot, purpose: str) -> tuple[bool, str]:
    """Portão de uso. Devolve (permitido, motivo). Atendimento humano é sempre permitido."""
    if purpose == "atendimento_humano":
        return True, "base_legal_tutela_saude"
    if purpose == "automacao":
        if snap.ack == "ciente":
            return True, "ciente"
        return False, "ciencia_" + snap.ack
    if purpose not in OPTIONAL:
        raise PrivacyError("purpose_invalid")
    if purpose in ADULT_ONLY and snap.minor:
        return False, "menor_de_idade"
    if purpose in NEEDS_LINK_WHEN_SHARED and snap.shared_contact and not snap.person_id:
        return False, "contato_compartilhado_sem_vinculo"
    st = snap.purposes[purpose]
    if st["status"] == "concedido" and st["current"]:
        return True, "consentimento_vigente"
    return False, "consentimento_" + st["status"]


# ------------------------------------------------------------------ mensagens

@dataclass(frozen=True)
class Option:
    id: str
    title: str


@dataclass(frozen=True)
class Prompt:
    step: str
    text: str
    options: tuple[Option, ...] = ()


def render(prompt: Prompt, channel: str) -> dict:
    """Formato do canal. Títulos já cabem em 20 caracteres (limite comum WhatsApp/Instagram)."""
    for o in prompt.options:
        if len(o.title) > TITLE_MAX or not _PAYLOAD.fullmatch(o.id):
            raise PrivacyError("option_invalid")
    if channel == "whatsapp":
        if not prompt.options:
            return {"type": "text", "text": {"body": prompt.text[:4096]}}
        if len(prompt.options) <= 3:
            return {"type": "interactive", "interactive": {
                "type": "button", "body": {"text": prompt.text[:1024]},
                "action": {"buttons": [{"type": "reply", "reply": {"id": o.id, "title": o.title}}
                                       for o in prompt.options]}}}
        return {"type": "interactive", "interactive": {
            "type": "list", "body": {"text": prompt.text[:1024]},
            "action": {"button": "Escolher", "sections": [{"title": "Privacidade", "rows": [
                {"id": o.id, "title": o.title} for o in prompt.options[:10]]}]}}}
    if channel == "instagram":
        msg = {"text": prompt.text[:1000]}
        if prompt.options:
            msg["quick_replies"] = [{"content_type": "text", "title": o.title, "payload": o.id}
                                    for o in prompt.options[:13]]
        return msg
    if channel == "webchat":
        return {"text": prompt.text, "buttons": [{"id": o.id, "label": o.title} for o in prompt.options]}
    raise PrivacyError("channel_invalid")


@dataclass
class Inbound:
    button_id: str | None = None
    text: str | None = None


@dataclass
class Outcome:
    step: str
    prompts: list[Prompt]
    recorded: list[str]
    automation_allowed: bool
    handoff: bool
    held_message: bool = False   # mensagem livre retida até a ciência (fica na caixa para humano)


class Onboarding:
    """Máquina do primeiro atendimento. Sem estado próprio: tudo deriva do livro."""

    def __init__(self, catalog: PolicyCatalog, ledger, *, clock=_now):
        self.catalog, self.ledger, self.clock = catalog, ledger, clock

    # -- prompts
    def welcome(self, policy: Policy, *, outdated: bool = False) -> Prompt:
        head = (f"Olá! Aqui é a {policy.assistant_name}, assistente automática da {policy.brand_name}."
                if not outdated else
                f"Atualizamos nossa política de privacidade ({policy.version}). Antes de seguir:")
        body = "\n".join(["", *("• " + s for s in policy.summary), "",
                          "Se não concordar, tudo bem: uma pessoa da equipe continua seu atendimento."])
        v = policy.version
        return Prompt("welcome", head + "\n" + body, (
            Option(f"prv|welcome|ciente|{v}", "Concordo e sigo"),
            Option(f"prv|welcome|politica|{v}", "Ver política"),
            Option(f"prv|welcome|nao_concorda|{v}", "Não concordo"),
        ))

    def full_policy(self, policy: Policy) -> Prompt:
        url = f"\n\nVersão completa: {policy.policy_url}" if policy.policy_url else ""
        v = policy.version
        return Prompt("welcome", f"Política de privacidade {policy.brand_name} — versão {v}\n\n"
                      + "\n\n".join(policy.full_text) + url, (
            Option(f"prv|welcome|ciente|{v}", "Concordo e sigo"),
            Option(f"prv|welcome|nao_concorda|{v}", "Não concordo"),
            Option(f"prv|welcome|atendente|{v}", "Falar c/ atendente"),
        ))

    def role(self, policy: Policy) -> Prompt:
        v = policy.version
        return Prompt("perfil", "Para eu te atender direito: quem está falando?", (
            Option(f"prv|perfil|titular|{v}", "Sou o paciente"),
            Option(f"prv|perfil|responsavel|{v}", "Responsável (menor)"),
        ))

    def question(self, policy: Policy, purpose: str) -> Prompt:
        text, yes, no = QUESTIONS[purpose]
        v = policy.purpose_version(purpose)
        return Prompt(purpose, text.format(brand=policy.brand_name, assistant=policy.assistant_name)
                      + "\n(Você pode mudar quando quiser escrevendo PRIVACIDADE.)", (
            Option(f"prv|{purpose}|concedido|{v}", yes),
            Option(f"prv|{purpose}|recusado|{v}", no),
        ))

    def menu(self, policy: Policy, snap: Snapshot) -> Prompt:
        lines, opts = [f"Suas escolhas na {policy.brand_name}:"], []
        for p in OPTIONAL:
            ok, why = allows(snap, p)
            lines.append(f"• {LABEL[p].capitalize()}: {'ligado' if ok else 'desligado'}"
                         + (" (indisponível para menores)" if why == "menor_de_idade" else ""))
            if why == "menor_de_idade":
                continue
            pv = policy.purpose_version(p)
            opts.append(Option(f"prv|{p}|revogado|{pv}", f"Desligar {LABEL[p]}") if ok else
                        Option(f"prv|{p}|concedido|{pv}", f"Ligar {LABEL[p]}"))
        v = policy.version
        opts += [Option(f"prv|menu|politica|{v}", "Ver política"),
                 Option(f"prv|menu|atendente|{v}", "Falar c/ atendente")]
        lines.append("Para acesso, correção ou exclusão dos seus dados, peça a uma pessoa da equipe.")
        return Prompt("menu", "\n".join(lines), tuple(opts))

    def _next(self, policy: Policy, snap: Snapshot) -> tuple[str, list[Prompt]]:
        if snap.ack in ("pendente", "desatualizada"):
            return "welcome", [self.welcome(policy, outdated=snap.ack == "desatualizada")]
        if snap.ack == "nao_concorda":
            return "humano", []
        if snap.role is None:
            return "perfil", [self.role(policy)]
        for p in OPTIONAL:
            if p in ADULT_ONLY and snap.minor:
                continue
            st = snap.purposes[p]
            if st["status"] == "pendente" or (st["status"] == "reconsentir"):
                return p, [self.question(policy, p)]
        return "pronto", []

    # -- entrada
    def handle(self, tenant: str, channel: str, subject_ref: str, inbound: Inbound, *,
               minor_hint: bool = False, shared_hint: bool = False, person_id: str | None = None) -> Outcome:
        policy = self.catalog.current(tenant)
        events = self.ledger.events(tenant, subject_ref)
        snap = snapshot(events, policy, minor_hint=minor_hint, shared_hint=shared_hint)
        recorded: list[str] = []

        def record(purpose, decision, pv=""):
            actor = "responsavel" if (snap.minor and snap.role == "responsavel") or decision == "responsavel" else "titular"
            self.ledger.append(Event(tenant, subject_ref, channel, purpose, decision, actor, policy.version,
                                     pv, minor=snap.minor or decision == "responsavel",
                                     shared_contact=snap.shared_contact, person_id=None,
                                     reason="pedido_no_canal" if decision == "revogado" else None,
                                     at=self.clock()))
            recorded.append(f"{purpose}:{decision}")

        extra: list[Prompt] = []
        handoff = False
        step_now, _ = self._next(policy, snap)
        choice = self._interpret(inbound, step_now, policy)
        held = False

        if choice is None:
            held = bool(inbound.text) and step_now != "pronto"
        else:
            kind, step, value, ver = choice
            if kind == "stale":
                extra.append(Prompt("aviso", "Esse botão é de uma versão anterior. Veja a versão atual:"))
            elif value == "atendente":
                record("atendimento", "humano_solicitado"); handoff = True
            elif value == "politica":
                extra.append(self.full_policy(policy))
            elif kind == "menu":
                extra.append(self.menu(policy, snap))
            elif kind == "optout":
                for p in ("lembretes", "marketing"):
                    if allows(snap, p)[0]:
                        record(p, "revogado", policy.purpose_version(p))
                extra.append(Prompt("aviso", "Pronto: não enviaremos mais lembretes nem novidades. "
                                    "Seu atendimento continua normalmente."))
            elif step == "welcome":
                if value == "ciente":
                    record("ciencia_politica", "ciente"); record("atendimento", "base_legal")
                elif value == "nao_concorda":
                    record("ciencia_politica", "nao_concorda"); record("atendimento", "humano_solicitado")
                    handoff = True
                    extra.append(Prompt("aviso", "Entendido. A assistente automática fica desligada para você "
                                        "e uma pessoa da equipe vai continuar seu atendimento por aqui."))
            elif step == "perfil":
                record("perfil", value)
            elif step in OPTIONAL:
                if value == "concedido" and step in ADULT_ONLY and snap.minor:
                    extra.append(Prompt("aviso", "Essa opção não está disponível para atendimento de menores."))
                else:
                    record(step, value, ver)

        snap2 = snapshot(self.ledger.events(tenant, subject_ref), policy,
                         minor_hint=minor_hint, shared_hint=shared_hint)
        step, nxt = self._next(policy, snap2)
        if step == "pronto" and recorded and any(r.split(":")[0] in OPTIONAL for r in recorded) \
                and step_now in OPTIONAL:
            nxt = [Prompt("pronto", "Obrigado! Agora me conte: como posso ajudar?")]
        if handoff:
            nxt = []
            extra.append(Prompt("humano", "Vou chamar uma pessoa da equipe. Aguarde um instante."))
        ok, _ = allows(snap2, "automacao")
        return Outcome(step, extra + nxt, recorded, ok and not handoff and step == "pronto", handoff or snap2.ack == "nao_concorda", held)

    def _interpret(self, inbound: Inbound, step: str, policy: Policy):
        if inbound.button_id:
            m = _PAYLOAD.fullmatch(inbound.button_id)
            if not m:
                return None
            bstep, value, ver = m.groups()
            if bstep in OPTIONAL:
                if value not in DECISIONS[bstep]:
                    return None
                return ("stale", bstep, value, ver) if ver != policy.purpose_version(bstep) else ("button", bstep, value, ver)
            if ver != policy.version:
                return ("stale", bstep, value, ver)
            allowed = {"welcome": ("ciente", "nao_concorda", "politica", "atendente"),
                       "perfil": ("titular", "responsavel"), "menu": ("politica", "atendente")}
            if value not in allowed.get(bstep, ()):
                return None
            return ("button", bstep, value, ver)
        t = _fold(inbound.text or "")
        if not t:
            return None
        if t in _WORDS["handoff"]:
            return ("text", step, "atendente", "")
        if t in _WORDS["privacy"]:
            return ("menu", "menu", "menu", "")
        if t in _WORDS["optout"]:
            return ("optout", "menu", "optout", "")
        yes, no = t in _WORDS["yes"], t in _WORDS["no"]
        if step == "welcome" and (yes or no):
            return ("text", "welcome", "ciente" if yes else "nao_concorda", policy.version)
        if step in OPTIONAL and (yes or no):
            return ("text", step, "concedido" if yes else "recusado", policy.purpose_version(step))
        return None


# ------------------------------------------------------------------ Central (equipe)

class PrivacyCenter:
    """Visão e ações da equipe. Sem telefone, nome ou conteúdo: só referência mascarada."""

    def __init__(self, catalog: PolicyCatalog, ledger, *, clock=_now):
        self.catalog, self.ledger, self.clock = catalog, ledger, clock

    @staticmethod
    def mask(ref: str) -> str:
        return ref[:4] + "…" + ref[-4:]

    def subject(self, tenant: str, ref: str) -> dict:
        policy = self.catalog.current(tenant)
        events = self.ledger.events(tenant, ref)
        if not events:
            raise PrivacyError("subject_not_found")
        snap = snapshot(events, policy)
        return {"ref": ref, "masked": self.mask(ref), "channel": events[-1].channel,
                "snapshot": snap.as_dict(),
                "gates": {p: dict(zip(("allowed", "reason"), allows(snap, p)))
                          for p in ("automacao", *OPTIONAL)},
                "history": [{"at": e.at.isoformat(), "purpose": e.purpose, "decision": e.decision,
                             "actor": e.actor, "policy_version": e.policy_version,
                             "purpose_version": e.purpose_version, "reason": e.reason,
                             "staff": bool(e.staff_user)} for e in events]}

    def overview(self, tenant: str, *, limit: int = 200) -> dict:
        policy = self.catalog.current(tenant)
        counts = {"total": 0, "ciente": 0, "nao_concorda": 0, "pendente": 0, "desatualizada": 0,
                  "menores": 0, "compartilhados": 0, "humano_solicitado": 0}
        per = {p: {"concedido": 0, "recusado": 0, "revogado": 0, "pendente": 0, "reconsentir": 0} for p in OPTIONAL}
        rows = []
        for ref in self.ledger.subjects(tenant):
            events = self.ledger.events(tenant, ref)
            s = snapshot(events, policy)
            counts["total"] += 1
            counts[s.ack] += 1
            counts["menores"] += s.minor
            counts["compartilhados"] += s.shared_contact
            counts["humano_solicitado"] += s.handoff_requested
            for p in OPTIONAL:
                per[p][s.purposes[p]["status"]] += 1
            if len(rows) < limit:
                rows.append({"ref": ref, "masked": self.mask(ref), "channel": events[-1].channel,
                             "ack": s.ack, "role": s.role, "minor": s.minor, "shared": s.shared_contact,
                             "linked": bool(s.person_id),
                             "purposes": {p: s.purposes[p]["status"] for p in OPTIONAL},
                             "last_at": s.last_at.isoformat() if s.last_at else None})
        rows.sort(key=lambda r: r["last_at"] or "", reverse=True)
        return {"tenant": tenant, "policy": {"version": policy.version, "status": policy.status,
                                             "approved": policy.approved, "url": policy.policy_url,
                                             "purposes": policy.purposes,
                                             "history": self.catalog.versions(tenant)},
                "counts": counts, "purposes": per, "subjects": rows}

    def staff_record(self, tenant: str, ref: str, purpose: str, decision: str, *, user_id: str,
                     reason: str) -> dict:
        """Equipe registra RECUSA ou REVOGAÇÃO pedida pelo titular por outro meio. Nunca concede."""
        if purpose not in OPTIONAL or decision not in STAFF_DECISIONS:
            raise PrivacyError("staff_cannot_grant")
        events = self.ledger.events(tenant, ref)
        if not events:
            raise PrivacyError("subject_not_found")
        policy = self.catalog.current(tenant)
        last = events[-1]
        self.ledger.append(Event(tenant, ref, last.channel, purpose, decision, "equipe", policy.version,
                                 policy.purpose_version(purpose), minor=last.minor,
                                 shared_contact=last.shared_contact, staff_user=user_id, reason=reason,
                                 at=self.clock()))
        return self.subject(tenant, ref)

    def link_person(self, tenant: str, ref: str, person_id: str, *, user_id: str, minor: bool) -> dict:
        """Vínculo HUMANO do interlocutor a um cadastro existente (após conferência de identidade)."""
        events = self.ledger.events(tenant, ref)
        if not events:
            raise PrivacyError("subject_not_found")
        policy, last = self.catalog.current(tenant), events[-1]
        self.ledger.append(Event(tenant, ref, last.channel, "vinculo", "confirmado", "equipe", policy.version,
                                 minor=minor or last.minor, shared_contact=last.shared_contact,
                                 person_id=person_id, staff_user=user_id, reason="correcao_cadastral",
                                 at=self.clock()))
        return self.subject(tenant, ref)

    def canonical_proposals(self, tenant: str) -> list[dict]:
        """Revogações que DEVERIAM refletir em ``consents`` (canal whatsapp) — proposta para decisão
        humana; este módulo nunca escreve na tabela canônica."""
        out = []
        policy = self.catalog.current(tenant)
        for ref in self.ledger.subjects(tenant):
            s = snapshot(self.ledger.events(tenant, ref), policy)
            if s.person_id and s.purposes["lembretes"]["status"] == "revogado" \
                    and s.purposes["marketing"]["status"] == "revogado":
                out.append({"masked": self.mask(ref), "person_linked": True,
                            "proposal": "consents.whatsapp=revogado"})
        return out
