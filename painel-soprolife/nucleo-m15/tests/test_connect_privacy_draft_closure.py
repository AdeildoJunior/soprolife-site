"""LIFE-SOPRANA-CLOSURE-01 — o rascunho de governança só traz dado empresarial oficial."""
import json
from pathlib import Path

from app.connect import privacy_governance as gv

DRAFT = Path(__file__).resolve().parents[3] / "docs" / "connect" / "RASCUNHO_GOVERNANCA_PRIVACIDADE.json"


def test_closure_draft_is_valid_and_decides_nothing():
    content = json.loads(DRAFT.read_text(encoding="utf-8"))
    content.pop("_leia")
    out = gv.validate_draft(content, gv.load_governance())
    assert out["controller"]["name"] and out["controller"]["cnpj"] == "63.544.026/0001-10"
    others = {k: v for k, v in out["controller"].items() if k not in ("name", "cnpj")}
    assert all(v is None for v in others.values())                         # encarregado, aprovação: humanos
    assert out["request_deadline_days"] is None
    assert all(c["legal_basis"] is None and c["retention"] is None for c in out["categories"].values())
    assert not any(b["approved"] for b in out["bases"].values())
    assert all(p["contract"] is None and p["dpa"] is None for p in out["processors"].values())
