"""CONNECT-03-A — modelos (templates) aprovados do WhatsApp.

Fora da janela de atendimento de 24 h a Cloud API só aceita modelo
PRÉ-APROVADO pela Meta. Aqui fica o registro local, por marca, do que já foi
aprovado — a fonte é humana (WhatsApp Manager), nunca o próprio Connect.

Regras:

- só `APPROVED` e categoria `utility` podem ser usados pelo atendimento
  (marketing exige consentimento e política própria; autenticação não se
  aplica);
- o modelo pertence a UMA marca; modelo de outra marca é inexistente;
- parâmetros são curtos, de uma linha, sem sequência longa de dígitos
  (nada de telefone, CPF ou protocolo clínico num parâmetro) — e vêm do
  atendente, nunca de exemplo do modelo.

A mensagem guardada (cifrada) é a ESPECIFICAÇÃO (`nome`, `idioma`,
`parâmetros`), não o texto renderizado: o texto da tela é renderizado a
partir do registro, e a entrega reenvia exatamente a mesma especificação.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re

from .contracts import TemplateSend

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "connect" / "whatsapp-templates.json"
_NAME = re.compile(r"^[a-z0-9_]{1,60}$")
_LANG = re.compile(r"^[a-z]{2}(_[A-Z]{2})?$")
PARAM_MAX = 60
SPEC_PREFIX = "connect.template.v1:"


class TemplateError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Template:
    tenant: str
    name: str
    language: str
    category: str
    status: str
    body: str
    params: int
    purpose: str = "atendimento"    # PRIVACY-02: atendimento | lembretes | marketing

    @property
    def usable(self) -> bool:
        return self.status == "APPROVED" and self.category == "utility"

    def render(self, params: tuple[str, ...]) -> str:
        text = self.body
        for i, value in enumerate(params, start=1):
            text = text.replace("{{%d}}" % i, value)
        return text


def check_param(value: str) -> str:
    if not isinstance(value, str):
        raise TemplateError("template_param_invalid")
    value = value.strip()
    if (not value or len(value) > PARAM_MAX or any(ch in value for ch in "\n\r\t")
            or "    " in value or re.search(r"[0-9]{6,}", re.sub(r"[ .\-/()]", "", value))
            or any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)):
        raise TemplateError("template_param_invalid")
    return value


class TemplateRegistry:
    def __init__(self, items: list[Template]):
        self._items = {(t.tenant, t.name, t.language): t for t in items}

    @classmethod
    def from_file(cls, path: Path = FIXTURE) -> "TemplateRegistry":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if raw.get("format") != "connect.templates.v1":
            raise TemplateError("template_registry_format_invalid")
        items = []
        for t in raw.get("templates", []):
            if (not _NAME.fullmatch(t["name"]) or not _LANG.fullmatch(t["language"])
                    or t["status"] not in ("APPROVED", "PENDING", "REJECTED", "PAUSED", "DISABLED")
                    or t["category"] not in ("utility", "marketing", "authentication")
                    or not isinstance(t["params"], int) or not 0 <= t["params"] <= 3
                    or any("{{%d}}" % i not in t["body"] for i in range(1, t["params"] + 1))
                    or t.get("purpose", "atendimento") not in ("atendimento", "lembretes", "marketing")):
                raise TemplateError("template_registry_entry_invalid")
            items.append(Template(t["tenant"], t["name"], t["language"], t["category"], t["status"],
                                  t["body"], t["params"], t.get("purpose", "atendimento")))
        return cls(items)

    def get(self, tenant: str, name: str, language: str) -> Template | None:
        return self._items.get((tenant, name, language))

    def usable(self, tenant: str) -> list[Template]:
        return sorted((t for t in self._items.values() if t.tenant == tenant and t.usable),
                      key=lambda t: (t.name, t.language))

    def prepare(self, tenant: str, name: str, language: str, params) -> TemplateSend:
        t = self.get(tenant, name, language)
        if t is None:
            raise TemplateError("template_not_found")
        if not t.usable:
            raise TemplateError("template_not_approved")
        params = tuple(check_param(p) for p in (params or ()))
        if len(params) != t.params:
            raise TemplateError("template_params_mismatch")
        return TemplateSend(t.name, t.language, params)

    def purpose(self, tenant: str, name: str, language: str) -> str:
        t = self.get(tenant, name, language)
        return t.purpose if t else "marketing"     # desconhecido = o mais restrito

    def render(self, tenant: str, spec: TemplateSend) -> str:
        t = self.get(tenant, spec.name, spec.language)
        return t.render(spec.params) if t else "[modelo indisponível]"


def encode_spec(spec: TemplateSend) -> str:
    return SPEC_PREFIX + json.dumps({"n": spec.name, "l": spec.language, "p": list(spec.params)},
                                    ensure_ascii=False, separators=(",", ":"))


def decode_spec(text: str | None) -> TemplateSend | None:
    if not isinstance(text, str) or not text.startswith(SPEC_PREFIX):
        return None
    try:
        raw = json.loads(text[len(SPEC_PREFIX):])
        return TemplateSend(str(raw["n"]), str(raw["l"]), tuple(str(p) for p in raw["p"]))
    except (ValueError, KeyError, TypeError):
        return None
