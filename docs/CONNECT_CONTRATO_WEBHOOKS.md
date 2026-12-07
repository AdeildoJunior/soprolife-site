# Connect — contrato técnico dos webhooks (SOPRANA-OPERATIONAL-01)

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
| Assinaturas Meta | só `messages` (e `smb_message_echoes` no piloto 7192, coexistência) |
| Liga/desliga | `M15_CONNECT_ENABLED`, `M15_CONNECT_RC_EXTERNAL_CALLBACKS`, `M15_CONNECT_RC_CONTROLS`, `M15_CONNECT_CLOUD_TRANSPORT=graph_http`, `M15_CONNECT_WHATSAPP_CLOUD_STAGE` ≤ `AUTHORIZED_UP_TO` (código) |
| Pausa imediata | `POST /api/v1/connect/rc/channels/whatsapp/{id}` `{"mode":"paused"}` (admin) → callbacks recebem `503`; `inbound_only` recebe mas não envia |

Um número = um caminho de webhook. Receptor legado e Connect nunca ao mesmo tempo para o mesmo número.

## 2. Instagram Direct e chat do site (PILOT-FINAL-01 — implementado, etapa `simulated`)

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

O chat do site NÃO pode passar pelo proxy autenticado do painel em produção: precisa de um caminho
público próprio (Codex), que repasse `Origin` e `X-Connect-Session` e nada de cookie.

## 3. O que o proxy precisa garantir (Codex)

1. Corpo bruto intacto até o app (assinatura).
2. `client_max_body_size` ≥ 1 MiB nesses caminhos (não usar o teto de 26 MiB da assinatura externa — HOTFIX-413 só lá).
3. `Cache-Control: private, no-store` (já aplicado pelo proxy do Connect).
4. Sem autenticação de painel nesses caminhos (a Meta não tem sessão); a proteção é assinatura + etapa + cota.
5. Log sem corpo e sem telefone.
