# Connect + Soprana — roteiro único de homologação (LIFE-HOMOLOGATION-ACTIVATION-01)

**Branch:** `claude/homologation-activation-01`, commit `a59d809`, sobre a candidata congelada `6fbd5c8`
(tag local `connect-closure-candidate-6fbd5c8`). É só para o **ambiente isolado de homologação**. Não entra
em `painel-soprolife-v01` nem na produção (`1a0e745`).

## 0. O que esta branch libera no código (e nada além disso)

| Trava | Congelado (6fbd5c8) | Homologação (esta branch) | Continua fechado |
|---|---|---|---|
| `activation.AUTHORIZED_UP_TO` | `simulated` | `meta_test_number` | `official_homologation_1775`, `production_1775` |
| `CHANNEL_AUTHORIZED_UP_TO` | `simulated` | `instagram`/`webchat` = `homologation` | `production` |
| `LLM_EXTERNAL_AUTHORIZED_UP_TO` | `blocked` | `homologation_synthetic` (só o script) | `"external"` no atendimento |

Todas as travas recusam `M15_ENV=prod`. Com o código liberado, nada liga sozinho: cada canal só funciona
depois que as variáveis da §2 forem preenchidas.

Limites aplicados pelo código:
- WhatsApp: 1–5 destinatários. Mensagem recebida de número fora da lista é descartada sem gravar, e o envio para ele é recusado.
- Instagram: 1–5 IGSIDs de teste.
- Chat: 1–5 convites, com origem HTTPS exata.
- IA: no máximo 100 000 tokens por rodada (padrão 20 000), credencial separada e só perguntas sintéticas.

## 1. Autorizações humanas (antes de qualquer teste real)

1. **Aprovar a revisão do commit `a59d809`**, com aprovação específica das três travas acima, e autorizar a implantação dele **somente** no ambiente isolado.
2. **Codex:** atualizar o ambiente isolado para `a59d809`, com migração até `p261206plt` e a infraestrutura de `docs/CONNECT_CONTRATO_WEBHOOKS.md` §4.
3. **Meta:**
   - App com WhatsApp usando o **número de teste da Meta** e destinatários verificados.
   - Conta profissional do Instagram **de teste**, com usuários de teste autorizados (≤ 5).
   - Permissões de mensagens no modo de desenvolvimento.
4. **Anthropic:** chave **própria da homologação**, com limite de gasto no Console. A despesa (limitada pelo teto) precisa de autorização de quem paga.
5. **Privacidade:** carregar `docs/connect/RASCUNHO_GOVERNANCA_PRIVACIDADE.json` como rascunho. A homologação roda sem política publicada; publicar é decisão separada.

## 2. Configuração exata (`m15.env` do ambiente isolado, 0600, fora do Git)

```
M15_ENV=<diferente de prod>
M15_CONNECT_ENABLED=true
M15_CONNECT_PERSISTENCE=database
M15_CONNECT_RC_CONTROLS=true
M15_CONNECT_RC_EXTERNAL_CALLBACKS=true

# WhatsApp — número de teste Meta
M15_CONNECT_CLOUD_TRANSPORT=graph_http
M15_CONNECT_WHATSAPP_CLOUD_STAGE=meta_test_number
M15_CONNECT_CLOUD_TEST_TENANT=soprolife
M15_CONNECT_CLOUD_TEST_WABA_ID=<dígitos>
M15_CONNECT_CLOUD_TEST_PHONE_NUMBER_ID=<dígitos>
M15_CONNECT_CLOUD_TEST_DISPLAY_PHONE=<número de TESTE da Meta, E.164 sem +>
M15_CONNECT_CLOUD_APP_SECRET=<segredo do app>
M15_CONNECT_CLOUD_VERIFY_TOKEN=<token de verificação>
M15_CONNECT_CLOUD_ACCESS_TOKEN=<token de usuário do sistema>
M15_CONNECT_CLOUD_TEST_RECIPIENTS=<1 a 5 telefones de testadores, vírgula>

# Instagram — conta de teste
M15_CONNECT_INSTAGRAM_STAGE=homologation
M15_CONNECT_INSTAGRAM_TENANT=soprolife
M15_CONNECT_INSTAGRAM_ACCOUNT_ID=<id da conta profissional de teste>
M15_CONNECT_INSTAGRAM_APP_SECRET=<≥16, diferente do WhatsApp>
M15_CONNECT_INSTAGRAM_VERIFY_TOKEN=<≥16>
M15_CONNECT_INSTAGRAM_ACCESS_TOKEN=<token, diferente do WhatsApp>
M15_CONNECT_INSTAGRAM_TESTERS=<1 a 5 IGSIDs>

# Chat — ambiente isolado
M15_CONNECT_WEBCHAT_WIDGET=true
M15_CONNECT_WEBCHAT_STAGE=homologation
M15_CONNECT_WEBCHAT_TENANT=soprolife
M15_CONNECT_WEBCHAT_ORIGINS=https://<host do ambiente isolado>
M15_CONNECT_WEBCHAT_SESSION_KEY=<≥32 bytes, exclusiva>
M15_CONNECT_WEBCHAT_INVITES=<1 a 5 convites>

# Anthropic — só o script sintético
M15_CONNECT_SOPRANA_LLM_PROVIDER=off            # atendimento continua com texto literal
M15_CONNECT_SOPRANA_LLM_HOMOLOG_API_KEY=<chave própria da homologação>
M15_CONNECT_SOPRANA_LLM_EXTERNAL_MODEL=<modelo conferido na documentação oficial>
M15_CONNECT_SOPRANA_LLM_PRICES=<preços vigentes>
M15_CONNECT_SOPRANA_LLM_PAUSE_FILE=<caminho em var/>
```

Callbacks no painel da Meta: `https://<host>/api/v1/connect/callback/whatsapp/<phone_number_id>` e
`…/instagram/<ig_id>`, com os verify tokens acima. Assinaturas: `messages` (Instagram também `messaging_seen`).

Conferência: na Saúde operacional › Integrações, WhatsApp, Instagram e chat devem aparecer na etapa acima e sem
pendências de credencial. Um `503 <código>` indica a variável faltante ou reaproveitada; o valor nunca aparece.

## 3. Roteiro ponta a ponta (dados sintéticos, nenhum paciente real)

Repetir para WhatsApp (número de teste), Instagram (conta de teste) e chat (ambiente isolado). Para cada canal, anotar ✅/❌ e o horário.

| # | Etapa | Ação | Esperado |
|---|---|---|---|
| 1 | Mensagem recebida | O testador envia "Olá, quero agendar uma espirometria" | Conversa na fila de atendimento; reentrega da Meta não duplica |
| 2 | Marca e intenção | Abrir a conversa | Marca `soprolife` e intenção de agendamento; remetente mascarado |
| 3 | Privacidade | Testador escreve "não quero mais receber mensagens"; depois, Central de Privacidade › solicitação do titular | Contato bloqueado e nada mais sai; a solicitação mostra as pendências jurídicas. O **aviso automático de 1º contato** (`M15_CONNECT_PRIVACY_ONBOARDING`) só roda em simulação, por desenho: testar na rodada simulada do mesmo ambiente. Ligá-lo em canal real exige autorização própria |
| 4 | Base aprovada | Perguntar "Qual o horário de atendimento?" | Rascunho de resposta com o texto literal publicado, sem IA |
| 5 | IA sintética | No servidor: `scripts/soprana_llm_homologacao.py --real --max-total-tokens 20000 --report homolog.md` | Relatório de custo e qualidade; só identificadores saem; para no teto |
| 6 | Aprovação humana | O atendente revisa e aprova o rascunho | Nada sai sem aprovação |
| 7 | Entrega | — | WhatsApp/Instagram: mensagem chega ao testador. Chat: aparece no widget e continua lá depois de reiniciar a API |
| 8 | Agendamento | O atendente agenda pela Agenda (guarda 07-B) | Reserva pendente criada; 2ª reserva da mesma pessoa no mesmo dia é recusada |
| 9 | Recibos | — | Status `sent` → `delivered` → `read` (WhatsApp/Instagram); chat: `delivered` no ack |
| 10 | Pausa | Saúde operacional › pausar o canal; depois "Pausar IA agora" | Callbacks recebem `503`; envio fica retido; o script da IA para |
| 11 | Transferência humana | O testador escreve "quero falar com um atendente" ou uma pergunta clínica | A conversa vai para a fila humana e a Soprana não responde |

Teste negativo obrigatório: um número ou IGSID fora da lista, ou um chat sem convite, é descartado ou recusado (403).

**Encerramento:** desligar `M15_CONNECT_RC_EXTERNAL_CALLBACKS`, remover as assinaturas no app Meta (humano),
apagar a chave de homologação e registrar o resultado. A próxima etapa é a **homologação assistida do número oficial 1775** (§5), com nova aprovação. O piloto 7192 foi eliminado.

## 4. Polling da caixa do chat (avaliado com o Codex)

O widget consulta `/inbox` a cada 4 s. Com no máximo 5 sessões, isso dá ~1,25 req/s, sem impacto. O `/inbox` não entra
na cota dos callbacks: é só leitura, com sessão HMAC e origem conferidas. **Requisito para o Codex:**
`limit_req` no nginx só para `…/webchat/*/inbox`, 1 req/s por IP com `burst=5 nodelay`. Assim as outras rotas não
são afetadas. O app não precisa mudar.

## 5. Homologação assistida do número oficial +55 21 99890-1775 (LIFE-OFFICIAL-WHATSAPP-FINAL)

Decisão de 07/12/2026: **+55 21 99890-1775** (`+5521998901775`) é o único número empresarial do Connect e
da Soprana. O piloto no WhatsApp pessoal final 7192 foi eliminado. Sequência: número de teste da Meta (quando
necessário) → homologação assistida do 1775 → operação gradual. **Esta branch não libera o 1775**
(`AUTHORIZED_UP_TO` segue `meta_test_number`).

### 5.1 Portões humanos (nesta ordem; nenhum é executado por IA)
1. **Meta confirma a elegibilidade da coexistência** do 1775 (WhatsApp Business convencional continua no celular).
2. **Autorização específica e escrita** do responsável para registrar/conectar o 1775 na Cloud API. Sem ela, não
   migrar, registrar, desconectar nem ativar.
3. Lista de **1 a 5 testadores autorizados** (equipe interna), aprovada por escrito.
4. Ensaio de **pausa imediata** (canal `paused` + "Pausar IA agora") e do **fallback** (atendimento pelo app Business).
5. Revisão de código que muda `AUTHORIZED_UP_TO` para `official_homologation_1775` — etapa própria, revisada.

### 5.2 Configuração (só depois do 5.1; `m15.env` 0600, fora do Git)
```
M15_CONNECT_WHATSAPP_CLOUD_STAGE=official_homologation_1775
M15_CONNECT_CLOUD_TRANSPORT=graph_http
M15_CONNECT_CLOUD_PROD_WABA_ID=<dígitos>
M15_CONNECT_CLOUD_PROD_PHONE_NUMBER_ID=<dígitos>
M15_CONNECT_CLOUD_PROD_DISPLAY_PHONE=5521998901775
M15_CONNECT_CLOUD_OFFICIAL_TESTERS=<1 a 5 telefones E.164 ou BSUIDs, vírgula>
M15_CONNECT_SOPRANA_AUTONOMY=false
M15_CONNECT_FUNNEL_BRIDGE=true            # mesmo número do receptor legado: sem dupla entrada
M15_CONNECT_RC_CONTROLS=true
M15_CONNECT_RC_EXTERNAL_CALLBACKS=true
M15_CONNECT_CLOUD_TEMPLATE_REGISTRY=<caminho absoluto do catálogo privado aprovado>
```
O código recusa outro número de exibição (`cloud_official_number_mismatch`), `phone_number_id` igual ao do
teste (`cloud_official_number_not_independent`) e lista de testadores vazia ou com mais de 5.

### 5.3 Abertura
1. `GET /api/v1/connect/rc/official-1775` (admin) sem bloqueios além de `pilot_outbound_closed`.
2. Canal em `inbound_only`; conferir mensagem de testador, eco do app (`smb_message_echoes`) e um lead por evento.
3. Envio humano controlado → `active` só com autorização da etapa. Falhou: `paused`, e o atendimento segue no app.
4. Observação (proposta): 48 h, ≥ 20 callbacks legítimos, ACK P95 ≤ 2 s, outbox ≤ 300 s, erros ≤ 1%, zero
   incidente crítico. Operação gradual (`production_1775`) só com a homologação assinada; autonomia segue desligada.
