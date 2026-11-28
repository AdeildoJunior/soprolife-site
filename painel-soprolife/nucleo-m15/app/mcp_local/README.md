# Connect MCP local (read-only)

Protótipo stdio MCP, compatível com revisão `2025-11-25`. Não registrar no `main.py`; executar apenas como subprocesso local do host MCP.

Tools: `system_status` (projeção de `/health`), `connect_metrics` (GET `/connect/metrics`, autorização `gestor`) e `soprana_public_knowledge` (GET `/connect/soprana/facts`, autorização operacional e projeção de fatos `published` vigentes). A autorização definitiva e o recorte de marca são reaplicados pelas APIs existentes. O default restringe tenant a `soprolife`; `MCP_ALLOWED_TENANTS` pode limitar a lista em ambiente local. Passar `eeglife` requer também permissão EEG validada pela API.

Configuração local: `MCP_M15_API_BASE_URL` (default `http://127.0.0.1:8015/api/v1`, loopback obrigatório), `MCP_M15_API_BEARER_TOKEN` (token do usuário atual, opcional para `/health`) e `MCP_ALLOWED_TENANTS`. Não salvar tokens em configuração versionada ou passar bearer de admin compartilhado. No diretório `painel-soprolife/nucleo-m15`, executar como subprocesso MCP com `python -m app.mcp_local.server`; stdio usa apenas stdin/stdout do protocolo, o cliente HTTP recusa proxy/redirect e o processo limita chamadas a 60 por minuto e tenant.

Não há dependência MCP adicional nem rota nova na aplicação. Consultas são GET; não expõe pacientes, prontuários, operações financeiras, credenciais, tools de escrita, resources ou prompts.
