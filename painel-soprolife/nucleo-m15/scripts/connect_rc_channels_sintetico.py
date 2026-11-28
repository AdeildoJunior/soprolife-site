"""CONNECT-RC-02 — abre (ou fecha) os controles de canal das contas SINTÉTICAS da demonstração.

Com `M15_CONNECT_RC_CONTROLS=true`, conta sem linha em `connect_channel_controls` conta como
PAUSADA (fail-closed). A demo abre todas as contas simuladas registradas no motor (WhatsApp
simulado e Cloud simulada, Instagram e chat do laboratório) com o modo pedido. Só fora de prod.

    python scripts/connect_rc_channels_sintetico.py [active|inbound_only|paused]
"""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app.config import get_settings  # noqa: E402
from app.connect.channel_controls import ChannelControls  # noqa: E402
from app.connect.worker import make_engine  # noqa: E402
from app.db import get_sessionmaker  # noqa: E402


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "active"
    s = get_settings()
    if s.env == "prod" or not s.connect_rc_controls:
        print("recusado: exige M15_CONNECT_RC_CONTROLS=true fora de prod", file=sys.stderr)
        return 2
    _, bind = make_engine(s)
    with get_sessionmaker()() as db:
        engine = bind(db)
        control = ChannelControls(db.get_bind(), s.connect_identity_key.get_secret_value().encode())
        n = 0
        for account in engine.accounts.values():
            control.set_mode(db, account, mode)
            n += 1
        db.commit()
    print(f"controles de canal: {n} contas sintéticas em '{mode}'")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
