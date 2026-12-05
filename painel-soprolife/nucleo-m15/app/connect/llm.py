"""CONNECT-05-D/05-E — Soprana LLM: SELEÇÃO assistida, renderização determinística, sempre RASCUNHO.

Ordem (nunca muda):
1. ELEGIBILIDADE antes de qualquer coisa (motor): triagem fixa (urgência 192,
   clínica, opt-out, instrução suspeita, pedido de humano), supressão, lápide
   de eliminação, validade do conteúdo, janela de 24 h, estado da conversa e
   política de contato. Inelegível ⇒ nenhum prompt é montado.
2. RAG: só textos PUBLICADOS e válidos da marca + fatos verificados. Sem
   correspondência forte ⇒ nenhuma chamada (lacuna).
3. PRIVACIDADE POR CONSTRUÇÃO (05-E): o provedor NÃO recebe a mensagem nem o
   histórico. Recebe só o conhecimento autorizado e uma consulta ESTRUTURADA:
   tópicos da triagem + termos da pergunta que existem no vocabulário da base
   (nome, endereço, relato clínico ou número que não esteja na base nunca sai).
4. O modelo NÃO ESCREVE (05-E): devolve só JSON `{"trechos": [...], "fatos":
   [...]}` escolhendo entre os identificadores fornecidos. O texto do rascunho
   é RENDERIZADO pelo sistema: saudação aprovada da persona + corpos
   publicados (literais) + linhas de fatos verificados selecionados. Uma
   afirmação inventada ("é gratuito", "aceitamos todos os convênios") ou uma
   instrução injetada não tem como chegar ao texto; no máximo muda a escolha
   ENTRE trechos autorizados. Saída fora do contrato ⇒ queda para o literal.
5. Provedor intercambiável (`mock` autorizado; `local`/`external` preparados
   e BLOQUEADOS em `LLM_AUTHORIZED`). Sem ferramentas de ação.
6. Consumo: reserva atômica antes da chamada; tentativa e tokens registrados
   também em falha (reserva retida, conservador), em transação independente
   (não some com rollback do atendimento).
7. Rascunho guarda a SELEÇÃO; antes de enfileirar e de cada despacho o texto é
   re-renderizado a partir do conteúdo VIVO e precisa ser idêntico.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import ipaddress
import json
import re
from urllib.parse import urlsplit

from .intelligence import MANDATORY_LIMITS, Brain, Doc, _audit, _fold, best, compose, hints_for, rank

LLM_AUTHORIZED = frozenset({"mock"})
PROVIDER_IDS = ("mock", "local", "external")
MAX_PASSAGES = 3
MAX_TERMS = 12
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
BRANDS = {"soprolife": "SoproLife", "eeglife": "EEGLife"}
SELECTION_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["trechos", "fatos"],
    "properties": {"trechos": {"type": "array", "items": {"type": "string"}},
                   "fatos": {"type": "array", "items": {"type": "string"}}},
}


class LLMError(Exception):
    """Falha do provedor (indisponível, recusa, formato). Código fechado, sem conteúdo."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class LLMRefused(LLMError):
    """Configuração/etapa não autorizada: o provedor nem é construído para rede."""


class LLMRejected(LLMError):
    """A seleção devolvida não cumpre o contrato."""


def estimate_tokens(text: str) -> int:
    return max(1, (len(text or "") + 3) // 4)


def token_ceiling(text: str) -> int:
    """SECURITY-01 — teto VERIFICÁVEL de tokens de entrada: nenhum tokenizador produz mais
    tokens que bytes UTF-8 (cada token cobre ≥ 1 byte). É o que se reserva — não a estimativa."""
    return max(1, len((text or "").encode("utf-8")))


# SECURITY-01 — vocabulário CONTROLADO da consulta. Fechado, revisado em código. O provedor só
# recebe estes identificadores (nunca a palavra digitada, nunca texto livre). Cada entrada:
# identificador → formas de superfície (dobradas: minúsculas e sem acento).
CONTROLLED_TERMS: dict[str, tuple[str, ...]] = {
    "valor": ("valor", "valores", "preco", "precos", "custa", "custo", "quanto custa"),
    "horario": ("horario", "horarios", "funcionamento", "abre", "fecha", "hora"),
    "unidade": ("unidade", "unidades", "endereco", "onde fica", "local"),
    "pagamento": ("pagamento", "pagar", "pix", "cartao", "convenio", "dinheiro", "parcelar"),
    "exame": ("exame", "exames"),
    "espirometria": ("espirometria", "prova de funcao pulmonar"),
    "eeg": ("eeg", "eletroencefalograma"),
    "domicilio": ("domicilio", "domiciliar", "em casa", "residencia"),
    "clinica": ("clinica", "consultorio"),
    "teleconsulta": ("teleconsulta", "telemedicina", "online"),
    "consulta": ("consulta", "consultas"),
    "laudo": ("laudo", "laudos", "resultado", "resultados"),
    "preparo": ("preparo", "preparar", "jejum", "antes do exame"),
    "agendamento": ("agendar", "agendamento", "marcar", "horario disponivel"),
}
_SURFACE = sorted(((form, tid) for tid, forms in CONTROLLED_TERMS.items() for form in forms),
                  key=lambda x: -len(x[0]))


def controlled_terms(text: str) -> list[str]:
    """Identificadores do vocabulário presentes no texto (palavra/expressão inteira, dobrada)."""
    folded = " " + " ".join(re.findall(r"[a-z]+", _fold(text or ""))) + " "
    out = []
    for form, tid in _SURFACE:
        if f" {form} " in folded and tid not in out:
            out.append(tid)
    return out[:MAX_TERMS]


def neutralize(text: str) -> str:
    """Conteúdo nunca fecha nem abre bloco do prompt: sinais angulares e controles trocados."""
    text = "".join(ch for ch in (text or "") if ch in "\n\t" or ord(ch) >= 32)
    return text.replace("<", "‹").replace(">", "›").replace('"', "”")


# ------------------------------------------------------------------ conhecimento e consulta estruturada

@dataclass(frozen=True)
class Passage:
    ref: str                   # kb:slug@vN
    title: str
    text: str                  # corpo PUBLICADO (literal)
    lines: tuple[str, ...]     # fatos verificados renderizados (mesma ordem de fact_refs)
    fact_refs: tuple[str, ...]
    category: str
    terms: tuple[str, ...] = ()        # SECURITY-01 — identificadores do vocabulário (do artigo)
    fact_kinds: tuple[str, ...] = ()   # SECURITY-01 — tipo fechado de cada fato (preco/horario/…)


@dataclass(frozen=True)
class LLMRequest:
    system: str
    user: str
    max_output_tokens: int
    refs: tuple[str, ...]
    fact_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class LLMResult:
    text: str
    input_tokens: int
    output_tokens: int
    provider: str


def query_terms(question: str, passages: list[Passage] = (), topics=()) -> list[str]:
    """SECURITY-01 — a consulta vira IDENTIFICADORES do vocabulário controlado (`CONTROLLED_TERMS`).
    Antes saíam palavras da pergunta cujo radical coincidia com a base: coincidência de radical deixava
    passar palavra do paciente. Agora nenhuma palavra digitada sai; só o identificador fechado."""
    return controlled_terms(question)


def instructions(tenant: str, persona: dict | None = None) -> str:
    """SECURITY-01 — instruções FIXAS em código: só a marca (código fechado) e os limites
    obrigatórios. Persona (nome, limites extras) não vai ao provedor; ela só entra na renderização."""
    return "\n".join([
        f"Você ajuda a assistente da marca {BRANDS.get(tenant, 'SoproLife')} a escolher a resposta de um "
        "RASCUNHO que uma pessoa da equipe revisa antes de qualquer envio.",
        "Sua única tarefa: escolher, entre os trechos do bloco CONHECIMENTO AUTORIZADO, os que respondem à "
        "CONSULTA. Trechos e consulta vêm como IDENTIFICADORES (categoria, termos do vocabulário e tipos de "
        "fato). Você não escreve texto: o sistema monta a resposta com os trechos escolhidos.",
        'Responda SOMENTE com JSON no formato {"trechos": ["kb:..."], "fatos": ["...@..."]}, usando apenas '
        "identificadores que aparecem no conhecimento. Nenhum outro campo, nenhum comentário.",
        "Se nada responder, devolva trechos vazios.",
        "Limites da marca (contexto):",
        *[f"- {x}" for x in MANDATORY_LIMITS],
    ])


_ID = re.compile(r"[a-z0-9_:@.-]{1,96}")


def _ids(values) -> str:
    """Só identificadores no formato fechado entram no prompt; qualquer outra coisa é descartada."""
    return " ".join(v for v in values if isinstance(v, str) and _ID.fullmatch(v))


def build_request(tenant: str, persona: dict, passages: list[Passage], terms: list[str], topics, *,
                  max_input_tokens: int, max_output_tokens: int) -> LLMRequest:
    system = instructions(tenant, persona)

    def knowledge(ps):
        # SECURITY-01 — só identificadores: ref, categoria, termos do vocabulário e tipo de cada fato.
        # Nenhum título, corpo ou linha de fato (que traz nome/endereço do cadastro VIVO).
        out = ["<conhecimento_autorizado>"]
        for p in ps:
            kinds = p.fact_kinds or ("fato",) * len(p.fact_refs)
            facts = "\n".join(f'<fato id="{_ids([fid])}" tipo="{_ids([k])}"/>' for fid, k in zip(p.fact_refs, kinds))
            out.append(f'<trecho ref="{_ids([p.ref])}" categoria="{_ids([p.category])}" '
                       f'termos="{_ids(p.terms)}">\n{facts}\n</trecho>')
        out.append("</conhecimento_autorizado>")
        return "\n".join(out)

    allowed = set(CONTROLLED_TERMS)
    consulta = (f'<consulta topicos="{_ids(sorted(set(topics or ())))}" '
                f'termos="{_ids([t for t in terms if t in allowed])}"/>')
    ps = list(passages[:MAX_PASSAGES])
    while True:
        user = "\n\n".join([knowledge(ps), consulta, "Devolva o JSON de seleção."])
        if token_ceiling(system + user) <= max_input_tokens:
            break
        if len(ps) > 1:
            ps.pop()                        # o trecho menos relevante sai primeiro (o principal nunca)
        else:
            raise LLMError("llm_input_too_large")
    return LLMRequest(system, user, max_output_tokens, tuple(p.ref for p in ps),
                      tuple(f for p in ps for f in p.fact_refs))


# ------------------------------------------------------------------ seleção e renderização determinística

def parse_selection(text: str, passages: list[Passage], refs: tuple[str, ...]) -> tuple[list[str], list[str]]:
    raw = (text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    try:
        data = json.loads(raw)
    except ValueError:
        raise LLMRejected("llm_not_selection") from None
    if not isinstance(data, dict) or set(data) != {"trechos", "fatos"}:
        raise LLMRejected("llm_unexpected_field")
    chosen, facts = data["trechos"], data["fatos"]
    if (not isinstance(chosen, list) or not isinstance(facts, list)
            or any(not isinstance(x, str) for x in chosen + facts)):
        raise LLMRejected("llm_not_selection")
    if not chosen:
        raise LLMRejected("llm_empty_selection")
    if len(set(chosen)) != len(chosen) or any(r not in refs for r in chosen):
        raise LLMRejected("llm_ungrounded_selection")
    allowed = {f for p in passages if p.ref in chosen for f in p.fact_refs}
    if len(set(facts)) != len(facts) or any(f not in allowed for f in facts):
        raise LLMRejected("llm_ungrounded_selection")
    return chosen, facts


def render_selection(persona: dict, passages: list[Passage], chosen: list[str], facts: list[str]) -> str:
    """Texto do rascunho a partir SÓ de conteúdo aprovado: saudação da persona, corpos publicados
    na ordem escolhida e as linhas dos fatos selecionados (na ordem do trecho)."""
    by = {p.ref: p for p in passages}
    blocks = []
    if persona.get("greeting"):
        blocks.append(persona["greeting"])
    lines = []
    for ref in chosen:
        p = by[ref]
        blocks.append(p.text)
        lines += [line for fid, line in zip(p.fact_refs, p.lines) if fid in facts]
    body = "\n\n".join(blocks)
    return compose(body, lines)


# ------------------------------------------------------------------ provedores

class LLMProvider:
    id = "base"

    def complete(self, request: LLMRequest) -> LLMResult:   # pragma: no cover - interface
        raise NotImplementedError


class MockLLMProvider(LLMProvider):
    """Determinístico e local: escolhe o primeiro trecho e todos os seus fatos.
    `responder(system, user) -> str` permite respostas ADVERSARIAIS nos testes.
    Não guarda requisições, a menos que `record=True` (testes)."""
    id = "mock"

    def __init__(self, responder=None, *, fail: str | None = None, record: bool = False):
        self.responder, self.fail, self.record, self.calls = responder, fail, record, []

    def complete(self, request: LLMRequest) -> LLMResult:
        if self.record:
            self.calls.append(request)
        if self.fail:
            raise LLMError(self.fail)
        if self.responder:
            text = self.responder(request.system, request.user)
        else:
            m = re.search(r'<trecho ref="([^"]+)"[^>]*>(.*?)</trecho>', request.user, re.S)
            text = json.dumps({"trechos": [m.group(1)], "fatos": re.findall(r'<fato id="([^"]+)"', m.group(2))})
        return LLMResult(text, estimate_tokens(request.system + request.user), estimate_tokens(text), self.id)


def _require_authorized(provider_id: str, transport) -> None:
    import httpx
    if not isinstance(transport, httpx.MockTransport) and provider_id not in LLM_AUTHORIZED:
        raise LLMRefused("llm_provider_not_authorized")


def _client(transport, timeout: float):
    import httpx
    return httpx.Client(transport=transport, timeout=httpx.Timeout(timeout, connect=3.0), follow_redirects=False,
                        trust_env=False)


class LocalHTTPProvider(LLMProvider):
    """Servidor de modelo NO PRÓPRIO HOST (API de chat estilo Ollama). Só loopback."""
    id = "local"

    def __init__(self, base_url: str, model: str, *, transport=None, timeout: float = 20.0):
        host = urlsplit(base_url).hostname or ""
        try:
            loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if urlsplit(base_url).scheme != "http" or not loopback:
            raise LLMRefused("llm_local_must_be_loopback")
        if not model:
            raise LLMRefused("llm_model_required")
        _require_authorized(self.id, transport)
        self.url, self.model = base_url.rstrip("/") + "/api/chat", model
        self._http = _client(transport, timeout)

    def complete(self, request: LLMRequest) -> LLMResult:
        import httpx
        payload = {"model": self.model, "stream": False, "format": SELECTION_SCHEMA,
                   "options": {"num_predict": request.max_output_tokens},
                   "messages": [{"role": "system", "content": request.system},
                                {"role": "user", "content": request.user}]}
        try:
            r = self._http.post(self.url, json=payload)
        except httpx.HTTPError:
            raise LLMError("llm_unavailable") from None
        if r.status_code != 200:
            raise LLMError(f"llm_http_{r.status_code}")
        try:
            data = r.json()
            text = data["message"]["content"]
        except (ValueError, KeyError, TypeError):
            raise LLMError("llm_bad_response") from None
        return LLMResult(text, int(data.get("prompt_eval_count") or estimate_tokens(request.system + request.user)),
                         int(data.get("eval_count") or estimate_tokens(text)), self.id)


class AnthropicProvider(LLMProvider):
    """Provedor EXTERNO preparado (Messages API, formato REST documentado).

    Bloqueado nesta etapa. Antes de ativar: DPA/base legal, avaliação LGPD,
    preferir o SDK oficial `anthropic` (não instalado no ambiente atual) e
    revisar orçamento. Sistema separado das mensagens, nenhuma ferramenta,
    fallback de servidor ligado, `refusal` tratado como falha (cai para o local).
    """
    id = "external"
    ENDPOINT = "https://api.anthropic.com/v1/messages"
    VERSION = "2026-10-21"

    def __init__(self, api_key, model: str = "claude-opus-5-5", *, effort: str = "low", transport=None,
                 timeout: float = 20.0):
        key = api_key.get_secret_value() if hasattr(api_key, "get_secret_value") else api_key
        if not key or not isinstance(key, str) or not key.isascii() or not key.isprintable() or " " in key:
            raise LLMRefused("llm_api_key_required")
        if not model:
            raise LLMRefused("llm_model_required")
        _require_authorized(self.id, transport)
        self._key, self.model, self.effort = key, model, effort
        self._http = _client(transport, timeout)

    def __repr__(self) -> str:                         # nunca expõe a chave
        return f"AnthropicProvider(model={self.model})"

    def payload(self, request: LLMRequest) -> dict:
        return {"model": self.model, "max_tokens": request.max_output_tokens, "system": request.system,
                "messages": [{"role": "user", "content": request.user}],
                # 05-E — saída ESTRUTURADA: só a seleção (esquema fechado), nunca texto livre.
                "output_config": {"effort": self.effort,
                                  "format": {"type": "json_schema", "schema": SELECTION_SCHEMA}},
                "fallbacks": "default"}

    def complete(self, request: LLMRequest) -> LLMResult:
        import httpx
        headers = {"x-api-key": self._key, "anthropic-version": self.VERSION, "content-type": "application/json",
                   "anthropic-beta": "server-side-fallback-2026-07-01"}
        try:
            r = self._http.post(self.ENDPOINT, content=json.dumps(self.payload(request)), headers=headers)
        except httpx.HTTPError:
            raise LLMError("llm_unavailable") from None
        if r.status_code != 200:
            raise LLMError(f"llm_http_{r.status_code}")
        try:
            data = r.json()
            if data.get("stop_reason") == "refusal":
                raise LLMError("llm_refusal")
            text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
            usage = data.get("usage") or {}
        except (ValueError, AttributeError, TypeError):
            raise LLMError("llm_bad_response") from None
        return LLMResult(text, int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0), self.id)


def build_provider(settings, *, transport=None) -> LLMProvider | None:
    """Provedor da configuração; `off` ⇒ None. Prod recusa o mock; local/externo recusam rede não autorizada."""
    kind = settings.connect_soprana_llm_provider
    if kind == "off":
        return None
    if kind == "mock":
        if settings.env == "prod":
            raise LLMRefused("llm_mock_refused_in_prod")
        return MockLLMProvider()
    if kind == "local":
        return LocalHTTPProvider(settings.connect_soprana_llm_local_url, settings.connect_soprana_llm_local_model,
                                 transport=transport, timeout=settings.connect_soprana_llm_timeout_seconds)
    return AnthropicProvider(settings.connect_soprana_llm_external_api_key,
                             settings.connect_soprana_llm_external_model,
                             effort=settings.connect_soprana_llm_external_effort, transport=transport,
                             timeout=settings.connect_soprana_llm_timeout_seconds)


# ------------------------------------------------------------------ consumo


BUDGET_ROW = "_reserva"     # linha técnica por marca/dia: tokens RESERVADOS (não é provedor)


class Budget:
    """INTEGRATION-02 — orçamento diário por marca com RESERVA ATÔMICA.

    Antes: ler o consumo e depois registrar (duas composições simultâneas podiam
    passar juntas do limite). Agora: um único `UPDATE … WHERE reservado + n <=
    limite` decide; no PostgreSQL roda numa transação CURTA e independente (não
    segura trava durante a chamada ao provedor nem depende do commit do
    atendimento). Depois da chamada, a reserva é ajustada ao consumo real; falha
    antes do consumo devolve a reserva. Em SQLite (testes/demo) usa a própria
    sessão — o banco já serializa escritas."""

    def __init__(self, db, daily: int):
        self.db, self.daily = db, daily

    def _run(self, fn):
        bind = self.db.get_bind()
        if bind.dialect.name != "postgresql":
            out = fn(self.db)
            self.db.flush()
            return out
        from sqlalchemy.orm import Session
        with Session(bind=bind) as s:
            out = fn(s)
            s.commit()
            return out

    def _ensure(self, s, tenant: str, day: date) -> None:
        from ..models import SopranaLLMUsage as U
        dialect = s.get_bind().dialect.name
        if dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert
        s.execute(insert(U).values(tenant=tenant, day=day, provider=BUDGET_ROW, requests=0, input_tokens=0,
                                   output_tokens=0, fallbacks=0, rejected=0).on_conflict_do_nothing())

    def reserve(self, tenant: str, day: date, tokens: int) -> bool:
        from sqlalchemy import update
        from ..models import SopranaLLMUsage as U

        def op(s):
            self._ensure(s, tenant, day)
            r = s.execute(update(U).where(U.tenant == tenant, U.day == day, U.provider == BUDGET_ROW,
                                          U.rejected == 0, U.input_tokens + tokens <= self.daily)
                          .values(input_tokens=U.input_tokens + tokens, requests=U.requests + 1)
                          .execution_options(synchronize_session=False))
            return r.rowcount == 1
        return self._run(op)

    def refund(self, tenant: str, day: date, unused: int) -> None:
        """SECURITY-01 — devolve SÓ o que não foi usado (nunca soma depois do consumo)."""
        if unused > 0:
            self.adjust(tenant, day, -unused)

    def close_day(self, tenant: str, day: date) -> None:
        """SECURITY-01 — consumo acima da reserva (provedor desonesto ou tokenização inesperada):
        o dia fica ESGOTADO para a marca. Nenhuma chamada a mais até o próximo dia."""
        from sqlalchemy import update
        from ..models import SopranaLLMUsage as U

        def op(s):
            self._ensure(s, tenant, day)
            s.execute(update(U).where(U.tenant == tenant, U.day == day, U.provider == BUDGET_ROW)
                      .values(input_tokens=self.daily, rejected=U.rejected + 1)
                      .execution_options(synchronize_session=False))
        self._run(op)

    def status(self, tenant: str, day: date) -> dict:
        """Verificação: reservado ≤ teto SEMPRE (UPDATE condicionado); `overruns` > 0 = dia fechado."""
        from sqlalchemy import select
        from ..models import SopranaLLMUsage as U
        row = self.db.execute(select(U.input_tokens, U.rejected).where(
            U.tenant == tenant, U.day == day, U.provider == BUDGET_ROW)).first()
        reserved, overruns = (int(row[0]), int(row[1])) if row else (0, 0)
        return {"reserved": reserved, "daily": self.daily, "overruns": overruns,
                "within_ceiling": reserved <= self.daily}

    def adjust(self, tenant: str, day: date, delta: int) -> None:
        from sqlalchemy import case, update
        from ..models import SopranaLLMUsage as U
        if not delta:
            return

        def op(s):
            new = U.input_tokens + delta
            s.execute(update(U).where(U.tenant == tenant, U.day == day, U.provider == BUDGET_ROW,
                                      U.rejected == 0)
                      .values(input_tokens=case((new < 0, 0), else_=new))
                      .execution_options(synchronize_session=False))
        self._run(op)

    def used(self, tenant: str, day: date) -> int:
        from ..models import SopranaLLMUsage as U
        from sqlalchemy import select
        return int(self.db.scalar(select(U.input_tokens).where(U.tenant == tenant, U.day == day,
                                                               U.provider == BUDGET_ROW)) or 0)


def usage_summary(db, tenant: str, *, days: int, today: date, daily_budget: int) -> dict:
    from datetime import timedelta
    from sqlalchemy import select
    from ..models import SopranaLLMUsage as U
    rows = db.execute(select(U).where(U.tenant == tenant, U.day > today - timedelta(days=days))).scalars().all()
    per = {}
    for r in rows:
        if r.provider.startswith("_"):
            continue                      # linha técnica de reserva
        acc = per.setdefault(r.provider, {"provider": r.provider, "requests": 0, "input_tokens": 0, "output_tokens": 0,
                                          "fallbacks": 0, "rejected": 0})
        for k in ("requests", "input_tokens", "output_tokens", "fallbacks", "rejected"):
            acc[k] += getattr(r, k)
    status = Budget(db, daily_budget).status(tenant, today)
    used = status["reserved"]
    remaining = 0 if status["overruns"] else max(0, daily_budget - used)
    return {"providers": sorted(per.values(), key=lambda x: x["provider"]), "today_tokens": used,
            "daily_budget": daily_budget, "remaining_today": remaining}


# ------------------------------------------------------------------ composição fundamentada (RAG)



class UsageLedger:
    """Consumo por marca/dia/provedor. 05-E: gravado em transação INDEPENDENTE no PostgreSQL
    (o mesmo mecanismo da reserva): rollback do atendimento não apaga o que foi gasto."""

    def __init__(self, db):
        self.db = db

    def record(self, tenant: str, day: date, provider: str, **inc) -> None:
        from sqlalchemy import update
        from ..models import SopranaLLMUsage as U
        budget = Budget(self.db, 0)

        def op(s):
            dialect = s.get_bind().dialect.name
            if dialect == "postgresql":
                from sqlalchemy.dialects.postgresql import insert
            else:
                from sqlalchemy.dialects.sqlite import insert
            s.execute(insert(U).values(tenant=tenant, day=day, provider=provider, requests=0, input_tokens=0,
                                       output_tokens=0, fallbacks=0, rejected=0).on_conflict_do_nothing())
            s.execute(update(U).where(U.tenant == tenant, U.day == day, U.provider == provider)
                      .values(**{k: getattr(U, k) + int(v) for k, v in inc.items()})
                      .execution_options(synchronize_session=False))
        budget._run(op)


# ------------------------------------------------------------------ composição (RAG + seleção)

@dataclass
class Outcome:
    text: str
    ref: str
    score: float
    category: str
    facts: tuple[str, ...]
    mode: str                         # llm | local
    provider: str | None = None
    reason: str | None = None         # por que caiu para o local (código fechado)
    input_tokens: int = 0
    output_tokens: int = 0
    refs: tuple[str, ...] = field(default=())


def passage_for(brain, tenant: str, d: Doc) -> Passage | None:
    """Trecho com os fatos RENDERIZADOS AGORA (cadastro vivo); fato ligado ausente ⇒ None."""
    r = brain.render_facts(tenant, d)
    if r["missing"]:
        return None
    terms = tuple(controlled_terms(" ".join(d.keywords or ())))
    return Passage(f"kb:{d.slug}@{d.version}", d.title, d.body, tuple(r["lines"]),
                   tuple(f"{f['slug']}@{f['version']}" for f in r["facts"]), d.category, terms,
                   tuple(f["kind"] for f in r["facts"]))


def selection_marker(provider_id: str) -> str:
    return f"llm:{provider_id}"


class GroundedComposer:
    def __init__(self, db, provider: LLMProvider, *, clock=None, max_output_tokens: int = 400,
                 max_input_tokens: int = 4000, daily_tokens: int = 200000, context_turns: int = 6):
        self.db = db
        self.brain = Brain(db, clock=clock) if clock else Brain(db)
        self.provider = provider
        self.max_output, self.max_input = max_output_tokens, max_input_tokens
        self.daily = daily_tokens
        self.ledger = UsageLedger(db)
        self.budget = Budget(db, daily_tokens)

    @classmethod
    def from_settings(cls, db, settings, *, clock=None, transport=None):
        provider = build_provider(settings, transport=transport)
        if provider is None:
            return None
        return cls(db, provider, clock=clock, max_output_tokens=settings.connect_soprana_llm_max_output_tokens,
                   max_input_tokens=settings.connect_soprana_llm_max_input_tokens,
                   daily_tokens=settings.connect_soprana_llm_daily_tokens)

    def passage(self, tenant: str, d: Doc) -> Passage | None:
        return passage_for(self.brain, tenant, d)

    def compose(self, tenant: str, question: str, topics, context=()) -> Outcome | None:
        """`context` é IGNORADO por construção (05-E): histórico não vai ao provedor."""
        docs = self.brain.published_docs(tenant)          # SÓ a marca da conversa
        primary, hints = hints_for(topics)
        chosen = best(docs, question, hints=hints, primary=primary)
        if chosen is None:
            return None                                    # lacuna: nenhuma chamada sem fundamento
        doc, score, hits = chosen
        main = self.passage(tenant, doc)
        if main is None:
            return None
        passages = [main]
        for d, s in hits or rank(docs, question, hints=hints):
            if len(passages) >= MAX_PASSAGES:
                break
            if d.slug != doc.slug and s >= 0.5 * score and d.category == doc.category:
                p = self.passage(tenant, d)
                if p:
                    passages.append(p)
        local = Outcome(compose(main.text, list(main.lines)), main.ref, score, doc.category, main.fact_refs, "local")
        today = self.brain.clock().date()
        pid = self.provider.id

        def fallback(code: str, **usage) -> Outcome:
            self.ledger.record(tenant, today, pid, fallbacks=1, **usage)
            _audit(self.db, "llm.fallback", "soprana", tenant, None, marca=tenant, contexto=code, provedor=pid)
            local.reason, local.provider = code, pid
            return local

        persona = self.brain.persona(tenant)["current"]
        terms = query_terms(question, passages, topics)
        try:
            req = build_request(tenant, persona, passages, terms, topics, max_input_tokens=self.max_input,
                                max_output_tokens=self.max_output)
        except LLMError as exc:
            return fallback(exc.code)
        # SECURITY-01 — reserva o TETO verificável (bytes da entrada + teto de saída enviado ao
        # provedor como max_tokens), não a estimativa. O consumo real nunca pode passar disso.
        ceiling_in = token_ceiling(req.system + req.user)
        reserved = ceiling_in + self.max_output
        if not self.budget.reserve(tenant, today, reserved):
            return fallback("llm_budget_exhausted")
        try:
            res = self.provider.complete(req)
        except Exception as exc:                            # provedor nunca derruba o atendimento
            # 05-E — a tentativa CONTA e a reserva fica retida: não se sabe se o provedor consumiu.
            code = exc.code if isinstance(exc, LLMError) else "llm_provider_error"
            return fallback(code, requests=1, input_tokens=ceiling_in)
        tokens = (max(0, int(res.input_tokens)), max(0, int(res.output_tokens)))
        if tokens[0] > ceiling_in or tokens[1] > self.max_output:
            # Consumo acima do teto: não se "ajusta para cima" (o teto deixaria de ser verificável).
            # Registra o real, fecha o dia da marca e descarta a seleção.
            self.budget.close_day(tenant, today)
            _audit(self.db, "llm.budget_overrun", "soprana", tenant, None, marca=tenant, provedor=pid,
                   tokens=sum(tokens))
            return fallback("llm_budget_overrun", requests=1, rejected=1, input_tokens=tokens[0],
                            output_tokens=tokens[1])
        self.budget.refund(tenant, today, reserved - sum(tokens))   # reserva → consumo real (só para baixo)
        try:
            picked, picked_facts = parse_selection(res.text, passages, req.refs)
            text = render_selection(persona, passages, picked, picked_facts)
            if len(text) > int(persona.get("max_answer_chars") or 700) * 2:
                raise LLMRejected("llm_length")
        except LLMRejected as exc:
            return fallback(exc.code, requests=1, rejected=1, input_tokens=tokens[0], output_tokens=tokens[1])
        self.ledger.record(tenant, today, pid, requests=1, input_tokens=tokens[0], output_tokens=tokens[1])
        _audit(self.db, "llm.run", "soprana", tenant, None, marca=tenant, contexto="ok", provedor=pid,
               tokens=sum(tokens))
        primary_ref = picked[0]
        # Guarda a SELEÇÃO: trechos extras, fatos escolhidos e o marcador; a revalidação re-renderiza.
        stored = tuple(r for r in picked[1:]) + tuple(picked_facts) + (selection_marker(pid),)
        return Outcome(text, primary_ref, score, doc.category, stored, "llm", pid, None, tokens[0], tokens[1],
                       tuple(picked))
