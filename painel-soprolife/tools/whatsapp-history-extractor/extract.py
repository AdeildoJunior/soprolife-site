#!/usr/bin/env python3
"""CONNECT-HISTORY-EXTRACTOR — extrator LOCAL do histórico do WhatsApp a partir de um backup
criptografado do iPhone (iTunes/Finder/Apple Devices). Gratuito, offline, Windows e Fedora.

O que faz (e só isso):
1. Pede a senha do backup no terminal (getpass) — nunca por argumento, variável ou arquivo.
2. Abre o backup SOMENTE PARA LEITURA com `iphone_backup_decrypt` (MIT) e decifra UM arquivo:
   `ChatStorage.sqlite` do domínio do WhatsApp. Fotos, contatos, mensagens SMS, saúde, chaves e
   qualquer outro dado do aparelho NÃO são lidos. A criptografia do backup/aparelho não muda.
3. Lê o banco do WhatsApp (esquema do iOS documentado pelo WhatsApp-Chat-Exporter, MIT) e mostra
   só as conversas INDIVIDUAIS (grupos, status e canais ficam fora).
4. Você escolhe as conversas comerciais. Só elas são exportadas, com minimização:
   texto apenas (sem mídia, localização, contatos, chamadas), janela de dias (padrão 180),
   números longos/CPF mascarados no texto, nome do contato fora (salvo --manter-nomes),
   duplicatas removidas.
5. Grava um JSON (permissão 0600) FORA da pasta do backup. A cópia decifrada temporária é
   sobrescrita e apagada no fim, mesmo em erro.

Nada sai da máquina: sem rede, sem LLM, sem nuvem.

Uso:
    python extract.py --backup "<pasta do backup>" --saida historico.json
    python extract.py --listar-backups                 # onde estão os backups neste computador
    python extract.py --chatstorage ChatStorage.sqlite --saida h.json   # banco já extraído (testes)
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time

FORMAT = "soprolife.whatsapp-history.v1"
APPLE_EPOCH = 978307200                 # 2001-01-01 UTC (Core Data)
TEXT_TYPE = 0                           # ZMESSAGETYPE de texto puro
INDIVIDUAL = re.compile(r"^(\d{8,15})@s\.whatsapp\.net$")
SENSITIVE = (re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b"),       # CPF
             re.compile(r"\d[\d .\-/]{9,}\d"))                    # cartão, conta, telefone longo
MASK = "•••"


def default_backup_roots() -> list[Path]:
    home = Path.home()
    if os.name == "nt":
        roots = [Path(os.environ.get("APPDATA", home)) / "Apple Computer" / "MobileSync" / "Backup",
                 home / "Apple" / "MobileSync" / "Backup"]
    elif sys.platform == "darwin":
        roots = [home / "Library" / "Application Support" / "MobileSync" / "Backup"]
    else:
        roots = [home / ".local" / "share" / "idevicebackup", home / "iPhoneBackup"]
    return [r for r in roots if r.is_dir()]


def list_backups() -> list[Path]:
    found = []
    for root in default_backup_roots():
        found += [p for p in root.iterdir() if (p / "Manifest.plist").is_file()]
    return found


def _wipe(path: Path) -> None:
    """Sobrescreve e apaga a cópia decifrada (melhor esforço; SSD pode reter blocos)."""
    try:
        size = path.stat().st_size
        with open(path, "r+b") as fh:
            fh.write(b"\0" * size)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError:
        pass
    path.unlink(missing_ok=True)


def decrypt_chatstorage(backup: Path, workdir: Path) -> Path:
    """Decifra SÓ o ChatStorage.sqlite do WhatsApp para `workdir` (pasta privada temporária)."""
    try:
        from iphone_backup_decrypt import EncryptedBackup, RelativePath, DomainLike
    except ImportError:
        sys.exit("Falta a dependência. Rode o script de instalação (setup-fedora.sh / setup-windows.ps1).")
    if not (backup / "Manifest.plist").is_file():
        sys.exit("Pasta não parece um backup do iPhone (sem Manifest.plist).")
    password = getpass.getpass("Senha do backup do iPhone (não aparece na tela): ")
    try:
        eb = EncryptedBackup(backup_directory=str(backup), passphrase=password)
        out = workdir / "ChatStorage.sqlite"
        data = eb.extract_file_as_bytes(RelativePath.WHATSAPP_MESSAGES, domain_like=DomainLike.WHATSAPP)
    except Exception as exc:                       # senha errada, backup sem criptografia, sem WhatsApp
        sys.exit("Não foi possível abrir o backup: " + type(exc).__name__ +
                 " (confira a senha e se o backup é criptografado e contém o WhatsApp).")
    finally:
        password = None                            # noqa: F841 — não manter a senha viva
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    del data
    return out


def minimize_text(text: str) -> str:
    for rx in SENSITIVE:
        text = rx.sub(MASK, text)
    return text.strip()


def read_chats(db: Path) -> list[dict]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)        # somente leitura
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute("""
            SELECT s.Z_PK AS pk, s.ZCONTACTJID AS jid, s.ZPARTNERNAME AS name,
                   count(m.Z_PK) AS total, max(m.ZMESSAGEDATE) AS last
            FROM ZWACHATSESSION s LEFT JOIN ZWAMESSAGE m ON m.ZCHATSESSION = s.Z_PK
            GROUP BY s.Z_PK ORDER BY last DESC""").fetchall()
    finally:
        con.close()
    chats = []
    for r in rows:
        m = INDIVIDUAL.match(r["jid"] or "")
        if not m:                                  # grupos (@g.us), status, canais, broadcast
            continue
        chats.append({"pk": r["pk"], "wa_id": m.group(1), "name": r["name"] or "",
                      "total": r["total"], "last": int(APPLE_EPOCH + r["last"]) if r["last"] else None})
    return chats


def read_messages(db: Path, pk: int, since: int, stats: dict) -> list[dict]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute("""SELECT ZSTANZAID AS sid, ZISFROMME AS me, ZMESSAGEDATE AS d,
                                     ZTEXT AS text, ZMESSAGETYPE AS type
                              FROM ZWAMESSAGE WHERE ZCHATSESSION = ? ORDER BY ZMESSAGEDATE""", (pk,)).fetchall()
    finally:
        con.close()
    out, seen_ids, seen_hash = [], set(), set()
    for r in rows:
        ts = int(APPLE_EPOCH + (r["d"] or 0))
        if r["type"] != TEXT_TYPE or not (r["text"] or "").strip():
            stats["dropped_non_text"] += 1
            continue
        if ts < since:
            stats["dropped_old"] += 1
            continue
        text = minimize_text(r["text"])[:4096]
        digest = hashlib.sha256(f"{r['me']}|{ts}|{text}".encode()).hexdigest()
        sid = r["sid"] or digest[:32]
        if sid in seen_ids or digest in seen_hash:
            stats["duplicates"] += 1
            continue
        seen_ids.add(sid)
        seen_hash.add(digest)
        out.append({"id": "ios:" + sid, "ts": ts, "from_me": bool(r["me"]), "text": text})
    return out


def mask_phone(wa_id: str) -> str:
    return "+" + wa_id[:2] + " •••• " + wa_id[-4:]


def choose(chats: list[dict], spec: str | None) -> list[dict]:
    for i, c in enumerate(chats, 1):
        last = time.strftime("%d/%m/%Y", time.localtime(c["last"])) if c["last"] else "—"
        print(f"{i:4d}. {mask_phone(c['wa_id'])}  {c['name'][:30]:30s}  {c['total']:6d} msgs  última {last}")
    if spec is None:
        spec = input("\nNúmeros das conversas COMERCIAIS a exportar (ex.: 1,3,7-9; vazio cancela): ")
    picked = set()
    for part in filter(None, (p.strip() for p in spec.split(","))):
        a, _, b = part.partition("-")
        if not (a.isdigit() and (not b or b.isdigit())):
            sys.exit("Seleção inválida: " + part)
        picked.update(range(int(a), int(b or a) + 1))
    return [c for i, c in enumerate(chats, 1) if i in picked]


def export(db: Path, selected: list[dict], days: int, keep_names: bool) -> dict:
    since = int(time.time()) - days * 86400
    stats = {"dropped_non_text": 0, "dropped_old": 0, "duplicates": 0}
    chats = []
    for c in selected:
        msgs = read_messages(db, c["pk"], since, stats)
        if msgs:
            chat = {"wa_id": c["wa_id"], "messages": msgs}
            if keep_names and c["name"]:
                chat["display_name"] = c["name"][:80]
            chats.append(chat)
    return {"format": FORMAT, "generated_at": int(time.time()), "source": "ios-backup",
            "window_days": days, "selection": "manual", "chats": chats, "stats": stats,
            "minimization": ["text_only", "individual_chats_only", "numbers_masked",
                             "names_kept" if keep_names else "names_removed"]}


def write_private(path: Path, payload: dict, backup: Path | None) -> None:
    path = path.resolve()
    if backup is not None and backup.resolve() in path.parents:
        sys.exit("Recuso gravar dentro da pasta do backup (ela é somente leitura).")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)
    if os.name != "nt":
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Extrator local do histórico do WhatsApp (backup do iPhone).")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--backup", type=Path, help="pasta do backup (contém Manifest.plist)")
    src.add_argument("--chatstorage", type=Path, help="ChatStorage.sqlite já extraído (testes)")
    src.add_argument("--listar-backups", action="store_true")
    ap.add_argument("--saida", type=Path, help="arquivo JSON de saída")
    ap.add_argument("--dias", type=int, default=180, help="janela em dias (padrão 180)")
    ap.add_argument("--selecao", help="seleção não interativa, ex.: 1,3,5-7")
    ap.add_argument("--manter-nomes", action="store_true", help="incluir o nome salvo do contato")
    a = ap.parse_args(argv)
    if a.listar_backups:
        for p in list_backups():
            print(p)
        return 0
    if not a.saida or not 1 <= a.dias <= 3650:
        ap.error("--saida é obrigatório e --dias entre 1 e 3650")
    workdir = Path(tempfile.mkdtemp(prefix="wa-extract-"))
    os.chmod(workdir, 0o700)
    try:
        db = decrypt_chatstorage(a.backup, workdir) if a.backup else a.chatstorage
        chats = read_chats(db)
        if not chats:
            print("Nenhuma conversa individual encontrada.")
            return 1
        selected = choose(chats, a.selecao)
        if not selected:
            print("Nada selecionado; nada exportado.")
            return 1
        payload = export(db, selected, a.dias, a.manter_nomes)
        write_private(a.saida, payload, a.backup)
        n = sum(len(c["messages"]) for c in payload["chats"])
        print(f"Exportadas {len(payload['chats'])} conversa(s), {n} mensagem(ns) → {a.saida}")
        print("Descartadas: " + ", ".join(f"{k}={v}" for k, v in payload["stats"].items()))
        return 0
    finally:
        for f in workdir.glob("*"):
            _wipe(f)
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
