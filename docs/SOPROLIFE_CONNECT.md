# SoproLife Connect — arquitetura e contrato (CONNECT-01, 02-A e 02-B)

Plataforma própria de comunicação omnichannel do Centro de Comando Life,
integrada ao Núcleo M15, sobre APIs oficiais da Meta. Este documento é o
contrato vigente; o relatório da missão fica fora do Git.

**Estado em 2026-11-27 (CONNECT-02-A):** simulação desligada por padrão
(`M15_CONNECT_ENABLED=false`), recusada com `M15_ENV=prod`, agora com
**persistência** em tabelas próprias `connect_*` (migration aditiva
`c271126cnx`), conteúdo cifrado com AES-256-GCM e trilha em `audit_logs`.
Nenhum envio externo, webhook Meta, LLM ou dado real. Sem interface visual.
O receptor WhatsApp oficial (`/integrations/whatsapp/*`, `w141126wa`) segue
**intocado** e continua descartando o conteúdo das mensagens.

## 1. Infraestrutura existente reaproveitada

| Componente | Onde | Como o Connect usa |
|---|---|---|
| Receptor WhatsApp Cloud API (HMAC `X-Hub-Signature-256`, WABA/Phone ID permitidos, 256 KiB, 100 eventos, lock/timeout PG, descarte de conteúdo) | `nucleo-m15/app/routers/whatsapp.py`, `app/services/whatsapp.py` | Padrão de segurança do adaptador real (CONNECT-03). Não é substituído; continua alimentando o funil |
| Pseudonimização por HMAC (`sender_key`, `event_key`), sufixo de 4 dígitos | `services/whatsapp.py::digest` | Mesmo desenho em `adapters.keyed_digest` (`connect-sender-v1`, `connect-event-v1`) |
| Identidade estrita por telefone (`exact_people`) | `services/whatsapp.py` | Reutilizada literalmente em `connect/directory.py::CoreDirectory` |
| Tabelas `whatsapp_peers`, `whatsapp_intakes`, `whatsapp_events` | migration `w141126wa` | Intocadas; CONNECT-02 decide se o intake vira ponte para conversas |
| Funil (`leads`, `funnel_events`, `/funil/*`) | `services/funnel.py` | Integração futura via o próprio receptor; Connect não cria lead |
| Pessoas, contatos, consentimentos, `nao_contatar`, arquivamento | `people`, `person_contacts`, `consents` | Lidos via `CoreDirectory` (somente leitura) |
| Consentimento WhatsApp por marca | `services/followup.py::whatsapp_consent_status`, `eeg_enrollments.consentimento_whatsapp` | Política de saída lê a fonte da marca. `nao_contatar` e arquivamento continuam corporativos |
| Cinco modelos do CRM + `wa.me` assistido | `services/crm.py::TEMPLATES`, `build_whatsapp_url` | Seguem como canal assistido; viram candidatos a templates Meta (CONNECT-05) |
| Follow-up semestral | `services/crm.py::semestral_rows` | Futuro disparo por template **só** com consentimento e aprovação humana |
| RBAC `admin ⊃ gestor ⊃ operacional ⊃ leitura`, `can_access_eeg` | `app/security.py` | Mesmas dependências nas rotas `/connect/*` |
| Marca no servidor (`soprolife`/`eeglife`), `eeg_enrollments` | `routers/command_center.py`, `models.EegEnrollment` | `tenant` do Connect; recorte EEG por vínculo |
| Instagram Graph (token longo, host fixo) | `services/instagram_feed.py` | Referência para o adaptador Instagram Messaging |
| Auditoria append-only de vocabulário fechado | `app/audit.py` | Trilha oficial do Connect (`connect.*`), com ação e contexto validados antes de `audit()` |

Implementações históricas: `codex/whatsapp-funil-preparacao-20261114` já está
integrada na trunk; commits antigos de "WhatsApp" (`c7ee1be`, `9ab56ce`,
`dd2d0c7`) são links `wa.me` do site/CRM, sem cliente de API.

## 2. Arquitetura

```
 Meta WhatsApp ─┐  Instagram ─┐  Chat do site ─┐   Simulado ─┐
                ▼             ▼                ▼             ▼
            ┌──────────────── adapters.py (ChannelAdapter) ─────────────┐
            │ verify(bytes) → parse(payload) → ParsedInbound            │
            │ send(OutboundMessage aprovado)                             │
            └──────────────────────────┬────────────────────────────────┘
                                       ▼  contracts.py (InboundEvent, tenant obrigatório)
            ┌──────────────────────── engine.py ───────────────────────┐
            │ idempotência · conversa por (tenant,canal,conta,remetente)│
            │ estados · handoff · rascunho → aprovação → envio          │
            │ retenção · exclusão · memória allowlist · métricas · trilha│
            └───────┬──────────────────────┬──────────────────┬────────┘
                    ▼                      ▼                  ▼
          soprana.py (triagem +   directory.py (porta    routers/connect.py
          base aprovada)          RO: pessoas/consent.)  (RBAC, flag, API)
```

Separação canal × negócio: `adapters`, `contracts` e `engine` não importam
modelos da SoproLife. O que é da SoproLife fica em `directory.py` (quem é a
pessoa, pode ser contatada) e na base de conhecimento. A Medicaralia reutiliza
o pacote com outro `ContactDirectory`, outra base e outro `tenant`.

### Estados da conversa

`new → triage → awaiting_human → human_active → resolved` (`resolved → new`
em nova mensagem). Eventos atrasados entram no histórico, preservam a
ordem da triagem e podem sinalizar handoff ou bloquear por opt-out. `blocked`
é terminal durante a simulação. Transições seguem `TRANSITIONS`. O atendente
atribuído pode transferir ou encerrar a conversa ativa. Outra atribuição
exige que a conversa volte à fila.

### Identidade

| Situação | Estado | Efeito |
|---|---|---|
| nenhum cadastro | `unknown` | atendimento normal, sem dado pessoal |
| exatamente um | `suggested` | **sugestão**; API não devolve `person_id` na lista |
| mais de um (telefone compartilhado) | `ambiguous` | handoff `identity_required` |
| ato humano sobre pessoa existente | `confirmed` | único estado que vincula. Havendo candidatos, só aceita um deles |

Mensagem nunca cria pessoa. A confirmação pela API simulada exige cadastro
com contato ativo de teste. Para `eeglife`, o vínculo `eeg_enrollments`
precisa estar ativo. Telefone compartilhado no cadastro corporativo sinaliza
`ambiguous` em qualquer marca e exige confirmação antes da resposta. A
confirmação só aceita candidatos da marca e a API oculta a referência quando
o cadastro deixa de ser elegível. A forma do telefone com e sem `+` usa a
mesma conversa. Instagram e chat começam como `unknown`.

### Soprana (nesta fase)

Triagem determinística; não é LLM, não envia, não diagnostica, não prescreve.
O opt-out bloqueia mesmo quando a mesma mensagem sinaliza urgência, que
continua visível na fila. Os demais sinais seguem a ordem urgência,
clínica, instrução suspeita, pedido de humano, tópicos e geral. Tópicos
(CONNECT-02-C), em precedência: valores/convênio, telemedicina, horários de
funcionamento, unidades/domicílio e agendamento — "quanto custa a
teleconsulta?" é valor; urgência vence qualquer tópico. Sem entrada aprovada
para o tópico na marca, não há rascunho. A base recusa texto aprovado que
afirme fato operacional (preço, endereço, horário, CEP, número além do 192):
a Soprana nunca inventa e o texto encaminha ao atendente.
Urgência, clínica, mídia e instrução suspeita encaminham ao atendimento
humano ou sinalizam a conversa já assumida. Rascunho só de entrada
`approved` (maior versão; `draft` e
`retired` nunca), com evidência `approved_by`/`approved_at`. Texto do contato
é `UntrustedText`: lido por expressões fixas, nunca concatenado a instrução,
`repr` sem conteúdo.

### Saída (sempre humana)

`reply` exige conversa `human_active` atribuída ao mesmo usuário e janela
aberta de menos de 24 h desde a última entrada. Opt-out, ambiguidade sem
confirmação, arquivamento, `nao_contatar` e revogação na marca impedem a saída.
Na simulação, `desconhecido` permite resposta humana no mesmo canal e conversa
iniciada pelo contato. A regra de resposta solicitada em produção exige
decisão formal sobre a finalidade e a base legal. Envio proativo continua
sujeito a `concedido` e fica para CONNECT-05.

## 3. Contratos da API (simulação)

Prefixo `/api/v1/connect` (proxy do painel: `/painel-soprolife/api/m15/connect/...`).
A checagem de configuração antecede autenticação e leitura do corpo. Todas as
rotas devolvem 404 `connect_disabled` com flag desligada ou `M15_ENV=prod` e
503 quando faltam chaves independentes e válidas. `tenant=soprolife|eeglife`
tem padrão `soprolife`. `eeglife` exige `can_access_eeg` além do papel da
rota. Conversa de outra marca devolve 404. Respostas bem-sucedidas usam
`Cache-Control: no-store`.

| Método e rota | Papel | Função |
|---|---|---|
| `GET /status` | admin | contas, adaptadores, base, retenção |
| `POST /sim/{channel}/{account_id}/inbound` | admin | entrada simulada `connect.sim.v1`, teto de 64 KiB e 5 s de leitura. Verifica `X-Connect-Signature: sha256=…` sobre bytes originais antes do JSON. Devolve `processed`, `duplicates`, `conversations` |
| `GET /inbox` | operacional | fila paginada por cursor opaco (`cursor`, `limit` ≤ 50) com filtros fechados `channel`, `state`, `priority`, `assigned=me\|none`. Ordem: urgente **aberta**, aguardando, triagem/nova, em atendimento, bloqueada, encerrada; dentro do grupo, atividade mais recente. Devolve `itens` (sem texto), `next_cursor` e `counts` (por estado/canal, urgentes abertas, aguardando sem responsável, minhas). Cursor inválido ⇒ 400; filtro inválido ⇒ 422 |
| `GET /conversations/{id}` | operacional | mensagens (marcadas `untrusted`), rascunhos, memória, sugestão e `contact_context`: identidade, cadastro sugerido/confirmado (código público e nome de cadastro **elegível** da marca), candidatos de telefone compartilhado, consentimento/`nao_contatar`/arquivamento, supressão, `reply_block` e fim da janela de 24 h. Nunca telefone completo |
| `POST /conversations/{id}/handoff` | operacional | transferir para humano |
| `POST /conversations/{id}/assign` | operacional | assumir |
| `POST /conversations/{id}/reply` | operacional | texto próprio ou `draft_id`. Se ambos forem informados, o texto precisa corresponder ao rascunho. `Idempotency-Key` (UUID) **obrigatória** (428 sem ela); reuso igual reapresenta o recibo, divergente devolve 409. Grava mensagem + entrega no outbox na mesma transação e tenta entregar uma vez; devolve `delivery` (§3C) |
| `POST /inbox/search` | operacional | mesma fila de `GET /inbox`, filtros no corpo + `q` (≤ 60): final do telefone mascarado ou nome/código de cadastro **elegível** com identidade **confirmada**. POST para que nome nunca vá a URL/log |
| `GET /conversations/{id}/stamp` | operacional | só a versão do agregado (muda com mensagem, rascunho, estado ou entrega); sem conteúdo e sem trilha |
| `POST /conversations/{id}/deliveries/{d}/retry` | operacional (responsável) | decisão humana sobre entrega `failed` ou `uncertain`: reenvia com a **mesma** chave de idempotência, revalidando bloqueios |
| `POST /conversations/{id}/deliveries/{d}/cancel` | operacional (responsável/autor) | cancela entrega em fila, espera, falha ou incerta |
| `POST /sim/faults` | admin | só simulação: enfileira falhas nas próximas tentativas (`transient`, `reject`, `timeout_before`, `timeout_after`, `timeout_unknown`) |
| `POST /conversations/{id}/identity` | operacional | confirmar pessoa **existente** |
| `POST /conversations/{id}/memory` | operacional | preferência por chave e valor de vocabulário fechado |
| `POST /conversations/{id}/resolve` | operacional | encerrar |
| `POST /conversations/{id}/erase` | gestor | eliminação: conteúdo, rascunhos, memória |
| `GET /metrics` | gestor | por estado, urgentes abertas, handoffs por motivo, mediana da 1ª resposta |

`POST /conversations/{id}/drafts/{draft_id}/discard` (operacional,
responsável quando atribuída) registra a recusa humana de um rascunho.
`GET /conversations/{id}` registra `connect.content.viewed`.

Configuração (`m15.env`, nunca em Git): `M15_CONNECT_ENABLED` (false),
`M15_CONNECT_MODE` (`simulation`), `M15_CONNECT_SIM_SECRET` (≥16 bytes),
`M15_CONNECT_IDENTITY_KEY` (≥32 bytes, distinta de `WHATSAPP_IDENTITY_KEY`),
`M15_CONNECT_PERSISTENCE` (`database` padrão | `memory`),
`M15_CONNECT_CONTENT_KEYS` (`v1:<base64 32 bytes>[,v2:…]`, independentes das
chaves HMAC), `M15_CONNECT_CONTENT_KEY_ACTIVE`, `M15_CONNECT_CONTENT_RETENTION_HOURS`
(24), `M15_CONNECT_METADATA_RETENTION_DAYS` (30) e
`M15_CONNECT_RECEIPT_RETENTION_DAYS` (30, mínimo 14). Chave de conteúdo
ausente, malformada, repetida entre versões ou igual a uma chave HMAC ⇒ 503.

## 3B. Caixa de entrada (CONNECT-02-B)

Seção `#connect` do Centro de Comando (`js/connect-inbox.js`,
`css/connect-inbox.css`), carregada sob demanda pelo grupo `connect` do
`boot-gate.js`. A entrada do menu nasce oculta e só aparece quando
`GET /connect/inbox` responde para o usuário (papel operacional, flag ligada,
fora de prod). Duas colunas no desktop (fila + conversa + painel do contato),
lista/detalhe com “voltar” abaixo de 820 px.

- **Fila:** filtros por canal, estado, prioridade e responsável; “Carregar
  mais” segue o cursor; indicadores compactos a partir de `counts`; marca pelo
  seletor (SoproLife/EEGLife conforme `LifeCommandCenter.allowedContexts()`).
- **Atendimento:** assumir, transferir para a fila, encerrar; sugestão da
  Soprana com aprovar-e-enviar (rascunho exato), editar (vira texto próprio) e
  descartar; resposta sempre marcada como simulada com `Idempotency-Key`.
- **Contato:** identidade sugerida/confirmada, confirmação de candidato,
  consentimento, opt-out, “não contatar”, arquivamento e motivo do bloqueio
  sempre visíveis; o compositor explica por que está travado.
- **Atalhos** (só SoproLife e só com identidade confirmada): CRM, paciente
  (`SoproCommandCenter.openTarget({tipo:'pessoa'})`, validado no servidor) e
  agendamento (`SoproCentral.open('atendimento', {person_codigo})`).
- **Segurança de apresentação:** todo conteúdo de terceiro entra por
  `textContent`; nada em `localStorage`/`sessionStorage`; sessão encerrada limpa
  o estado em memória.
- **Experimentar localmente:** `M15_TEST_PYTHON=<venv>/bin/python bash
  painel-soprolife/scripts/connect-local-demo.sh` (SQLite descartável, chaves
  aleatórias 0600, 40 conversas fictícias de `nucleo-m15/scripts/connect_seed_sintetico.py`).
- **Teste de navegador:** `scripts/test-connect-inbox-browser.cjs` (Chromium +
  Firefox, `PLAYWRIGHT_MODULE`, `M15_TEST_PYTHON`).

## 3C. Polimento, atualização automática e outbox (CONNECT-02-C)

**Interface.** Sem cabeçalho nem seletor de marca próprios: a marca entra no
seletor de caixa (“SoproLife · WhatsApp”, “EEGLife · Todos os canais”, só
para quem tem acesso). Indicadores clicáveis são os filtros (Todas, Urgentes
abertas, Aguardando sem responsável, Comigo, Não lidas, Bloqueadas,
Encerradas; `state=open|waiting` e `unread=1` no servidor) e “Entregas a
revisar” aparece quando há falha/incerteza. A caixa ocupa a altura da janela
(`--cx-h`) com rolagem interna por coluna; lista mais larga com nome do
cadastro confirmado; busca; painel do contato recolhível (coluna no desktop,
gaveta abaixo de 1180 px, preferência separada larga/estreita); compositor
fixo; contador de não lidas por atendente (`connect_read_marks`, marcado ao
abrir). No celular a caixa desconta a barra fixa do topo.

**Atualização automática.** A cada 5 s a fila é relida com os mesmos filtros,
busca e quantidade carregada (rolagem preservada) e a conversa aberta só é
recarregada quando `/stamp` muda — texto digitado (também guardado em memória
por conversa), foco, seleção do texto e rolagem do histórico ficam como
estavam. Pausa com a aba oculta, fora da seção Connect e sem sessão (nada vai
ao servidor). Nada é persistido no navegador.

**Outbox transacional** (`connect_outbox`, migration aditiva `c271127obx`).
A entrega faz parte do agregado da conversa: nasce na transação da resposta e
só muda sob a trava da conversa, então dois despachantes nunca enviam o mesmo
item. O id da entrega é a chave de idempotência no provedor.

| Estado | Significado |
|---|---|
| `queued` | gravado com a mensagem; a requisição tenta uma vez logo após o commit |
| `sending` | reivindicado, com lease de 60 s; o envio acontece FORA da transação |
| `retry_wait` | recusa transitória (antes de aceitar); backoff 5 s, 10 s, 20 s… até 5 min; 5 tentativas por ciclo |
| `sent` | aceito (`provider_ref`); terminal (trigger no PostgreSQL) |
| `failed` | recusa definitiva ou tentativas esgotadas; humano reenvia (novo ciclo) ou cancela |
| `uncertain` | timeout/erro depois de enviar, ou lease vencido (processo caiu). Consulta o provedor pela chave: achou ⇒ `sent`; provou ausência ⇒ `retry_wait`; não sabe (3 consultas) ⇒ `needs_human`. **Nunca reenvia às cegas** |
| `cancelled` | bloqueio que surgiu depois (opt-out, janela de 24 h, conteúdo indisponível), eliminação do contato ou humano; terminal |

Toda passada revalida bloqueios e consentimento antes de enviar. Despachante:
thread na API com `M15_CONNECT_OUTBOX_WORKER=true` (padrão false;
`M15_CONNECT_OUTBOX_POLL_SECONDS`, 2) ou `python -m app.cli connect despachar
[--laco]`. Recusado em prod. Trilha `connect.outbox.*` só com códigos.
Reinício: itens `queued`/`retry_wait` são enviados pelo processo novo; item
`sending` com lease vencido vira `uncertain`. O provedor simulado lembra
entregas só no próprio processo — depois de reinício ele “não sabe”, e a
decisão é humana.

## 3A. Persistência (CONNECT-02-A)

| Tabela | Conteúdo | Garantias |
|---|---|---|
| `connect_conversations` | estado, prioridade, identidade sugerida/confirmada (IDs de `people`), responsável (`users`), motivo, flags, instantes, `version` | única por (marca, canal, conta, `sender_ref`); `UNIQUE(id, tenant)` para FKs compostas; `human_active` exige responsável |
| `connect_event_receipts` | recibo mínimo por (marca, canal, conta, `event_key`) | deduplicação persistente por `INSERT … ON CONFLICT DO NOTHING RETURNING`; expira em `receipt_retention`; evento com mais de 7 dias é ignorado |
| `connect_messages` | metadados + `content_ct/nonce/key_version` | FK composta (conversa, marca) com CASCADE; `content_state` present/absent/expired/erased; `UNIQUE(conversa, autor, reply_key)` |
| `connect_drafts` | `kb_ref` (entrada@versão), decisão humana, conteúdo cifrado | pendente exige conteúdo presente |
| `connect_preferences` | chave/valor de catálogo, valor cifrado | expira com a retenção de conteúdo |
| `connect_suppressions` | opt-out por remetente/conta, sem corpo | append-only (trigger PG); sobrevive a eliminação e expurgo; recria o bloqueio em conversa nova |
| `connect_erasures` | lápide por remetente + instante | conteúdo anterior à lápide nunca reaparece (reentrega atrasada, linha restaurada) |

- **Transação.** Cada operação do motor é uma unidade de trabalho
  (`store.SqlStore`): recibo, mutação, supressão e auditoria no mesmo commit.
  A conversa é travada com `SELECT … FOR UPDATE` e a escrita confere
  `version`; conflito de versão, deadlock e falha de serialização refazem a
  operação (3 tentativas). Falha em qualquer leitura de política desfaz tudo,
  inclusive o recibo: a reentrega é processada. Sem lock global no
  PostgreSQL; SQLite (só testes) serializa no processo.
- **Cifra.** AES-256-GCM na aplicação, nonce aleatório por operação, AAD =
  `connect.content.v1|marca|classe|id`. Chave errada, versão ausente ou
  ciphertext movido entre linhas/marcas ⇒ `content: "unavailable"`, nunca
  bytes crus; a leitura falha não sobrescreve o conteúdo.
- **Triggers PG.** Conteúdo removido não volta a `present`; marca/conversa
  de mensagem e rascunho e escopo da conversa são imutáveis; conversa
  `blocked` não é desbloqueada pelo Connect; supressão é append-only.
- **Manutenção** (`python -m app.cli connect …`, recusada em prod):
  `expurgar` (lotes idempotentes, contagem por classe, conversas `resolved`
  além de `metadata_retention`), `rotacionar-chaves` (recifra com a ativa;
  depois a versão antiga sai do keyring), `exportar-eliminacoes` e
  `reaplicar-eliminacoes` (procedimento de restauração abaixo).
- **Restauração.** Exportar o livro de eliminações junto de cada backup e
  fora do banco (0600). Ao restaurar um backup, rodar `reaplicar-eliminacoes`
  com o livro mais recente **antes** de reabrir o acesso: o backup antigo não
  conhece eliminações posteriores e traria o conteúdo de volta.
- **RLS.** Avaliado e adiado: o Núcleo usa um único papel de banco; as
  consultas são sempre escopadas por marca e as FKs compostas impedem
  associação cruzada. RLS com `SET LOCAL` por marca fica para quando houver
  papel separado de expurgo/operação.

Simulação aceita só identificadores fictícios: `+55210000xxxx`,
`sim-ig-NNNN`, `sim-web-NNNN`. Demonstração estática:
`cd painel-soprolife/nucleo-m15 && python -m app.connect.demo <saida.html>`.

## 4. Dependências da Meta (inspeção read-only de 2026-11-26)

Feita com os MCPs oficiais `devtools` e `whatsapp_business_tools`
(`facebook/agentic-tools`, plugin `devtools@facebook` 0.1.0), sem escrita.

| Item | Situação observada |
|---|---|
| Portfólio "SoproLife Diagnósticos e Soluções em Saúde" | perfil **incompleto**, **não verificado** |
| App "SoproLife Notificações" (caso de uso WhatsApp) | existe, **modo desenvolvimento**, sem callback, 0 campos assinados |
| Número de produção / conta WhatsApp Business | **nenhum**; só número de teste público |
| Assinatura de conta, forma de pagamento | pendentes (dependem do número) |
| Outro portfólio pessoal | sem app; não usar |

Coexistência (doc oficial "Onboard WhatsApp Business app users"): exige ser
**Solution Partner ou Tech Provider** e Embedded Signup v4 com
`featureType=whatsapp_business_app_onboarding` e *session logging*; Business
App ≥ 2.24.17; throughput fixo de 20 mps; ao entrar, mensagens temporárias,
visualização única, localização ao vivo e listas de transmissão são
desativadas; dispositivos vinculados são desconectados (Windows/WearOS sem
suporte e sem webhook); janela de 24 h só abre para mensagem recebida após o
onboarding; mensagens pelo app continuam gratuitas, pela API são cobradas.
Campos: `account_update`, `history`, `smb_app_state_sync`,
`smb_message_echoes`. **`history` e `smb_app_state_sync` trazem até 6 meses de
conversas e contatos: não assinar** (ou descartar no adaptador) enquanto não
houver política de armazenamento aprovada. **Elegibilidade não presumida.**

Instagram Messaging: webhooks `messages`/`message_reactions`; permissões
`instagram_business_basic` + `instagram_business_manage_messages` (Instagram
Login) e App Review; sem grupo; pedidos inativos >30 dias somem da API.

## 5. Riscos LGPD e segurança

| Risco | Mitigação atual | Pendente |
|---|---|---|
| Conteúdo de saúde em mensagens (dado sensível, art. 11) | limite de 2000 caracteres, AES-256-GCM em repouso, expiração na leitura e expurgo em lotes, eliminação com lápide, dump sem texto claro | política aprovada pelo controlador, prazos de produção, agendamento do expurgo e custódia de chave (KMS/arquivo 0600 fora do Git) antes de uso real |
| Telefone compartilhado | `ambiguous` transfere e impede saída até confirmação de candidato elegível | validação operacional da relação da pessoa com o número em uso real |
| Injeção de instruções | `UntrustedText`, regras fixas, flag + handoff | guarda antes/depois do LLM (CONNECT-04) |
| Resposta automática indevida / diagnóstico | nada sai sem humano; base aprovada | revisão médica da base; logs de aprovação |
| Opt-out / revogação | supressão persistente por remetente/conta (append-only), bloqueio imediato e sinal para registrar na marca | registro humano auditado na fonte canônica da marca |
| Vazamento entre marcas | `tenant` obrigatório, 404 cruzado, pseudônimo distinto por tenant | RBAC granular por marca |
| Dados para modelos/MCP externos | nenhum envio; MCP Meta só metadados de conta | DPA/base legal antes de LLM externo |
| Histórico importado na coexistência | não assinar `history`/`smb_app_state_sync` | decisão formal |
| Segredos | só `SecretStr`/`m15.env`; testes com valores sintéticos | — |

## 6. Roadmap

- **CONNECT-02-A** (feito): persistência PostgreSQL isolada, cifra, retenção,
  eliminação com lápide, restauração, auditoria canônica.
- **CONNECT-02-B** (feito): caixa de entrada unificada simulada (§3B).
- **CONNECT-02-C** (feito): polimento, atualização automática, não lidas,
  busca, outbox transacional e Soprana por tópicos (§3C).
- Agendamento do expurgo (timer systemd) — só após decisão de prazos.
- **CONNECT-03** adaptador WhatsApp real **em leitura**: reaproveitar o receptor
  `w141126wa` como fonte (ou adaptador gêmeo com o mesmo HMAC/limites), após
  perfil completo, verificação, número, app publicado e decisão de coexistência.
- **CONNECT-04** Soprana com LLM sob a mesma guarda; sem dado pessoal no prompt.
- **CONNECT-05** envio real com aprovação humana sobre o outbox da 02-C
  (adaptador real precisa implementar `lookup` por chave de idempotência); templates Meta a partir dos
  cinco modelos do CRM; custo e consentimento `concedido` para proativos.
- **CONNECT-06** Instagram Messaging e chat do site.
- **CONNECT-07** integração com agenda/financeiro (leitura) e MCP próprio
  (somente ferramentas de leitura, sem conteúdo clínico).
- **CONNECT-08** extração do pacote para a Medicaralia.
