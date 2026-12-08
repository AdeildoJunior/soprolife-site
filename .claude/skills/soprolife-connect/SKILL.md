---
name: soprolife-connect
description: Use em qualquer mudança no SoproLife Connect (app/connect/, rotas /connect/*) ou em integração de WhatsApp, Instagram ou chat do site com o Núcleo M15 — contrato de canais, identidade por telefone, Soprana, autonomia simulada, LGPD e bloqueios da Meta.
---

# Skill: SoproLife Connect

## Objetivo
Evoluir a plataforma omnichannel própria do Centro de Comando Life sem quebrar
o receptor WhatsApp existente e reutilizar as entidades canônicas. Contrato
vigente em `docs/SOPROLIFE_CONNECT.md`.

## Antes de mexer
1. Ler `docs/SOPROLIFE_CONNECT.md` e a seção Connect do contexto mestre.
2. Rodar `pytest tests/test_connect.py tests/test_connect_persistence.py tests/test_whatsapp.py tests/test_funnel.py tests/test_followups.py`.
   Para a parte PostgreSQL (concorrência, triggers, dump, restauração), subir um
   banco DESCARTÁVEL (`podman run --rm -d --tmpfs /var/lib/postgresql/data … postgres:16-alpine`)
   e exportar `M15_TEST_POSTGRES_URL` e `M15_TEST_PG_CONTAINER`. O schema `public` é recriado.
3. Confirmar que `M15_CONNECT_ENABLED` continua `false` por padrão e que o modo
   `simulation` segue recusado com `M15_ENV=prod`.

## Mapa
- `app/pix_lab/` — Pix persistente de laboratório. Use PostgreSQL descartável
  em loopback, com nome `pix_lab_*`, e siga o README do módulo.
  Preserve aprovação independente por snapshot, txid estável e PSP simulado.
  A baixa e a liquidação compartilham a transação do inbox e usam
  `FinancialEntry` como fonte canônica. Preserve divergências para revisão.
  Painel (`routers/pix_lab_panel.py`), exceções/resoluções (`operations.py`) e
  workers (`workers.py`, CLI `worker.py`): nunca dar baixa fora de
  `accept_late` de valor exato; toda decisão por gestor ≠ preparador, motivo do
  vocabulário fechado; workers nascem pausados e rodam um por vez. Tabela nova
  no `schema.sql` exige entrar nos TRUNCATE dos testes PostgreSQL.
  Emissão: `_authorize_issue` revalida receita e lease DENTRO da transação do
  PSP simulado; obrigação divergente vai para `review`, nunca QR/aviso.
  Banco `pix_lab_*` precisa estar VAZIO por módulo de teste: módulo novo cria o
  seu (ver `pix_db` em `tests/test_connect_integration_04.py`).
- `app/mcp_local/` — stdio, só leitura; tenant obrigatório e igual; fato só com
  aprovação no catálogo `public_facts.py` (marca + versão + texto exato).
- Webhook de status NUNCA espera o portão de transporte: `_apply_status` usa
  `conversation_try_lock` e estaciona sob `status_lock` se a entrega está em
  `sending`. Qualquer caminho novo que trave a conversa durante o envio precisa
  do mesmo cuidado.
- `app/connect/monitoring.py` + `monitor.py` — monitoramento só com agregados
  (nunca conteúdo/telefone/nome); alerta novo = código em `ACTIONS` com
  responsável e ação do runbook `docs/CONNECT_RUNBOOK_RC.md`, limiar em `DEFAULTS`.
- Controles do RC (`channel_controls.py`): conta sem linha = PAUSADA; em demo ou
  teste com `M15_CONNECT_RC_CONTROLS=true`, abrir as contas antes de qualquer
  fluxo pela API (`scripts/connect_rc_channels_sintetico.py`). Migration nova:
  atualizar TODOS os testes que fixam o head (6 arquivos + cadeia M63).
- Painel `js/connect-health.js` + ensaio `/connect/monitoring/drills`: cenário
  novo = entrada em `SCENARIOS` e caso em `simulate()`; nunca ler/gravar dados.
- Rollback para antes do RC-SECURITY perde a pausa por canal: fechar por flag.
- Candidata final: seguir `docs/CONNECT_RC_FINAL_READINESS.md`. Rodar a
  regressão completa com PostgreSQL descartável, o ensaio de carga
  `tests/test_connect_resilience.py` e `scripts/connect-rc-drill.sh` no painel.
  Verificar upgrade a partir da base produtiva e rollback de binário sem
  downgrade de schema, mantendo o HOTFIX-413 nos dois bundles. Use portas e
  contêineres exclusivos, inclusive na demo. A sequência externa é número de
  teste Meta (quando necessário) → homologação assistida do 1775 → operação gradual 1775, com aprovação registrada em cada etapa.
- Número oficial ÚNICO do Connect/Soprana: +55 21 99890-1775 (`OFFICIAL_E164`, conferido
  exatamente). O piloto 7192 foi eliminado (07/12/2026): não recriar etapa, variável nem rota.
  O 7192 do funil público (`funil/`) é contato comercial, não configuração do Connect.
  Homologação do 1775 = testadores autorizados (`M15_CONNECT_CLOUD_OFFICIAL_TESTERS`, 1–5),
  atendimento humano, pausa imediata, fallback no app Business (coexistência).
- HOTFIX-413 (permanente em toda release): o proxy
  `painel-soprolife/scripts/command-center-local-server.py` aceita multipart de
  até 26 MiB em `POST /laudos/assinatura-externa/enviar` (além de `/laudos` e
  das rotas EEG). Ao integrar ou mexer no proxy, manter a regra e rodar
  `test_command_center_m15_proxy.py`.
- UI da caixa: nunca recriar controles clicáveis na releitura automática;
  atualizar no lugar (clique perdido no Firefox).
- Validação conjunta de falhas: `tests/test_connect_integration_04.py`
  (timeout, perda de trava, revogação, idempotência, concorrência).
- `app/connect/contracts.py` — tipos canônicos; `tenant` obrigatório; `UntrustedText`.
- `app/connect/adapters.py` — `ChannelAdapter` (verify bytes → parse → send);
  `SimulatedAdapter` (só identificadores fictícios); `MetaPendingAdapter` (bloqueado).
- `app/connect/engine.py` — regras: idempotência, estados, handoff, envio
  aprovado, retenção, exclusão, preferências allowlist, métricas. Sem estado:
  toda operação pública é `_run(fn)` numa unidade de trabalho do repositório.
- `app/connect/store.py` — `InMemoryStore` (demo/unidade, rollback por cópia)
  e `SqlStore` (tabelas `connect_*`, `ON CONFLICT … RETURNING`, `FOR UPDATE`,
  `version`, retry, auditoria `connect.*` em `audit_logs`).
- `app/connect/crypto.py` — AES-256-GCM, chaves versionadas, AAD marca|classe|id.
- `app/connect/maintenance.py` — expurgo em lotes, rotação, livro de eliminações.
- Migration `c271126cnx` — só tabelas `connect_*` + triggers PG de defesa.
- `app/connect/soprana.py` — triagem determinística + base versionada aprovada.
- `app/connect/directory.py` — porta somente-leitura para pessoas/consentimentos.
- `app/routers/connect.py` — API com RBAC existente e `can_access_eeg`.
- `fixtures/connect/knowledge-base.json` — base FICTÍCIA (não é aprovação real).

- Privacidade (§3Y, `privacy.py`): ciência da política ≠ consentimento; recusar a política nunca nega
  atendimento humano; finalidade nova = entrada em `OPTIONAL` + `QUESTIONS` + `purposes` das duas políticas;
  mudar texto de finalidade = subir a versão dela (força reconsentimento); equipe só recusa/revoga; livro
  só INSERT; botões validados com `fullmatch` (o `$` do Python aceita `\n` final). Ativação real só com
  política `aprovada` + migração Alembic + passagem pelo portão de autonomia/outbox.
- Histórico do iPhone (§3X): só pelo extrator local + revisão por conversa; nunca ler outro arquivo do
  backup, nunca mudar a criptografia do aparelho, nunca enviar a LLM; uma fonte de histórico por número.
- Copiloto (§3W): escrita só via `confirm` com token HMAC da ação exata; nova escrita = incluir em
  `WRITE_PATHS` com revisão; nunca preparo clínico/financeiro/fiscal/Pix; intérprete LLM só `mock`.
- `app/connect/copilot.py` — copiloto interno (§3V): só rotas existentes com a credencial do usuário;
  nunca escreve (preparo + confirmação humana); nada de ferramenta para financeiro/fiscal/clínico/Pix de escrita.
- `app/connect/knowledge_map.py` — contas teste Meta e oficial 1775, janela de 24 h do histórico e mapa de
  capacidades (§3U). Toda capacidade nova reaproveita rota existente; clínico/financeiro/fiscal = `nunca`.

## Regra permanente de testes e economia (CONNECT-CONSOLIDATION-FINAL)
- Rodar SOMENTE os testes diretamente afetados pela mudança.
- Conferir a coleta antes de executar (`pytest --collect-only -q <arquivos>`): nenhum diretório solto.
- PROIBIDO executar a suíte completa sem autorização explícita do usuário.
- Não repetir testes já aprovados na mesma entrega.
- Toda execução com limite de duração (`timeout`) e progresso gravado em arquivo, para detectar travamento.
- Evitar consultas repetitivas, documentação redundante e desperdício de tokens.

## Integração com a base fiscal

- A candidata `codex/connect-production-sync` une `cd8f6b7` à versão fiscal
  `bbfc243`. Inventarie as descendentes antes de escolher uma nova candidata.
  Preserve a worktree da PRIVACY-03 enquanto houver trabalho em curso.
- A revisão Alembic `m261204cnxf` converge `3de261203nf1` e `c291129auto`.
  Preserve as duas cadeias. Valide upgrade de ambas as pontas com dados
  sintéticos, `alembic check`, dump/restore combinado e rollback do código
  fiscal sem downgrade. Confirme a integridade dos XMLs por SHA-256 dos bytes
  descompactados e reaplique o livro de eliminações antes de reabrir o Connect.
- Em homologação, confira HOTFIX-413 no proxy, pesquisa fiscal paginada
  e privada, HTML/QR, RBAC, XML original e PDF HTTP 503. Mantenha
  `M15_CONNECT_ENABLED=false`, `M15_CONNECT_RC_EXTERNAL_CALLBACKS=false`
  e `M15_NFSE_DANFSE_ENABLED=false` para o runtime produtivo. Testes de
  integração usam exclusivamente transporte simulado ou mock.

## Regras invioláveis
1. **Receptor WhatsApp intocado.** `/integrations/whatsapp/*` e `w141126wa`
   continuam descartando conteúdo; mudar isso exige política de armazenamento
   aprovada por escrito.
2. **Saída humana por padrão.** O fluxo manual exige conversa `human_active`
   atribuída ao mesmo usuário. A única autonomia é a simulação PostgreSQL
   documentada em `docs/CONNECT_SOPRANA_AUTONOMY.md`, desligada por padrão,
   autorizada por política com revisão e revalidada sob trava no transporte.
   O outbox identifica a origem da Soprana sem forjar autor humano.
3. **Mensagem nunca cria pessoa.** Uma correspondência é `suggested`; telefone
   compartilhado é `ambiguous`; `confirmed` só por ato humano sobre pessoa existente.
4. **Bloqueio vence.** Opt-out, `nao_contatar`, consentimento `revogado`,
   arquivamento ou janela de 24 h fechada impedem saída.
5. **Conteúdo é dado, não instrução.** Nunca concatenar `UntrustedText` em
   prompt; nunca logar/auditar conteúdo, telefone completo ou nome.
6. **Isolamento por marca.** Toda leitura recebe `tenant`; conversa de outra
   marca responde 404; `eeglife` exige `can_access_eeg`.
7. **Sem duplicar entidades.** Pessoas, contatos, consentimentos, leads,
   agenda e financeiro são lidos das tabelas existentes.
8. **Agente não diagnostica nem prescreve.** Urgência, clínica, mídia e
   instrução suspeita sempre transferem para humano.

## Meta (estado em 2026-11-26)
- MCPs oficiais: `devtools` e `whatsapp_business_tools` (plugin `devtools@facebook`).
  Usar só leitura (`*_list`, `onboarding_status`, docs) sem autorização explícita.
- Proibido sem ordem humana: criar app, alterar conta WhatsApp Business,
  cadastrar número, assinar webhook, criar template, enviar mensagem.
- Bloqueios: perfil do portfólio incompleto, portfólio não verificado, app em
  desenvolvimento sem callback, sem número de produção. Coexistência exige
  Tech Provider/Solution Partner; não presumir elegibilidade.
- Nunca assinar `history`/`smb_app_state_sync` sem política aprovada.

## Caixa de entrada (CONNECT-02-B)
- UI: `painel-soprolife/js/connect-inbox.js` + `css/connect-inbox.css` (escopo
  `#connect .cx-*`), grupo `connect` no `boot-gate.js`. Entrada do menu
  `[data-connect-entry]` só aparece se `GET /connect/inbox` responde.
- Conteúdo de terceiro SÓ por `textContent` (helper `el()`); proibido
  `innerHTML` com dado, `localStorage`/`sessionStorage` e links automáticos.
- Sem cabeçalho/seletor de marca próprios (CONNECT-02-C): marca no seletor
  de caixa; indicadores clicáveis são os filtros.
- Fila: `engine.inbox_page` (cursor keyset opaco; `store.queue_key` = ordem e
  `queue_sort` = ordenação em memória — manter iguais ao `ORDER BY` do SQL).
  Urgência só antecipa conversa aberta.
- Cargas concorrentes da fila: só vale a mais recente (`queueSeq`); sem isso,
  trocar filtro rápido somava duas respostas.
- O proxy local só repassa cabeçalhos da allowlist: a entrada simulada
  assinada (`X-Connect-Signature`) vai direto à API em loopback nos testes.
- Mudou UI? `node painel-soprolife/scripts/test-connect-inbox-browser.cjs`
  (Chromium+Firefox) e trocar o `?v=` dos assets alterados.
- Demo para o usuário: `bash painel-soprolife/scripts/connect-local-demo.sh`.

## Outbox, atualização automática e busca (CONNECT-02-C)
- Resposta = mensagem + `Delivery` no MESMO agregado/transação; envio só em
  `engine.dispatch` (fora da transação, sob lease). Nunca chamar
  `adapter.send` dentro de `_run`. `reply_key` obrigatório (428).
- Estados e regras em `docs/SOPROLIFE_CONNECT.md` §3C e no runbook R3.
  `DeliveryUncertain` exige correlação por status ou confirmação do provedor.
  Graph real mantém a entrega incerta bloqueada para reenvio mesmo com ação
  humana (`delivery_requires_provider_confirmation`). Onde o fluxo permite
  retry, a chave permanece o ID da entrega.
- `_claim` revalida `_outbound_block` a cada tentativa: bloqueio novo cancela.
- Opt-out e eliminação cancelam entregas abertas (`_cancel_open`).
- Carimbo da tela = `Conversation.version`; qualquer mudança no agregado
  (mensagem, rascunho, entrega) sobe a versão (SQL `flush` e memória).
  Ler/abrir NÃO muda a versão (marca de leitura é tabela à parte).
- Busca vai no corpo (`POST /inbox/search`): nome nunca em URL/log/trilha.
  Por nome/código só acha identidade CONFIRMADA de cadastro elegível.
- Soprana: tópicos em `soprana.TOPICS` (ordem = precedência); a base recusa
  texto aprovado com preço/endereço/horário/número (`_INVENTED_FACT`).
- Falhas simuladas: `POST /sim/faults` (admin) ou
  `SimulatedAdapter.inject_faults`. O “provedor” simulado lembra entregas só
  no processo: após reinício, `lookup` responde “não sei”.
- UI: `SoproConnect.polling()/configure()/tick()/reveal()` existem para
  teste; ciclo pausa com aba oculta, fora de `#connect` e sem sessão.
- Testes: `tests/test_connect_outbox.py` (+ PostgreSQL) e o teste de navegador
  (`CONNECT_BROWSERS=chromium,firefox`).

## WhatsApp Cloud API (CONNECT-03-A)
- `app/connect/cloud_api.py` (adaptador `whatsapp_cloud`). Contrato §3D de
  `docs/SOPROLIFE_CONNECT.md` — confirmado na doc oficial via MCP; reconfira
  antes de mudar envio, status ou erros.
- A Cloud API NÃO tem idempotência nem consulta pela nossa chave: `lookup()`
  responde `None`. Incerto só sai por webhook de status com
  `biz_opaque_callback_data` (= id da entrega) ou por decisão humana.
- 200 da Graph = `provider_status=accepted`, não envio. `sent/delivered/read/
  failed` só por webhook; ranking monotônico (`PROVIDER_RANK`), `failed`
  depois de `delivered/read` é ignorado; `failed` depois do aceite mantém
  `sent` e pede humano (`Delivery.attention`).
- Remetente pelo BSUID (telefone pode faltar). Endereço de resposta só em
  `connect_channel_addresses` (AES-GCM, kind `address`); apagar em
  eliminação/opt-out; sem endereço ⇒ cancela, nunca adivinha.
- Erro novo da Graph? Classificar por `code` em `RETRYABLE`/`DEFINITIVE`;
  502/5xx sem corpo da Graph ⇒ `DeliveryUncertain`.
- Modelos: `fixtures/connect/whatsapp-templates.json` é FICTÍCIO; só
  `APPROVED`+`utility` da mesma marca; a mensagem guarda a especificação.
- Ecos `smb_message_echoes` espelham a resposta feita no app (autor `None`);
  nunca abrem conversa. `history`/`smb_app_state_sync`: descartar
  (`coexistence.py`), nunca importar sem política aprovada.
- Funil/CRM: `funnel_bridge.py` chama `services.whatsapp.process` com a
  MESMA chave de evento do receptor — não reimplementar o funil nem tocar o
  receptor. Só com `M15_CONNECT_FUNNEL_BRIDGE=true` e mesmo número.
- Ativação: `activation.AUTHORIZED_UP_TO = "simulated"`. Avançar (teste Meta (quando necessário) →
  homologação assistida do 1775 → operação gradual 1775) exige etapa própria revisada;
  o adaptador recusa transporte não simulado e número fora da faixa fictícia.
- Simulação: `/sim/cloud/{pnid}/webhook`, `/sim/cloud/statuses`,
  `/sim/cloud/faults` (admin). Segredos da simulação DERIVADOS do
  `M15_CONNECT_SIM_SECRET` (`connect.build_cloud_simulation`).
- Testes: `tests/test_connect_cloud.py` (+ PostgreSQL: concorrência, corrida
  status×resposta HTTP, migration) e o teste de navegador.

## Transporte real (CONNECT-03-B) — preparado, desligado
- `graph_http.HttpGraphTransport` só monta com etapa real autorizada; o build
  fica em `AUTHORIZED_UP_TO = "simulated"`. Liberar etapa = etapa de código
  revisada + checklist `docs/CONNECT_CLOUD_ATIVACAO.md`. Nunca liberar por env.
- Testar o cliente SÓ com `httpx.MockTransport` e etapa liberada por
  monkeypatch dentro do teste (`test_connect_cloud_real.py`). Proibido rede.
- Conexão falha ⇒ `TransportNotSent`; falha depois de escrever ⇒
  `TransportUncertain` (incerto, sem reenvio). Nada de retry no httpx.
- Config do número de teste: `cloud_config.cloud_test_config` (fail-closed,
  1–5 destinatários). `describe()` é o único que vai para tela: booleanos.
- Status sem entrega casada vira `connect_pending_statuses` (sem PII) e é
  reaplicado quando a entrega ganha o WAMID; expira em 7 dias.
- Contato só com BSUID: nunca criar pessoa/lead/intake; só contar
  (`bridge.bsuid_only`). Vínculo futuro = `bsuid_crm.crm_bsuid_ref` + humano.
- Testes PostgreSQL que fazem downgrade/drop: banco próprio por módulo
  (`tests/_pg_isolation.isolated_database`). Nova migration ⇒ mover os pinos
  de head em test_migrations, fase2a, m26_34, m61, m26_integration e m63.

## Soprana Intelligence — regras vigentes (05-A → 05-E)
- Código: `app/connect/intelligence.py` (Brain), `facts.py`, `learning.py`,
  `llm.py`, `routers/soprana.py`, `js/soprana-intelligence.js`,
  `js/soprana-medical-review.js`. Contrato §3F–§3L.
- Texto da base é LITERAL e passa por `guard_text` + `guard_personal`: nunca
  preço, horário, endereço, número (só 192), contato, link ou instrução.
  Valor operacional SÓ por fato verificado (preço do catálogo existente,
  unidade `partner_units` lida ao vivo e autorizada por marca, pagamento do
  vocabulário do financeiro), renderizado pelo sistema.
- Aprovação: gestor SÓ no caminho operacional estruturado — corpo, título e
  palavras-chave de `OPERATIONAL_TEMPLATES/TITLES/KEYWORDS` (palavras-chave
  separadas por `KEYWORD_SEP` em `review_texts`); qualquer campo livre,
  categoria não operacional ou termo clínico/orientação ⇒ `medico`
  (`check_reviewer`). Vocabulário só ESCALA. Publicar: gestor. Quatro olhos
  no serviço e em CHECK. Médico puro usa só `/clinical-queue` (template
  aninhado, montado após a fila responder).
- Decisão editorial: SEMPRE `Brain._article(..., lock=True)` (artigo antes da
  versão) antes de ler/criar versões; base de proposta = versão PUBLICADA
  viva (nunca `versions[-1]`); sinal também.
- Aprendizado: atendimento envia só SINAL (`kb:slug@vN` + motivo fechado,
  sem texto — CHECK no banco); texto editorial só por gestor com
  `attest_institutional`. Conteúdo existe só enquanto `pending`, lido só por
  quem revisa; derivado rastreado por `from_proposal_id`.
- Metadados editoriais em vocabulário fechado (`CHANGE_REASONS`,
  `PROPOSAL_REASONS`, `FACT_NOTES`). Trilha só com chaves de
  `audit.ALLOWED_KEYS` — chave nova precisa entrar lá (senão é descartada).

## Soprana no atendimento e LLM
- Ordem inviolável no motor: triagem fixa → ELEGIBILIDADE (supressão,
  lápide, validade, janela, estado, política de contato) → base. Inelegível
  ⇒ nenhuma consulta, nenhum prompt.
- LLM (`llm.py`): o provedor recebe só conhecimento autorizado + consulta
  estruturada (`query_terms`), nunca mensagem/histórico; devolve só JSON de
  SELEÇÃO; o texto é `render_selection`. Nunca reintroduzir texto livre do
  modelo no rascunho nem enviar conteúdo recebido ao provedor.
- `LLM_AUTHORIZED = {"mock"}`; local/externo só com `httpx.MockTransport` até
  etapa própria (DPA, LGPD, SDK oficial `anthropic`). Nada de `tools`.
- Orçamento: só `Budget.reserve/adjust`; uso por `UsageLedger` (transação
  independente no PostgreSQL); falha conta tentativa e retém a reserva.
- Rascunho `kb:` guarda a seleção/versões em `facts`; `_knowledge_block` em
  `_reply` e `_claim`, e `send_guard` no transporte (FOR SHARE). Revalidação
  assistida = re-renderizar e comparar o texto. Despachante precisa de
  `with_knowledge` (`worker.make_engine`).
- Laboratório: triagem antes da busca; pergunta não é gravada.

## Laboratórios, demo e testes
- Homologação de conversação da Soprana: `python -m app.connect.soprana_homologation`
  no Núcleo M15. Usa app independente em loopback, PostgreSQL efêmero próprio,
  relógio e contas fictícias. A lista de conhecimento entra como rascunho e
  qualquer aprovação é manual e local. Ver `docs/CONNECT_SOPRANA_HOMOLOGATION.md`.
- `history_lab.py`/`.sql` é ensaio OFFLINE: não importar do app, sem
  migration para `connect_lab_*`. Esquemas `omni_*`/`connect_commercial_*`
  ficam fora do Alembic (fixture `lab` instala no banco descartável).
- Demo unificada: `scripts/connect-unified-demo.sh` (PostgreSQL efêmero) +
  `connect-unified-demo-shots.cjs`; seeds sintéticos usam `_composer` e a
  mesma regra de rota da aprovação (`KEYWORD_SEP`).
- UX final (§3S do contrato): prévia da fila atrás de `M15_CONNECT_INBOX_PREVIEW` (padrão
  false) e sem texto sensível; telefone compartilhado só aceita a pergunta FIXA
  `IDENTITY_QUESTION` (nunca texto livre, nunca citar nome); agenda na conversa só pelo funil
  canônico; ações da caixa seguem `allowedActions` (estado + dono). Teste visual:
  `scripts/test-connect-ux-final-browser.cjs` contra a demo ao vivo.
- Demo pelo celular: `scripts/connect-demo-mobile.sh start|status|stop` (tailnet
  only, sem root). `tailscale serve`/`cert` exigem root aqui (usuário não é
  operator); por isso a borda é socat TLS no IP do tailnet. Não registrar nó
  novo no tailnet nem usar Funnel.
- PostgreSQL de teste: `M15_TEST_POSTGRES_URL` (+ `M15_TEST_PG_CONTAINER` para
  dump/restauração); tabela nova do Connect/Soprana entra em `CONNECT_TABLES`
  (`test_connect_persistence.py`) para o TRUNCATE entre testes.
- `report-workflow.js` e `.css` sobem de versão JUNTOS (pino em
  `test_m25_29e_pos_assinatura_downloads.py`).
- Envio: nunca chamar adaptador fora de `_transport_gate`; nunca gravar o
  resultado (`settle`) com o portão aberto (trava a si mesmo). Gravador novo
  de política de contato deve travar a linha que o portão lê (pessoa FOR
  UPDATE, conversa, ou trava consultiva da persona). Limites: 3 s de espera,
  `TOTAL_TIMEOUT_S`+5 s de retenção.
- LLM: só identificadores no prompt (`CONTROLLED_TERMS`, refs, categorias,
  ids/tipos de fato); termo novo entra no vocabulário por código revisado.
  Reservar o teto (`token_ceiling` + saída máxima); nunca ajustar para cima.
- Agenda: ordem `agenda_guard.LOCK_ORDER`; sequência de códigos SEMPRE por
  último (alocar o código depois da guarda e do reaproveitamento).
- Agenda: toda criação/movimento de reserva pendente passa por
  `services/agenda_guard` (pessoa travada ANTES do lead/exame). Nunca
  duplicar a regra no Connect nem travar em outra ordem (impasse).
- Caixa: `loadQueue(false)` marca `state.loadingMore`; `refreshQueue` cede a
  vez. Não remover (era a intermitência do Firefox na paginação).
- Widget do chat: `scripts/test-connect-widget-browser.cjs` (exige
  `M15_TEST_POSTGRES_URL`; intercepta `https://<marca>.example` e repassa à
  API local com `X-Forwarded-Proto: https`).
- Guardas são heurísticas — nunca descrever como anonimização.

## Persistência (CONNECT-02-A)
- Conteúdo (mensagem, rascunho, preferência) só entra no banco por
  `SqlStore.seal`; nunca coluna de texto claro, índice, busca ou cache.
- Nova ação de trilha: acrescentar em `store.TRAIL_ACTIONS`; `contexto` precisa
  casar `^[a-z0-9_.@:-]{1,80}$`. Nada de texto livre em `audit()`.
- Mudou estado/coluna da conversa? Atualizar `_conv_fields`, `_to_conversation`,
  model, migration e os CHECKs dos dois lados.
- Opt-out grava `connect_suppressions` (append-only); eliminação grava
  `connect_erasures`. Nenhum dos dois é apagado por expurgo.
- Restaurar backup ⇒ `python -m app.cli connect reaplicar-eliminacoes <livro>`
  ANTES de reabrir acesso.
- psycopg 3 devolve `rowcount=-1` em `INSERT … ON CONFLICT`: usar `RETURNING`.
- Testes PG: fechar toda sessão (sessão "idle in transaction" trava o TRUNCATE
  do teste seguinte); `audit_logs` é append-only e acumula — medir por delta
  ou por `entidade_id`.

## Alembic na integração final (05/12/2026)
- Head única `m261205prvx` = união vazia de `m261204cnxf` (fiscal+Connect) e
  `c041204prv` (privacidade). `c041204prv` mantém o pai `c291129auto` porque já
  estava aplicada nos bancos da demo e do laboratório Soprana: nunca reescrever
  `down_revision` de revisão já aplicada em banco a preservar.

## Cache do proxy (75c2e4a, 06/12/2026)
- Toda resposta de `/api/m15/connect` e `/connect/*` sai com `Cache-Control:
  private, no-store` + `nosniff`, sobrescrevendo o upstream e também em 401/403/404.
  O limite é o segmento: `/connectivity` não é Connect. Regressão:
  `CONNECT_CACHE_ONLY=1 node scripts/test-connect-inbox-browser.cjs`.
- Fixture de modelos: `sl_lembrete_exame` (aprovado, utility, PRIVACY-02) aparece no
  seletor fora da janela de 24 h; o teste de navegador escolhe modelo por rótulo, nunca
  por índice.
- Suítes health/pix/widget exigem `M15_TEST_POSTGRES_URL` (PG efêmero via podman);
  ux-final exige `CONNECT_DEMO_SENHA` da demo.

## Soprana operacional (SOPRANA-OPERATIONAL-01)

- Provedor externo SÓ pelo SDK `anthropic` 2.x (transporte `httpx2.MockTransport` nos testes; `httpx.MockTransport` não serve).
  Real continua bloqueado em `LLM_AUTHORIZED`; homologação sintética: `scripts/soprana_llm_homologacao.py` (`--real` sai 3).
- `Budget(db, daily, monthly)`: `monthly=None` = sem teto; `0` = FECHADO. `monthly_ceiling(settings)` aplica o teto em USD.
- Consumo por finalidade grava `provedor:finalidade` (String(20)); `usage_summary` mantém `providers` agregado (compatível).
- Ação de trilha nova exige entrada em `store.py` (allowlist) — senão `connect_trail_action_not_allowed`.
- `audit_logs` não é truncado entre testes PG: contar por diferença.
- Head do Alembic: `m261207fin` (união vazia de `t261207spx` + `p261206plt`, FINAL-CONSOLIDATION-01). Ao integrar outra migração, criar revisão de união e repinar os testes de head.
- Privacidade: fiscal/clínico protegidos no código (o JSON não muda isso); nunca preencher base legal, prazo,
  responsável ou fornecedor "aprovado" sem decisão humana.
- Teste de navegador da missão: `scripts/test-soprana-operational-browser.cjs` (demo unificada ao vivo).

## Piloto final (PILOT-FINAL-01)
- Instagram e chat do site têm adaptador REAL em `app/connect/meta_channels.py`; etapa por canal em
  `CHANNEL_AUTHORIZED_UP_TO` (hoje `simulated`). Avançar = etapa de código revisada, nunca variável.
- IGSID fictício nas fixtures: `9000000xxxxxx`; IG_IDs `178400000000001x1`. Sessão do widget `ws-<24 hex>`.
- Endereço de resposta aceita `igsid`/`session` só depois da migração `p261206plt` (CHECK do banco).
- Widget: POST em `session|messages|inbox` (GET da mesma origem não manda `Origin`). O proxy local
  repassa só `Origin` e `X-Connect-Session` além da lista antiga; ele BLOQUEIA `PUT` (use POST).
- Arquivo estático do painel exige sessão: a página do widget de teste abre depois do login.
- IA externa: `LLM_EXTERNAL_AUTHORIZED_UP_TO` (hoje `blocked`); guarda de dado pessoal em
  `AnthropicProvider.complete`; pausa por arquivo `M15_CONNECT_SOPRANA_LLM_PAUSE_FILE`.
- Governança: rascunho em `privacy_governance_drafts` nunca vale; `effective_governance(db)` usa a
  última revisão APROVADA sobre o JSON. Prazo de retenção sempre estruturado e finito.

## Encerramento (CLOSURE-01)
- A caixa do chat do site NÃO tem estado em memória. Ela é lida por `engine.webchat_mailbox` a partir de
  `connect_outbox` (`sent`), e `WebchatAdapter.send` só devolve a ref determinística `ref_for(chave)`.
  Quem precisar mexer na caixa mexe na outbox, não no adaptador.
- O `ack` do widget move `provider_status` para `delivered`, sem regredir. Ack de outra sessão ou marca é ignorado.
- Homologação de Instagram/chat: `channel_config.py` (m15.env). Construtor e transporte recusam enquanto
  `CHANNEL_AUTHORIZED_UP_TO` estiver em `simulated`. Avançar continua sendo etapa de código revisada.
- `history_import.py` é o único módulo além de `history_lab.py` que cita o laboratório. Os testes proíbem que
  outro módulo o importe.

## Relatório de entrega (regra permanente)
- Salve o relatório vigente em `~/Documentos/Relatorios-IA/` no arquivo
  canônico do agente (`SOPROLIFE_CONNECT_CODEX.md` ou
  `SOPROLIFE_CONNECT_CLAUDE.md`). Arquive a versão anterior em `Arquivados/`
  com nome datado, preservando versões existentes. No computador, informe
  apenas o caminho. Exiba o relatório integral em bloco copiável somente
  quando o usuário informar que está pelo celular.
- Enxuto e só da ÚLTIMA entrega, nesta ordem: commit, alterações, testes,
  riscos, pendências. Sem histórico de etapas anteriores.

## Proibido
- APIs não oficiais, raspagem, importação de conversas reais, dados de
  pacientes em fixtures/MCP/LLM externo, tokens em Git/argv/log/relatório.
- Ativar `M15_CONNECT_ENABLED` em produção nesta fase (o portão da rota e o
  `SqlStore` recusam `M15_ENV=prod`).
- Chave de conteúdo em Git, banco, argv, log ou relatório; reutilizar chave HMAC
  como chave de conteúdo.

## Privacidade no Connect (CONNECT-PRIVACY-02)
- Primeiro atendimento ligado ao motor por `app/connect/privacy_engine.py` (flag
  `M15_CONNECT_PRIVACY_ONBOARDING`, só simulação; recusada em prod/transporte real).
- Prompts vão pelo OUTBOX (entrega sem autor, concessão `privacy`); o despacho
  reconfere versão, texto, estado humano e transporte simulado.
- Urgência, clínica, mídia e ATENDENTE nunca dependem de aceite.
- `consent_purposes` = projeção canônica pessoa×marca×finalidade; revogação em
  qualquer canal bloqueia modelos `lembretes`/`marketing` (`privacy_<fin>_<motivo>`).
- `aprendizado_ia` desabilitado (validação recusa). Marketing só pessoa confirmada adulta.
- Migration `c041204prv` (head); ao mexer, atualizar os testes que fixam o head.
- Políticas: fonte única `nucleo-m15/tools/privacy_policy/` (fixture + página do site); nunca inventar dado
  institucional — o que não tem fonte fica “[a confirmar]”.
- Cookies do site: validar com `tools/validar-consentimento-cookies.cjs` do soprolife-site (0 requisição
  de terceiro antes do aceite e após revogar).
- Integração com produção fiscal: só depois do `connect-production-sync` do Codex; ver
  `docs/CONNECT_PRIVACY_HOMOLOGACAO.md` §4. Modelos de NFS-e/Pix = `purpose: atendimento`.


## Candidatas finais (LIFE-FINAL-CONSOLIDATION-01)
- Produtiva: `claude/final-consolidation-prod-01`, com as travas congeladas (`simulated`/`simulated`/`blocked`).
  Somente esta linha segue para `painel-soprolife-v01`.
- Homologação: `claude/final-consolidation-homolog-01` = produtiva + 1 commit de travas. Esse commit nunca
  vai para produção. Para trocar de etapa, edite esse commit e mantenha a produtiva intocada.
- Os testes da produtiva afirmam o build congelado. Os testes da homologação afirmam as etapas aprovadas.
