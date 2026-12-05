"""Liveness of the PostgreSQL transactions authorizing one outbound attempt."""

from contextlib import contextmanager
from contextvars import ContextVar
from selectors import EVENT_READ, EVENT_WRITE, DefaultSelector
from time import monotonic

from psycopg.pq import ExecStatus, TransactionStatus

PROBE_TIMEOUT_S = 0.25
HEARTBEAT_S = 0.25
_connections = ContextVar("connect_send_connections", default=())


class SendGuardLost(Exception):
    """The authorization cannot be proven on its original connection."""


@contextmanager
def hold(connection):
    current = _connections.get()
    token = _connections.set(current if connection in current else (*current, connection))
    try:
        yield
    finally:
        _connections.reset(token)


def require_send_lock(*, deadline=None, required=False):
    """Probe the original transactions, without reconnecting or waiting on SQL locks."""
    probe_deadline = monotonic() + PROBE_TIMEOUT_S
    deadline = probe_deadline if deadline is None else min(deadline, probe_deadline)
    connections = _connections.get()
    if required and not connections:
        raise SendGuardLost
    for connection in connections:
        try:
            if connection.closed or connection.invalidated or not connection.in_transaction():
                raise SendGuardLost
            pg = connection.connection.driver_connection.pgconn
            if (not pg.nonblocking or monotonic() >= deadline
                    or pg.transaction_status != TransactionStatus.INTRANS):
                raise SendGuardLost
            pg.send_query(b"SELECT 1")
            while pg.flush():
                _ready(pg.socket, deadline, writing=True)
            result = _result(pg, deadline)
            if (result is None or result.status != ExecStatus.TUPLES_OK
                    or _result(pg, deadline) is not None or pg.transaction_status != TransactionStatus.INTRANS):
                raise SendGuardLost
        except Exception:
            if not connection.closed and not connection.invalidated:
                connection.invalidate()
            raise SendGuardLost from None


def _ready(socket, deadline, *, writing=False):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise SendGuardLost
    with DefaultSelector() as selector:
        selector.register(socket, EVENT_WRITE if writing else EVENT_READ)
        if not selector.select(remaining):
            raise SendGuardLost


def _result(pg, deadline):
    while pg.is_busy():
        _ready(pg.socket, deadline)
        pg.consume_input()
    return pg.get_result()
