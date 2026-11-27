# SoproLife Connect — checklist de ativação e rollback da Cloud API

Estado em 27/11/2026 (CONNECT-03-B): **nenhuma etapa real liberada.**
`app/connect/activation.py` tem `AUTHORIZED_UP_TO = "simulated"`; qualquer
outra etapa faz o Connect responder 503, e em produção ele continua 404.
A fonte da verdade da ordem, dos pré-requisitos e do rollback é
`activation.STAGES` (exposta em `GET /connect/status` → `activation_plan`).

Regras que valem para TODAS as etapas:

- uma etapa por vez, cada uma liberada por uma etapa de código revisada que
  muda `AUTHORIZED_UP_TO` — nunca só por variável de ambiente;
- segredos (`M15_CONNECT_CLOUD_*`) só no `m15.env` com permissão 0600, fora
  do Git, de argv, de log, de relatório e da tela;
- nada é reenviado sozinho: entrega incerta só sai por webhook de status com a
  nossa correlação ou por decisão humana (a Cloud API não tem idempotência);
- histórico de coexistência nunca é importado sem política escrita;
- rollback antes de investigar: primeiro voltar ao simulado, depois entender.

## Etapa 1 — número de teste da Meta (`meta_test_number`)

### Antes (humano, na Meta)

1. Perfil do portfólio completo e verificação iniciada.
2. App com caso de uso WhatsApp; token de **usuário do sistema** gerado (nunca
   token pessoal temporário).
3. Até 5 destinatários de teste verificados no painel do app — só números de
   pessoas da equipe que aceitaram participar.
4. Callback HTTPS público planejado (a rota pública do webhook é etapa própria;
   hoje só existe a rota de simulação, admin).

### Antes (código e servidor)

1. Etapa de código revisada: `AUTHORIZED_UP_TO = "meta_test_number"`.
2. `m15.env`: `M15_CONNECT_CLOUD_TRANSPORT=graph_http`,
   `M15_CONNECT_WHATSAPP_CLOUD_STAGE=meta_test_number`, IDs do número de teste,
   app secret, verify token, access token e `M15_CONNECT_CLOUD_TEST_RECIPIENTS`.
3. `GET /connect/status` → `whatsapp_cloud.real_transport.test_number_configured`
   = `true` e `test_config_problem` = `null` (se não, o código diz o que falta,
   sem mostrar valor).
4. Fora de produção; `M15_CONNECT_ENABLED` só no ambiente de teste.

### Verificar

- mensagem de um destinatário autorizado entra; de qualquer outro número é
  descartada sem gravar nada;
- resposta para destinatário autorizado é aceita (WAMID) e os status chegam;
  para não autorizado é recusada (`recipient_not_authorized`);
- erro 190/401 pausa os envios por 15 min (`graph_halted`) em vez de repetir.

### Rollback

1. `M15_CONNECT_CLOUD_TRANSPORT=simulated` e reiniciar a API.
2. Remover a assinatura do callback no painel do app (humano).
3. Revogar o token de usuário do sistema se houver suspeita de exposição.
4. Entregas `uncertain` ficam para decisão humana; nada é reenviado.

## Etapa 2 — piloto no WhatsApp Business final 7192 (`pilot_business_7192`)

### Antes

- Etapa 1 concluída e revisada por escrito.
- Coexistência via Tech Provider / Solution Partner **confirmada na Meta**
  (elegibilidade não presumida).
- Política escrita de armazenamento de conteúdo, endereço (BSUID/telefone) e
  histórico; decisão sobre contatos só com BSUID no CRM (`bsuid_crm.py`).
- Webhooks assinados: só `messages` e `smb_message_echoes`.
- Receptor legado e Connect sem dupla entrada para o mesmo número
  (`M15_CONNECT_FUNNEL_BRIDGE=true` com o mesmo `WHATSAPP_*`).
- Modelos utility aprovados no WhatsApp Manager e registrados no
  `whatsapp-templates.json` (hoje fictício) por humano.

### Rollback

1. Transporte simulado e reiniciar a API.
2. O app no celular continua funcionando (a coexistência não depende do Connect).
3. Offboarding da coexistência só por decisão humana na Meta; o histórico
   nunca foi importado.
4. O receptor legado continua como caminho de metadados do funil.

## Etapa 3 — produção no WhatsApp do Faustino, final 1775 (`production_1775`)

### Antes

- Piloto aprovado por escrito; cobrança e limites de mensagens conferidos.
- `M15_CONNECT_ENABLED` em produção autorizado por escrito.
- Plano de desligamento do caminho legado para o número.

### Rollback

1. Transporte simulado; reapontar o webhook para o receptor legado (humano, na Meta).
2. Manter o outbox: pendências não somem e não são reenviadas sem humano.
3. `M15_CONNECT_ENABLED=false` em produção se o problema for do Connect.
