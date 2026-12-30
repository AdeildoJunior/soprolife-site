#!/usr/bin/env python3
"""Confere se o site contém só o que pode ser público. Não mostra o valor encontrado, só o lugar.

Uso: verificar-site.py [pasta]. Regras gerais, sem nenhum dado de cadastro.
"""
import os
import re
import sys

PASTAS = {
    "assets", "conheca", "consulta-pneumologista-rio-de-janeiro", "espirometria",
    "espirometria-barra-da-tijuca", "espirometria-domiciliar-rio-de-janeiro",
    "espirometria-ipanema", "espirometria-rio-de-janeiro",
    "espirometria-zona-norte-rio-de-janeiro", "exclusao-de-dados", "funil", "img",
    "links", "politica-de-privacidade", "resultados", "servicos", "telemedicina", "verificar",
}
TIPOS = {
    "html", "css", "js", "png", "jpg", "jpeg", "webp", "svg", "ico", "webmanifest",
    "xml", "txt", "ttf", "woff2",
}
BINARIOS = {"png", "jpg", "jpeg", "webp", "ico", "ttf", "woff2"}
SOLTOS = {
    "CNAME", ".nojekyll", ".gitignore", ".github/workflows/publicar.yml",
    ".github/verificar-site.py",
}
TELEFONES = {"21998901775", "21999999999"}  # comercial e exemplo do formulário
EMAILS = {"contato@soprolife.com.br"}

COD_INTERNO = re.compile(r"\b(?:ESP|LAU|PES)-?\d{6}\b", re.I)
COD_LAUDO = re.compile(r"\b(?=[A-Z]*\d)(?=\d*[A-Z])[A-HJKMNP-Z2-9]{12}\b")
CPF = re.compile(r"(?<![\d.])(?:\d{3}\.\d{3}\.\d{3}-\d{2}|\d{11})(?![\d.])")
FONE = re.compile(r"(?<![\d.])(?:\+?55[ -]?)?\(?([1-9]\d)\)?[ -]?(9\d{4}|[2-5]\d{3})[ -]?(\d{4})(?![\d.])")
EMAIL = re.compile(r"[\w.+-]+@(?:[\w-]+\.)+[A-Za-z]{2,}\b")


def cpf_valido(d):
    if len(set(d)) == 1:
        return False
    for n in (9, 10):
        if sum(int(d[i]) * (n + 1 - i) for i in range(n)) * 10 % 11 % 10 != int(d[n]):
            return False
    return True


def ver_linha(s):
    r = set()
    if COD_INTERNO.search(s):
        r.add("código interno")
    if COD_LAUDO.search(s):
        r.add("possível código de laudo")
    if any(m.lower() not in EMAILS for m in EMAIL.findall(s)):
        r.add("e-mail fora da lista")
    for m in CPF.finditer(s):
        d = re.sub(r"\D", "", m.group())
        if cpf_valido(d) and d not in TELEFONES:
            r.add("número no formato de CPF")
    for m in FONE.finditer(s):
        if "".join(m.groups()) not in TELEFONES:
            r.add("telefone fora da lista")
    return r


def conferir(raiz):
    erros = []
    for pasta, dirs, arqs in os.walk(raiz):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        for a in sorted(arqs):
            f = os.path.join(pasta, a)
            c = os.path.relpath(f, raiz)
            if c == ".git":
                continue
            ext = a.rsplit(".", 1)[-1].lower() if "." in a else ""
            fora = "/" in c and c.split("/")[0] not in PASTAS
            if os.path.islink(f) or (c not in SOLTOS and (ext not in TIPOS or fora)) or ver_linha(c):
                erros.append((c, 0, "arquivo fora do que o site pode ter"))
                continue
            if ext in BINARIOS or c == ".github/verificar-site.py":
                continue
            with open(f, encoding="utf-8", errors="replace") as t:
                for n, linha in enumerate(t, 1):
                    erros += [(c, n, e) for e in sorted(ver_linha(linha))]
    return erros


if __name__ == "__main__":
    achados = conferir(sys.argv[1] if len(sys.argv) > 1 else ".")
    for i, (c, n, e) in enumerate(achados, 1):
        print(f"{c}, linha {n}: {e}" if n else f"item {i}: {e}")
    print("Site reprovado." if achados else "Site aprovado.")
    sys.exit(bool(achados))
