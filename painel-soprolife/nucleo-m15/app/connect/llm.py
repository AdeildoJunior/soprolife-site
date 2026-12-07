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
from pathlib import Path
from urllib.parse import urlsplit

from .intelligence import MANDATORY_LIMITS, Brain, Doc, _audit, _fold, best, compose, hints_for, rank

LLM_AUTHORIZED = frozenset({"mock"})
# PILOT-FINAL-01 — etapas do provedor EXTERNO, fail-closed. `homologation_synthetic` libera SÓ o
# script de homologação (perguntas sintéticas, credencial separada, teto mínimo); o atendimento
# continua exigindo "external" em LLM_AUTHORIZED. Avançar exige mudar a constante numa etapa revisada.
LLM_EXTERNAL_STAGES = ("blocked", "homologation_synthetic", "pilot", "production")
LLM_EXTERNAL_AUTHORIZED_UP_TO = "homologation_synthetic"
HOMOLOGATION_MAX_TOKENS = 100_000          # teto absoluto de uma rodada de homologação
# Guarda final antes de QUALQUER envio externo: o pedido só leva identificadores e termos do
# vocabulário controlado; se aparecer algo com cara de dado pessoal, nada sai (queda para o literal).
_PII = (re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b"),                 # CPF
        re.compile(r"\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b"),         # CNPJ
        re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),                          # e-mail
        re.compile(r"(?<!\d)(?:\+?55\s?)?\(?\d{2}\)?\s?9?\d{4}[\s-]?\d{4}(?!\d)"))  # telefone BR


def external_stage_allows(stage: str) -> bool:
    return LLM_EXTERNAL_STAGES.index(stage) <= LLM_EXTERNAL_STAGES.index(LLM_EXTERNAL_AUTHORIZED_UP_TO)


def assert_no_personal_data(*texts: str) -> None:
    for t in texts:
        if any(rx.search(t or "") for rx in _PII):
            raise LLMRefused("llm_payload_pii_blocked")


def paused(settings) -> bool:
    """Pausa imediata sem reiniciar: existe o arquivo-sentinela ⇒ nenhuma chamada sai."""
    path = getattr(settings, "connect_soprana_llm_pause_file", None)
    return bool(path) and Path(path).exists()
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
    purpose: str = "atendimento"        # atendimento | copiloto (modelo e consumo por finalidade)
    schema: dict | None = None          # None = SELECTION_SCHEMA


@dataclass(frozen=True)
class LLMResult:
    text: str
    input_tokens: int
    output_tokens: int
    provider: str
    model: str = ""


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


def _is_simulated(transport) -> bool:
    import httpx
    if isinstance(transport, httpx.MockTransport):
        return True
    try:
        import httpx2
    except ImportError:
        return False
    return isinstance(transport, httpx2.MockTransport)


def _require_authorized(provider_id: str, transport, *, homologation: bool = False) -> None:
    if _is_simulated(transport) or provider_id in LLM_AUTHORIZED:
        return
    if homologation and provider_id == "external" and external_stage_allows("homologation_synthetic"):
        from ..config import get_settings
        if get_settings().env == "prod":          # homologação nunca roda no ambiente produtivo
            raise LLMRefused("llm_homologation_refused_in_prod")
        return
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


PURPOSES = ("atendimento", "copiloto")


class AnthropicProvider(LLMProvider):
    """Provedor EXTERNO pelo SDK OFICIAL `anthropic` (SOPRANA-OPERATIONAL-01).

    Continua BLOQUEADO em `LLM_AUTHORIZED` até: DPA/termos aceitos, avaliação LGPD,
    credencial própria em cofre e orçamento revisado. Só aceita transporte simulado
    (`httpx.MockTransport`) enquanto bloqueado. Sistema separado da consulta,
    nenhuma ferramenta, saída ESTRUTURADA (esquema fechado), fallback de servidor
    opcional, `refusal`/`max_tokens` tratados como falha (cai para o literal).
    Modelo por finalidade (`atendimento`/`copiloto`); timeout e tentativas limitados.
    """
    id = "external"
    SERVER_FALLBACK_BETA = "server-side-fallback-2026-07-01"

    def __init__(self, api_key, model: str = "claude-opus-5-5", *, effort: str = "low", transport=None,
                 timeout: float = 20.0, max_retries: int = 1, models: dict | None = None,
                 server_fallback: bool = True, homologation: bool = False):
        key = api_key.get_secret_value() if hasattr(api_key, "get_secret_value") else api_key
        if not key or not isinstance(key, str) or not key.isascii() or not key.isprintable() or " " in key:
            raise LLMRefused("llm_api_key_required")
        if not model:
            raise LLMRefused("llm_model_required")
        _require_authorized(self.id, transport, homologation=homologation)
        try:
            import anthropic
        except ImportError:                                # SDK ausente ⇒ recusa explícita, nunca HTTP "na mão"
            raise LLMRefused("llm_sdk_missing") from None
        self.model, self.effort, self.server_fallback = model, effort, bool(server_fallback)
        self.models = {p: m for p, m in (models or {}).items() if p in PURPOSES and m}
        self._sdk = anthropic
        import httpx2                                       # cliente HTTP do próprio SDK (2.x)
        if transport is not None and not isinstance(transport, httpx2.BaseTransport):
            raise LLMRefused("llm_transport_incompatible")
        http = httpx2.Client(transport=transport, timeout=httpx2.Timeout(timeout, connect=3.0),
                             follow_redirects=False, trust_env=False)
        self._client = anthropic.Anthropic(api_key=key, http_client=http, timeout=timeout,
                                           max_retries=int(max_retries))

    def __repr__(self) -> str:                         # nunca expõe a chave
        return f"AnthropicProvider(model={self.model})"

    def model_for(self, purpose: str) -> str:
        return self.models.get(purpose) or self.model

    def kwargs(self, request: LLMRequest) -> dict:
        out = {"model": self.model_for(request.purpose), "max_tokens": request.max_output_tokens,
               "system": request.system, "messages": [{"role": "user", "content": request.user}],
               # 05-E — saída ESTRUTURADA: só a seleção (esquema fechado), nunca texto livre.
               "output_config": {"effort": self.effort,
                                 "format": {"type": "json_schema", "schema": request.schema or SELECTION_SCHEMA}}}
        if self.server_fallback:
            out.update(fallbacks="default", betas=[self.SERVER_FALLBACK_BETA])
        return out

    def complete(self, request: LLMRequest) -> LLMResult:
        a = self._sdk
        assert_no_personal_data(request.system, request.user)    # PILOT-FINAL-01: última barreira
        try:
            msg = self._client.beta.messages.create(**self.kwargs(request))
        except a.APITimeoutError:
            raise LLMError("llm_timeout") from None
        except a.APIConnectionError:
            raise LLMError("llm_unavailable") from None
        except a.RateLimitError:
            raise LLMError("llm_http_429") from None
        except a.APIStatusError as exc:
            raise LLMError(f"llm_http_{exc.status_code}") from None
        except (a.APIError, ValueError, TypeError):
            raise LLMError("llm_bad_response") from None
        if not hasattr(msg, "stop_reason"):                 # corpo fora do contrato (HTML, texto)
            raise LLMError("llm_bad_response")
        usage = getattr(msg, "usage", None)
        tin, tout = int(getattr(usage, "input_tokens", 0) or 0), int(getattr(usage, "output_tokens", 0) or 0)
        if msg.stop_reason == "refusal":
            raise LLMError("llm_refusal")
        if msg.stop_reason == "max_tokens":
            raise LLMError("llm_truncated")
        text = "".join(getattr(b, "text", "") for b in (msg.content or []) if getattr(b, "type", "") == "text")
        return LLMResult(text, tin, tout, self.id, getattr(msg, "model", "") or self.model_for(request.purpose))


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
    return build_external(settings, transport=transport)


def build_external(settings, *, transport=None) -> "AnthropicProvider":
    return AnthropicProvider(settings.connect_soprana_llm_external_api_key,
                             settings.connect_soprana_llm_external_model,
                             effort=settings.connect_soprana_llm_external_effort, transport=transport,
                             timeout=settings.connect_soprana_llm_timeout_seconds,
                             max_retries=getattr(settings, "connect_soprana_llm_external_max_retries", 1),
                             models={"copiloto": getattr(settings, "connect_soprana_llm_external_model_copiloto", "")},
                             server_fallback=getattr(settings, "connect_soprana_llm_external_server_fallback", True))


# ------------------------------------------------------------------ preços e limites

def parse_prices(spec: str) -> dict[str, tuple[float, float]]:
    """`"modelo=entrada:saida;..."` (USD por milhão de tokens) → {modelo: (entrada, saída)}.
    Entrada malformada é IGNORADA (custo fica desconhecido), nunca inventada."""
    out = {}
    for part in (spec or "").split(";"):
        model, _, prices = part.strip().partition("=")
        pin, _, pout = prices.partition(":")
        try:
            a, b = float(pin), float(pout)
        except ValueError:
            continue
        if model.strip() and a >= 0 and b >= 0:
            out[model.strip()] = (a, b)
    return out


def cost_usd(prices: dict, model: str, input_tokens: int, output_tokens: int) -> float | None:
    p = prices.get(model)
    if p is None:
        return None
    return round((input_tokens * p[0] + output_tokens * p[1]) / 1_000_000, 6)


def monthly_ceiling(settings) -> int | None:
    """Teto mensal EFETIVO em tokens: o menor entre o de tokens e o derivado do teto em USD
    (preço de SAÍDA — o mais caro — aplicado a todo token: conservador). None = sem teto;
    0 = FECHADO (ex.: teto em USD sem preço conhecido)."""
    tokens = int(getattr(settings, "connect_soprana_llm_monthly_tokens", 0) or 0) or None
    usd = float(getattr(settings, "connect_soprana_llm_monthly_usd", 0) or 0)
    if usd > 0 and settings.connect_soprana_llm_provider == "external":
        prices = parse_prices(getattr(settings, "connect_soprana_llm_prices", ""))
        models = {settings.connect_soprana_llm_external_model,
                  getattr(settings, "connect_soprana_llm_external_model_copiloto", "") or
                  settings.connect_soprana_llm_external_model}
        worst = max((prices[m][1] for m in models if m in prices), default=None)
        # Sem preço conhecido não há como respeitar o teto em dinheiro ⇒ teto ZERO (fecha).
        by_usd = int(usd * 1_000_000 / worst) if worst else 0
        tokens = min(tokens, by_usd) if tokens is not None else by_usd
    return tokens


# ------------------------------------------------------------------ consumo


BUDGET_ROW = "_reserva"     # linha técnica por marca/dia: tokens RESERVADOS (não é provedor)
MONTH_ROW = "_reserva_mes"  # linha técnica por marca/MÊS (dia = 1º do mês)


def month_key(day: date) -> date:
    return day.replace(day=1)


class Budget:
    """INTEGRATION-02 — orçamento diário por marca com RESERVA ATÔMICA.
    SOPRANA-OPERATIONAL-01 — e teto MENSAL (linha `_reserva_mes` no 1º dia do mês).

    Um único `UPDATE … WHERE reservado + n <= limite` decide cada teto; se o mensal
    recusa, a reserva diária é desfeita na MESMA transação. No PostgreSQL roda numa
    transação CURTA e independente (não segura trava durante a chamada ao provedor
    nem depende do commit do atendimento). Depois da chamada, a reserva é ajustada
    ao consumo real (só para baixo). Em SQLite (testes/demo) usa a própria sessão."""

    def __init__(self, db, daily: int, monthly: int | None = None):
        self.db, self.daily = db, daily
        self.monthly = None if monthly is None else max(0, int(monthly))     # None = sem teto; 0 = fechado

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

    def _ensure(self, s, tenant: str, day: date, row: str = BUDGET_ROW) -> None:
        from ..models import SopranaLLMUsage as U
        dialect = s.get_bind().dialect.name
        if dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert
        s.execute(insert(U).values(tenant=tenant, day=day, provider=row, requests=0, input_tokens=0,
                                   output_tokens=0, fallbacks=0, rejected=0).on_conflict_do_nothing())

    def reserve(self, tenant: str, day: date, tokens: int) -> bool:
        from sqlalchemy import update
        from ..models import SopranaLLMUsage as U

        def take(s, d, row, limit):
            return s.execute(update(U).where(U.tenant == tenant, U.day == d, U.provider == row,
                                             U.rejected == 0, U.input_tokens + tokens <= limit)
                             .values(input_tokens=U.input_tokens + tokens, requests=U.requests + 1)
                             .execution_options(synchronize_session=False)).rowcount == 1

        def op(s):
            self._ensure(s, tenant, day)
            if not take(s, day, BUDGET_ROW, self.daily):
                return False
            if self.monthly is not None:
                self._ensure(s, tenant, month_key(day), MONTH_ROW)
                if not take(s, month_key(day), MONTH_ROW, self.monthly):
                    s.execute(update(U).where(U.tenant == tenant, U.day == day, U.provider == BUDGET_ROW)
                              .values(input_tokens=U.input_tokens - tokens, requests=U.requests - 1)
                              .execution_options(synchronize_session=False))
                    return False
            return True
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

    def _row(self, tenant, day, row):
        from sqlalchemy import select
        from ..models import SopranaLLMUsage as U
        r = self.db.execute(select(U.input_tokens, U.rejected).where(
            U.tenant == tenant, U.day == day, U.provider == row)).first()
        return (int(r[0]), int(r[1])) if r else (0, 0)

    def status(self, tenant: str, day: date) -> dict:
        """Verificação: reservado ≤ teto SEMPRE (UPDATE condicionado); `overruns` > 0 = dia fechado."""
        reserved, overruns = self._row(tenant, day, BUDGET_ROW)
        month = self._row(tenant, month_key(day), MONTH_ROW)[0]
        return {"reserved": reserved, "daily": self.daily, "overruns": overruns,
                "within_ceiling": reserved <= self.daily and (self.monthly is None or month <= self.monthly),
                "month_reserved": month, "monthly": self.monthly}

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
            if self.monthly is not None:
                s.execute(update(U).where(U.tenant == tenant, U.day == month_key(day), U.provider == MONTH_ROW)
                          .values(input_tokens=case((new < 0, 0), else_=new))
                          .execution_options(synchronize_session=False))
        self._run(op)

    def used(self, tenant: str, day: date) -> int:
        from ..models import SopranaLLMUsage as U
        from sqlalchemy import select
        return int(self.db.scalar(select(U.input_tokens).where(U.tenant == tenant, U.day == day,
                                                               U.provider == BUDGET_ROW)) or 0)


def _level(used: int, limit: int | None, alert_percent: int) -> str:
    if limit is None:
        return "sem_teto"
    if used >= limit:
        return "esgotado"
    return "alerta" if used * 100 >= limit * alert_percent else "ok"


def usage_summary(db, tenant: str, *, days: int, today: date, daily_budget: int, monthly_budget: int | None = None,
                  alert_percent: int = 80, prices: dict | None = None, models: dict | None = None) -> dict:
    """Consumo agregado (só contagens). `providers` por provedor (compatível); `by_purpose` por
    provedor+finalidade com custo ESTIMADO quando há preço configurado para o modelo."""
    from datetime import timedelta
    from sqlalchemy import select
    from ..models import SopranaLLMUsage as U
    since = min(today - timedelta(days=days), month_key(today) - timedelta(days=1))
    rows = db.execute(select(U).where(U.tenant == tenant, U.day > since)).scalars().all()
    keys = ("requests", "input_tokens", "output_tokens", "fallbacks", "rejected")
    per, purposes, month = {}, {}, {k: 0 for k in keys}
    for r in rows:
        if r.provider.startswith("_"):
            continue                      # linhas técnicas de reserva
        prov, _, purpose = r.provider.partition(":")
        purpose = purpose or "atendimento"
        if r.day >= month_key(today):
            for k in keys:
                month[k] += getattr(r, k)
            acc = purposes.setdefault((prov, purpose), {"provider": prov, "purpose": purpose, **{k: 0 for k in keys}})
            for k in keys:
                acc[k] += getattr(r, k)
        if r.day > today - timedelta(days=days):
            acc = per.setdefault(prov, {"provider": prov, **{k: 0 for k in keys}})
            for k in keys:
                acc[k] += getattr(r, k)
    prices, models = prices or {}, models or {}
    total_cost, unknown = 0.0, False
    for (prov, purpose), acc in purposes.items():
        model = models.get(purpose) if prov == "external" else None
        acc["model"] = model
        c = cost_usd(prices, model, acc["input_tokens"], acc["output_tokens"]) if model else None
        acc["cost_usd"] = c
        if prov == "external" and c is None and acc["requests"]:
            unknown = True
        total_cost += c or 0.0
    status = Budget(db, daily_budget, monthly_budget).status(tenant, today)
    used = status["reserved"]
    remaining = 0 if status["overruns"] else max(0, daily_budget - used)
    day_level = "esgotado" if status["overruns"] else _level(used, daily_budget, alert_percent)
    month_level = _level(status["month_reserved"], monthly_budget, alert_percent)
    order = ("esgotado", "alerta", "ok", "sem_teto")
    return {"providers": sorted(per.values(), key=lambda x: x["provider"]), "today_tokens": used,
            "daily_budget": daily_budget, "remaining_today": remaining,
            "month_tokens": status["month_reserved"], "monthly_budget": monthly_budget,
            "remaining_month": (max(0, monthly_budget - status["month_reserved"])
                                if monthly_budget is not None else None),
            "by_purpose": sorted(purposes.values(), key=lambda x: (x["provider"], x["purpose"])),
            "month_totals": month, "month_cost_usd": round(total_cost, 4),
            "cost_known": not unknown, "alert_percent": alert_percent,
            "alert": {"day": day_level, "month": month_level,
                      "level": min((day_level, month_level), key=order.index)}}


def usage_from_settings(db, tenant: str, settings, *, days: int, today: date) -> dict:
    model = settings.connect_soprana_llm_external_model
    return usage_summary(db, tenant, days=days, today=today, daily_budget=settings.connect_soprana_llm_daily_tokens,
                         monthly_budget=monthly_ceiling(settings),
                         alert_percent=settings.connect_soprana_llm_alert_percent,
                         prices=parse_prices(settings.connect_soprana_llm_prices),
                         models={"atendimento": model,
                                 "copiloto": settings.connect_soprana_llm_external_model_copiloto or model})


# ------------------------------------------------------------------ composição fundamentada (RAG)



class UsageLedger:
    """Consumo por marca/dia/provedor[:finalidade]. 05-E: gravado em transação INDEPENDENTE no
    PostgreSQL (o mesmo mecanismo da reserva): rollback do atendimento não apaga o que foi gasto.
    SOPRANA-OPERATIONAL-01 — finalidade diferente de `atendimento` vira `provedor:finalidade`."""

    def __init__(self, db):
        self.db = db

    def record(self, tenant: str, day: date, provider: str, purpose: str = "atendimento", **inc) -> None:
        from sqlalchemy import update
        from ..models import SopranaLLMUsage as U
        budget = Budget(self.db, 0)
        key = provider if purpose == "atendimento" else f"{provider}:{purpose}"[:20]

        def op(s):
            dialect = s.get_bind().dialect.name
            if dialect == "postgresql":
                from sqlalchemy.dialects.postgresql import insert
            else:
                from sqlalchemy.dialects.sqlite import insert
            s.execute(insert(U).values(tenant=tenant, day=day, provider=key, requests=0, input_tokens=0,
                                       output_tokens=0, fallbacks=0, rejected=0).on_conflict_do_nothing())
            s.execute(update(U).where(U.tenant == tenant, U.day == day, U.provider == key)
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
                 max_input_tokens: int = 4000, daily_tokens: int = 200000, context_turns: int = 6,
                 monthly_tokens: int | None = None):
        self.db = db
        self.brain = Brain(db, clock=clock) if clock else Brain(db)
        self.provider = provider
        self.max_output, self.max_input = max_output_tokens, max_input_tokens
        self.daily = daily_tokens
        self.ledger = UsageLedger(db)
        self.budget = Budget(db, daily_tokens, monthly_tokens)
        self.paused = lambda: False


    @classmethod
    def from_settings(cls, db, settings, *, clock=None, transport=None):
        provider = build_provider(settings, transport=transport)
        if provider is None:
            return None
        out = cls(db, provider, clock=clock, max_output_tokens=settings.connect_soprana_llm_max_output_tokens,
                  max_input_tokens=settings.connect_soprana_llm_max_input_tokens,
                  daily_tokens=settings.connect_soprana_llm_daily_tokens,
                  monthly_tokens=monthly_ceiling(settings))
        out.paused = lambda: paused(settings)
        return out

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
        if self.paused():
            return fallback("llm_paused")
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
