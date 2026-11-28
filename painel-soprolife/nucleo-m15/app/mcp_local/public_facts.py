"""Explicit, tenant-scoped snapshots approved for MCP disclosure."""

import re
from datetime import date

TENANTS = frozenset({"soprolife", "eeglife"})
KINDS = frozenset({"preco", "horario", "unidade", "pagamento"})
FIELDS = {"tenant", "slug", "version", "kind", "label", "preview"}


def public_catalog(entries):
    if not isinstance(entries, (tuple, list)):
        raise ValueError("MCP public catalog must be a list")
    catalog = {}
    for row in entries:
        if (not isinstance(row, dict) or set(row) != FIELDS
                or type(row["version"]) is not int or row["version"] < 1
                or any(not isinstance(row[key], str) for key in FIELDS - {"version"})
                or row["tenant"] not in TENANTS or row["kind"] not in KINDS
                or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,59}", row["slug"])
                or not 1 <= len(row["label"].strip()) <= 80 or not 1 <= len(row["preview"].strip()) <= 1000):
            raise ValueError("invalid MCP public catalog entry")
        key = (row["tenant"], row["slug"], row["version"])
        if key in catalog:
            raise ValueError("duplicate MCP public catalog entry")
        catalog[key] = {field: row[field] for field in FIELDS - {"tenant"}}
    return catalog


def published_public_facts(tenant, upstream, catalog, today):
    if not isinstance(upstream, list):
        return []
    facts = {}
    for row in upstream:
        if (not isinstance(row, dict) or row.get("state") != "published"
                or type(row.get("version")) is not int or not isinstance(row.get("slug"), str)):
            continue
        key = (tenant, row["slug"], row["version"])
        approved = catalog.get(key)
        if approved is None or row.get("kind") != approved["kind"]:
            continue
        # The current rendering must still match the approved snapshot exactly.
        # Changes to a linked unit, its authorization or other live metadata
        # suppress publication until a human updates the explicit catalog.
        if row.get("label") != approved["label"] or row.get("preview") != approved["preview"]:
            continue
        try:
            start = date.fromisoformat(row["valid_from"]) if row["valid_from"] is not None else date.min
            end = date.fromisoformat(row["valid_until"]) if row["valid_until"] is not None else date.max
        except (KeyError, TypeError, ValueError):
            continue
        if start <= today <= end:
            facts[key] = approved.copy()
    return list(facts.values())
