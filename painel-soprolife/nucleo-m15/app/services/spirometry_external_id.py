"""LIFE-SPIROMETRY-MULTI-EXAM-01 — identificador externo do equipamento.

O caso (07/12/2026): duas espirometrias legítimas da mesma paciente no mesmo
dia (sentada e deitada). O app do MIR funde exames pelo identificador do
paciente, então o operador registrou um com o CPF verdadeiro e o outro com o
mesmo CPF seguido de um traço ("123.456.789-09-").

Regras:

* o CPF CADASTRAL continua sendo o de `people.cpf`, verdadeiro e validado
  pela função canônica (`services/cpf.py`) — nada aqui o relaxa;
* o identificador do equipamento é preservado como veio
  (`SpirometryExam.identificador_externo_original`);
* "CPF válido + traço(s) no fim" é reconhecido como ALTERNATIVO do mesmo CPF,
  mas a associação exige confirmação humana — nunca é automática;
* CPF que diverge do cadastro bloqueia; CPF que pertence a OUTRA pessoa
  cadastrada bloqueia sem confirmação possível;
* nada aqui cria pessoa.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select

from .cpf import cpf_valido, mascarar_cpf

# Base: CPF com ou sem máscara. Sufixo: um ou mais traços no fim — e só isso.
_PADRAO = re.compile(r"^(\d{3}\.?\d{3}\.?\d{3}-?\d{2})(-+)?$")

CONFERE = "confere"
CONFIRMACAO_NECESSARIA = "confirmacao_necessaria"
DIVERGENTE = "divergente"
DE_OUTRA_PESSOA = "de_outra_pessoa"


@dataclass(frozen=True)
class IdentificadorExterno:
    original: str
    # 'cpf' | 'cpf_com_traco' | 'outro'
    tipo: str
    cpf: str | None  # 11 dígitos, só quando a base é um CPF VÁLIDO

    @property
    def cpf_mascarado(self) -> str | None:
        return mascarar_cpf(self.cpf) if self.cpf else None


def analisar(valor: str | None) -> IdentificadorExterno | None:
    if valor is None:
        return None
    comparavel = valor.strip()
    if not comparavel:
        return None
    m = _PADRAO.fullmatch(comparavel)
    if m:
        digitos = re.sub(r"\D", "", m.group(1))
        if cpf_valido(digitos):
            return IdentificadorExterno(
                valor, "cpf_com_traco" if m.group(2) else "cpf", digitos
            )
    # Qualquer outra coisa (inclusive CPF com dígito verificador errado):
    # preservado, mas sem associação automática.
    return IdentificadorExterno(valor, "outro", None)


def avaliar_vinculo(db, person, ident: IdentificadorExterno) -> dict:
    """Situação do vínculo identificador ↔ pessoa escolhida. Nunca grava."""

    from ..models import Person

    if ident.cpf:
        dono = db.scalar(select(Person).where(Person.cpf == ident.cpf))
        if dono is not None and dono.id != person.id:
            return {
                "situacao": DE_OUTRA_PESSOA,
                "mensagem": (
                    "O CPF do identificador pertence a outro paciente "
                    "cadastrado. A associação foi bloqueada."
                ),
            }
        if person.cpf and person.cpf != ident.cpf:
            return {
                "situacao": DIVERGENTE,
                "mensagem": (
                    "O CPF do identificador diverge do CPF do cadastro. "
                    "Confira o PDF e o paciente selecionado. Se houver erro no CPF cadastrado, use a correção cadastral antes de lançar."
                ),
            }
        if person.cpf == ident.cpf and ident.tipo == "cpf":
            return {"situacao": CONFERE, "mensagem": None}
        if person.cpf == ident.cpf:
            return {
                "situacao": CONFIRMACAO_NECESSARIA,
                "mensagem": (
                    "Identificador alternativo do mesmo CPF (traço adicional, "
                    "usado no equipamento para separar exames). Confirme que "
                    "é a mesma paciente."
                ),
            }
        return {
            "situacao": CONFIRMACAO_NECESSARIA,
            "mensagem": (
                "O cadastro não tem CPF. Confirme que o identificador é desta "
                "pessoa; o CPF cadastral não é preenchido automaticamente."
            ),
        }
    return {
        "situacao": CONFIRMACAO_NECESSARIA,
        "mensagem": "Identificador não é um CPF válido. Confirme a identidade.",
    }


def exigir_vinculo(db, person, valor: str | None, confirmado: bool, fail) -> str | None:
    """Valida antes de gravar. Devolve o original a preservar (ou None).

    `fail(codigo, mensagem, status)` é o formato de erro do router chamador.
    """

    ident = analisar(valor)
    if ident is None:
        return None
    vinculo = avaliar_vinculo(db, person, ident)
    situacao = vinculo["situacao"]
    if situacao == DE_OUTRA_PESSOA:
        fail("identificador_de_outra_pessoa", vinculo["mensagem"], 409)
    if situacao == DIVERGENTE:
        fail("identidade_divergente", vinculo["mensagem"], 409)
    if situacao == CONFIRMACAO_NECESSARIA and not confirmado:
        fail("confirmacao_vinculo_necessaria", vinculo["mensagem"], 409)
    return ident.original
