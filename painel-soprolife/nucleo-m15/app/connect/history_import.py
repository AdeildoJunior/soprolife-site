"""CONNECT-HISTORY-EXTRACTOR — importação SUPERVISIONADA do export local do iPhone para o history_lab.

Entrada: o JSON `soprolife.whatsapp-history.v1` gerado por
`painel-soprolife/tools/whatsapp-history-extractor/extract.py` (texto, conversas individuais,
já minimizado). Saída: blocos no formato do webhook oficial `history` da coexistência, entregues
a `history_lab.capture` — a mesma fila cifrada, com a mesma deduplicação por id e os mesmos
bloqueios (opt-out / não contatar) do caminho oficial. Nada vai para a caixa de entrada, nada
reabre conversa, nada aciona a Soprana, nenhum LLM é chamado.

Supervisão (nada entra sem humano):
1. `plan(export)` — revisão: cada conversa com número mascarado, contagens e período; nenhum texto.
2. A pessoa aprova conversa a conversa (`approved` = lista de wa_id) e se identifica (`reviewer`).
3. `to_changes` / `import_export` — só as aprovadas; o restante do arquivo é ignorado.
4. Aprendizado: o histórico NUNCA vira conhecimento sozinho. Quem quiser propor um artigo a partir
   do que leu escreve do zero no fluxo de propostas da Soprana (revisão + publicação).

Ambiente: `history_lab` recusa produção; esta importação também.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re

from ..config import get_settings
from .activation import ActivationRefused

FORMAT = "soprolife.whatsapp-history.v1"
CHUNK = 200
DAY = 86400
WA_ID = re.compile(r"^\d{8,15}$")
ID = re.compile(r"^ios:[A-Za-z0-9._:\-]{1,128}$")


class ExportInvalid(ValueError):
    pass


@dataclass(frozen=True)
class Review:
    approved: frozenset[str]
    reviewer: str


def validate(export: dict) -> dict:
    if not isinstance(export, dict) or export.get("format") != FORMAT:
        raise ExportInvalid("history_export_format")
    seen = set()
    for chat in export.get("chats", []):
        if not WA_ID.fullmatch(str(chat.get("wa_id", ""))) or chat["wa_id"] in seen:
            raise ExportInvalid("history_export_chat")
        seen.add(chat["wa_id"])
        for m in chat.get("messages", []):
            if not (ID.fullmatch(str(m.get("id", ""))) and type(m.get("ts")) is int and m["ts"] >= 0
                    and isinstance(m.get("from_me"), bool) and isinstance(m.get("text"), str)
                    and 0 < len(m["text"]) <= 4096):
                raise ExportInvalid("history_export_message")
    return export


def _mask(wa_id: str) -> str:
    return "+" + wa_id[:2] + " •••• " + wa_id[-4:]


def plan(export: dict) -> list[dict]:
    """O que o revisor vê: sem texto, sem nome, número mascarado."""
    validate(export)
    out = []
    for c in export["chats"]:
        ts = [m["ts"] for m in c["messages"]]
        out.append({"wa_id": c["wa_id"], "masked": _mask(c["wa_id"]), "messages": len(ts),
                    "from_business": sum(m["from_me"] for m in c["messages"]),
                    "first": min(ts) if ts else None, "last": max(ts) if ts else None})
    return out


def _phase(age_seconds: int) -> int:
    # Mesmas fases da sincronização oficial: 0 = dia 0–1, 1 = dia 1–90, 2 = dia 90–180+.
    return 0 if age_seconds <= DAY else 1 if age_seconds <= 90 * DAY else 2


def to_changes(export: dict, review: Review, phone_number_id: str, *, now: int) -> list[dict]:
    validate(export)
    if not review.reviewer or not review.approved:
        raise ExportInvalid("history_review_required")
    unknown = review.approved - {c["wa_id"] for c in export["chats"]}
    if unknown:
        raise ExportInvalid("history_review_unknown_chat")
    by_phase: dict[int, list[tuple[str, dict]]] = {0: [], 1: [], 2: []}
    for chat in export["chats"]:
        if chat["wa_id"] not in review.approved:
            continue
        for m in chat["messages"]:
            msg = {"id": m["id"], "timestamp": str(m["ts"]), "type": "text", "text": {"body": m["text"]},
                   "from": phone_number_id if m["from_me"] else chat["wa_id"],
                   "history_context": {"from_me": m["from_me"], "status": "READ"}}
            by_phase[_phase(now - m["ts"])].append((chat["wa_id"], msg))
    changes, order = [], 0
    total = sum(len(v) for v in by_phase.values())
    done = 0
    for phase in (0, 1, 2):
        items = by_phase[phase]
        for i in range(0, len(items), CHUNK):
            part = items[i:i + CHUNK]
            done += len(part)
            threads: dict[str, list] = {}
            for wa_id, msg in part:
                threads.setdefault(wa_id, []).append(msg)
            changes.append({"field": "history", "value": {
                "messaging_product": "whatsapp", "metadata": {"phone_number_id": phone_number_id},
                "history": [{"metadata": {"phase": phase, "chunk_order": order,
                                          "progress": 100 if done == total else int(100 * done / total)},
                             "threads": [{"id": w, "context": {"wa_id": w}, "messages": ms}
                                         for w, ms in threads.items()]}]}})
            order += 1
    return changes


def import_export(conn, cipher, secret: bytes, tenant: str, phone_number_id: str, export: dict,
                  review: Review, *, now: int) -> dict:
    """Entrega as conversas aprovadas à fila cifrada do history_lab (mesma deduplicação e bloqueios)."""
    if get_settings().env == "prod":
        raise ActivationRefused("history_refused_in_prod")
    from . import history_lab
    changes = to_changes(export, review, phone_number_id, now=now)
    for change in changes:
        history_lab.capture(conn, cipher, secret, tenant, phone_number_id, change)
    return {"chunks": len(changes), "chats": len(review.approved), "reviewer": review.reviewer}


def load(path) -> dict:
    with open(path, encoding="utf-8") as fh:
        return validate(json.load(fh))


if __name__ == "__main__":                   # revisão humana: python -m app.connect.history_import <arquivo.json>
    import sys
    from datetime import datetime
    rows = plan(load(sys.argv[1]))
    for i, r in enumerate(rows, 1):
        span = "—" if r["first"] is None else (datetime.fromtimestamp(r["first"]).strftime("%d/%m/%Y") + " a "
                                               + datetime.fromtimestamp(r["last"]).strftime("%d/%m/%Y"))
        print(f"{i:3d}. {r['masked']}  {r['messages']:5d} msgs ({r['from_business']} da empresa)  {span}")
    print("Nenhum texto exibido. Aprovação é por conversa, com nome do revisor, antes de qualquer importação.")
