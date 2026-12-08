# Connect — contrato técnico dos webhooks (consolidado em LIFE-SOPRANA-CLOSURE-01)

**Dono da infraestrutura (nginx, TLS, DNS, painel Meta, systemd): Codex.**
Este documento só fixa o que a aplicação espera e devolve. Não altera a implementação do Codex.

## 1. WhatsApp Cloud API (já implementado no núcleo)

| Item | Contrato |
|---|---|
| Verificação | `GET /api/v1/connect/callback/whatsapp/{phone_number_id}` com `hub.mode`, `hub.verify_token`, `hub.challenge` → `200 text/plain` com o challenge; `Cache-Control: no-store` |
| Eventos | `POST /api/v1/connect/callback/whatsapp/{phone_number_id}`, `Content-Type: application/json` (senão `415`), corpo ≤ 1 MiB |
| Assinatura | `X-Hub-Signature-256: sha256=<HMAC-SHA256(corpo bruto, app secret)>`; o proxy NÃO pode reescrever o corpo nem remover o cabeçalho |
| `phone_number_id` | só dígitos (5–40); conta precisa existir em `cloud_config` |
| Esquema | `https` obrigatório até a aplicação (o proxy repassa `X-Forwarded-Proto`; o app recusa `http` com `404`) |
| Respostas | `200 OK` aceito (inclui duplicado); `404 connect_callback_disabled` (etapa/flag fechada — a Meta deve ver isso como falha e a equipe investigar); `429` + `Retry-After: 60` (cota por minuto); `503` + `Retry-After` (canal pausado ou banco indisponível) |
| Idempotência | por WAMID/ID do evento; reentrega da Meta não duplica mensagem nem status |
| Assinaturas Meta | só `messages` (e `smb_message_echoes` na homologação assistida do 1775, coexistência) |
| Liga/desliga | `M15_CONNECT_ENABLED`, `M15_CONNECT_RC_EXTERNAL_CALLBACKS`, `M15_CONNECT_RC_CONTROLS`, `M15_CONNECT_CLOUD_TRANSPORT=graph_http`, `M15_CONNECT_WHATSAPP_CLOUD_STAGE` ≤ `AUTHORIZED_UP_TO` (código) |
| Pausa imediata | `POST /api/v1/connect/rc/channels/whatsapp/{id}` `{"mode":"paused"}` (admin) → callbacks recebem `503`; `inbound_only` recebe mas não envia |

Um número = um caminho de webhook. Receptor legado e Connect nunca ao mesmo tempo para o mesmo número.

## 2. Instagram Direct e chat do site (implementado; etapa liberada no código: `simulated`)

| Item | Instagram | Chat do site |
|---|---|---|
| Rotas | `GET/POST /api/v1/connect/callback/instagram/{ig_id}` | `POST /api/v1/connect/callback/webchat/{conta}/session`, `/messages`, `/inbox` (+ `OPTIONS`) |
| Autenticação | `X-Hub-Signature-256` (app secret da Meta) sobre o corpo bruto; verificação `hub.*` como no WhatsApp | token de sessão HMAC em `X-Connect-Session` + `Origin` da lista da marca |
| Corpo | JSON ≤ 1 MiB, `object=instagram` | JSON ≤ 16 KiB, `object=connect.webchat.v1` |
| Idempotência | por `mid` (e `mid:read` para leitura) | por sessão + id do evento |
| Marca | cada `ig_id` ligado a um tenant; `entry.id` diferente ⇒ 403 | conta `web-<tenant>`; token de uma marca não vale na outra |
| Respostas | 200 / 404 (`connect_callback_disabled`) / 429 / 503, como no WhatsApp | 200 / 403 (origem, sessão) / 404 (widget desligado) / 429 / 503 |
| Liga/desliga | `CHANNEL_AUTHORIZED_UP_TO["instagram"]` (código) + `M15_CONNECT_RC_EXTERNAL_CALLBACKS` + `M15_CONNECT_RC_CONTROLS` + HTTPS | `M15_CONNECT_WEBCHAT_WIDGET`; fora de `simulated` também HTTPS e controles |
| Assinaturas Meta | só `messages` (e `messaging_seen` se quiser recibo de leitura) | — |

Configuração de homologação (CLOSURE-01, `app/connect/channel_config.py`), lida do `m15.env`:
`M15_CONNECT_INSTAGRAM_{STAGE=homologation,TENANT,ACCOUNT_ID,APP_SECRET,VERIFY_TOKEN,ACCESS_TOKEN,TESTERS}` e
`M15_CONNECT_WEBCHAT_{STAGE=homologation,TENANT,ORIGINS,SESSION_KEY,INVITES}`. Se faltar algo, se um valor for fraco
ou se um segredo for reaproveitado (do WhatsApp, da simulação ou da chave de identidade), o núcleo responde `503`
com o código do erro, nunca com o valor. Mesmo completa, a configuração não liga nada enquanto
`CHANNEL_AUTHORIZED_UP_TO` estiver em `simulated` (`503 channel_stage_not_authorized`).

### 2a. Caixa de saída do chat (CLOSURE-01 — persistente)

| Item | Contrato |
|---|---|
| Pedido | `POST …/webchat/{conta}/inbox` `{"after": "<id>"?, "ack": ["web-<24 hex>", …≤50]}` com `Origin` e `X-Connect-Session` |
| Resposta | `{"messages": [{"id", "text", "at", "received"}]}`, no máximo 50, em ordem de envio; `no-store`, `Vary: Origin` |
| Fonte | `connect_outbox` (itens `sent`) + texto cifrado de `connect_messages`. Não há nada em memória: sobrevive a reinício e serve vários processos |
| Idempotência | `id` = HMAC-SHA256 determinístico da chave da outbox: o mesmo item recebe o mesmo id em qualquer processo |
| Confirmação | `ack` grava `provider_status = delivered` (nunca regride). Ack de outra sessão ou marca não muda nada; ack mal formado → `422` |
| Isolamento | marca + conta + sessão definem uma conversa; outra sessão ou marca recebe `[]` |
| Retenção | segue a retenção e a eliminação da própria mensagem: conteúdo expirado ou eliminado sai da caixa |
| Migration | nenhuma (usa colunas existentes; head continua `p261206plt`) |

O chat do site NÃO pode passar pelo proxy autenticado do painel em produção: precisa de um caminho
público próprio (Codex), que repasse `Origin` e `X-Connect-Session` e nada de cookie.

## 3. O que o proxy precisa garantir (Codex)

1. Corpo bruto intacto até o app (assinatura).
2. `client_max_body_size` ≥ 1 MiB nesses caminhos (não usar o teto de 26 MiB da assinatura externa — HOTFIX-413 só lá).
3. `Cache-Control: private, no-store` (já aplicado pelo proxy do Connect).
4. Sem autenticação de painel nesses caminhos (a Meta não tem sessão); a proteção é assinatura + etapa + cota.
5. Log sem corpo e sem telefone.
6. Repassar `X-Forwarded-Proto` e iniciar o uvicorn com `--proxy-headers --forwarded-allow-ips=127.0.0.1`. Fora de `simulated`, o app recusa (`404`) qualquer pedido que não chegue como `https`.
7. Callbacks da Meta: sem rate-limit no nginx abaixo da cota do app (o app responde `429` com `Retry-After`, e a Meta reentrega por até 7 dias).

## 4. Requisitos concretos para a homologação (entrega ao Codex)

| # | Requisito | Valor |
|---|---|---|
| 1 | Host | Somente de homologação, separado da produção. O widget usa um ambiente isolado com origem HTTPS própria em `M15_CONNECT_WEBCHAT_ORIGINS` |
| 2 | TLS | Certificado válido e público (a Meta recusa autoassinado). HSTS no host |
| 3 | Caminhos públicos | `/api/v1/connect/callback/whatsapp/`, `/api/v1/connect/callback/instagram/`, `/api/v1/connect/callback/webchat/`. O resto da API continua atrás do painel |
| 4 | Corpo | `client_max_body_size 1m` nesses caminhos, `proxy_request_buffering on`, sem gzip ou reescrita do corpo |
| 5 | Cabeçalhos repassados | `X-Hub-Signature-256`, `Content-Type`, `Origin`, `X-Connect-Session`, `X-Forwarded-Proto`, `X-Forwarded-For`. Cookies descartados (`proxy_set_header Cookie ""`) |
| 6 | Métodos | WhatsApp e Instagram: `GET` (verificação) e `POST`. Chat: `POST` e `OPTIONS` (o CORS é respondido pelo app; o nginx não deve acrescentar `Access-Control-*`) |
| 7 | Logs | Sem corpo, sem query string em `GET` de verificação (`hub.verify_token`) e sem `X-Connect-Session` |
| 8 | Callback na Meta | `https://<host>/api/v1/connect/callback/whatsapp/<phone_number_id>` e `…/instagram/<ig_id>`, com o verify token do `m15.env` |
| 9 | Replay | O app deduplica por id do evento e ignora eventos antigos; a sessão do chat expira em 12 h. O nginx não precisa de nada além do corpo intacto |
| 10 | Pausa | `POST /api/v1/connect/rc/channels/{canal}/{id}` `{"mode":"paused"}` (admin) → `503` imediato |
| 11 | Migração do banco | Até `p261206plt` (o chat persistente não exige nova migração) |
| 12 | Proibido | Etapa `production`, registro/ativação do número oficial 1775 e alteração de `AUTHORIZED_UP_TO`, `CHANNEL_AUTHORIZED_UP_TO` ou `LLM_EXTERNAL_AUTHORIZED_UP_TO` sem aprovação específica |

