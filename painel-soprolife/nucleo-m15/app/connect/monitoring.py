"""CONNECT-RC-01 — monitoramento e alertas do plano 11-A (§3), somente leitura.

Coleta AGREGADOS por marca — contagens, idades e consumo — e nunca conteúdo, telefone,
nome, payload ou identificador de pessoa. Cada alerta traz severidade, responsável e a
ação do runbook (`docs/CONNECT_RUNBOOK_RC.md`).

    disponibilidade  banco do núcleo (latência), banco Pix de laboratório
    filas            conversas aguardando humano, urgentes, idade da mais antiga sem resposta
    falhas           outbox: vencidos (idade = despachante parado), falha, incerto, humano,
                     "sending" com lease vencido; status estacionados vencidos
    consumo          LLM da Soprana: tokens do dia × teto diário, recusas, dia fechado
    pagamentos       Pix de laboratório: revisão, emissão incerta, exceções abertas,
                     inbox parado, worker pausado ou sem rodar

Limiares por variável de ambiente `M15_CONNECT_ALERT_<NOME>` (inteiros), padrões em
`DEFAULTS`. Nada aqui escreve no banco nem chama serviço externo.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import os
import time

TENANTS = ("soprolife", "eeglife")
OPEN_STATES = ("new", "triage", "awaiting_human", "human_active")

DEFAULTS = {
    "DB_LATENCY_MS": 500,               # aviso
    "QUEUE_AWAITING_HUMAN": 20,         # conversas sem atendente
    "OLDEST_UNANSWERED_MIN": 30,        # conversa aberta sem 1ª resposta humana
    "URGENT_OPEN": 1,                   # urgente aberta (crítico a partir de 1)
    "OUTBOX_DUE_AGE_S": 120,            # item vencido parado = despachante parado
    "OUTBOX_FAILED": 1,
    "OUTBOX_UNCERTAIN": 1,
    "PARKED_EXPIRED": 1,
    "LLM_BUDGET_PCT": 80,               # aviso; 100 % = crítico
    "LLM_REJECTED": 1,
    "PIX_REVIEW": 1,
    "PIX_EXCEPTIONS": 1,
    "PIX_INBOX_AGE_S": 300,
    "PIX_WORKER_STALE_S": 900,          # worker ativo sem rodar há mais que isso
    "SEND_DEFERRED": 1,                 # RC-02: adiadas por cota/canal/trava
}

# RC-02 — códigos de adiamento do RC-SECURITY (channel_controls / send_guard), por último erro.
DEFER_CODES = ("connect_send_rate_limited", "connect_channel_paused", "connect_send_controls_unavailable",
               "send_guard_lost_before_send", "send_guard_busy")

# código → (responsável, ação do runbook)
ACTIONS = {
    "db_unavailable": ("técnico", "R1 — banco indisponível: verificar serviço PostgreSQL; desligar canais (D1)."),
    "db_slow": ("técnico", "R1 — latência do banco: carga, travas longas (pg_stat_activity), disco."),
    "queue_backlog": ("operações", "R2 — fila: reforçar atendentes; não reduzir verificações."),
    "unanswered_too_long": ("operações", "R2 — conversa sem resposta humana além do SLO."),
    "urgent_open": ("operações", "R2 — urgência aberta: assumir agora (atendimento humano)."),
    "outbox_stalled": ("técnico", "R3 — despachante parado: health do worker, reiniciar a API; nunca reenviar à mão."),
    "outbox_failed": ("operações", "R3 — entrega falhou: decisão humana na conversa (reenviar ou cancelar)."),
    "outbox_uncertain": ("operações", "R3 — entrega incerta: aguardar reconciliação; humano decide; nunca reenvio cego."),
    "outbox_lease_expired": ("técnico", "R3 — 'sending' com lease vencido: processo caiu; o despachante reconcilia."),
    "status_parked_expired": ("técnico", "R3 — status do provedor sem entrega correspondente: conferir correlação."),
    "llm_budget_high": ("produto", "R4 — consumo LLM perto do teto diário."),
    "llm_budget_closed": ("produto", "R4 — teto LLM atingido/dia fechado: Soprana em fallback local."),
    "llm_rejected": ("produto", "R4 — respostas do LLM recusadas pelas guardas: revisar amostra (sem conteúdo em log)."),
    "pix_unavailable": ("técnico", "R5 — banco Pix de laboratório indisponível."),
    "pix_review": ("financeiro", "R5 — cobranças em revisão: decidir no painel Pix (gestor ≠ preparador)."),
    "pix_uncertain": ("financeiro", "R5 — emissão incerta: reprocessar pelo painel; nunca emitir de novo à mão."),
    "pix_exceptions": ("financeiro", "R5 — exceções Pix abertas."),
    "pix_inbox_stalled": ("técnico", "R5 — evento Pix recebido e não processado: worker parado?"),
    "pix_worker_paused": ("técnico", "R5 — worker Pix pausado (informativo; retomar só por decisão)."),
    "pix_worker_stale": ("técnico", "R5 — worker Pix ativo e sem rodar."),
    "channel_paused": ("operações", "R6 — canal pausado: atendimento segue pelo app Business (coexistência)."),
    "channel_inbound_only": ("operações", "R6 — canal só de entrada: respostas ficam na fila até reabrir."),
    "send_rate_limited": ("técnico", "R6 — cota de envio por conta/destinatário atingida: itens adiados 1 min."),
    "send_controls_unavailable": ("técnico", "R6 — controles de canal indisponíveis: nada sai (fail-closed)."),
    "send_guard_lost": ("técnico", "R3 — trava de autorização perdida antes do envio: nova tentativa revalida."),
}


@dataclass(frozen=True)
class Alert:
    code: str
    severity: str           # "warning" | "critical" | "info"
    tenant: str | None
    value: float | int
    threshold: float | int
    owner: str
    action: str


def thresholds(env=None) -> dict:
    env = os.environ if env is None else env
    out = {}
    for k, v in DEFAULTS.items():
        raw = env.get("M15_CONNECT_ALERT_" + k)
        try:
            out[k] = int(raw) if raw not in (None, "") else v
        except ValueError:
            out[k] = v                  # valor inválido nunca desliga o alerta
    return out


def _age(now, then) -> float | None:
    if then is None:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return max(0.0, (now - then).total_seconds())


# ------------------------------------------------------------------ coleta
def collect_core(db, *, now: datetime | None = None, daily_tokens: int | None = None) -> dict:
    """Agregados do núcleo (Connect + Soprana LLM). `db` = Session SQLAlchemy."""
    from sqlalchemy import func, select, text
    from ..models import ConnectConversation as CC, ConnectOutbox as CO, ConnectPendingStatus as P
    now = now or datetime.now(timezone.utc)
    out: dict = {"at": now.isoformat(), "availability": {}, "tenants": {}}
    t0 = time.monotonic()
    try:
        db.execute(text("SELECT 1"))
        out["availability"]["db"] = {"ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1)}
    except Exception:
        db.rollback()
        out["availability"]["db"] = {"ok": False, "latency_ms": None}
        return out
    for tenant in TENANTS:
        m: dict = {}
        conv = dict(db.execute(select(CC.state, func.count()).where(CC.tenant == tenant, CC.erased_at.is_(None))
                               .group_by(CC.state)).all())
        m["conversations"] = {"open": sum(conv.get(s, 0) for s in OPEN_STATES),
                              "awaiting_human": conv.get("awaiting_human", 0)}
        m["conversations"]["urgent_open"] = db.scalar(select(func.count()).where(
            CC.tenant == tenant, CC.priority == "urgent", CC.state.in_(OPEN_STATES), CC.erased_at.is_(None))) or 0
        oldest = db.scalar(select(func.min(CC.first_inbound_at)).where(
            CC.tenant == tenant, CC.state.in_(OPEN_STATES), CC.first_human_reply_at.is_(None),
            CC.erased_at.is_(None)))
        m["conversations"]["oldest_unanswered_s"] = _age(now, oldest)
        states = dict(db.execute(select(CO.state, func.count()).where(CO.tenant == tenant)
                                 .group_by(CO.state)).all())
        due = db.scalar(select(func.min(CO.next_attempt_at)).where(
            CO.tenant == tenant, CO.state.in_(("queued", "retry_wait")), CO.next_attempt_at <= now))
        m["outbox"] = {
            "by_state": {k: int(v) for k, v in states.items()},
            "oldest_due_s": _age(now, due),
            "needs_human": db.scalar(select(func.count()).where(
                CO.tenant == tenant, CO.state.in_(("failed", "uncertain")), CO.next_attempt_at.is_(None))) or 0,
            "lease_expired": db.scalar(select(func.count()).where(
                CO.tenant == tenant, CO.state == "sending", CO.lease_until < now)) or 0,
        }
        m["parked_statuses"] = {
            "active": db.scalar(select(func.count()).where(P.tenant == tenant, P.expires_at > now)) or 0,
            "expired": db.scalar(select(func.count()).where(P.tenant == tenant, P.expires_at <= now)) or 0,
        }
        m["llm"] = _llm(db, tenant, now, daily_tokens)
        deferred = dict(db.execute(select(CO.last_error, func.count()).where(
            CO.tenant == tenant, CO.state == "retry_wait", CO.last_error.in_(DEFER_CODES))
            .group_by(CO.last_error)).all())
        m["outbox"]["deferred"] = {k: int(v) for k, v in deferred.items()}
        m["channels"] = _channels(db, tenant)
        out["tenants"][tenant] = m
    return out


def _channels(db, tenant) -> dict | None:
    """RC-SECURITY — modo por conta (active/inbound_only/paused). None = tabela ausente (antes de
    c281128rcsec). Conta SEM linha conta como pausada só quando os controles estão ligados."""
    from sqlalchemy import func, inspect, select, table, column
    if not inspect(db.get_bind()).has_table("connect_channel_controls"):
        return None
    t = table("connect_channel_controls", column("tenant"), column("channel"), column("mode"))
    rows = db.execute(select(t.c.channel, t.c.mode, func.count()).where(t.c.tenant == tenant)
                      .group_by(t.c.channel, t.c.mode)).all()
    out: dict = {}
    for channel, mode, n in rows:
        out.setdefault(channel, {})[mode] = int(n)
    return out


def _llm(db, tenant, now, daily_tokens):
    from sqlalchemy import func, select
    from ..models import SopranaLLMUsage as U
    row = db.execute(select(func.coalesce(func.sum(U.input_tokens + U.output_tokens), 0),
                            func.coalesce(func.sum(U.requests), 0), func.coalesce(func.sum(U.rejected), 0),
                            func.coalesce(func.sum(U.fallbacks), 0))
                     .where(U.tenant == tenant, U.day == now.date())).one()
    used = int(row[0])
    pct = round(100.0 * used / daily_tokens, 1) if daily_tokens else None
    return {"tokens_today": used, "daily_tokens": daily_tokens, "budget_pct": pct,
            "requests": int(row[1]), "rejected": int(row[2]), "fallbacks": int(row[3])}


def collect_pix(lab, *, now: datetime | None = None) -> dict:
    """Agregados do Pix de laboratório (banco próprio). `lab` = PersistentPixLab."""
    from ..pix_lab.operations import PixOperations
    from ..pix_lab.postgres import execute
    from ..pix_lab.workers import control
    now = now or datetime.now(timezone.utc)
    try:
        ops = PixOperations(lab)
        out: dict = {"ok": True, "tenants": {}}
        for tenant in TENANTS:
            ov = ops.overview(tenant)
            with lab.database.transaction() as conn:
                oldest = execute(conn, """
                    SELECT min(i.received_at) FROM pix_lab_inbox i JOIN pix_lab_charges c ON c.id=i.charge_id
                    WHERE c.tenant=:t AND i.outcome='received'
                """, t=tenant).scalar_one()
            out["tenants"][tenant] = {"review": ov["counts"].get("review", 0),
                                      "uncertain": ov["counts"].get("uncertain", 0),
                                      "exceptions": ov["exceptions"], "backlog": ov["backlog"],
                                      "oldest_inbox_s": _age(now, oldest)}
        c = control(lab)
        out["worker"] = {"paused": bool(c["paused"]), "last_run_s": _age(now, c["last_run_at"])}
        return out
    except Exception:
        return {"ok": False}


# ------------------------------------------------------------------ avaliação
def evaluate(core: dict, pix: dict | None = None, limits: dict | None = None) -> list[Alert]:
    th = limits or thresholds()
    alerts: list[Alert] = []

    def add(code, severity, tenant, value, threshold):
        owner, action = ACTIONS[code]
        alerts.append(Alert(code, severity, tenant, value, threshold, owner, action))

    db = core.get("availability", {}).get("db", {})
    if not db.get("ok"):
        add("db_unavailable", "critical", None, 0, 1)
    elif db.get("latency_ms") is not None and db["latency_ms"] >= th["DB_LATENCY_MS"]:
        add("db_slow", "warning", None, db["latency_ms"], th["DB_LATENCY_MS"])
    for tenant, m in core.get("tenants", {}).items():
        conv, ob = m["conversations"], m["outbox"]
        if conv["awaiting_human"] >= th["QUEUE_AWAITING_HUMAN"]:
            add("queue_backlog", "warning", tenant, conv["awaiting_human"], th["QUEUE_AWAITING_HUMAN"])
        age = conv["oldest_unanswered_s"]
        if age is not None and age >= th["OLDEST_UNANSWERED_MIN"] * 60:
            add("unanswered_too_long", "warning", tenant, round(age / 60, 1), th["OLDEST_UNANSWERED_MIN"])
        if conv["urgent_open"] >= th["URGENT_OPEN"]:
            add("urgent_open", "critical", tenant, conv["urgent_open"], th["URGENT_OPEN"])
        if ob["oldest_due_s"] is not None and ob["oldest_due_s"] >= th["OUTBOX_DUE_AGE_S"]:
            add("outbox_stalled", "critical", tenant, round(ob["oldest_due_s"]), th["OUTBOX_DUE_AGE_S"])
        if ob["by_state"].get("failed", 0) >= th["OUTBOX_FAILED"]:
            add("outbox_failed", "warning", tenant, ob["by_state"]["failed"], th["OUTBOX_FAILED"])
        if ob["by_state"].get("uncertain", 0) >= th["OUTBOX_UNCERTAIN"]:
            sev = "critical" if ob["needs_human"] else "warning"
            add("outbox_uncertain", sev, tenant, ob["by_state"]["uncertain"], th["OUTBOX_UNCERTAIN"])
        if ob["lease_expired"]:
            add("outbox_lease_expired", "warning", tenant, ob["lease_expired"], 1)
        for code, n in ob.get("deferred", {}).items():
            if n < th["SEND_DEFERRED"]:
                continue
            if code == "connect_send_rate_limited":
                add("send_rate_limited", "warning", tenant, n, th["SEND_DEFERRED"])
            elif code == "connect_send_controls_unavailable":
                add("send_controls_unavailable", "critical", tenant, n, th["SEND_DEFERRED"])
            elif code in ("send_guard_lost_before_send", "send_guard_busy"):
                add("send_guard_lost", "warning", tenant, n, th["SEND_DEFERRED"])
        for channel, modes in (m.get("channels") or {}).items():
            if modes.get("paused"):
                add("channel_paused", "warning", tenant, modes["paused"], 0)
            if modes.get("inbound_only"):
                add("channel_inbound_only", "info", tenant, modes["inbound_only"], 0)
        if m["parked_statuses"]["expired"] >= th["PARKED_EXPIRED"]:
            add("status_parked_expired", "warning", tenant, m["parked_statuses"]["expired"], th["PARKED_EXPIRED"])
        llm = m["llm"]
        if llm["budget_pct"] is not None:
            if llm["budget_pct"] >= 100:
                add("llm_budget_closed", "critical", tenant, llm["budget_pct"], 100)
            elif llm["budget_pct"] >= th["LLM_BUDGET_PCT"]:
                add("llm_budget_high", "warning", tenant, llm["budget_pct"], th["LLM_BUDGET_PCT"])
        if llm["rejected"] >= th["LLM_REJECTED"]:
            add("llm_rejected", "warning", tenant, llm["rejected"], th["LLM_REJECTED"])
    if pix is not None:
        if not pix.get("ok"):
            add("pix_unavailable", "critical", None, 0, 1)
        else:
            for tenant, p in pix["tenants"].items():
                if p["review"] >= th["PIX_REVIEW"]:
                    add("pix_review", "warning", tenant, p["review"], th["PIX_REVIEW"])
                if p["uncertain"]:
                    add("pix_uncertain", "critical", tenant, p["uncertain"], 1)
                if p["exceptions"] >= th["PIX_EXCEPTIONS"]:
                    add("pix_exceptions", "warning", tenant, p["exceptions"], th["PIX_EXCEPTIONS"])
                if p["oldest_inbox_s"] is not None and p["oldest_inbox_s"] >= th["PIX_INBOX_AGE_S"]:
                    add("pix_inbox_stalled", "critical", tenant, round(p["oldest_inbox_s"]), th["PIX_INBOX_AGE_S"])
            w = pix.get("worker", {})
            if w.get("paused"):
                add("pix_worker_paused", "info", None, 1, 1)
            elif w.get("last_run_s") is None or w["last_run_s"] >= th["PIX_WORKER_STALE_S"]:
                add("pix_worker_stale", "warning", None, round(w.get("last_run_s") or -1), th["PIX_WORKER_STALE_S"])
    return alerts


def report(core: dict, pix: dict | None = None, limits: dict | None = None, tenants=None) -> dict:
    """Corpo único para API e CLI. `tenants` limita o que sai (RBAC da marca)."""
    alerts = evaluate(core, pix, limits)
    if tenants is not None:
        core = {**core, "tenants": {t: v for t, v in core.get("tenants", {}).items() if t in tenants}}
        if pix and pix.get("ok"):
            pix = {**pix, "tenants": {t: v for t, v in pix["tenants"].items() if t in tenants}}
        alerts = [a for a in alerts if a.tenant is None or a.tenant in tenants]
    worst = "ok"
    for a in alerts:
        if a.severity == "critical":
            worst = "critical"
        elif a.severity == "warning" and worst != "critical":
            worst = "warning"
    return {"status": worst, "core": core, "pix": pix, "alerts": [asdict(a) for a in alerts]}


# ------------------------------------------------------------------ alertas simulados (ensaio)
# RC-02 — cenários SINTÉTICOS para treinar a leitura do painel e o runbook. Não tocam o banco,
# não mudam estado e saem marcados `simulated: true`; a API só os oferece fora de produção.
SCENARIOS = {
    "fila_parada": "Despachante parado com entregas vencidas e uma incerta aguardando humano",
    "canal_pausado": "WhatsApp pausado por emergência; Direct só de entrada; envios adiados",
    "urgencia_sem_resposta": "Urgência aberta e fila acima do limite sem resposta humana",
    "pix_revisao": "Pagamentos Pix em revisão, emissão incerta e worker parado",
    "consumo_llm": "Consumo do LLM acima do teto diário e respostas recusadas",
    "banco_fora": "Banco do núcleo indisponível",
}


def _blank_tenant() -> dict:
    return {"conversations": {"open": 0, "awaiting_human": 0, "urgent_open": 0, "oldest_unanswered_s": None},
            "outbox": {"by_state": {}, "oldest_due_s": None, "needs_human": 0, "lease_expired": 0, "deferred": {}},
            "parked_statuses": {"active": 0, "expired": 0},
            "llm": {"tokens_today": 0, "daily_tokens": None, "budget_pct": None, "requests": 0, "rejected": 0,
                    "fallbacks": 0},
            "channels": {}}


def simulate(scenario: str) -> tuple[dict, dict | None]:
    """(core, pix) sintéticos do cenário. Nenhum dado real, nenhum identificador."""
    if scenario not in SCENARIOS:
        raise ValueError("monitoring_scenario_unknown")
    if scenario == "banco_fora":
        return {"availability": {"db": {"ok": False, "latency_ms": None}}, "tenants": {}}, None
    t = _blank_tenant()
    pix = None
    if scenario == "fila_parada":
        t["outbox"].update(by_state={"retry_wait": 6, "uncertain": 1, "failed": 1}, oldest_due_s=540,
                           needs_human=1, lease_expired=1)
    elif scenario == "canal_pausado":
        t["channels"] = {"whatsapp": {"paused": 1}, "instagram": {"inbound_only": 1}}
        t["outbox"].update(by_state={"retry_wait": 3},
                           deferred={"connect_channel_paused": 2, "connect_send_rate_limited": 1})
    elif scenario == "urgencia_sem_resposta":
        t["conversations"].update(open=31, awaiting_human=24, urgent_open=2, oldest_unanswered_s=47 * 60)
    elif scenario == "pix_revisao":
        pix = {"ok": True, "worker": {"paused": False, "last_run_s": 1800},
               "tenants": {"soprolife": {"review": 3, "uncertain": 1, "exceptions": 4,
                                         "backlog": {"issue": 0, "notify": 0, "inbox": 2}, "oldest_inbox_s": 600}}}
    elif scenario == "consumo_llm":
        t["llm"].update(tokens_today=212000, daily_tokens=200000, budget_pct=106.0, requests=140, rejected=4,
                        fallbacks=9)
    return {"availability": {"db": {"ok": True, "latency_ms": 2.0}}, "tenants": {"soprolife": t}}, pix
