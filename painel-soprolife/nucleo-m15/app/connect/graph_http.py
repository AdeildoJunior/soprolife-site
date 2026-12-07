"""CONNECT-03-B — cliente HTTP oficial da Graph API (DESLIGADO por padrão).

Só é montado quando a etapa de ativação autorizada permite transporte real
(`activation.AUTHORIZED_UP_TO` ≥ `meta_test_number`) E a configuração pede
`M15_CONNECT_CLOUD_TRANSPORT=graph_http`. Neste build a etapa autorizada é
`simulated`, então este cliente não é usado fora dos testes — que o exercitam
com `httpx.MockTransport` (sem rede).

Garantias:

- destino fixo `https://graph.facebook.com`, caminho validado
  (`/vNN.0/<phone_number_id>/messages`), TLS verificado, sem redirecionamento,
  sem proxy do ambiente (`trust_env=False`) e sem retry automático (`retries=0`):
  quem decide repetir é o outbox, sabendo se o pedido saiu ou não;
- prazo total cancelável de 10 s, adicional aos limites por fase;
- erro de CONEXÃO (o pedido não foi escrito) ⇒ `TransportNotSent` (pode
  tentar de novo); qualquer falha DEPOIS de começar a escrever (timeout de
  escrita/leitura, conexão caída, protocolo) ⇒ `TransportUncertain` (não se
  sabe se a Meta aceitou: decisão humana ou webhook);
- resposta limitada a 256 KiB; corpo maior ⇒ incerto;
- o token só existe no cabeçalho `Authorization` do pedido: nunca em URL,
  exceção, `repr`, log ou resposta. Exceções do httpx não são encadeadas
  (`from None`) para não carregar o pedido no traceback.
"""
from __future__ import annotations

import asyncio
import json
import re
from time import monotonic

from .cloud_api import TOTAL_TIMEOUT_S, GraphResponse, TransportNotSent, TransportUncertain
from .send_guard import HEARTBEAT_S, SendGuardLost, require_send_lock

GRAPH_BASE = "https://graph.facebook.com"
MAX_RESPONSE = 256 * 1024
_PATH = re.compile(r"^/v[0-9]{2}\.0/[0-9]{1,40}/messages$")
USER_AGENT = "soprolife-connect/1"


class HttpGraphTransport:
    simulated = False

    def __init__(self, *, transport=None, connect: float = 3.0, write: float = 5.0, read: float = 10.0,
                 pool: float = 2.0, total: float = TOTAL_TIMEOUT_S, stage: str = "meta_test_number"):
        import httpx
        self._mock = isinstance(transport, httpx.MockTransport)
        if not self._mock:
            from app.config import get_settings
            from .activation import assert_stage
            if stage == "instagram_homologation":           # CLOSURE-01: trava própria do canal
                from .meta_channels import assert_channel_stage
                assert_channel_stage("instagram", "homologation", env=get_settings().env)
            elif stage not in ("meta_test_number", "official_homologation_1775"):
                raise ValueError("graph_transport_stage_invalid")
            else:
                assert_stage(stage, env=get_settings().env)
        if not 0 < total <= TOTAL_TIMEOUT_S:
            raise ValueError("graph_total_timeout_invalid")
        self._httpx = httpx
        self._transport = transport
        self.total = total
        self.timeout = httpx.Timeout(connect=connect, write=write, read=read, pool=pool)

    def __repr__(self) -> str:
        return "HttpGraphTransport(base=graph.facebook.com)"

    def post_json(self, path: str, payload: dict, *, token: str, timeout=None) -> GraphResponse:
        if not isinstance(path, str) or not _PATH.fullmatch(path):
            raise ValueError("graph_path_invalid")
        if not isinstance(token, str) or not token or not token.isascii() or not token.isprintable() or " " in token:
            raise TransportNotSent("graph_token_invalid")
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(self._post(path, body, token))
        finally:
            # Cancelled DNS may still finish in an OS resolver thread. Closing the
            # loop without joining its executor prevents DNS from extending the deadline.
            loop.close()

    async def _post(self, path: str, body: bytes, token: str) -> GraphResponse:
        httpx = self._httpx
        body_started = False
        deadline = monotonic() + self.total

        async def guarded_body():
            # O último controle acontece ao entregar o corpo ao transporte, após conectar.
            nonlocal body_started
            require_send_lock(deadline=deadline, required=not self._mock)
            if monotonic() >= deadline:
                raise TimeoutError
            body_started = True
            yield body

        async def request(client):
            async with client.stream("POST", path, content=guarded_body(), headers={
                    "Authorization": "Bearer " + token, "Content-Type": "application/json",
                    "Content-Length": str(len(body)), "Accept-Encoding": "identity"}) as response:
                raw = bytearray()
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise TransportUncertain("graph_response_encoding")
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) > MAX_RESPONSE:
                        raise TransportUncertain("graph_response_too_large")
                headers = {"retry-after": response.headers.get("retry-after", "")}
                try:
                    parsed = json.loads(raw) if raw else None
                except (ValueError, UnicodeDecodeError, RecursionError):
                    parsed = None
                return GraphResponse(response.status_code, parsed if isinstance(parsed, dict) else None,
                                     {key: value for key, value in headers.items() if value})

        async def watch_lock():
            while True:
                await asyncio.sleep(HEARTBEAT_S)
                require_send_lock(deadline=deadline, required=not self._mock)

        try:
            async with asyncio.timeout(self.total):
                require_send_lock(deadline=deadline, required=not self._mock)
                async with httpx.AsyncClient(
                    base_url=GRAPH_BASE, timeout=self.timeout, follow_redirects=False, trust_env=False, verify=True,
                    transport=self._transport or httpx.AsyncHTTPTransport(retries=0, verify=True),
                    headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                ) as client:
                    pending = asyncio.create_task(request(client))
                    guard = asyncio.create_task(watch_lock())
                    try:
                        done, _ = await asyncio.wait((pending, guard), return_when=asyncio.FIRST_COMPLETED)
                        if guard in done:
                            guard.result()
                        if monotonic() >= deadline:
                            raise TimeoutError
                        return pending.result()
                    finally:
                        for task in (pending, guard):
                            task.cancel()
                        await asyncio.gather(pending, guard, return_exceptions=True)
        except SendGuardLost:
            if body_started:
                reason = "graph_total_timeout" if monotonic() >= deadline else "send_guard_lost"
                raise TransportUncertain(reason) from None
            raise                          # o motor pode repetir porque nenhum corpo saiu
        except TimeoutError:
            if body_started:
                raise TransportUncertain("graph_total_timeout") from None
            raise TransportNotSent("graph_total_timeout_before_send") from None
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol):
            if not body_started:
                raise TransportNotSent("graph_connect_failed") from None
            # MockTransport consome o corpo antes de simular o erro de conexão.
            if self._mock:
                raise TransportNotSent("graph_connect_failed") from None
            raise TransportUncertain("graph_transport_error") from None
        except httpx.HTTPError:
            raise TransportUncertain("graph_transport_error") from None
