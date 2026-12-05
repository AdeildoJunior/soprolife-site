"""CONNECT-PRIVACY — primeiro atendimento com política de privacidade e consentimento por finalidade.

Contrato: docs/CONNECT_PRIVACY_ONBOARDING.md. Resumo das regras:

* Ciência da política ≠ consentimento. O atendimento humano e a orientação de URGÊNCIA nunca
  dependem do aceite (o gancho do motor deixa a triagem de segurança agir antes de tudo).
* Primeiro atendimento SIMPLES (PRIVACY-02): política (3 botões) → uma pergunta (lembretes) → pronto.
  Marketing não é perguntado: só pelo menu PRIVACIDADE, com identidade confirmada e adulto.
  Aprendizado de IA está DESABILITADO: nunca perguntado, nunca concedido, `allows` sempre nega.
* Livro append-only (`connect_privacy_events`); estado derivado. Com pessoa vinculada, o evento
  também atualiza a projeção canônica `consent_purposes` (pessoa×marca×finalidade) na MESMA transação,
  e essa projeção vale em todos os canais da pessoa — revogar em um canal bloqueia em todos.
* Versão da política reabre a ciência; versão da finalidade exige reconsentir; botão velho não grava.
* Menor (pela ficha: nascimento < 18 anos ou vínculo menor–responsável): marketing/IA nunca valem.
* Telefone compartilhado (identidade ambígua): marketing só depois de vínculo humano.
* Nada de telefone, nome ou conteúdo no livro: só `subject_ref` (HMAC do Connect) e códigos.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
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
DISABLED = frozenset({"aprendizado_ia"})          # PRIVACY-02: desabilitado até decisão humana
ASKED = ("lembretes",)                            # única pergunta do primeiro atendimento
ADULT_ONLY = ("marketing", "aprendizado_ia")
NEEDS_CONFIRMED_PERSON = ("marketing",)
DECISIONS = {
    "ciencia_politica": ("ciente", "nao_concorda"),
    "atendimento": ("base_legal", "humano_solicitado"),
    "vinculo": ("confirmado", "desfeito"),
    **{p: ("concedido", "recusado", "revogado") for p in OPTIONAL},
}
ACTORS = ("titular", "responsavel", "equipe", "sistema")
STAFF_DECISIONS = ("recusado", "revogado")        # equipe nunca CONCEDE em nome do titular
REASONS = ("pedido_no_canal", "pedido_por_telefone", "pedido_presencial", "pedido_por_email",
           "comando_sair", "menor_de_idade", "correcao_cadastral", "identidade_confirmada", "outro")

QUESTIONS = {
    "lembretes": ("Posso te mandar por aqui lembretes do exame, do preparo e do retorno?",
                  "Sim, quero", "Não, obrigado"),
    "marketing": ("Quer receber novidades e campanhas da {brand} (no máximo 2 por mês)?",
                  "Sim, quero", "Não, obrigado"),
}
LABEL = {"lembretes": "lembretes", "marketing": "novidades", "aprendizado_ia": "uso p/ IA"}
TITLE_MAX = 20   # Instagram quick reply e botão do WhatsApp

PAYLOAD = re.compile(r"prv\|(welcome|lembretes|marketing|aprendizado_ia|menu)\|([a-z_]{1,24})\|([0-9A-Za-z.\-]{1,40})")
_WORDS = {
    "handoff": ("atendente", "humano", "pessoa", "falar com alguem", "falar com atendente"),
    "privacy": ("privacidade", "lgpd", "meus dados"),
    "optout": ("sair", "parar", "stop", "cancelar", "descadastrar"),
    "yes": ("sim", "aceito", "concordo", "quero", "ok", "1"),
    "no": ("nao", "nao concordo", "nao aceito", "nao obrigado", "2"),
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


def is_payload(value) -> bool:
    return isinstance(value, str) and len(value) <= 80 and PAYLOAD.fullmatch(value) is not None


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
    """Políticas versionadas por marca (a última é a vigente). Ativação real exige aprovada."""

    def __init__(self, policies: list[Policy]):
        self._by: dict[str, list[Policy]] = {}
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
        if self.purpose in OPTIONAL and self.decision == "concedido":
            if self.actor not in ("titular", "responsavel"):
                raise PrivacyError("staff_cannot_grant")
            if self.purpose in DISABLED:
                raise PrivacyError("purpose_disabled")
            if self.purpose in ADULT_ONLY and self.minor:
                raise PrivacyError("purpose_adult_only")
        if self.reason is not None and self.reason not in REASONS:
            raise PrivacyError("reason_invalid")
        if not re.fullmatch(r"[0-9a-f]{16,128}", self.subject_ref or ""):
            raise PrivacyError("subject_ref_invalid")   # nunca telefone/IGSID cru
        return self


def _project(ev: Event) -> dict | None:
    if ev.person_id and ev.purpose in OPTIONAL:
        return {"status": ev.decision, "policy_version": ev.policy_version,
                "purpose_version": ev.purpose_version, "channel": ev.channel,
                "source_event_id": ev.id, "updated_at": ev.at}
    return None


class MemoryLedger:
    """Livro append-only em memória (testes e simulação em memória)."""

    def __init__(self):
        self._events: list[Event] = []
        self._canon: dict[tuple[str, str, str], dict] = {}
        self._lock = threading.Lock()

    def append(self, event: Event) -> Event:
        event.validate()
        with self._lock:
            self._events.append(event)
            proj = _project(event)
            if proj:
                self._canon[(event.person_id, event.tenant, event.purpose)] = proj
        return event

    def lock_subject(self, tenant: str, subject_ref: str) -> None:
        return None

    def events(self, tenant: str, subject_ref: str) -> list[Event]:
        return [e for e in self._events if e.tenant == tenant and e.subject_ref == subject_ref]

    def subjects(self, tenant: str) -> list[str]:
        return list(dict.fromkeys(e.subject_ref for e in self._events if e.tenant == tenant))

    def canonical(self, tenant: str, person_id: str) -> dict:
        return {p: dict(v) for (pid, t, p), v in self._canon.items() if pid == person_id and t == tenant}


class SqlLedger:
    """Livro nas tabelas canônicas (migração c041204prv). Só INSERT no livro; a projeção
    `consent_purposes` é escrita na mesma transação. Concorrência: trava consultiva por interlocutor
    e, para a projeção, trava da linha da pessoa (mesma ordem do motor: conversa → pessoa)."""

    def __init__(self, db):
        self.db = db

    def _pg(self) -> bool:
        return self.db.get_bind().dialect.name == "postgresql"

    def lock_subject(self, tenant: str, subject_ref: str) -> None:
        if self._pg():
            from sqlalchemy import text
            self.db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 7))"),
                            {"k": f"privacy:{tenant}:{subject_ref}"})

    def append(self, event: Event) -> Event:
        from ..models import ConnectPrivacyEvent, ConsentPurpose
        event.validate()
        self.db.add(ConnectPrivacyEvent(**asdict(event)))
        proj = _project(event)
        if proj:
            key = (event.person_id, event.tenant, event.purpose)
            if self._pg():   # dois canais da mesma pessoa ao mesmo tempo: serializa a projeção
                from sqlalchemy import text
                self.db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 7))"),
                                {"k": f"privacy-person:{event.tenant}:{event.person_id}"})
            row = self.db.get(ConsentPurpose, key, with_for_update=self._pg())
            if row is None:
                self.db.add(ConsentPurpose(person_id=event.person_id, tenant=event.tenant,
                                           purpose=event.purpose, **proj))
            else:
                for k, v in proj.items():
                    setattr(row, k, v)
        self.db.flush()
        return event

    def events(self, tenant: str, subject_ref: str) -> list[Event]:
        from sqlalchemy import select
        from ..models import ConnectPrivacyEvent as T
        rows = self.db.scalars(select(T).where(T.tenant == tenant, T.subject_ref == subject_ref)
                               .order_by(T.seq)).all()
        out = []
        for r in rows:
            d = {k: getattr(r, k) for k in Event.__dataclass_fields__}
            if d["at"].tzinfo is None:
                d["at"] = d["at"].replace(tzinfo=timezone.utc)
            out.append(Event(**d))
        return out

    def subjects(self, tenant: str) -> list[str]:
        from sqlalchemy import func, select
        from ..models import ConnectPrivacyEvent as T
        rows = self.db.execute(select(T.subject_ref, func.min(T.seq).label("f")).where(T.tenant == tenant)
                               .group_by(T.subject_ref).order_by("f")).all()
        return [r[0] for r in rows]

    def canonical(self, tenant: str, person_id: str) -> dict:
        from sqlalchemy import select
        from ..models import ConsentPurpose as C
        out = {}
        for r in self.db.scalars(select(C).where(C.person_id == person_id, C.tenant == tenant)):
            at = r.updated_at if r.updated_at.tzinfo else r.updated_at.replace(tzinfo=timezone.utc)
            out[r.purpose] = {"status": r.status, "policy_version": r.policy_version,
                              "purpose_version": r.purpose_version, "channel": r.channel,
                              "source_event_id": r.source_event_id, "updated_at": at}
        return out


# ------------------------------------------------------------------ estado

@dataclass
class Snapshot:
    ack: str                 # pendente | ciente | nao_concorda | desatualizada
    ack_version: str | None
    minor: bool
    shared_contact: bool
    person_id: str | None
    purposes: dict           # finalidade -> {status, version, current, at, source}
    handoff_requested: bool
    last_at: datetime | None

    def as_dict(self) -> dict:
        d = asdict(self)
        d["last_at"] = self.last_at.isoformat() if self.last_at else None
        for v in d["purposes"].values():
            v["at"] = v["at"].isoformat() if v["at"] else None
        return d


def snapshot(events: list[Event], policy: Policy, *, minor_hint: bool = False, shared_hint: bool = False,
             person_id: str | None = None, canonical: dict | None = None) -> Snapshot:
    """Estado derivado. `person_id`+`canonical` (projeção da pessoa CONFIRMADA) prevalece sobre o
    histórico do interlocutor — revogação em outro canal vale aqui."""
    ack, ack_version, handoff = "pendente", None, False
    minor, shared, linked = minor_hint, shared_hint, None
    purposes = {p: {"status": "pendente", "version": None, "current": False, "at": None, "source": None}
                for p in OPTIONAL}
    last = None
    for e in events:
        last = e.at
        minor = minor or e.minor
        shared = shared or e.shared_contact
        if e.purpose == "ciencia_politica":
            ack, ack_version = ("ciente" if e.decision == "ciente" else "nao_concorda"), e.policy_version
        elif e.purpose == "vinculo":
            linked = e.person_id if e.decision == "confirmado" else None
        elif e.purpose == "atendimento" and e.decision == "humano_solicitado":
            handoff = True
        elif e.purpose in OPTIONAL:
            purposes[e.purpose] = {"status": e.decision, "version": e.purpose_version, "at": e.at,
                                   "current": e.purpose_version == policy.purpose_version(e.purpose),
                                   "source": "canal"}
    person = person_id or linked
    # Com pessoa confirmada, a projeção canônica É a decisão mais recente da pessoa (todo evento
    # posterior ao vínculo também a atualiza): prevalece sempre — inclusive com carimbos iguais.
    for p, row in (canonical or {}).items():
        purposes[p] = {"status": row["status"], "version": row["purpose_version"], "at": row["updated_at"],
                        "current": row["purpose_version"] == policy.purpose_version(p), "source": "pessoa"}
    if ack == "ciente" and ack_version != policy.version:
        ack = "desatualizada"
    for v in purposes.values():
        if v["status"] == "concedido" and not v["current"]:
            v["status"] = "reconsentir"
    return Snapshot(ack, ack_version, minor, shared, person, purposes, handoff, last)


def allows(snap: Snapshot, purpose: str) -> tuple[bool, str]:
    """Portão de uso. Atendimento humano e orientação de urgência: sempre."""
    if purpose in ("atendimento_humano", "urgencia"):
        return True, "base_legal_tutela_saude"
    if purpose == "automacao":
        return (True, "ciente") if snap.ack == "ciente" else (False, "ciencia_" + snap.ack)
    if purpose not in OPTIONAL:
        raise PrivacyError("purpose_invalid")
    if purpose in DISABLED:
        return False, "desabilitado"
    if purpose in ADULT_ONLY and snap.minor:
        return False, "menor_de_idade"
    if purpose in NEEDS_CONFIRMED_PERSON and not snap.person_id:
        return False, ("contato_compartilhado_sem_vinculo" if snap.shared_contact else "identidade_nao_confirmada")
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
    """Formato do canal. Títulos cabem em 20 caracteres (limite comum WhatsApp/Instagram)."""
    for o in prompt.options:
        if len(o.title) > TITLE_MAX or not is_payload(o.id):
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


def plain_text(prompt: Prompt) -> str:
    """Texto persistido na caixa (e enviado em canais sem botão): opções numeradas."""
    if not prompt.options:
        return prompt.text
    return prompt.text + "\n\n" + "\n".join(f"{i}. {o.title}" for i, o in enumerate(prompt.options, 1))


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
    consumed: bool = False       # a entrada era um comando/botão de privacidade


class Onboarding:
    """Máquina do primeiro atendimento. Sem estado próprio: tudo deriva do livro."""

    def __init__(self, catalog: PolicyCatalog, ledger, *, clock=_now):
        self.catalog, self.ledger, self.clock = catalog, ledger, clock

    # -- prompts (determinísticos: o motor re-renderiza e compara no transporte)
    def welcome(self, policy: Policy, *, outdated: bool = False) -> Prompt:
        head = (f"Olá! Aqui é a {policy.assistant_name}, assistente automática da {policy.brand_name}."
                if not outdated else
                f"Atualizamos nossa política de privacidade ({policy.version}). Antes de seguir:")
        body = "\n".join(["", *("• " + s for s in policy.summary), "",
                          "Em caso de urgência, ligue 192 (SAMU) — você não precisa aceitar nada para isso. "
                          "Se não concordar, uma pessoa da equipe continua seu atendimento."])
        v = policy.version
        return Prompt("welcome", head + "\n" + body, (
            Option(f"prv|welcome|ciente|{v}", "Concordo e sigo"),
            Option(f"prv|welcome|politica|{v}", "Ver política"),
            Option(f"prv|welcome|nao_concorda|{v}", "Não concordo"),
        ))

    def full_policy(self, policy: Policy) -> Prompt:
        url = f"\n\nVersão completa: {policy.policy_url}" if policy.policy_url else ""
        v = policy.version
        return Prompt("politica", f"Política de privacidade {policy.brand_name} — versão {v}\n\n"
                      + "\n\n".join(policy.full_text) + url, (
            Option(f"prv|welcome|ciente|{v}", "Concordo e sigo"),
            Option(f"prv|welcome|nao_concorda|{v}", "Não concordo"),
            Option(f"prv|welcome|atendente|{v}", "Falar c/ atendente"),
        ))

    def question(self, policy: Policy, purpose: str) -> Prompt:
        text, yes, no = QUESTIONS[purpose]
        v = policy.purpose_version(purpose)
        return Prompt(purpose, text.format(brand=policy.brand_name)
                      + "\n(Você pode mudar quando quiser escrevendo PRIVACIDADE.)", (
            Option(f"prv|{purpose}|concedido|{v}", yes),
            Option(f"prv|{purpose}|recusado|{v}", no),
        ))

    def menu(self, policy: Policy, snap: Snapshot) -> Prompt:
        lines, opts = [f"Suas escolhas na {policy.brand_name}:"], []
        for p in OPTIONAL:
            if p in DISABLED:
                continue
            ok, why = allows(snap, p)
            lines.append(f"• {LABEL[p].capitalize()}: {'ligado' if ok else 'desligado'}")
            pv = policy.purpose_version(p)
            if ok:
                opts.append(Option(f"prv|{p}|revogado|{pv}", f"Desligar {LABEL[p]}"))
            elif why.startswith("consentimento_"):
                opts.append(Option(f"prv|{p}|concedido|{pv}", f"Ligar {LABEL[p]}"))
        v = policy.version
        opts += [Option(f"prv|menu|politica|{v}", "Ver política"),
                 Option(f"prv|menu|atendente|{v}", "Falar c/ atendente")]
        lines.append("Para acesso, correção ou exclusão dos seus dados, peça a uma pessoa da equipe.")
        return Prompt("menu", "\n".join(lines), tuple(opts))

    def ack_prompt(self, step: str) -> Prompt:
        text = {"recusa": "Entendido. A assistente automática fica desligada para você e uma pessoa da equipe "
                          "vai continuar seu atendimento por aqui.",
                "optout": "Pronto: não enviaremos mais lembretes nem novidades. Seu atendimento continua.",
                "humano": "Vou chamar uma pessoa da equipe. Aguarde um instante.",
                "pronto": "Obrigado! Agora me conte: como posso ajudar?",
                "aviso_versao": "Esse botão é de uma versão anterior. Veja a versão atual:",
                "aviso_indisponivel": "Essa opção não está disponível neste atendimento."}[step]
        return Prompt(step, text)

    def prompt_for(self, tenant: str, step: str, snap: Snapshot) -> Prompt | None:
        """Re-renderização usada pelo motor para revalidar uma entrega pendente."""
        policy = self.catalog.current(tenant)
        if step == "welcome":
            return self.welcome(policy, outdated=snap.ack_version not in (None, policy.version))
        if step == "politica":
            return self.full_policy(policy)
        if step in QUESTIONS:
            return self.question(policy, step)
        if step == "menu":
            return self.menu(policy, snap)
        try:
            return self.ack_prompt(step)
        except KeyError:
            return None

    def _next(self, policy: Policy, snap: Snapshot) -> tuple[str, list[Prompt]]:
        if snap.ack in ("pendente", "desatualizada"):
            return "welcome", [self.welcome(policy, outdated=snap.ack == "desatualizada")]
        if snap.ack == "nao_concorda":
            return "humano", []
        for p in ASKED:
            if snap.purposes[p]["status"] in ("pendente", "reconsentir"):
                return p, [self.question(policy, p)]
        return "pronto", []

    def state(self, tenant: str, subject_ref: str, **hints) -> Snapshot:
        return self._snap(tenant, subject_ref, hints)

    def _snap(self, tenant, subject_ref, hints) -> Snapshot:
        policy = self.catalog.current(tenant)
        events = self.ledger.events(tenant, subject_ref)
        person = hints.get("person_id")
        canonical = self.ledger.canonical(tenant, person) if person else None
        return snapshot(events, policy, minor_hint=hints.get("minor_hint", False),
                        shared_hint=hints.get("shared_hint", False), person_id=person, canonical=canonical)

    # -- entrada
    def handle(self, tenant: str, channel: str, subject_ref: str, inbound: Inbound, *,
               minor_hint: bool = False, shared_hint: bool = False, person_id: str | None = None) -> Outcome:
        self.ledger.lock_subject(tenant, subject_ref)
        hints = {"minor_hint": minor_hint, "shared_hint": shared_hint, "person_id": person_id}
        policy = self.catalog.current(tenant)
        snap = self._snap(tenant, subject_ref, hints)
        recorded: list[str] = []

        def record(purpose, decision, pv="", reason=None):
            actor = "titular"
            self.ledger.append(Event(tenant, subject_ref, channel, purpose, decision, actor, policy.version, pv,
                                     minor=snap.minor, shared_contact=snap.shared_contact,
                                     person_id=snap.person_id, reason=reason, at=self.clock()))
            recorded.append(f"{purpose}:{decision}")

        extra: list[Prompt] = []
        handoff = False
        step_now, _ = self._next(policy, snap)
        choice = self._interpret(inbound, step_now, policy)
        held = choice is None and bool(inbound.text) and step_now != "pronto"
        consumed = choice is not None

        if choice is not None:
            kind, step, value, ver = choice
            if kind == "stale":
                extra.append(self.ack_prompt("aviso_versao"))
            elif value == "atendente":
                record("atendimento", "humano_solicitado")
                handoff = True
            elif value == "politica":
                extra.append(self.full_policy(policy))
            elif kind == "menu":
                extra.append(self.menu(policy, snap))
            elif kind == "optout":
                for p in ("lembretes", "marketing"):
                    if snap.purposes[p]["status"] in ("concedido", "reconsentir"):
                        record(p, "revogado", policy.purpose_version(p), reason="comando_sair")
                extra.append(self.ack_prompt("optout"))
            elif step == "welcome":
                if value == "ciente":
                    record("ciencia_politica", "ciente")
                    record("atendimento", "base_legal")
                elif value == "nao_concorda":
                    record("ciencia_politica", "nao_concorda")
                    record("atendimento", "humano_solicitado")
                    handoff = True
                    extra.append(self.ack_prompt("recusa"))
            elif step in OPTIONAL:
                if value == "concedido" and not self._grantable(snap, step):
                    extra.append(self.ack_prompt("aviso_indisponivel"))
                else:
                    record(step, value, ver, reason="pedido_no_canal" if value == "revogado" else None)

        snap2 = self._snap(tenant, subject_ref, hints)
        step, nxt = self._next(policy, snap2)
        if step == "pronto" and step_now in ASKED and any(r.split(":")[0] in ASKED for r in recorded):
            nxt = [self.ack_prompt("pronto")]
        if handoff:
            nxt = []
            if not any(p.step == "recusa" for p in extra):
                extra.append(self.ack_prompt("humano"))
        ok, _ = allows(snap2, "automacao")
        return Outcome(step, extra + nxt, recorded, ok and not handoff and step == "pronto",
                       handoff or snap2.ack == "nao_concorda", held, consumed)

    @staticmethod
    def _grantable(snap: Snapshot, purpose: str) -> bool:
        if purpose in DISABLED or (purpose in ADULT_ONLY and snap.minor):
            return False
        return not (purpose in NEEDS_CONFIRMED_PERSON and not snap.person_id)

    def _interpret(self, inbound: Inbound, step: str, policy: Policy):
        if inbound.button_id:
            m = PAYLOAD.fullmatch(inbound.button_id) if is_payload(inbound.button_id) else None
            if not m:
                return None
            bstep, value, ver = m.groups()
            if bstep in OPTIONAL:
                if value not in DECISIONS[bstep]:
                    return None
                return ("stale" if ver != policy.purpose_version(bstep) else "button", bstep, value, ver)
            if ver != policy.version:
                return ("stale", bstep, value, ver)
            allowed = {"welcome": ("ciente", "nao_concorda", "politica", "atendente"),
                       "menu": ("politica", "atendente")}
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
        if step in ASKED and (yes or no):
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

    def _snap(self, tenant, events):
        policy = self.catalog.current(tenant)
        s = snapshot(events, policy)
        if s.person_id:
            s = snapshot(events, policy, person_id=s.person_id,
                         canonical=self.ledger.canonical(tenant, s.person_id))
        return s

    def subject(self, tenant: str, ref: str) -> dict:
        events = self.ledger.events(tenant, ref)
        if not events:
            raise PrivacyError("subject_not_found")
        snap = self._snap(tenant, events)
        return {"ref": ref, "masked": self.mask(ref), "channel": events[-1].channel,
                "snapshot": snap.as_dict(),
                "gates": {p: dict(zip(("allowed", "reason"), allows(snap, p))) for p in ("automacao", *OPTIONAL)},
                "history": [{"at": e.at.isoformat(), "purpose": e.purpose, "decision": e.decision,
                             "actor": e.actor, "policy_version": e.policy_version,
                             "purpose_version": e.purpose_version, "reason": e.reason,
                             "staff": bool(e.staff_user)} for e in events]}

    def overview(self, tenant: str, *, limit: int = 200) -> dict:
        policy = self.catalog.current(tenant)
        counts = {"total": 0, "ciente": 0, "nao_concorda": 0, "pendente": 0, "desatualizada": 0,
                  "menores": 0, "compartilhados": 0, "humano_solicitado": 0, "vinculados": 0}
        per = {p: {"concedido": 0, "recusado": 0, "revogado": 0, "pendente": 0, "reconsentir": 0} for p in OPTIONAL}
        rows = []
        for ref in self.ledger.subjects(tenant):
            events = self.ledger.events(tenant, ref)
            s = self._snap(tenant, events)
            counts["total"] += 1
            counts[s.ack] += 1
            counts["menores"] += s.minor
            counts["compartilhados"] += s.shared_contact
            counts["humano_solicitado"] += s.handoff_requested
            counts["vinculados"] += bool(s.person_id)
            for p in OPTIONAL:
                per[p][s.purposes[p]["status"]] += 1
            if len(rows) < limit:
                rows.append({"ref": ref, "masked": self.mask(ref), "channel": events[-1].channel,
                             "ack": s.ack, "minor": s.minor, "shared": s.shared_contact,
                             "linked": bool(s.person_id),
                             "purposes": {p: s.purposes[p]["status"] for p in OPTIONAL},
                             "last_at": s.last_at.isoformat() if s.last_at else None})
        rows.sort(key=lambda r: r["last_at"] or "", reverse=True)
        return {"tenant": tenant, "policy": {"version": policy.version, "status": policy.status,
                                             "approved": policy.approved, "url": policy.policy_url,
                                             "purposes": policy.purposes, "disabled": sorted(DISABLED),
                                             "history": self.catalog.versions(tenant)},
                "counts": counts, "purposes": per, "subjects": rows}

    def staff_record(self, tenant: str, ref: str, purpose: str, decision: str, *, user_id: str,
                     reason: str) -> dict:
        """Equipe registra RECUSA ou REVOGAÇÃO pedida pelo titular por outro meio. Nunca concede."""
        if purpose not in OPTIONAL or decision not in STAFF_DECISIONS:
            raise PrivacyError("staff_cannot_grant")
        self.ledger.lock_subject(tenant, ref)
        events = self.ledger.events(tenant, ref)
        if not events:
            raise PrivacyError("subject_not_found")
        policy, last = self.catalog.current(tenant), events[-1]
        person = self._snap(tenant, events).person_id
        self.ledger.append(Event(tenant, ref, last.channel, purpose, decision, "equipe", policy.version,
                                 policy.purpose_version(purpose), minor=last.minor,
                                 shared_contact=last.shared_contact, person_id=person, staff_user=user_id,
                                 reason=reason, at=self.clock()))
        return self.subject(tenant, ref)

    def link_person(self, tenant: str, ref: str, person_id: str, *, user_id: str | None, minor: bool,
                    channel: str | None = None) -> dict | None:
        """Vínculo HUMANO do interlocutor a um cadastro existente. As escolhas JÁ feitas no canal passam
        a valer para a pessoa (projeção), salvo se a pessoa tiver decisão mais recente em outro canal."""
        self.ledger.lock_subject(tenant, ref)
        events = self.ledger.events(tenant, ref)
        if not events and channel is None:
            raise PrivacyError("subject_not_found")
        policy = self.catalog.current(tenant)
        ch = events[-1].channel if events else channel
        shared = any(e.shared_contact for e in events)
        self.ledger.append(Event(tenant, ref, ch, "vinculo", "confirmado", "equipe" if user_id else "sistema",
                                 policy.version, minor=minor, shared_contact=shared, person_id=person_id,
                                 staff_user=user_id, reason="identidade_confirmada", at=self.clock()))
        canon = self.ledger.canonical(tenant, person_id)
        own = snapshot(events, policy)
        for p in OPTIONAL:
            st = own.purposes[p]
            if st["status"] in ("pendente", "reconsentir") or st["source"] != "canal":
                continue
            if p in canon and canon[p]["updated_at"] >= st["at"]:
                continue
            if st["status"] == "concedido" and (p in DISABLED or (p in ADULT_ONLY and minor)):
                continue
            src = next(e for e in reversed(events) if e.purpose == p)
            self.ledger.append(Event(tenant, ref, src.channel, p, src.decision, src.actor if src.actor != "equipe"
                                     else "equipe", src.policy_version, src.purpose_version, minor=minor,
                                     shared_contact=shared, person_id=person_id, staff_user=src.staff_user,
                                     reason=src.reason, at=src.at))
        return self.subject(tenant, ref) if events else None
