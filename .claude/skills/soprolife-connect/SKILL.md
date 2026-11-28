---
name: soprolife-connect
description: Use em qualquer mudança no SoproLife Connect (app/connect/, rotas /connect/*) ou em integração de WhatsApp, Instagram ou chat do site com o Núcleo M15 — contrato de canais, identidade por telefone, Soprana, saída só humana, LGPD e bloqueios da Meta.
---

# Skill: SoproLife Connect

## Objetivo
Evoluir a plataforma omnichannel própria do Centro de Comando Life sem quebrar
o receptor WhatsApp existente, sem duplicar entidades e sem nenhum disparo
automático. Contrato vigente: `docs/SOPROLIFE_CONNECT.md`.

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

## Regras invioláveis
1. **Receptor WhatsApp intocado.** `/integrations/whatsapp/*` e `w141126wa`
   continuam descartando conteúdo; mudar isso exige política de armazenamento
   aprovada por escrito.
2. **Nada sai sem humano.** Envio exige conversa `human_active` atribuída ao
   mesmo usuário. Soprana só gera rascunho de entrada `approved`.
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
- Estados e regras em `docs/SOPROLIFE_CONNECT.md` §3C. Resultado incerto:
  `DeliveryUncertain` → `lookup(chave)`; sem resposta ⇒ `needs_human`. Nunca
  reenviar às cegas; o reenvio humano usa a MESMA chave (id da entrega).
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
- Ativação: `activation.AUTHORIZED_UP_TO = "simulated"`. Avançar (número de
  teste Meta → piloto 7192 → produção 1775) exige etapa própria revisada;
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

## Soprana Intelligence (CONNECT-05-A)
- `app/connect/intelligence.py` (Brain) + `routers/soprana.py` +
  `js/soprana-intelligence.js`. Contrato §3F. Tabelas `soprana_*`.
- Texto da base é LITERAL e passa por `guard_text` (mesma `_INVENTED_FACT` da
  Soprana): nunca preço, horário, endereço, número (só 192), e-mail, link ou
  instrução. Valor operacional = referência viva em `CANONICAL`, nunca cópia;
  sem fonte canônica, a resposta descreve a política e transfere.
- Quatro olhos em DOIS lugares (Brain e CHECK no banco); preparo exige
  `medico`/`admin`; publicar arquiva a publicada anterior (índice único parcial).
- Laboratório: `triage` da Soprana ANTES da busca — urgência/clínica/opt-out/
  injeção/pedido de humano nunca chegam ao BM25. Pergunta não é gravada.
- Auditoria só com chaves permitidas (`marca`, `contexto`, `version`,
  `decisao`, `tipo`) — nada de corpo de texto em `audit()`.
- Provedor externo: só mudar `PROVIDERS` em etapa própria (DPA, base legal,
  guarda antes/depois). Sem isso, `provider()` recusa (409).
- Ranking: BM25 com piso de IDF 1.0 (bases pequenas) e peso pela repetição
  na pergunta; ajuste de sinônimos em `_SYN` exige teste em
  `test_soprana_intelligence.py`.
- UI: `SoproSoprana.render()/reveal()`; `reveal` desconta a barra fixa do topo
  (celular). Teste: `scripts/test-soprana-intelligence-browser.cjs`.

## Inteligência no atendimento (CONNECT-05-B)
- Flag `M15_CONNECT_SOPRANA_KB_SOURCE` (`fixture` padrão | `published`);
  `engine.with_knowledge(PublishedKnowledge(db))` no `_engine` do router.
  A consulta à base vem DEPOIS da triagem: nunca mexer nessa ordem.
- Escolha = `intelligence.best`: correspondência forte (título/palavras-chave)
  e categoria do tópico PRINCIPAL primeiro (`hints_for`). Mudou sinônimo,
  stopword ou seed? Rodar `test_routing_by_primary_topic_and_strong_match`.
- Valor operacional SÓ por fato verificado (`facts.py`): preço com
  `service_ref` de catálogo existente, unidade = FK `partner_units` (lida ao
  vivo), pagamento = `schemas.FormaPagamento`. Texto livre: nenhum dígito (só 192).
- Clínico (`is_clinical`: preparo ou termo de `soprana.CLINICAL`) ⇒ papel
  `medico` explícito; não clínico ⇒ `gestor`. Publicar: gestor.
- Médico sem papel administrativo não vê a central (shell clínico do
  `boot-gate`) — não abrir isso sem etapa de segurança própria.
- Correção: `reply(corrects_draft_id=…)` → `draft.corrected` (só ref) →
  `POST /soprana/proposals` (texto revisado pelo atendente, guardado) →
  `review` por outra pessoa cria versão `approved`; publicar é separado.
- Métricas: `learning.metrics` lê `audit_logs` (detalhes `marca`/`contexto`);
  formato do `draft.suggested` = `kb:slug@vN:relevância`.

## Integração 05-B × histórico (CONNECT-INTEGRATION-01)
- Rascunho `kb:` é conferido NO ENVIO (`PublishedKnowledge.revalidate`):
  mesma versão publicada + fatos renderizados idênticos, senão 409
  `draft_knowledge_stale` (base desligada: `draft_knowledge_unverifiable`).
  Mudou `compose`/`render`? O texto sugerido precisa continuar reproduzível.
- Proposta `draft_correction` exige `conversation_id`; o servidor confere em
  memória contra as mensagens RECEBIDAS (`guard_conversation`, 5 palavras ou
  nome próprio do contato) e `guard_personal` vale para proposta e artigo.
  Nunca gravar a conversa na proposta.
- `history_lab.py`/`.sql` (Codex) é ensaio OFFLINE: não importar do app, não
  criar migration para `connect_lab_*`, não ligar ao webhook nem à Soprana.
  Aprendizado com histórico real continua bloqueado (ver §3H/03-H2 do contrato).
- Testes de dump/restauração exigem `M15_TEST_PG_CONTAINER=<contêiner>`
  além de `M15_TEST_POSTGRES_URL`; sem isso são pulados.

## Segurança final da Soprana (CONNECT-05-C)
- Gestor aprova SÓ `ADMIN_CATEGORIES` (preços, horários, unidades,
  pagamentos) sem termo clínico/orientação; o resto é médico
  (`intelligence.check_reviewer`). Nunca usar vocabulário para DISPENSAR médico.
- Rascunho `kb:` guarda `facts` (`slug@vN`); `_knowledge_block` roda em
  `_reply` E em `_claim` (cada tentativa). Despachante precisa de
  `with_knowledge` (ver `worker.make_engine`).
- Proposta: em branco no painel, conteúdo só `pending` (CHECK no banco),
  lista com corpo só para gestor/médico, origem na versão EXATA, vigência
  herdada (`renew_until` explícito). Não reintroduzir pré-preenchimento.
- `change_note`/`note` são vocabulário fechado (`CHANGE_REASONS`,
  `PROPOSAL_REASONS`, `FACT_NOTES`); aceitam código ou rótulo, gravam rótulo.
- Unidade só com `soprana_unit_authorizations` da marca (admin).
- Médico puro: só `/clinical-queue`, aprovar/devolver versão, revisar
  proposta. A entrada no shell clínico é template ANINHADO montado só após a
  fila responder; `report-workflow.css` libera `#soprana-revisao-medica`.
- Guardas são heurísticas — nunca descrever como anonimização.

## Soprana LLM (CONNECT-05-D)
- Ordem inviolável: triagem fixa → RAG da marca → prompt em 3 blocos →
  provedor → `check_grounding` → senão texto literal. Nunca chamar modelo
  antes da triagem nem sem trecho publicado.
- Nunca concatenar conteúdo recebido nas instruções; usar `build_request`
  (neutraliza e mascara). Nada de `tools` em payload de provedor.
- `LLM_AUTHORIZED = {"mock"}`: ativar `local`/`external` exige etapa própria
  (DPA, LGPD, SDK oficial `anthropic`, orçamento). Testes de provedor real só
  com `httpx.MockTransport`.
- Rascunho assistido tem `llm:<id>` em `facts`; revalidação confere versões e
  números. Não trocar para comparação de texto literal.
- Gestor: só `OPERATIONAL_TEMPLATES`. Atendimento: só sinal sem texto.
- `report-workflow.js` e `.css` sobem de versão JUNTOS, com o pino em
  `test_m25_29e_pos_assinatura_downloads.py`.

## Integração 02 (LLM + Direct/chat + comercial)
- Decisão editorial: sempre `Brain._article(..., lock=True)` ANTES de ler ou
  criar versões; base de proposta = versão PUBLICADA (nunca `versions[-1]`).
- Orçamento LLM só por `Budget.reserve/adjust` (nunca ler-e-depois-gravar).
- Esquemas `omni_*`/`connect_commercial_*` ficam fora do Alembic; testes que
  precisam deles instalam no banco descartável (fixture `lab`).
- Seeds de demo: `connect_seed_omnichannel_sintetico.py` (Direct/chat pelo
  caminho HTTP real) e `connect_seed_comercial_sintetico.py` (pessoa
  `seed_demo` + confirmar/lead/agenda). Demo: `connect-unified-demo.sh`.
- Teste de navegador do Connect tem intermitência no Firefox na paginação
  ("carregar mais") sob carga: repetir isolado antes de concluir regressão.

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

## Proibido
- APIs não oficiais, raspagem, importação de conversas reais, dados de
  pacientes em fixtures/MCP/LLM externo, tokens em Git/argv/log/relatório.
- Ativar `M15_CONNECT_ENABLED` em produção nesta fase (o portão da rota e o
  `SqlStore` recusam `M15_ENV=prod`).
- Chave de conteúdo em Git, banco, argv, log ou relatório; reutilizar chave HMAC
  como chave de conteúdo.
