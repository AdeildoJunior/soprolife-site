#!/usr/bin/env python3
"""Testes unitários do proxy M15, sem abrir portas nem acessar rede."""

import contextlib
import email.message
import importlib.util
import io
import json
import os
import socket
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock


SCRIPT_DIR = Path(__file__).resolve().parent
SERVER_PATH = SCRIPT_DIR / "command-center-local-server.py"
SPEC = importlib.util.spec_from_file_location("command_center_local_server", SERVER_PATH)
server = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(server)


class FakeResponse:
    def __init__(self, status=200, body=b'{"status":"ok"}', headers=None):
        self.status = status
        self._body = body
        self._headers = {k.lower(): v for k, v in (headers or {
            "Content-Type": "application/json",
            "X-Request-ID": "api-rid-1",
        }).items()}

    def read(self, size=-1):
        return self._body if size < 0 else self._body[:size]

    def getheader(self, name, default=None):
        return self._headers.get(name.lower(), default)


class FakeSocket:
    def __init__(self):
        self.timeout = None

    def settimeout(self, value):
        self.timeout = value


class FakeConnection:
    response = FakeResponse()
    connect_error = None
    instances = []

    def __init__(self, host, port, timeout):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock = FakeSocket()
        self.request_args = None
        type(self).instances.append(self)

    def connect(self):
        if type(self).connect_error:
            raise type(self).connect_error

    def request(self, method, target, body=None, headers=None):
        self.request_args = (method, target, body, dict(headers or {}))

    def getresponse(self):
        return type(self).response

    def close(self):
        pass


class Harness(server._Handler):
    def __init__(self, path, headers=None, body=b""):
        self.path = path
        self.command = "GET"
        self.directory = os.getcwd()
        self.headers = email.message.Message()
        for name, value in (headers or {}).items():
            self.headers[name] = value
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.statuses = []
        self.output_headers = []

    def send_response(self, code, message=None):
        self.statuses.append(code)

    def send_header(self, name, value):
        self.output_headers.append((name, value))

    def end_headers(self):
        pass

    def send_error(self, code, message=None, explain=None):
        self.statuses.append(code)

    @property
    def response_headers(self):
        return {name.lower(): value for name, value in self.output_headers}


class ProxyM15Tests(unittest.TestCase):
    def setUp(self):
        FakeConnection.response = FakeResponse()
        FakeConnection.connect_error = None
        FakeConnection.instances = []
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        os.environ.pop("SOPROLIFE_M15_UPSTREAM", None)

    def tearDown(self):
        self.env.stop()

    def run_m15(self, method="GET", path="/painel-soprolife/api/m15/health",
                headers=None, body=b""):
        headers = dict(headers or {})
        if body and "Content-Length" not in headers:
            headers["Content-Length"] = str(len(body))
        handler = Harness(path, headers, body)
        handler.command = method
        with mock.patch.object(server.http.client, "HTTPConnection", FakeConnection):
            getattr(handler, "do_" + method)()
        return handler

    def test_health_get_e_traducao_fixa(self):
        handler = self.run_m15(path="/painel-soprolife/api/m15/health?probe=1")
        self.assertEqual(handler.statuses[-1], 200)
        conn = FakeConnection.instances[-1]
        self.assertEqual((conn.host, conn.port), ("127.0.0.1", 8015))
        self.assertEqual(conn.request_args[:2], ("GET", "/api/v1/health?probe=1"))
        self.assertEqual(json.loads(handler.wfile.getvalue()), {"status": "ok"})

    def test_cancelamento_do_cliente_nao_vira_falha_upstream(self):
        for exception in (BrokenPipeError, ConnectionResetError):
            for phase in ("headers", "body"):
                with self.subTest(exception=exception, phase=phase):
                    handler = Harness("/painel-soprolife/api/m15/health")
                    if phase == "headers":
                        handler.end_headers = mock.Mock(side_effect=exception())
                    else:
                        handler.wfile.write = mock.Mock(side_effect=exception())
                    with mock.patch.object(server.http.client, "HTTPConnection", FakeConnection), \
                            mock.patch.object(handler, "_m15_log") as log:
                        handler.do_GET()
                    self.assertEqual(handler.statuses, [200])
                    self.assertTrue(handler.close_connection)
                    self.assertEqual(log.call_args.args[1], 499)

    def test_cliente_desconectado_durante_resposta_de_erro(self):
        handler = Harness("/painel-soprolife/api/m15/health")
        handler.wfile.write = mock.Mock(side_effect=BrokenPipeError())
        FakeConnection.connect_error = ConnectionRefusedError()
        with mock.patch.object(server.http.client, "HTTPConnection", FakeConnection), \
                mock.patch.object(handler, "_m15_log") as log:
            handler.do_GET()
        self.assertEqual(handler.statuses, [502])
        self.assertTrue(handler.close_connection)
        self.assertEqual(log.call_args.args[1], 502)

    def test_get_autorizado_e_allowlist_de_headers(self):
        handler = self.run_m15(headers={
            "Authorization": "Bearer token-sintetico",
            "Accept": "application/json",
            "Cookie": "sessao=nao-encaminhar",
            "Host": "cliente.example",
            "Connection": "keep-alive",
            "Proxy-Authorization": "nao",
            "X-Outro": "nao",
        })
        self.assertEqual(handler.statuses[-1], 200)
        forwarded = FakeConnection.instances[-1].request_args[3]
        self.assertEqual(forwarded["Authorization"], "Bearer token-sintetico")
        self.assertEqual(forwarded["Accept"], "application/json")
        for forbidden in ("Cookie", "Host", "Connection", "Proxy-Authorization", "X-Outro"):
            self.assertNotIn(forbidden, forwarded)

    def test_post_json_preserva_idempotencia_e_request_id(self):
        body = b'{"q":"Pessoa Sintetica"}'
        handler = self.run_m15(
            "POST", "/painel-soprolife/api/m15/pessoas/busca",
            {
                "Content-Type": "application/json",
                "Idempotency-Key": "idem-001",
                "X-Request-ID": "req-001",
            }, body,
        )
        self.assertEqual(handler.statuses[-1], 200)
        method, target, sent_body, sent_headers = FakeConnection.instances[-1].request_args
        self.assertEqual((method, target, sent_body),
                         ("POST", "/api/v1/pessoas/busca", body))
        self.assertEqual(sent_headers["Idempotency-Key"], "idem-001")
        self.assertEqual(sent_headers["X-Request-ID"], "req-001")
        self.assertEqual(handler.response_headers["x-request-id"], "api-rid-1")

    def test_patch_e_metodo_proibido(self):
        self.assertEqual(self.run_m15(
            "PATCH", "/painel-soprolife/api/m15/leads/LEA-000001",
            {"Content-Type": "application/json"}, b'{"etapa":"novo"}',
        ).statuses[-1], 200)
        denied = self.run_m15("PUT", "/painel-soprolife/api/m15/health")
        self.assertEqual(denied.statuses[-1], 405)
        self.assertEqual(
            denied.response_headers["allow"], "GET, POST, PATCH, DELETE"
        )
        head = self.run_m15("HEAD", "/painel-soprolife/api/m15/health")
        self.assertEqual(head.statuses[-1], 405)

    def test_delete_atravessa_para_revogar_assinatura(self):
        """M25.4 — DELETE é necessário para revogar o ativo de assinatura.

        Sem ele o botão "Revogar" do painel recebia 405 do PRÓPRIO proxy,
        antes mesmo de a API decidir sobre a autorização. PUT continua
        bloqueado no teste acima: liberar um verbo não libera os outros.
        """

        resultado = self.run_m15(
            "DELETE",
            "/painel-soprolife/api/m15/laudos/admin/medicos/"
            "11111111-1111-1111-1111-111111111111/assinatura",
        )
        self.assertEqual(resultado.statuses[-1], 200)
        self.assertEqual(FakeConnection.instances[-1].request_args[0], "DELETE")

    def test_request_id_longo_nao_e_encaminhado(self):
        self.run_m15(headers={"X-Request-ID": "x" * 500})
        forwarded = FakeConnection.instances[-1].request_args[3]
        self.assertNotIn("X-Request-ID", forwarded)

    def test_cliente_nao_controla_upstream(self):
        self.run_m15(
            path="/painel-soprolife/api/m15/health?upstream=http://externo.example",
            headers={"X-Upstream": "http://externo.example"},
        )
        conn = FakeConnection.instances[-1]
        self.assertEqual((conn.host, conn.port), ("127.0.0.1", 8015))
        self.assertNotIn("X-Upstream", conn.request_args[3])

    def test_prefixo_incorreto_nao_e_proxiado(self):
        """Um prefixo parecido com o do M15 NUNCA vira chamada ao upstream.

        M25.23 — o POST continua 404. O GET passou a 401 porque o caminho fica
        sob /painel-soprolife/ e o gate é fail-closed: para quem não tem
        sessão, "não existe" e "não pode" respondem igual, e é assim que se
        evita usar 404/401 para mapear o que existe no servidor.
        """
        antes = len(FakeConnection.instances)

        handler = Harness("/painel-soprolife/api/m15-externo/health")
        handler.command = "POST"
        handler.do_POST()
        self.assertEqual(handler.statuses[-1], 404)

        handler = Harness("/painel-soprolife/api/m15-externo/health")
        with mock.patch.object(server, "_session_identity", return_value=None):
            handler.do_GET()
        self.assertEqual(handler.statuses[-1], 401)

        self.assertEqual(len(FakeConnection.instances), antes,
                         "prefixo incorreto não pode abrir conexão upstream")

    def test_arquivo_estatico_delegado_somente_com_sessao(self):
        """M25.23 — a entrega do painel passou a depender da sessão.

        Antes, `/painel-soprolife/index.html` ia direto para o servidor de
        arquivos, para qualquer um: era exatamente por isso que o conteúdo
        restrito chegava ao navegador antes do login.
        """
        # COM sessão administrativa: delega ao servidor de arquivos, como antes.
        handler = Harness("/painel-soprolife/index.html")
        with mock.patch.object(
            server, "_session_identity",
            return_value={"id": "u1", "papeis_efetivos": ["gestor"]},
        ):
            with mock.patch.object(
                server.http.server.SimpleHTTPRequestHandler, "do_GET", autospec=True
            ) as inherited:
                handler.do_GET()
        inherited.assert_called_once_with(handler)

        # SEM sessão: nunca delega — entrega a casca de login.
        handler = Harness("/painel-soprolife/index.html")
        with mock.patch.object(server, "_session_identity", return_value=None):
            with mock.patch.object(
                server.http.server.SimpleHTTPRequestHandler, "do_GET", autospec=True
            ) as inherited:
                # PosixPath não aceita patch de método na instância; troca-se o
                # objeto inteiro por um dublê com a mesma interface mínima.
                with mock.patch.object(
                    server, "_LOGIN_PAGE",
                    types.SimpleNamespace(read_bytes=lambda: b"<form id=loginForm>"),
                ):
                    handler.do_GET()
        inherited.assert_not_called()
        self.assertEqual(handler.statuses[-1], 200)
        self.assertEqual(handler.response_headers.get("cache-control"), "no-store")

    def test_dado_operacional_exige_sessao_administrativa(self):
        """Sem sessão 401; sessão só clínica 403; administrativa delega."""
        alvo = "/painel-soprolife/data/financeiro-summary.local.json"

        handler = Harness(alvo)
        with mock.patch.object(server, "_session_identity", return_value=None):
            handler.do_GET()
        self.assertEqual(handler.statuses[-1], 401)

        handler = Harness(alvo)
        with mock.patch.object(
            server, "_session_identity",
            return_value={"id": "u2", "papeis_efetivos": ["medico"]},
        ):
            handler.do_GET()
        self.assertEqual(handler.statuses[-1], 403)

        handler = Harness(alvo)
        with mock.patch.object(
            server, "_session_identity",
            return_value={"id": "u1", "papeis_efetivos": ["leitura"]},
        ):
            with mock.patch.object(
                server.http.server.SimpleHTTPRequestHandler, "do_GET", autospec=True
            ) as inherited:
                handler.do_GET()
        inherited.assert_called_once_with(handler)

    def test_fonte_privada_e_repositorio_nunca_saem(self):
        """404 mesmo com sessão administrativa: não é conteúdo web."""
        for alvo in (
            "/painel-soprolife/data-private/followup-pacientes.local.json",
            "/painel-soprolife/data-private/",
            "/.git/config",
            "/painel-soprolife/nucleo-m15/app/config.py",
            "/painel-soprolife/scripts/command-center-local-server.py",
        ):
            handler = Harness(alvo)
            with mock.patch.object(
                server, "_session_identity",
                return_value={"id": "u1", "papeis_efetivos": ["admin", "gestor"]},
            ):
                with mock.patch.object(
                    server.http.server.SimpleHTTPRequestHandler, "do_GET", autospec=True
                ) as inherited:
                    handler.do_GET()
            self.assertEqual(handler.statuses[-1], 404, alvo)
            inherited.assert_not_called()

    def test_listagem_de_diretorio_desativada(self):
        """Era a listagem que entregava o índice inteiro da fonte privada."""
        handler = Harness("/painel-soprolife/templates/")
        self.assertIsNone(handler.list_directory("/qualquer/caminho"))
        self.assertEqual(handler.statuses[-1], 404)

    def test_head_passa_pelo_mesmo_gate_do_get(self):
        """Sem isto, HEAD ainda confirmaria existência e tamanho dos arquivos."""
        handler = Harness("/painel-soprolife/data-private/leads.local.json")
        handler.command = "HEAD"
        with mock.patch.object(
            server.http.server.SimpleHTTPRequestHandler, "do_HEAD", autospec=True
        ) as inherited:
            handler.do_HEAD()
        self.assertEqual(handler.statuses[-1], 404)
        inherited.assert_not_called()

    def test_sessao_e_fail_closed_quando_a_api_nao_responde(self):
        """Backend fora do ar FECHA o painel — nunca abre."""
        with mock.patch.object(
            server.http.client, "HTTPConnection", side_effect=OSError("recusado")
        ):
            self.assertIsNone(
                server._session_identity("soprolife_m15_sessao=qualquer")
            )

    def test_sessao_sem_papel_resolvido_nao_vale(self):
        """Resposta degradada da API não pode virar acesso liberado."""
        casos = (
            (200, b'{"id":"u1"}'),                     # sem papéis
            (200, b'{"id":"u1","papeis_efetivos":[]}'),  # papéis vazios
            (200, b"{}"),                              # sem identidade
            (200, b"nao-e-json"),                      # corpo ilegível
            (401, b'{"detail":"Token ausente."}'),     # recusado pela API
            (500, b'{"erro":"interno"}'),              # API com defeito
        )
        original = FakeConnection.response
        try:
            for status, corpo in casos:
                FakeConnection.response = FakeResponse(status=status, body=corpo)
                with mock.patch.object(
                    server.http.client, "HTTPConnection", FakeConnection
                ):
                    self.assertIsNone(
                        server._session_identity("soprolife_m15_sessao=qualquer"),
                        f"status={status} corpo={corpo!r}",
                    )
        finally:
            FakeConnection.response = original

    def test_sessao_administrativa_reconhecida(self):
        """O caminho feliz também é fixado: papéis chegam do /auth/me."""
        original = FakeConnection.response
        try:
            FakeConnection.response = FakeResponse(
                status=200, body=b'{"id":"u1","papeis_efetivos":["gestor","leitura"]}'
            )
            with mock.patch.object(server.http.client, "HTTPConnection", FakeConnection):
                identidade = server._session_identity("soprolife_m15_sessao=qualquer")
            self.assertIsNotNone(identidade)
            self.assertTrue(server._is_administrative(identidade))
            self.assertFalse(
                server._is_administrative({"id": "u2", "papeis_efetivos": ["medico"]})
            )
        finally:
            FakeConnection.response = original

    def test_cookie_fora_da_allowlist_nao_vira_sessao(self):
        """Sem o cookie do painel não há consulta ao /auth/me — nem sessão."""
        antes = len(FakeConnection.instances)
        self.assertIsNone(server._session_identity(None))
        self.assertIsNone(server._session_identity("outro_cookie=abc"))
        self.assertEqual(len(FakeConnection.instances), antes)

    def test_path_traversal_rejeitado(self):
        for path in (
            "/painel-soprolife/api/m15/../command-center/status",
            "/painel-soprolife/api/m15/%2e%2e/health",
            "/painel-soprolife/api/m15//health",
            "/painel-soprolife/api/m15/..%2fhealth",
        ):
            handler = Harness(path)
            handler.do_GET()
            self.assertEqual(handler.statuses[-1], 400, path)

    def test_timeout_e_conexao_recusada(self):
        FakeConnection.connect_error = socket.timeout()
        self.assertEqual(self.run_m15().statuses[-1], 504)
        FakeConnection.connect_error = ConnectionRefusedError()
        self.assertEqual(self.run_m15().statuses[-1], 502)

    def test_status_da_api_preservado(self):
        for status in (401, 403, 409, 422):
            FakeConnection.response = FakeResponse(
                status=status, body=json.dumps({"status": status}).encode()
            )
            self.assertEqual(self.run_m15().statuses[-1], status)

    def test_limite_de_corpo_sem_contatar_upstream(self):
        handler = Harness(
            "/painel-soprolife/api/m15/pessoas",
            {"Content-Length": str(server._M15_MAX_REQUEST_BODY + 1)},
        )
        handler.command = "POST"
        with mock.patch.object(server.http.client, "HTTPConnection", FakeConnection):
            handler.do_POST()
        self.assertEqual(handler.statuses[-1], 413)
        self.assertEqual(FakeConnection.instances, [])

    def test_eeg_upload_e_download_tem_allowlist_exata(self):
        ident = "11111111-1111-4111-8111-111111111111"
        mime = "multipart/form-data; boundary=synthetic-eeg"
        body = b"x" * (server._M15_MAX_REQUEST_BODY + 1)
        handler = self.run_m15("POST", f"/painel-soprolife/api/m15/eeg/exames/{ident}/laudo", {"Content-Type": mime}, body)
        self.assertEqual(handler.statuses[-1], 200)
        self.assertEqual(FakeConnection.instances[-1].request_args[2], body)
        self.assertFalse(server._is_report_upload("POST", f"/eeg/exames/{ident}/arquivo-tecnico", mime))
        self.assertFalse(server._is_report_upload("POST", "/eeg/exames/invalido/laudo", mime))
        pdf = b"%PDF-synthetic-eeg"
        FakeConnection.response = FakeResponse(body=pdf, headers={"Content-Type": "application/pdf"})
        handler = self.run_m15("GET", f"/painel-soprolife/api/m15/eeg/laudos/{ident}/arquivo")
        self.assertEqual(handler.statuses[-1], 200)
        self.assertEqual(handler.wfile.getvalue(), pdf)
        self.assertFalse(server._is_report_content("GET", f"/eeg/exames/{ident}/arquivo-tecnico"))

    def test_fiscal_pdf_xml_somente_no_download_autenticado_exato(self):
        ident = "11111111-1111-4111-8111-111111111111"
        path = f"/fiscal/documentos/{ident}/arquivos/{ident}/conteudo"
        for mime, body in [("application/xml", b"<NFSe>SYNTHETIC</NFSe>"),
                           ("application/pdf", b"%PDF-SYNTHETIC")]:
            FakeConnection.response = FakeResponse(body=body, headers={"Content-Type": mime})
            handler = self.run_m15("GET", "/painel-soprolife/api/m15" + path)
            self.assertEqual(handler.statuses[-1], 200)
            self.assertEqual(handler.wfile.getvalue(), body)
        self.assertFalse(server._is_report_content("GET", path.replace(ident, "invalid", 1)))
        self.assertFalse(server._is_report_content("POST", path))
        self.assertFalse(server._is_report_content("GET", "/pessoas"))
        FakeConnection.response = FakeResponse(body=b"<not-allowed/>", headers={"Content-Type": "application/xml"})
        handler = self.run_m15("GET", "/painel-soprolife/api/m15/pessoas")
        self.assertEqual(handler.statuses[-1], 502)

    def test_danfse_tem_allowlist_pdf_apenas_no_get_exato(self):
        ident = "11111111-1111-4111-8111-111111111111"
        path = f"/fiscal/documentos/{ident}/danfse"
        pdf = b"%PDF-synthetic-danfse"
        FakeConnection.response = FakeResponse(body=pdf, headers={"Content-Type": "application/pdf"})
        handler = self.run_m15("GET", "/painel-soprolife/api/m15" + path)
        self.assertEqual(handler.statuses[-1], 200)
        self.assertEqual(handler.wfile.getvalue(), pdf)
        self.assertFalse(server._is_report_content("GET", path.replace(ident, "invalid")))
        self.assertFalse(server._is_report_content("POST", path))
        FakeConnection.response = FakeResponse(body=b"<NFSe/>", headers={"Content-Type": "application/xml"})
        handler = self.run_m15("GET", "/painel-soprolife/api/m15" + path)
        self.assertEqual(handler.statuses[-1], 502)

    def test_respostas_connect_tem_no_store_e_preservam_status(self):
        routes = (
            ("GET", "/connect/inbox?tenant=eeglife", b"", 200, "no-store"),
            ("GET", "/connect/conversations/fixture", b"", 401, None),
            ("GET", "/connect/conversations/fixture/stamp", b"", 403, None),
            ("GET", "/connect/soprana/overview", b"", 404, None),
            ("POST", "/connect/inbox/search", b"{}", 200, "public, max-age=600"),
        )
        for method, path, payload, status, upstream_cache in routes:
            with self.subTest(method=method, path=path, status=status):
                body = b'{"resultado":"sintetico"}'
                headers = {"Content-Type": "application/json"}
                if upstream_cache is not None:
                    headers["Cache-Control"] = upstream_cache
                FakeConnection.response = FakeResponse(status, body, headers)
                handler = self.run_m15(method, "/painel-soprolife/api/m15" + path, body=payload)
                self.assertEqual(handler.statuses, [status])
                self.assertEqual(handler.wfile.getvalue(), body)
                self.assertEqual(handler.response_headers["cache-control"], "private, no-store")
                self.assertEqual(handler.response_headers["x-content-type-options"], "nosniff")

    def test_no_store_do_connect_respeita_limite_do_namespace(self):
        outside = self.run_m15("GET", "/painel-soprolife/api/m15/connectivity")
        self.assertNotIn("cache-control", outside.response_headers)
        inside = self.run_m15("GET", "/painel-soprolife/api/m15/connect")
        self.assertEqual(inside.response_headers["cache-control"], "private, no-store")

    def test_visualizacao_fiscal_json_e_privada_na_rota_exata(self):
        ident = "11111111-1111-4111-8111-111111111111"
        path = f"/painel-soprolife/api/m15/fiscal/documentos/{ident}/visualizacao"
        body = b'{"numero":"42"}'
        FakeConnection.response = FakeResponse(body=body, headers={"Content-Type": "application/json"})
        handler = self.run_m15("GET", path)
        self.assertEqual(handler.statuses[-1], 200)
        self.assertEqual(handler.wfile.getvalue(), body)
        self.assertEqual(handler.response_headers["cache-control"], "private, no-store")
        self.assertEqual(handler.response_headers["x-content-type-options"], "nosniff")
        self.assertNotIn("content-disposition", handler.response_headers)

        other = self.run_m15("GET", path + "/outro")
        self.assertNotIn("cache-control", other.response_headers)
        FakeConnection.response = FakeResponse(body=b"<NFSe/>", headers={"Content-Type": "application/xml"})
        self.assertEqual(self.run_m15("GET", path).statuses[-1], 502)

    def test_pesquisa_fiscal_privada_preserva_json_e_nao_abre_allowlist_binaria(self):
        payload = b'{"numero":"42"}'
        for route in ("pesquisar", "por-chave"):
            path = f"/painel-soprolife/api/m15/fiscal/producao/documentos/{route}"
            FakeConnection.response = FakeResponse(body=b'{"itens":[]}', headers={"Content-Type": "application/json"})
            handler = self.run_m15("POST", path, {"Content-Type": "application/json"}, payload)
            self.assertEqual(handler.statuses[-1], 200)
            self.assertEqual(handler.response_headers["cache-control"], "private, no-store")
            self.assertEqual(handler.response_headers["x-content-type-options"], "nosniff")
            self.assertEqual(handler.wfile.getvalue(), b'{"itens":[]}')
            FakeConnection.response = FakeResponse(body=b"%PDF-sintetico", headers={"Content-Type": "application/pdf"})
            self.assertEqual(self.run_m15("POST", path).statuses[-1], 502)

    def test_upload_multipart_de_laudo_tem_limite_dedicado_e_preserva_boundary(self):
        body = b"x" * (server._M15_MAX_REQUEST_BODY + 1)
        content_type = "multipart/form-data; boundary=fronteira-sintetica-m24a"
        handler = self.run_m15(
            "POST",
            "/painel-soprolife/api/m15/laudos",
            {"Content-Type": content_type},
            body,
        )
        self.assertEqual(handler.statuses[-1], 200)
        method, target, sent_body, sent_headers = (
            FakeConnection.instances[-1].request_args
        )
        self.assertEqual((method, target), ("POST", "/api/v1/laudos"))
        self.assertEqual(sent_body, body)
        self.assertEqual(sent_headers["Content-Type"], content_type)
        self.assertGreater(
            server._M15_MAX_REPORT_REQUEST_BODY,
            server._M15_MAX_REQUEST_BODY,
        )

    def test_laudo_online_pdf_tecnico_tem_upload_e_download_privados(self):
        path = "/painel-soprolife/api/m15/laudos/exames/ESP-000001/laudo-externo/pdf-tecnico"
        body = b"x" * (server._M15_MAX_REQUEST_BODY + 1)
        headers = {"Content-Type": "multipart/form-data; boundary=tecnico-sintetico"}
        self.assertEqual(self.run_m15("POST", path, headers, body).statuses[-1], 200)
        pdf = b"%PDF-tecnico-sintetico"
        FakeConnection.response = FakeResponse(body=pdf, headers={"Content-Type": "application/pdf"})
        handler = self.run_m15("GET", path)
        self.assertEqual(handler.statuses[-1], 200)
        self.assertEqual(handler.wfile.getvalue(), pdf)
        self.assertEqual(handler.response_headers["cache-control"], "private, no-store")
        self.assertEqual(self.run_m15("GET", path + "-invalido").statuses[-1], 502)

    def test_assinatura_externa_encaminha_multipart_acima_do_limite_json(self):
        boundary = "fronteira-sintetica-assinatura"
        content_type = f"multipart/form-data; boundary={boundary}"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="arquivos"; filename="sintetico.pdf"\r\n'
            "Content-Type: application/pdf\r\n\r\n"
        ).encode("ascii") + b"%PDF-sintetico\n" + b"x" * server._M15_MAX_REQUEST_BODY
        body += f"\r\n--{boundary}--\r\n".encode("ascii")
        FakeConnection.response = FakeResponse(status=403, body=b'{"detail":"fixture"}')
        handler = self.run_m15(
            "POST",
            "/painel-soprolife/api/m15/laudos/assinatura-externa/enviar",
            {"Content-Type": content_type},
            body,
        )
        self.assertEqual(handler.statuses[-1], 403)
        method, target, sent_body, sent_headers = FakeConnection.instances[-1].request_args
        self.assertEqual((method, target), ("POST", "/api/v1/laudos/assinatura-externa/enviar"))
        self.assertEqual(sent_body, body)
        self.assertEqual(sent_headers["Content-Type"], content_type)

    def test_teto_e_allowlist_da_assinatura_externa(self):
        path = "/painel-soprolife/api/m15/laudos/assinatura-externa/"
        mime = "multipart/form-data; boundary=sintetica"
        cases = (
            ("POST", "enviar", mime, server._M15_MAX_REPORT_REQUEST_BODY),
            ("POST", "enviar", "application/json", server._M15_MAX_REQUEST_BODY),
            ("POST", "confirmar", mime, server._M15_MAX_REQUEST_BODY),
            ("PATCH", "enviar", mime, server._M15_MAX_REQUEST_BODY),
        )
        for method, action, content_type, limit in cases:
            with self.subTest(method=method, action=action, content_type=content_type):
                handler = Harness(
                    path + action,
                    {"Content-Type": content_type, "Content-Length": str(limit + 1)},
                )
                handler.command = method
                with mock.patch.object(server.http.client, "HTTPConnection", FakeConnection):
                    getattr(handler, "do_" + method)()
                self.assertEqual(handler.statuses[-1], 413)
                self.assertEqual(FakeConnection.instances, [])

    def test_limite_ampliado_nao_se_aplica_a_json_nem_multipart_em_outra_rota(self):
        body = b"x" * (server._M15_MAX_REQUEST_BODY + 1)
        for path, content_type in (
            ("/painel-soprolife/api/m15/laudos", "application/json"),
            (
                "/painel-soprolife/api/m15/pessoas",
                "multipart/form-data; boundary=nao-e-laudo",
            ),
        ):
            with self.subTest(path=path, content_type=content_type):
                FakeConnection.instances = []
                handler = Harness(
                    path,
                    {
                        "Content-Type": content_type,
                        "Content-Length": str(len(body)),
                    },
                    body,
                )
                handler.command = "POST"
                with mock.patch.object(
                    server.http.client, "HTTPConnection", FakeConnection
                ):
                    handler.do_POST()
                self.assertEqual(handler.statuses[-1], 413)
                self.assertEqual(FakeConnection.instances, [])

    def test_entrega_pdf_autenticada_preserva_conteudo_e_headers_seguros(self):
        document_id = "11111111-1111-4111-8111-111111111111"
        version_id = "22222222-2222-4222-8222-222222222222"
        pdf = b"%PDF-" + b"x" * server._M15_MAX_RESPONSE_BODY
        disposition = 'inline; filename="laudo-ESP-000001-v2-rascunho.pdf"'
        FakeConnection.response = FakeResponse(
            body=pdf,
            headers={
                "Content-Type": "application/pdf",
                "Content-Disposition": disposition,
            },
        )
        handler = self.run_m15(
            "GET",
            (
                "/painel-soprolife/api/m15/laudos/"
                f"{document_id}/versoes/{version_id}/conteudo?modo=inline"
            ),
        )
        self.assertEqual(handler.statuses[-1], 200)
        self.assertEqual(handler.wfile.getvalue(), pdf)
        self.assertEqual(handler.response_headers["content-type"], "application/pdf")
        self.assertEqual(
            handler.response_headers["content-disposition"], disposition
        )
        self.assertEqual(
            handler.response_headers["cache-control"], "private, no-store"
        )
        self.assertEqual(
            handler.response_headers["x-content-type-options"], "nosniff"
        )
        self.assertGreater(
            server._M15_MAX_REPORT_RESPONSE_BODY,
            server._M15_MAX_RESPONSE_BODY,
        )

    def test_pdf_so_e_aceito_na_rota_exata_de_conteudo(self):
        FakeConnection.response = FakeResponse(
            body=b"%PDF-sintetico",
            headers={"Content-Type": "application/pdf"},
        )
        self.assertEqual(
            self.run_m15(
                "GET", "/painel-soprolife/api/m15/laudos/templates"
            ).statuses[-1],
            502,
        )
        # Mesmo com 36 caracteres, hífens fora do formato UUID não ganham o
        # limite/resposta binária privilegiados.
        self.assertEqual(
            self.run_m15(
                "GET",
                (
                    "/painel-soprolife/api/m15/laudos/"
                    "111111111111111111111111111111111---/versoes/"
                    "22222222-2222-4222-8222-222222222222/conteudo"
                ),
            ).statuses[-1],
            502,
        )

    def test_erro_json_da_entrega_pdf_preserva_status(self):
        document_id = "11111111-1111-4111-8111-111111111111"
        version_id = "22222222-2222-4222-8222-222222222222"
        FakeConnection.response = FakeResponse(
            status=401,
            body='{"erro":{"mensagem":"Não autenticado."}}'.encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        handler = self.run_m15(
            "GET",
            (
                "/painel-soprolife/api/m15/laudos/"
                f"{document_id}/versoes/{version_id}/conteudo"
            ),
        )
        self.assertEqual(handler.statuses[-1], 401)
        self.assertEqual(
            json.loads(handler.wfile.getvalue())["erro"]["mensagem"],
            "Não autenticado.",
        )

    def test_content_disposition_inseguro_nao_e_repassado(self):
        document_id = "11111111-1111-4111-8111-111111111111"
        version_id = "22222222-2222-4222-8222-222222222222"
        FakeConnection.response = FakeResponse(
            body=b"%PDF-sintetico",
            headers={
                "Content-Type": "application/pdf",
                "Content-Disposition": "inline; filename=\"ok.pdf\"\r\nX-Injetado: 1",
            },
        )
        handler = self.run_m15(
            "GET",
            (
                "/painel-soprolife/api/m15/laudos/"
                f"{document_id}/versoes/{version_id}/conteudo"
            ),
        )
        self.assertEqual(handler.statuses[-1], 200)
        self.assertNotIn("content-disposition", handler.response_headers)

    def test_resposta_invalida_e_excedente(self):
        FakeConnection.response = FakeResponse(headers={"Content-Type": "text/html"})
        self.assertEqual(self.run_m15().statuses[-1], 502)
        FakeConnection.response = FakeResponse(body=b"x" * (server._M15_MAX_RESPONSE_BODY + 1))
        self.assertEqual(self.run_m15().statuses[-1], 502)

    def test_log_nao_contem_token_body_pii_query_ou_url(self):
        secret = "Bearer SEGREDO-QUE-NAO-PODE-VAZAR"
        body = b'{"nome":"Pessoa Privada","telefone":"21999999999","cpf":"123"}'
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            self.run_m15(
                "POST",
                "/painel-soprolife/api/m15/pessoas/busca?q=PessoaPrivada",
                {"Authorization": secret, "Content-Type": "application/json"},
                body,
            )
        logs = stream.getvalue()
        for forbidden in (
            secret, "SEGREDO", "Pessoa Privada", "PessoaPrivada", "21999999999",
            "cpf", "127.0.0.1", "/api/v1", "?q=",
        ):
            self.assertNotIn(forbidden, logs)
        self.assertIn("operation=proxy method=POST status=200", logs)

    def test_upstream_nao_loopback_rejeitado(self):
        invalid = (
            "http://100.87.98.100:8015/api/v1",
            "http://0.0.0.0:8015/api/v1",
            "http://localhost:8015/api/v1",
            "https://127.0.0.1:8015/api/v1",
            "http://127.0.0.1:8015/outra-api",
            "http://127.0.0.1:8015/api/v1?next=http://externo",
        )
        for value in invalid:
            with self.subTest(value=value), mock.patch.dict(
                os.environ, {"SOPROLIFE_M15_UPSTREAM": value}
            ):
                with self.assertRaises(ValueError):
                    server._m15_upstream()

    def test_rota_apps_script_foi_desativada_no_m23(self):
        """M23 — a escrita via Apps Script/Google Sheets deixou de existir.

        Antes este teste provava que o encaminhamento para o Web App
        continuava funcionando. Com o PostgreSQL como fonte operacional
        única, o comportamento correto é recusar: um cliente antigo em cache
        precisa receber um erro claro, nunca uma gravação em planilha.
        """
        payload = b'{"action":"registrar","data":{"campo":"valor"}}'
        handler = Harness(
            server._API_PATH,
            {"Content-Length": str(len(payload)), "Content-Type": "application/json"},
            payload,
        )
        handler.command = "POST"
        handler.do_POST()

        self.assertEqual(handler.statuses[-1], 410)
        corpo = json.loads(handler.wfile.getvalue().decode("utf-8"))
        self.assertFalse(corpo["ok"])
        self.assertEqual(corpo["canonical_source"], "postgresql")

    def test_servidor_nao_tem_mais_cliente_http_de_saida(self):
        """Sem urllib.request não há como contatar o Apps Script."""
        self.assertFalse(hasattr(server, "_CONFIG_PATH"))
        fonte = (SCRIPT_DIR / "command-center-local-server.py").read_text(encoding="utf-8")
        self.assertNotIn("urllib.request", fonte)
        self.assertNotIn("apiToken", fonte)

    def test_status_declara_rota_descomissionada(self):
        handler = Harness(server._STATUS_PATH, {}, b"")
        handler.command = "GET"
        handler.do_GET()

        corpo = json.loads(handler.wfile.getvalue().decode("utf-8"))
        self.assertFalse(corpo["configured"])
        self.assertTrue(corpo["decommissioned"])
        self.assertEqual(corpo["canonical_source"], "postgresql")


class FrontendConfigTests(unittest.TestCase):
    def test_config_mesma_origem_flag_ligada_go_live(self):
        # M15.5A: go-live controlado — flag global ligada; api_base continua
        # de mesma origem (o proxy loopback segue obrigatório).
        config_path = SCRIPT_DIR.parent / "data" / "m15-config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertIs(config["enabled"], True)
        self.assertEqual(config["api_base"], "/painel-soprolife/api/m15")
        self.assertNotIn("://", config["api_base"])

    def test_token_somente_memoria_e_limpeza_legada(self):
        js = (SCRIPT_DIR.parent / "js" / "m15-nucleo.js").read_text(encoding="utf-8")
        self.assertIn('localStorage.removeItem("soproM15Token")', js)
        self.assertNotRegex(js, r'(localStorage|sessionStorage)\.setItem\(["\']soproM15Token')
        self.assertNotIn("http://127.0.0.1:8015", js)
        self.assertNotIn("http://localhost:8015", js)
        self.assertIn('apiBase: "/painel-soprolife/api/m15"', js)
        self.assertIn(
            'config.api_base === "/painel-soprolife/api/m15"', js
        )


class DeploymentKitTests(unittest.TestCase):
    def test_unit_tem_bind_usuario_ambiente_e_hardening(self):
        unit = (SCRIPT_DIR.parent / "systemd" / "soprolife-m15-api.service").read_text(
            encoding="utf-8"
        )
        required = (
            "User=soprolife", "Group=soprolife",
            "WorkingDirectory=/opt/soprolife/soprolife-site/painel-soprolife/nucleo-m15",
            "EnvironmentFile=/opt/soprolife/secrets/m15.env",
            "Environment=M15_API_HOST=127.0.0.1", "Environment=M15_API_PORT=8015",
            "ExecStart=/opt/soprolife/venvs/m15/bin/python -m app.serve",
            "NoNewPrivileges=yes", "PrivateTmp=yes", "ProtectSystem=strict",
            "UMask=0077", "ReadWritePaths=", "Requires=postgresql.service",
        )
        for item in required:
            self.assertIn(item, unit)
        self.assertNotRegex(unit, r"(?im)^M15_(AUTH_SECRET|DATABASE_URL)=")
        self.assertNotIn("0.0.0.0", unit)

    def test_deploy_fail_closed_sem_ativacao_ou_dados(self):
        deploy = (
            SCRIPT_DIR.parent / "nucleo-m15" / "scripts" / "deploy-producao-vps.sh"
        ).read_text(encoding="utf-8")
        self.assertIn("set -Eeuo pipefail", deploy)
        self.assertIn("requirements.lock", deploy)
        self.assertIn("alembic\" upgrade head", deploy)
        self.assertIn("pg_restore --list", deploy)
        self.assertIn("M15_API_HOST=127.0.0.1", deploy)
        # M15.5B: enabled=true segue rejeitado por padrão; só entra pelo modo
        # go-live explícito e fail-closed da ponte (lib-go-live-gate.sh), com
        # validação HTTPS antes e depois da mutação.
        self.assertIn('cfg["enabled"] is (sys.argv[2] == "true")', deploy)
        self.assertIn("soprolife_go_live_exigir_autorizacao", deploy)
        self.assertIn("soprolife_go_live_validar_https pre", deploy)
        self.assertIn("soprolife_go_live_validar_https pos", deploy)
        for forbidden in ("seed-demo", "seed-institucional", "podman ", "docker "):
            self.assertNotIn(forbidden, deploy.lower())


class HardeningM153BTests(unittest.TestCase):
    """M15.3B: unit loopback versionada + espera de health no deploy."""

    UNIT = SCRIPT_DIR.parent / "systemd" / "soprolife-painel-loopback.service"
    DEPLOY = SCRIPT_DIR.parent / "nucleo-m15" / "scripts" / "deploy-producao-vps.sh"
    LIB = SCRIPT_DIR.parent / "nucleo-m15" / "scripts" / "lib-deploy-hardening.sh"

    def test_unit_loopback_bind_exclusivo_em_loopback(self):
        unit = self.UNIT.read_text(encoding="utf-8")
        self.assertIn("Environment=SOPROLIFE_PANEL_HOST=127.0.0.1", unit)
        self.assertIn("Environment=SOPROLIFE_PANEL_PORT=8765", unit)
        self.assertNotIn("0.0.0.0", unit)
        self.assertNotIn("SOPROLIFE_PANEL_HOST=100.", unit)

    def test_unit_loopback_usuario_diretorio_e_servidor_corretos(self):
        unit = self.UNIT.read_text(encoding="utf-8")
        self.assertIn("User=soprolife", unit)
        self.assertIn("Group=soprolife", unit)
        self.assertIn("WorkingDirectory=/opt/soprolife/soprolife-site", unit)
        self.assertIn("command-center-local-server.py", unit)
        self.assertIn("Restart=on-failure", unit)

    def test_unit_loopback_hardening_somente_leitura_sem_segredos(self):
        unit = self.UNIT.read_text(encoding="utf-8")
        for item in (
            "NoNewPrivileges=yes", "PrivateTmp=yes", "ProtectSystem=strict",
            "ProtectHome=yes", "ReadOnlyPaths=/opt/soprolife/soprolife-site",
            "UMask=0077", "CapabilityBoundingSet=",
        ):
            self.assertIn(item, unit)
        # Sem acesso a segredos desnecessários e sem escrita no repositório.
        self.assertNotIn("EnvironmentFile", unit)
        self.assertNotIn("ReadWritePaths", unit)
        self.assertNotIn("/opt/soprolife/secrets", unit)

    def test_unit_loopback_nao_substitui_unit_tailscale(self):
        unit = self.UNIT.read_text(encoding="utf-8")
        self.assertNotIn("Alias=", unit)
        self.assertNotIn("Conflicts=", unit)
        deploy = self.DEPLOY.read_text(encoding="utf-8")
        self.assertNotIn(
            'install -o root -g root -m 0644 "$LOOPBACK_UNIT_SOURCE" '
            '"/etc/systemd/system/soprolife-painel.service"',
            deploy,
        )

    def test_deploy_instala_habilita_e_reinicia_unit_loopback(self):
        deploy = self.DEPLOY.read_text(encoding="utf-8")
        self.assertIn("soprolife-painel-loopback.service", deploy)
        self.assertIn('"$LOOPBACK_UNIT_SOURCE" "$LOOPBACK_UNIT_TARGET"', deploy)
        self.assertIn("systemctl daemon-reload", deploy)
        self.assertIn("systemctl enable soprolife-painel-loopback.service", deploy)
        self.assertIn("systemctl restart soprolife-painel-loopback.service", deploy)

    def test_deploy_usa_espera_de_health_e_nao_sleep_fixo(self):
        deploy = self.DEPLOY.read_text(encoding="utf-8")
        self.assertIn("lib-deploy-hardening.sh", deploy)
        self.assertIn(
            'soprolife_wait_health_ok "http://127.0.0.1:8015/api/v1/health"',
            deploy,
        )
        self.assertIn(
            '"http://127.0.0.1:8765/painel-soprolife/api/m15/health"', deploy
        )
        self.assertNotRegex(deploy, r"(?m)^\s*sleep\s+\d+\s*$")

    def test_deploy_conflito_de_porta_passa_pela_validacao_fail_closed(self):
        deploy = self.DEPLOY.read_text(encoding="utf-8")
        self.assertIn("soprolife_garantir_porta_loopback_livre", deploy)
        lib = self.LIB.read_text(encoding="utf-8")
        self.assertIn("fail-closed", lib)
        for validacao in ("ps -o user=", "ps -o args=", "cgroup", "MainPID"):
            self.assertIn(validacao, lib)
        # kill nunca é incondicional: só aparece depois das validações.
        indice_kill = lib.index('SOPROLIFE_KILL_CMD')
        for validacao in ("ps -o user=", "ps -o args=", "/cgroup"):
            self.assertLess(lib.index(validacao), indice_kill)

    def test_deploy_sem_admin_sem_importacao_sem_flag(self):
        deploy = self.DEPLOY.read_text(encoding="utf-8")
        lib = self.LIB.read_text(encoding="utf-8")
        for texto in (deploy, lib):
            self.assertNotIn("criar-usuario", texto)
            self.assertNotIn("csv_import", texto)
            self.assertNotIn("importar-csv", texto)
            self.assertNotIn('"enabled": true', texto)
        # M15.5B: o deploy nunca liga a flag por conta própria; enabled=true
        # exige autorização explícita (SOPROLIFE_M15_GO_LIVE=YES) fail-closed.
        self.assertIn('cfg["enabled"] is (sys.argv[2] == "true")', deploy)
        self.assertIn("SOPROLIFE_M15_GO_LIVE=YES", deploy)


class CookieDeSessaoTests(unittest.TestCase):
    """M21 — o cookie de sessão precisa atravessar o proxy, e SÓ ele."""

    COOKIE = "soprolife_m15_sessao"

    def setUp(self):
        FakeConnection.response = FakeResponse()
        FakeConnection.connect_error = None
        FakeConnection.instances = []
        os.environ.pop("SOPROLIFE_M15_UPSTREAM", None)

    def _run(self, method="GET", headers=None, response=None):
        if response is not None:
            FakeConnection.response = response
        handler = Harness("/painel-soprolife/api/m15/auth/sessao", dict(headers or {}))
        handler.command = method
        with mock.patch.object(server.http.client, "HTTPConnection", FakeConnection):
            getattr(handler, "do_" + method)()
        return handler

    def test_cookie_do_painel_e_repassado_para_a_api(self):
        self._run(headers={"Cookie": f"{self.COOKIE}=abc.def.ghi"})
        enviados = FakeConnection.instances[-1].request_args[3]
        self.assertEqual(enviados.get("Cookie"), f"{self.COOKIE}=abc.def.ghi")

    def test_cookies_de_terceiros_nao_chegam_a_api(self):
        self._run(headers={
            "Cookie": f"_ga=GA1.2.3; {self.COOKIE}=abc.def.ghi; outro=valor",
        })
        enviados = FakeConnection.instances[-1].request_args[3]
        self.assertEqual(enviados.get("Cookie"), f"{self.COOKIE}=abc.def.ghi")
        self.assertNotIn("_ga", enviados.get("Cookie", ""))
        self.assertNotIn("outro", enviados.get("Cookie", ""))

    def test_sem_cookie_do_painel_nenhum_cabecalho_cookie_e_enviado(self):
        self._run(headers={"Cookie": "_ga=GA1.2.3; sessao_alheia=x"})
        self.assertNotIn("Cookie", FakeConnection.instances[-1].request_args[3])

    def test_cabecalho_csrf_e_repassado(self):
        self._run(headers={"X-CSRF-Token": "token-csrf-sintetico"})
        enviados = FakeConnection.instances[-1].request_args[3]
        self.assertEqual(enviados.get("X-CSRF-Token"), "token-csrf-sintetico")

    def test_set_cookie_da_api_chega_ao_navegador_com_flags_intactas(self):
        bruto = (f"{self.COOKIE}=abc.def.ghi; HttpOnly; Secure; "
                 "SameSite=strict; Path=/painel-soprolife/api/m15")
        handler = self._run(response=FakeResponse(headers={
            "Content-Type": "application/json", "Set-Cookie": bruto,
        }))
        enviados = [v for n, v in handler.output_headers if n == "Set-Cookie"]
        # o proxy repassa o valor EXATO: não reescreve nenhum atributo
        self.assertEqual(enviados, [bruto])

    def test_set_cookie_de_nome_desconhecido_e_descartado(self):
        handler = self._run(response=FakeResponse(headers={
            "Content-Type": "application/json",
            "Set-Cookie": "cookie_intruso=x; HttpOnly",
        }))
        self.assertEqual([v for n, v in handler.output_headers if n == "Set-Cookie"], [])

    def test_set_cookie_com_quebra_de_linha_e_descartado(self):
        self.assertFalse(server._allowed_set_cookie(
            f"{self.COOKIE}=x\r\nX-Injetado: 1"))

    def test_cabecalho_cookie_gigante_e_ignorado(self):
        self.assertIsNone(server._filter_request_cookie("a=" + "x" * 5000))

    def test_nome_de_cookie_invalido_no_ambiente_cai_no_padrao(self):
        with mock.patch.dict(os.environ,
                             {"SOPROLIFE_M15_SESSION_COOKIE": "nome invalido;"}):
            self.assertEqual(server._m15_cookie_names(),
                             frozenset({server._M15_DEFAULT_COOKIE}))



class EegCostsScopeTests(unittest.TestCase):
    def test_eeg_costs_requires_eeg_finance_or_admin(self):
        path='/painel-soprolife/data/custos-investimentos-eeglife.local.json'
        for role in ('admin','eeg_financeiro'):
            self.assertTrue(server._can_read_operational_data(path,{'papeis_efetivos':[role]}))
        for role in ('gestor','operacional','leitura','medico','medical_eeg','eeg_operador','eeg_tecnico'):
            self.assertFalse(server._can_read_operational_data(path,{'papeis_efetivos':[role]}))
        self.assertFalse(server._can_read_operational_data(path,None))

    def test_eeg_finance_cannot_read_respiratory_snapshots(self):
        identity={'papeis_efetivos':['eeg_financeiro']}
        for file in ('resumo.local.json','financeiro-summary.local.json','custos-investimentos-summary.local.json'):
            self.assertFalse(server._can_read_operational_data('/painel-soprolife/data/'+file,identity))
        self.assertFalse(server._can_read_operational_data('/painel-soprolife/data/../data/custos-investimentos-eeglife.local.json',identity))

if __name__ == "__main__":
    unittest.main(verbosity=2)
