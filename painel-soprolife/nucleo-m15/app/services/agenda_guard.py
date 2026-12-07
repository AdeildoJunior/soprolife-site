"""CONNECT-07-B — guarda ÚNICA de agenda (canônica e Connect).

Todo caminho que CRIA ou MOVE uma reserva pendente passa por aqui:
funil (`AGENDADO`/`REMARCADO`), cadastro e edição de espirometria,
atendimento composto, criação de exame EEG e mudança de status EEG para
`agendado` — e, por delegação, a aplicação comercial do Connect (07-A), que
chama essas mesmas operações canônicas.

Regra (evita duplicata SEM impedir agendamento legítimo):
- trava a AGENDA DA PESSOA (`SELECT … FOR UPDATE` na linha de `people`), sempre
  ANTES do lead/exame — a mesma ordem em todos os caminhos, sem impasse;
- espirometria: recusa uma SEGUNDA reserva PENDENTE da mesma pessoa no MESMO
  DIA (a própria reserva, ao remarcar, não conta);
- EEG: recusa uma segunda reserva pendente da mesma pessoa no MESMO HORÁRIO;
- não bloqueia: outra pessoa no mesmo dia (não há limite de vagas aqui), a
  mesma pessoa em outro dia/horário, espirometria e EEG no mesmo dia, reserva
  cancelada/não comparecida, nem o registro da REALIZAÇÃO (status realizado,
  que reaproveita a reserva por `reuse_scheduled`).
Em SQLite a trava é inócua (escritas já serializadas); a checagem vale igual.

SECURITY-01 — ORDEM ÚNICA DE TRAVAS (todo caminho de agenda, canônico ou Connect):

    1. conversa do Connect (`connect_conversations`, só no Connect)
    2. pessoa (`people`, `lock_person`)
    3. lead (`leads`, `lead_for_update`)
    4. exames (`spirometry_exams` / `eeg_exams`)
    5. sequência de códigos públicos (`code_sequences`) — SEMPRE por último

A sequência é global e quente: quem a trava antes da pessoa inverte a ordem de quem trava a
pessoa e depois aloca código (o funil), e o PostgreSQL aborta um dos dois por impasse. Por isso
o código público do exame novo é alocado no FIM, depois da guarda e do reaproveitamento.
O envio do Connect (portão de transporte) trava conversa → pessoa FOR SHARE, na mesma ordem.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import select

LOCK_ORDER = ("connect_conversations", "people", "leads", "exams", "code_sequences")
SPIRO_PENDING = ("Agendado", "Aguardando", "Remarcado")
MESSAGE_DAY = "Já existe reserva pendente desse paciente nessa data."
MESSAGE_TIME = "Já existe reserva pendente desse paciente nesse horário."


def lock_person(db, person_id: str | None) -> None:
    if not person_id:
        return
    from ..models import Person
    db.execute(select(Person.id).where(Person.id == person_id).with_for_update()).first()


# LIFE-SPIROMETRY-MULTI-EXAM-01 — duas reservas do mesmo dia só coexistem
# quando AMBAS declaram posições distintas e concretas (ex.: sentada e
# deitada). Sem posição, a regra antiga vale: segunda reserva é duplicata.
_POSICOES_DISTINGUEM = ("sentada", "decubito_dorsal", "em_pe", "outra")


def spirometry_conflict(db, person_id: str, day: date, exclude_id: str | None = None,
                        posicao: str | None = None) -> bool:
    from ..models import SpirometryExam as E
    q = select(E.id).where(E.person_id == person_id, E.data_exame == day, E.status.in_(SPIRO_PENDING))
    if exclude_id:
        q = q.where(E.id != exclude_id)
    if posicao in _POSICOES_DISTINGUEM:
        q = q.where((E.posicao_realizacao.is_(None))
                    | (E.posicao_realizacao.notin_(_POSICOES_DISTINGUEM))
                    | (E.posicao_realizacao == posicao))
    return db.scalar(q.limit(1)) is not None


def guard_spirometry(db, person_id: str | None, day: date | None, status: str | None, exclude_id: str | None,
                     fail, posicao: str | None = None) -> None:
    """`fail(mensagem, status)` é o formato de erro de quem chama (cada router tem o seu)."""
    if not person_id or day is None or status not in SPIRO_PENDING:
        return
    lock_person(db, person_id)
    if spirometry_conflict(db, person_id, day, exclude_id, posicao):
        fail(MESSAGE_DAY, 409)


def eeg_conflict(db, person_id: str, when: datetime, exclude_id: str | None = None) -> bool:
    from ..models import EegEnrollment, EegExam
    from . import eeg_flow
    q = (select(EegExam.id).join(EegEnrollment, EegEnrollment.id == EegExam.enrollment_id)
         .where(EegEnrollment.person_id == person_id, EegExam.agendado_para == when,
                EegExam.status.in_((eeg_flow.AGENDADO, eeg_flow.CONFIRMADO))))
    if exclude_id:
        q = q.where(EegExam.id != exclude_id)
    return db.scalar(q.limit(1)) is not None


def guard_eeg(db, person_id: str | None, when: datetime | None, exclude_id: str | None, fail) -> None:
    if not person_id or when is None:
        return
    lock_person(db, person_id)
    if eeg_conflict(db, person_id, when, exclude_id):
        fail(MESSAGE_TIME, 409)
