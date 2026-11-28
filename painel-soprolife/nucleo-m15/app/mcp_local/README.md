# Connect MCP local (read-only)

Protótipo stdio MCP, compatível com revisão `2025-11-25`. Não registrar no `main.py`; executar apenas como subprocesso local do host MCP.

Ferramentas disponíveis. `system_status` projeta `/health`. `connect_metrics` lê agregados de `/connect/metrics` com autorização de gestor. `soprana_public_knowledge` usa `/connect/soprana/facts` com autorização operacional. As duas consultas por marca conferem o tenant retornado. O padrão permite `soprolife`. Defina `MCP_ALLOWED_TENANTS` para ajustar a lista. O acesso a `eeglife` exige permissão EEG na API.

`MCP_PUBLIC_FACTS_FILE` pode apontar para um catálogo JSON local de conteúdo aprovado para divulgação. Cada entrada exige `tenant`, `slug`, `version`, `kind`, `label` e `preview`. O padrão é um catálogo vazio. Uma entrada é exibida somente enquanto a versão correspondente estiver publicada, vigente e com o mesmo rótulo e texto. Uma mudança no cadastro vivo que altere a renderização exige revisão do catálogo antes de voltar a aparecer.

Configuração local: `MCP_M15_API_BASE_URL` (default `http://127.0.0.1:8015/api/v1`, loopback obrigatório), `MCP_M15_API_BEARER_TOKEN` (token do usuário atual, opcional para `/health`) e `MCP_ALLOWED_TENANTS`. Não salvar tokens em configuração versionada ou passar bearer de admin compartilhado. No diretório `painel-soprolife/nucleo-m15`, executar como subprocesso MCP com `python -m app.mcp_local.server`; stdio usa apenas stdin/stdout do protocolo, o cliente HTTP recusa proxy/redirect e o processo limita chamadas a 60 por minuto e tenant.

Não há dependência MCP adicional nem rota nova na aplicação. Consultas são GET; não expõe pacientes, prontuários, operações financeiras, credenciais, tools de escrita, resources ou prompts.
