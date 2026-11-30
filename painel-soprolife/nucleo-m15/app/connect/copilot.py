"""CONNECT-SOPRANA-COPILOT — copiloto interno da Soprana (funcionário autenticado).

Dois contextos, separados por construção:

- **Atendimento externo** (`engine`/`soprana.py`): fala com contatos, só com
  conhecimento PUBLICADO e as capacidades restritas de `knowledge_map`. Este
  módulo não é importado por ele.
- **Copiloto interno** (aqui): responde ao funcionário logado. Cada ferramenta
  chama uma rota EXISTENTE da própria API, em processo, com a credencial DO
  PRÓPRIO usuário (bearer ou cookie+CSRF repassados). Logo o RBAC, a marca, a
  auditoria e as recusas são as de sempre: o copiloto não tem credencial,
  papel ou atalho próprio, e nunca vê mais do que o usuário veria no painel.

Ferramentas `consulta` só fazem leituras (GET, ou POST de busca allowlisted).
Ferramentas `preparar` NÃO escrevem: devolvem uma ação proposta (método, rota,
corpo) que o painel mostra para confirmação; quem confirma é o humano, que
chama a rota de escrita existente com a própria sessão. Escrita sensível
(financeiro, fiscal, clínico, usuários, Pix) não tem ferramenta de preparo.

Linguagem natural: roteador determinístico em português (sem LLM externo).
Nada de conteúdo é registrado em log; a trilha guarda só o nome da ferramenta.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import re
import unicodedata

import httpx

API = "/api/v1"
FORWARD = ("authorization", "cookie", "x-csrf-token")
MAX_ITEMS = 10
READ_POSTS = frozenset({"/pessoas/busca", "/connect/soprana/articles/search"})


@dataclass(frozen=True)
class Tool:
    name: str
    module: str
    label: str
    kind: str          # consulta | preparar
    role: str          # papel mínimo da rota reaproveitada (a rota decide de verdade)
    method: str
    path: str
    keywords: tuple[str, ...]


TOOLS: tuple[Tool, ...] = (
    Tool("rascunho_institucional", "soprana", "Rascunho institucional com fontes", "preparar", "gestor",
         "POST", "/connect/soprana/articles/search", ("rascunho", "redigir", "redija", "texto institucional")),
    Tool("preparar_followup", "crm", "Preparar retorno (follow-up) para confirmar", "preparar", "operacional",
         "POST", "/followups", ("criar retorno", "agendar retorno", "lembrete", "criar follow", "preparar retorno")),
    Tool("buscar_pessoa", "pessoas", "Buscar cadastro", "consulta", "leitura", "POST", "/pessoas/busca",
         ("buscar", "procure", "procurar", "cadastro de", "paciente")),
    Tool("financeiro", "financeiro", "Painel de lucro", "consulta", "gestor", "GET", "/financeiro/lucro/painel",
         ("financeiro", "lucro", "receita", "faturamento", "despesa")),
    Tool("retornos", "crm", "Fila de retornos", "consulta", "leitura", "GET", "/followups/fila",
         ("retorno", "follow", "retomar", "atrasad")),
    Tool("agenda", "agenda", "Consultas registradas", "consulta", "leitura", "GET", "/consultas",
         ("agenda", "consulta", "agendamento")),
    Tool("crm_contatos", "crm", "Contatos a realizar", "consulta", "operacional", "GET", "/crm/contatos-a-realizar",
         ("contatos a realizar", "ligar", "prospec")),
    Tool("crm_kpis", "crm", "Indicadores do CRM", "consulta", "operacional", "GET", "/crm/kpis",
         ("crm", "lead", "clinica", "parceir")),
    Tool("funil", "crm", "Métricas do funil", "consulta", "operacional", "GET", "/funil/metricas", ("funil", "conversao")),
    Tool("atendimento", "connect", "Métricas do atendimento", "consulta", "gestor", "GET", "/connect/metrics",
         ("atendimento", "conversa", "whatsapp", "connect")),
    Tool("pendencias", "comando", "Pendências do painel", "consulta", "leitura", "GET", "/comando/pendencias",
         ("pendenc", "o que falta", "bloquead")),
    Tool("indicadores", "comando", "Resumo geral", "consulta", "leitura", "GET", "/comando/resumo",
         ("indicador", "resumo", "kpi", "panorama", "como estamos")),
)
BY_NAME = {t.name: t for t in TOOLS}
# Prioridade = ordem de TOOLS (preparos e buscas antes das leituras genéricas).


def fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text.lower()) if unicodedata.category(c) != "Mn")


def route(question: str) -> Tool | None:
    q = fold(question)
    for t in TOOLS:
        if any(k in q for k in t.keywords):
            return t
    return None


_DATE = {"hoje": 0, "amanha": 1, "depois de amanha": 2, "semana que vem": 7, "proxima semana": 7}


def _due(q: str, today: date) -> date:
    for word, days in sorted(_DATE.items(), key=lambda x: -len(x[0])):
        if word in q:
            return today + timedelta(days=days)
    m = re.search(r"em (\d{1,2}) dias?", q)
    return today + timedelta(days=int(m.group(1))) if m else today + timedelta(days=1)


def _term(question: str, tool: Tool) -> str:
    """Trecho após a palavra-chave ("buscar Maria Silva" → "Maria Silva")."""
    q = fold(question)
    for k in tool.keywords:
        i = q.find(k)
        if i >= 0:
            rest = question[i + len(k):].strip(" :,.?!")
            return re.sub(r"^(de|do|da|sobre|para|o|a)\s+", "", rest, flags=re.I).strip()[:120]
    return ""


def tools_for(roles: set[str]) -> list[dict]:
    return [{"name": t.name, "module": t.module, "label": t.label, "kind": t.kind, "role": t.role,
             "available": t.role in roles} for t in TOOLS]


def _trim(data):
    if isinstance(data, dict):
        out = {}
        for k, v in data.items():
            out[k] = v[:MAX_ITEMS] if isinstance(v, list) else v
            if isinstance(v, list) and len(v) > MAX_ITEMS:
                out[k + "_omitidos"] = len(v) - MAX_ITEMS
        return out
    if isinstance(data, list):
        return data[:MAX_ITEMS]
    return data


class Copilot:
    def __init__(self, app, headers, *, tenant: str, today: date | None = None):
        self.app, self.tenant, self.today = app, tenant, today or date.today()
        self.headers = {k: v for k, v in headers.items() if k.lower() in FORWARD}

    async def _call(self, method: str, path: str, *, params=None, json=None):
        if method != "GET" and path not in READ_POSTS:
            raise PermissionError("copilot_write_forbidden")              # o copiloto nunca escreve
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://copiloto.local") as c:
            r = await c.request(method, API + path, params=params, json=json, headers=self.headers)
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else None
        return r.status_code, body

    async def ask(self, question: str) -> dict:
        tool = route(question)
        if tool is None:
            return {"tool": None, "answer": "Não entendi o pedido. Exemplos: \"resumo geral\", \"pendências\", "
                    "\"retornos atrasados\", \"buscar Paciente 001\", \"financeiro\", \"rascunho sobre EEG\", "
                    "\"criar retorno para amanhã\".", "tools": [t.label for t in TOOLS]}
        handler = getattr(self, "_" + tool.name, None)
        return await (handler(tool, question) if handler else self._read(tool))

    def _result(self, tool, status, body, answer=None):
        if status in (401, 403):
            return {"tool": tool.name, "status": status, "answer": "Seu usuário não tem permissão para "
                    + tool.label.lower() + ". O copiloto usa exatamente as suas permissões."}
        if status == 404:
            return {"tool": tool.name, "status": status, "answer": tool.label + ": recurso indisponível nesta instalação."}
        if status >= 400:
            return {"tool": tool.name, "status": status, "answer": tool.label + ": a API recusou (" + str(status) + ")."}
        return {"tool": tool.name, "status": status, "answer": answer or tool.label + ":", "data": _trim(body)}

    async def _read(self, tool):
        params = {"tenant": self.tenant} if tool.path.startswith("/connect") else None
        status, body = await self._call(tool.method, tool.path, params=params)
        return self._result(tool, status, body)

    async def _retornos(self, tool, question):
        q = fold(question)
        fila = ("atrasado" if "atrasad" in q else "retomar_hoje" if "hoje" in q
                else "retomar_semana" if "semana" in q else None)
        status, body = await self._call("GET", tool.path, params={"fila": fila} if fila else None)
        return self._result(tool, status, body)

    async def _buscar_pessoa(self, tool, question):
        term = _term(question, tool)
        if len(term) < 2:
            return {"tool": tool.name, "answer": "Diga o nome ou código: \"buscar Paciente 001\"."}
        status, body = await self._call("POST", tool.path, json={"q": term})
        n = body.get("total", len(body.get("itens", []))) if isinstance(body, dict) else 0
        return self._result(tool, status, body, f"{n} cadastro(s) encontrado(s).")

    async def _preparar_followup(self, tool, question):
        due = _due(fold(question), self.today)
        return {"tool": tool.name, "answer": "Retorno preparado. Escolha a pessoa e confirme: nada foi gravado.",
                "action": {"label": "Criar retorno em " + due.strftime("%d/%m/%Y"), "method": "POST",
                           "path": tool.path, "requires": ["patient_person_id"],
                           "body": {"tipo": "manual", "due_date": due.isoformat(), "observacao": None}}}

    async def _rascunho_institucional(self, tool, question):
        topic = _term(question, tool)
        if len(topic) < 3:
            return {"tool": tool.name, "answer": "Diga o tema: \"rascunho sobre preparo da espirometria\"."}
        status, body = await self._call("POST", tool.path, params={"tenant": self.tenant}, json={"q": topic[:60]})
        if status >= 400:
            return self._result(tool, status, body)
        refs, parts, category = [], [], None
        for i in [i for i in (body or {}).get("itens", []) if i.get("published_version") and not i.get("expired")][:3]:
            st, det = await self._call("GET", "/connect/soprana/articles/" + i["id"], params={"tenant": self.tenant})
            v = next((v for v in (det or {}).get("versions", []) if v.get("state") == "published"), None) if st == 200 else None
            if v and v.get("body"):
                refs.append(f"kb:{i['slug']}@v{v['version']}")
                parts.append(v["body"])
                category = category or i.get("category")
        if not refs:
            return {"tool": tool.name, "answer": "Não há fonte canônica publicada sobre \"" + topic + "\". "
                    "Não redijo sem fonte: cadastre a fonte e o conteúdo na Soprana Intelligence."}
        draft = {"category": category, "slug": None, "title": "Rascunho: " + topic[:180],
                 "body": "\n\n".join(parts)[:4000],
                 "source": ("Consolidado pelo copiloto a partir de " + ", ".join(refs))[:300],
                 "change_note": "Rascunho do copiloto; exige revisão humana (médica no clínico) e publicação."}
        return {"tool": tool.name, "sources": refs,
                "answer": f"Rascunho montado SÓ com {len(refs)} conteúdo(s) publicado(s); revise antes de salvar.",
                "action": {"label": "Salvar como artigo em rascunho (vai para revisão)", "method": "POST",
                           "path": "/connect/soprana/articles?tenant=" + self.tenant, "requires": ["slug"],
                           "body": draft}}

    async def _financeiro(self, tool, question):
        q, t = fold(question), self.today
        if "ano" in q:
            start = t.replace(month=1, day=1)
        elif "mes passado" in q:
            end_prev = t.replace(day=1) - timedelta(days=1)
            start, t = end_prev.replace(day=1), end_prev
        else:
            start = t.replace(day=1)
        status, body = await self._call("GET", tool.path, params={"start": start.isoformat(), "end": t.isoformat()})
        return self._result(tool, status, body, "Painel de lucro de " + start.strftime("%d/%m/%Y") + " a "
                            + t.strftime("%d/%m/%Y") + " (mesmos números do Financeiro).")
