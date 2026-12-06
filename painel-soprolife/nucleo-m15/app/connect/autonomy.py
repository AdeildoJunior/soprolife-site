"""Soprana restrita a intenções exatas e ao outbox de simulação."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
import re
from typing import Annotated, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from ..models import AuditLog, ConnectAutonomyPolicy, ConnectConversation, ConnectOutbox
from .channel_controls import ChannelControls
from .contracts import ConversationState, HandoffReason
from .intelligence import Doc, OPERATIONAL_TEMPLATES, compose
from .learning import PublishedKnowledge
from .soprana import Triage, _fold
from .store import Delivery, Message, _id

Intent = Literal["saudacao", "servicos", "unidades", "horarios", "precos", "preparo", "identificacao",
                 "comercial", "transferencia", "fora_expediente", "urgencia"]
Mode = Literal["desligado", "assistido", "automatico_restrito"]
Day = Literal["seg", "ter", "qua", "qui", "sex", "sab", "dom"]
DAYS = ("seg", "ter", "qua", "qui", "sex", "sab", "dom")
LOCAL = ZoneInfo("America/Sao_Paulo")
URGENT = "Se houver uma emergência, ligue para o SAMU 192. Não espere resposta neste canal para procurar ajuda."
URGENT_REF = "seguranca:urgencia@1"
HANDOFF = {"identificacao", "comercial", "transferencia", "fora_expediente", "urgencia"}
CATEGORIES = {"servicos": "servicos", "unidades": "unidades", "horarios": "horarios", "precos": "precos",
              "preparo": "preparo"}
OPERATIONAL_FACTS = {"unidades": "unidade", "horarios": "horario", "precos": "preco"}
FIXED = {
    "saudacao": "Olá! Sou a Soprana, assistente virtual. Posso informar sobre os serviços da instituição.",
    "identificacao": "Para encaminhar seu contato, diga apenas qual serviço procura. A equipe pode continuar por aqui.",
    "comercial": "Vou encaminhar seu pedido para a equipe. Ela pode confirmar unidade, disponibilidade e próximos passos.",
    "transferencia": "Vou encaminhar sua mensagem para a equipe de atendimento.",
    "fora_expediente": "O atendimento humano está fora do expediente. Sua mensagem fica na fila para a equipe.",
}
PREP = {
    "soprolife": ("espirometria", "Tenha em mãos o pedido da espirometria, se houver. Confirme o preparo com a equipe."),
    "eeglife": ("eletroencefalograma", "Tenha em mãos o pedido do eletroencefalograma, se houver. Confirme o preparo com a equipe."),
}
SERVICE_BODIES = {
    "soprolife": {"O catálogo institucional inclui exames de função pulmonar.",
                  "O catálogo institucional inclui espirometria e telemedicina."},
    "eeglife": {"O catálogo institucional inclui exames de eletroencefalografia."},
}
PHRASES = {
    "saudacao": r"oi|ola|bom dia|boa tarde|boa noite",
    "servicos": r"quais (?:sao os )?servicos(?: voces oferecem)?|quais exames voces fazem",
    "unidades": r"quais (?:sao as )?unidades|onde voces atendem|quais os enderecos",
    "horarios": r"qual (?:e )?o horario de (?:atendimento|funcionamento)|quais os horarios de atendimento",
    "precos": r"quais (?:sao )?os precos|quais os valores|tabela de precos",
    "identificacao": r"como me identifico|preciso me identificar",
    "comercial": r"quero (?:agendar|marcar)(?: (?:um exame|uma espirometria|um eletroencefalograma))?|quero atendimento comercial",
    "transferencia": r"quero (?:falar com )?(?:(?:um |uma )?atendente|um humano|uma pessoa)|falar com atendente|atendente",
}
MATCHERS = {intent: re.compile(pattern) for intent, pattern in PHRASES.items()}
CONFIRMATIONS = frozenset({"resolveu minha duvida", "obrigado resolveu", "obrigada resolveu",
                           "obrigado, resolveu", "obrigada, resolveu"})
CLOSED_REASON = "autonomy_policy_closed"
TURN_PREFIX = "autonomy_intent:"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Window(StrictModel):
    opens: time
    closes: time

    @model_validator(mode="after")
    def check_window(self):
        if any(t.tzinfo or t.second or t.microsecond for t in (self.opens, self.closes)) or self.opens >= self.closes:
            raise ValueError("use horários locais HH:MM em ordem crescente")
        return self


class Rule(StrictModel):
    mode: Mode = "desligado"
    article: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{1,58}[a-z0-9]$")] | None = None


class Policy(StrictModel):
    paused: bool = True
    schedule: dict[Day, Annotated[list[Window], Field(max_length=3)]] = Field(default_factory=dict)
    closed_dates: Annotated[set[date], Field(max_length=90)] = Field(default_factory=set)
    max_per_minute: Annotated[int, Field(strict=True, ge=1, le=20)] = 10
    rules: dict[Intent, Rule] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_policy(self):
        for intervals in self.schedule.values():
            windows = sorted(intervals, key=lambda w: w.opens)
            if any(a.closes > b.opens for a, b in zip(windows, windows[1:])):
                raise ValueError("horários sobrepostos")
        for intent, rule in self.rules.items():
            if intent == "urgencia" and rule.article:
                raise ValueError("urgência usa a mensagem fixa")
            if intent != "urgencia" and rule.mode != "desligado" and not rule.article:
                raise ValueError("intenção ativa exige artigo publicado")
        return self

    def rule(self, intent):
        return self.rules.get(intent, Rule())

    def during_hours(self, now):
        local = now.astimezone(LOCAL)
        return local.date() not in self.closed_dates and any(
            w.opens <= local.time() < w.closes for w in self.schedule.get(DAYS[local.weekday()], ())
        )


class PolicyUpdate(Policy):
    expected_revision: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")] | None = None


@dataclass(frozen=True)
class Response:
    text: str
    ref: str
    facts: tuple[str, ...] = ()


@dataclass(frozen=True)
class Permit:
    intent: str
    policy: Policy
    deadline: datetime

    @property
    def urgent(self):
        return self.intent == "urgencia"

    @property
    def limit(self):
        return min(self.policy.max_per_minute, 5) if self.urgent else self.policy.max_per_minute

    def time_block(self, now):
        if now >= self.deadline:
            return "autonomy_expired"
        if not self.urgent and self.policy.during_hours(now) == (self.intent == "fora_expediente"):
            return "autonomy_hours_changed"
        return None


def get_policy(db, tenant, channel, *, lock=False):
    q = select(ConnectAutonomyPolicy).where(
        ConnectAutonomyPolicy.tenant == tenant, ConnectAutonomyPolicy.channel == channel)
    if lock:
        q = q.with_for_update(read=True)
    row = db.execute(q).scalar_one_or_none()
    if row is None:
        return None, Policy()
    try:
        return row.revision, Policy.model_validate(row.policy)
    except ValidationError:
        return row.revision, Policy()    # configuração ilegível é fechada e pode ser substituída


def set_policy(db, tenant, channel, policy, expected_revision):
    revision = uuid4().hex
    values = dict(revision=revision, policy=policy.model_dump(mode="json"))
    if expected_revision is None:
        stmt = insert(ConnectAutonomyPolicy).values(tenant=tenant, channel=channel, **values)
        stmt = stmt.on_conflict_do_nothing(index_elements=["tenant", "channel"])
    else:
        stmt = update(ConnectAutonomyPolicy).where(
            ConnectAutonomyPolicy.tenant == tenant, ConnectAutonomyPolicy.channel == channel,
            ConnectAutonomyPolicy.revision == expected_revision).values(**values)
    return db.scalar(stmt.returning(ConnectAutonomyPolicy.revision))


def pause(db, tenant, channel):
    stmt = insert(ConnectAutonomyPolicy).values(
        tenant=tenant, channel=channel, revision=uuid4().hex, policy=Policy().model_dump(mode="json"))
    # Preserva as regras e invalida toda autorização já enfileirada.
    from sqlalchemy import cast, true
    from sqlalchemy.dialects.postgresql import JSONB, array
    return db.scalar(stmt.on_conflict_do_update(
        index_elements=["tenant", "channel"], set_={
            "revision": stmt.excluded.revision,
            "policy": func.jsonb_set(cast(ConnectAutonomyPolicy.policy, JSONB),
                                     array(["paused"]), func.to_jsonb(true())),
        }).returning(ConnectAutonomyPolicy.revision))


def _classify(text, tenant, triage):
    if triage.handoff is HandoffReason.URGENCY:
        return "urgencia"
    if triage.handoff not in (None, HandoffReason.REQUESTED) or not text:
        return None
    clean = _fold(text).strip(" ?!.")
    if triage.handoff is None and clean in CONFIRMATIONS:
        return "confirmed"
    if clean == "qual o preparo para " + PREP[tenant][0]:
        return "preparo"
    return next((intent for intent, match in MATCHERS.items() if match.fullmatch(clean)), None)


def _literal(db, clock, tenant, intent, rule, *, automatic):
    if intent == "urgencia":
        return Response(URGENT, URGENT_REF)
    brain = PublishedKnowledge(db, clock=clock).brain
    doc: Doc | None = next((d for d in brain.published_docs(tenant) if d.slug == rule.article), None)
    if doc is None or doc.category != CATEGORIES.get(intent, "faq"):
        return None
    if intent in FIXED and (doc.body != FIXED[intent] or doc.fact_slugs):
        return None
    if automatic and intent == "servicos" and doc.body not in SERVICE_BODIES[tenant]:
        return None
    if automatic and intent in OPERATIONAL_FACTS and doc.body not in OPERATIONAL_TEMPLATES[intent].values():
        return None
    if intent == "preparo" and automatic and doc.body != PREP[tenant][1]:
        return None
    if intent == "preparo" and _fold(PREP[tenant][0]) not in _fold(doc.title):
        return None
    facts = brain.render_facts(tenant, doc)
    kind = OPERATIONAL_FACTS.get(intent)
    if facts["missing"] or (kind and not facts["facts"]) or any(f["kind"] != kind for f in facts["facts"]):
        return None
    text = compose(doc.body, facts["lines"])
    if len(text) > 1000:
        return None
    return Response(text, f"kb:{doc.slug}@{doc.version}", tuple(f"{f['slug']}@{f['version']}" for f in facts["facts"]))


def _handoff(engine, tx, c, reason):
    if c.state not in (ConversationState.HUMAN_ACTIVE, ConversationState.BLOCKED):
        engine._handoff(tx, c, c.handoff_reason or HandoffReason.REQUESTED, actor=None)
        engine._trail(tx, c, "autonomy.handoff", detail=reason)


def delivery_handoff(engine, tx, c):
    if c.state is not ConversationState.RESOLVED:
        _handoff(engine, tx, c, "delivery")


def repeat_resolution(c, event, triage):
    return ("autonomy_confirmed" in c.flags and c.state is ConversationState.RESOLVED
            and _classify(event.text.value if event.text else None, c.tenant, triage) == "confirmed")


def _resolve(engine, tx, c, now):
    latest = max((d for d in c.deliveries if d.autonomy), key=lambda d: d.created_at, default=None)
    if (c.state is not ConversationState.TRIAGE or latest is None or latest.autonomy["intent"] in HANDOFF
            or latest.state != "sent" or latest.provider_status == "failed" or not latest.sent_at
            or now - latest.sent_at > timedelta(minutes=10)):
        return
    engine._move(c, ConversationState.RESOLVED, detail="autonomy_confirmed", tx=tx)
    c.flags.add("autonomy_confirmed")
    engine._trail(tx, c, "autonomy.resolved", detail="contact_confirmed")


def _too_many(c, intent, now):
    recent = [d for d in c.deliveries if d.autonomy and now - d.created_at < timedelta(days=1)]
    if any(d.autonomy["intent"] == intent for d in recent):
        return "repeat"
    if intent != "urgencia" and (
        any(now - d.created_at < timedelta(minutes=1) for d in recent)
        or sum(now - d.created_at < timedelta(hours=1) for d in recent) >= 3
    ):
        return "cooldown"
    return None


def _cancel_prior(engine, tx, c, intent):
    c.flags = {flag for flag in c.flags if not flag.startswith(TURN_PREFIX)}
    if intent:
        c.flags.add(TURN_PREFIX + intent)
    for d in c.deliveries:
        if d.autonomy and d.autonomy["intent"] != intent and d.state in ("queued", "retry_wait"):
            d.state, d.last_error, d.next_attempt_at = "cancelled", "autonomy_superseded", None
            engine._trail(tx, c, "outbox.cancelled", detail=d.last_error)


def human_echo(engine, tx, c):
    _cancel_prior(engine, tx, c, None)
    if c.state is ConversationState.TRIAGE:
        _handoff(engine, tx, c, "human_echo")


def on_inbound(engine, tx, c, event, triage: Triage, eligible, stale, expires_at, now):
    # A triagem de segurança continua mesmo com a política desligada ou indisponível.
    triage = replace(triage, draft_text=None, draft_ref=None, draft_facts=None)
    if not eligible or c.state is ConversationState.HUMAN_ACTIVE:
        engine._apply_triage(tx, c, triage, False, stale, expires_at, now)
        return
    if repeat_resolution(c, event, triage):
        return

    revision, policy = get_policy(tx.s, c.tenant, c.channel)
    intent = _classify(event.text.value if event.text else None, c.tenant, triage)
    # SOPRANA-OPERATIONAL-01 — mensagem NÃO COMPREENDIDA: nunca se adivinha. Se a intenção
    # "transferencia" estiver ativa, o contato recebe o aviso literal aprovado de encaminhamento;
    # sempre vai para a fila humana e fica contada à parte nas métricas.
    if intent is None and not policy.paused and revision is not None:
        engine._trail(tx, c, "autonomy.not_understood", detail="sem_intencao")
        if policy.rule("transferencia").mode != "desligado":
            intent = "transferencia"
    if policy.paused or revision is None or intent is None or now - event.occurred_at >= timedelta(minutes=2):
        _cancel_prior(engine, tx, c, None)
        engine._apply_triage(tx, c, triage, False, stale, expires_at, now)
        _handoff(engine, tx, c, "paused" if policy.paused else "exception")
        return
    if intent == "confirmed":
        _resolve(engine, tx, c, now)
        _cancel_prior(engine, tx, c, None)
        if c.state is not ConversationState.RESOLVED:
            _handoff(engine, tx, c, "unconfirmed")
        return

    rule = policy.rule(intent)
    if rule.mode != "desligado" and intent != "urgencia" and not policy.during_hours(now):
        intent = "fora_expediente"
        rule = policy.rule(intent)
    _cancel_prior(engine, tx, c, intent)
    was_waiting = c.state is ConversationState.AWAITING_HUMAN
    if intent in HANDOFF and triage.handoff is None:
        triage = replace(triage, handoff=HandoffReason.REQUESTED)
    automatic = rule.mode == "automatico_restrito"
    response = None
    if rule.mode != "desligado" and (not was_waiting or intent == "urgencia"):
        response = _literal(tx.s, engine.clock, c.tenant, intent, rule, automatic=automatic)
    if response and not automatic:
        triage = replace(triage, draft_text=response.text, draft_ref=response.ref, draft_facts=response.facts)
    engine._apply_triage(tx, c, triage, bool(response and not automatic), stale, expires_at, now)
    if response is None:
        _handoff(engine, tx, c, "missing_or_disabled")
        return
    if intent in HANDOFF:
        engine._trail(tx, c, "autonomy.handoff", detail=intent)
    if not automatic:
        engine._trail(tx, c, "autonomy.assisted", detail=intent)
        return
    throttle = _too_many(c, intent, now)
    if throttle == "repeat":
        engine._trail(tx, c, "autonomy.suppressed", detail=intent)
        return
    adapter = engine.adapters[engine.account(c.channel, c.account_id).adapter]
    if not simulated(adapter) or throttle:
        _handoff(engine, tx, c, "limit")
        return

    msg = Message(_id(), "out", "text", now, response.text, min(expires_at, now + engine.retention))
    c.messages.append(msg)
    grant = dict(intent=intent, revision=revision, ref=response.ref, facts=list(response.facts))
    c.deliveries.append(Delivery(_id(), msg.id, None, now, now, autonomy=grant))
    engine._trail(tx, c, "autonomy.queued", detail=intent)
    engine._trail(tx, c, "outbox.queued")


def simulated(adapter):
    # Lista fechada, sem presumir que um adaptador desconhecido é simulado.
    from .adapters import SimulatedAdapter
    from .cloud_api import CloudApiAdapter, SimulatedGraph
    from .omnichannel_lab.database import Transport
    return type(adapter) in (SimulatedAdapter, Transport) or (
        type(adapter) is CloudApiAdapter and adapter.simulated and type(adapter.transport) is SimulatedGraph
    )


def bind(engine, settings, db):
    enabled = settings.connect_soprana_autonomy
    if enabled and db.get_bind().dialect.name != "postgresql":
        from .engine import ConnectError
        raise ConnectError("autonomy_requires_postgres", 503)
    engine.autonomy = ChannelControls(db.get_bind(), settings.connect_identity_key.get_secret_value().encode()) if enabled else None
    return engine


def authorize(engine, tx, c, delivery, message, *, lock=False):
    """Mesmo resultado antes da reivindicação e sob a trava durante transporte."""
    grant = delivery.autonomy
    if engine.autonomy is None or not grant or delivery.author is not None or message.author is not None:
        return CLOSED_REASON, None
    adapter = engine.adapters[engine.account(c.channel, c.account_id).adapter]
    if not simulated(adapter):
        return CLOSED_REASON, None
    now = engine.clock()
    revision, policy = get_policy(tx.s, c.tenant, c.channel, lock=lock)
    intent = grant["intent"]
    if revision != grant["revision"] or policy.paused or policy.rule(intent).mode != "automatico_restrito":
        return CLOSED_REASON, None
    if TURN_PREFIX + intent not in c.flags:
        return "autonomy_superseded", None
    if c.state not in (ConversationState.TRIAGE, ConversationState.AWAITING_HUMAN) or (
        c.state is ConversationState.AWAITING_HUMAN and intent not in HANDOFF
    ) or (c.priority == "urgent" and intent != "urgencia"):
        return "autonomy_human_queue", None
    if intent == "urgencia" and (message.text != URGENT or grant["ref"] != URGENT_REF or grant["facts"]):
        return CLOSED_REASON, None
    permit = Permit(intent, policy, delivery.created_at + timedelta(seconds=30 if intent == "urgencia" else 120))
    return permit.time_block(now), permit


def metrics(db, tenant, now):
    since = now - timedelta(days=30)
    channel = AuditLog.detalhes["canal"].as_string()
    action = AuditLog.acao
    rows = db.execute(select(channel, action, func.count()).where(
        AuditLog.ts_utc >= since, AuditLog.detalhes["marca"].as_string() == tenant,
        action.in_(("connect.autonomy.queued", "connect.autonomy.assisted", "connect.autonomy.handoff",
                    "connect.autonomy.resolved", "connect.autonomy.suppressed",
                    "connect.autonomy.not_understood"))).group_by(channel, action))
    out = {}
    for name, label, count in rows:
        out.setdefault(name, {})[label.rsplit(".", 1)[1]] = count
    for name, state, count in db.execute(
        select(ConnectConversation.channel, ConnectOutbox.state, func.count())
        .join(ConnectConversation, (ConnectConversation.id == ConnectOutbox.conversation_id)
              & (ConnectConversation.tenant == ConnectOutbox.tenant))
        .where(ConnectOutbox.tenant == tenant, ConnectOutbox.autonomy.is_not(None), ConnectOutbox.created_at >= since)
        .group_by(ConnectConversation.channel, ConnectOutbox.state)
    ):
        out.setdefault(name, {}).setdefault("outbox", {})[state] = count
    return {"tenant": tenant, "days": 30, "channels": out}


# ------------------------------------------------------------------ feriados (SUGESTÃO; humano aplica)

def _easter(year: int) -> date:
    """Domingo de Páscoa (algoritmo de Meeus/Jones/Butcher, calendário gregoriano)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    return date(year, month, (h + l - 7 * m + 114) % 31 + 1)


def holiday_suggestions(year: int) -> dict:
    """Feriados NACIONAIS (Lei 662/1949 e alterações, Lei 14.759/2023) + datas FACULTATIVAS
    e regionais do RJ apenas como sugestão marcada. Nada é aplicado sozinho: o gestor escolhe e
    grava em `closed_dates` pela política (com revisão), e confere o calendário municipal vigente."""
    if not 2020 <= year <= 2100:
        raise ValueError("ano fora do intervalo")
    easter = _easter(year)
    national = [(date(year, 1, 1), "Confraternização Universal"), (easter - timedelta(days=2), "Sexta-feira Santa"),
                (date(year, 4, 21), "Tiradentes"), (date(year, 5, 1), "Dia do Trabalho"),
                (date(year, 9, 7), "Independência"), (date(year, 10, 12), "Nossa Senhora Aparecida"),
                (date(year, 11, 2), "Finados"), (date(year, 11, 15), "Proclamação da República"),
                (date(year, 11, 20), "Dia Nacional de Zumbi e da Consciência Negra"), (date(year, 12, 25), "Natal")]
    optional = [(easter - timedelta(days=48), "Carnaval (segunda) — ponto facultativo"),
                (easter - timedelta(days=47), "Carnaval (terça) — ponto facultativo"),
                (easter + timedelta(days=60), "Corpus Christi — ponto facultativo")]
    regional_rj = [(date(year, 1, 20), "São Sebastião — município do Rio de Janeiro (conferir)"),
                   (date(year, 4, 23), "São Jorge — estado do RJ (conferir)")]
    fmt = lambda xs: [{"date": d.isoformat(), "label": n} for d, n in sorted(xs)]
    return {"year": year, "national": fmt(national), "optional": fmt(optional), "regional_rj": fmt(regional_rj),
            "note": "Sugestão. Nada é aplicado automaticamente: escolha as datas e salve a política."}
