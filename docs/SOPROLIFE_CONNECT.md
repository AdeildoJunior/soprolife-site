# SoproLife Connect — arquitetura e contrato (CONNECT-01, 02-A/B/C, 03-A/B e 05-A/B)

Plataforma própria de comunicação omnichannel do Centro de Comando Life,
integrada ao Núcleo M15, sobre APIs oficiais da Meta. Este documento é o
contrato vigente; o relatório da missão fica fora do Git.

**Autonomia Soprana (2026-11-29).** Ver [contrato e operação simulada](CONNECT_SOPRANA_AUTONOMY.md)
para a exceção restrita e opcional à saída humana descrita nas etapas históricas abaixo.
O head desta etapa é `c291129auto` e os portões de ativação externa continuam fechados.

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
| `GET /sim/cloud/{phone_number_id}/webhook` | admin | verificação de assinatura do webhook (`hub.mode`, `hub.verify_token`, `hub.challenge`), simulada (§3D) |
| `POST /sim/cloud/{phone_number_id}/webhook` | admin | webhook no formato **oficial** da Cloud API, `X-Hub-Signature-256` sobre os bytes originais, até 1 MiB. Grava no Connect e depois alimenta o funil/CRM existentes pela ponte (§3D). Devolve `processed`, `duplicates`, `statuses`, `echoes`, `unmatched`, `bridge` |
| `POST /sim/cloud/statuses` | admin | o “Meta” simulado emite, assinados e pelo mesmo caminho, os webhooks de status pendentes (`upto=sent\|delivered\|read`) |
| `POST /sim/cloud/faults` | admin | falhas da Graph API simulada (`rate_limit`, `pair_rate_limit`, `service_unavailable`, `bad_gateway`, `window_closed`, `auth_expired`, `invalid_param`, `template_paused`, `connection_refused`, `timeout_before`, `timeout_after`, `accepted_then_failed`) |
| `POST /conversations/{id}/template` | operacional (responsável) | fora da janela de 24 h: modelo **aprovado** da marca (`name`, `language`, `params`), `Idempotency-Key` obrigatória, mesma fila de entrega |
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

## 3D. Adaptador oficial WhatsApp Cloud API (CONNECT-03-A)

`app/connect/cloud_api.py`, com **transporte HTTP simulado** (`SimulatedGraph`,
sem socket). Nenhum número foi conectado, migrado ou alterado; nada foi
enviado; nenhuma configuração Meta mudou.

**Contrato confirmado na documentação oficial** (MCPs oficiais da Meta,
27/11/2026, Graph API v27.0):

| Ponto | O que a Meta garante | Decisão |
|---|---|---|
| Envio | `POST /{v}/{PHONE_NUMBER_ID}/messages`; 200 = pedido **aceito** + WAMID, não envio | entrega vira `sent` com `provider_status=accepted` |
| Status | `sent`, `delivered`, `read`, `failed` só por webhook `messages.statuses`; `read` pode vir sem `delivered`; ordem e unicidade não garantidas | ranking monotônico; duplicata e atraso são inócuos |
| Correlação | `biz_opaque_callback_data` enviado volta nos status | = id da entrega; resolve `uncertain` sem reenvio |
| Idempotência / consulta pela nossa chave | **não existe** na Cloud API (a idempotência documentada é da Marketing API; a Message History API pede id/WAMID) | `lookup()` sempre “não sei”: incerto só sai por webhook ou humano |
| Webhook | `X-Hub-Signature-256` (HMAC-SHA256 do corpo com o app secret); reentrega até 7 dias, com duplicatas; até 3 MB; sem API de webhook antigo | assinatura antes do JSON; recibo por WAMID(+status) |
| Usuário | BSUID (`user_id`, `from_user_id`, `recipient_user_id`); telefone pode vir omitido; envio por `to` ou `recipient` | remetente pelo BSUID; resposta ao BSUID; telefone só para identidade/funil |
| Janela | texto livre até 24 h após a última mensagem do contato (erro 131047); fora, só modelo aprovado | bloqueio já existente + rota de modelo |
| Erros | decidir por `code`; `is_transient` | tabela fechada: retry (4, 80007, 130429, 131056, 1, 2, 131000, 131016, 133004, 131057, 2494100), definitivo (janela, destinatário, autenticação, conta, modelo, pedido), 502 sem corpo da Graph ⇒ incerto |
| Coexistência | ecos do app em `smb_message_echoes`; histórico em `history` (180 dias, 3 fases, blocos fora de ordem), contatos em `smb_app_state_sync`; sincronização única e nas 24 h após o onboarding | ecos espelhados; histórico e contatos **descartados** (`coexistence.py`) |

**Entrada.** Allowlist dos formatos oficiais; conta (`entry.id`) e número
(`metadata.phone_number_id`) presos à marca, senão 403; grupo, `played`,
sistema e campos desconhecidos ignorados; botão/lista viram texto do rótulo;
localização, contato e reação viram `unsupported`. Nesta etapa só
identificadores FICTÍCIOS (telefone 55 21 0000-xxxx, BSUID `SIM.<dígitos>`).

**Endereço de resposta** (`connect_channel_addresses`, migration aditiva
`c271127cld`): BSUID (ou telefone, se não houver BSUID) cifrado com AES-GCM,
AAD = marca + `address` + canal:conta:remetente; expira 30 dias após a última
mensagem do contato; eliminação e opt-out apagam; reentrega anterior à
eliminação não o restaura; rotação de chave o recifra. Sem endereço, a
entrega é cancelada (`recipient_unavailable`), nunca “adivinhada”.

**Saída.** O outbox da 02-C não mudou de regra: o adaptador recebe o
destinatário aberto só em memória, a correlação e (fora da janela) o modelo.
`connect_outbox` ganhou `provider_status` (`accepted|sent|delivered|read|failed`),
`provider_status_at`, `provider_error` e `template_ref`. Status `sent`,
`delivered` ou `read` com a nossa correlação **provam** o envio e levam
`sending`/`uncertain`/`retry_wait`/`failed` a `sent`. `failed` depois do aceite
mantém `sent` (terminal) e marca `provider_status=failed`, que entra em
“Entregas a revisar” e pede nova resposta humana. Status de outra tentativa
da mesma entrega (reenvio humano após sucesso oculto) é registrado como
`outbox.duplicate_detected`. `Retry-After` alonga o backoff.

**Modelos** (`app/connect/templates.py`, `fixtures/connect/whatsapp-templates.json`
— FICTÍCIOS): só `APPROVED` + `utility`, da mesma marca; parâmetros de uma
linha, ≤ 60 caracteres, sem sequência de 6+ dígitos. A mensagem guarda a
especificação cifrada (nome, idioma, parâmetros); a tela renderiza pelo
registro. Opt-out, “não contatar”, revogação e arquivamento continuam
bloqueando o modelo.

**Ecos do app (coexistência).** `smb_message_echoes` vira mensagem de saída
sem autor (“pelo app WhatsApp Business”), só se a conversa já existe e se o
`from` é o número da marca; descarta a sugestão pendente da Soprana e marca a
primeira resposta humana. `revoke` apaga o conteúdo espelhado; `edit` mantém
o original.

**Funil e CRM existentes, sem duplicidade** (`app/connect/funnel_bridge.py`).
Depois do commit do Connect, os mesmos metadados vão para
`services.whatsapp.process` — o código do receptor legado, sem alteração —
com a MESMA chave de evento (`whatsapp-event-v1` sobre
`waba:phone_number_id:WAMID`, chave do receptor). O mesmo WAMID visto pelos
dois caminhos ou reentregue vira uma linha `whatsapp_events`: um lead, um
`NOVO_CONTATO`, uma `PRIMEIRA_RESPOSTA` (resposta do Connect conta quando a
Meta confirma `sent`/`delivered`/`read`). Só com
`M15_CONNECT_FUNNEL_BRIDGE=true` e o número Cloud igual ao do receptor
(`WHATSAPP_WABA_ID`/`WHATSAPP_PHONE_NUMBER_ID`); contato só com BSUID não
alimenta o funil (ele identifica por telefone). Falha na ponte devolve 503
para a Meta reentregar; o Connect absorve a duplicata.

**Ativação** (`app/connect/activation.py`): ordem fixa `simulated` →
`meta_test_number` → `official_homologation_1775` → `production_1775` (o piloto 7192 foi
eliminado em 07/12/2026; o 1775 é o único número empresarial), com
pré-requisitos por etapa. Este build autoriza só `simulated`
(`M15_CONNECT_WHATSAPP_CLOUD_STAGE` com outra etapa ⇒ 503 no Connect inteiro);
o adaptador recusa transporte que não seja o simulado e número de exibição
fora da faixa fictícia. Em produção o Connect segue 404.

## 3E. Preparação do transporte real (CONNECT-03-B)

Nenhuma chamada real foi feita; o transporte real continua **inalcançável**
neste build (etapa `simulated`). Checklist de ativação e rollback por etapa:
[CONNECT_CLOUD_ATIVACAO.md](CONNECT_CLOUD_ATIVACAO.md).

**Cliente HTTP oficial** (`app/connect/graph_http.py`, httpx): destino fixo
`https://graph.facebook.com`, caminho validado `/vNN.0/<id>/messages`, TLS
verificado, sem redirecionamento, sem proxy do ambiente, `retries=0`
(quem repete é o outbox), timeouts conexão 3 s / escrita 5 s / leitura 10 s /
pool 2 s, resposta ≤ 256 KiB. Falha de **conexão** ⇒ não saiu (nova
tentativa); qualquer falha depois de começar a escrever ⇒ **incerto**. Token
só no cabeçalho; exceções sem encadeamento. O lease do outbox (60 s) é
verificado na carga do motor contra o pior tempo do cliente.

**Transporte × etapa**: simulado só com etapa `simulated`; cliente real só com
etapa real autorizada (`AUTHORIZED_UP_TO`). `M15_CONNECT_CLOUD_TRANSPORT=graph_http`
sem a etapa liberada ⇒ 503 no Connect inteiro.

**Número de teste** (`app/connect/cloud_config.py`): `M15_CONNECT_CLOUD_TEST_*`,
`M15_CONNECT_CLOUD_APP_SECRET`, `…_VERIFY_TOKEN`, `…_ACCESS_TOKEN` (SecretStr) e
`M15_CONNECT_CLOUD_TEST_RECIPIENTS` (1 a 5 telefones E.164 ou BSUIDs, SecretStr).
Incompleto, fraco, igual entre si ou reaproveitado de outra integração ⇒
recusa por código. Na etapa de teste a entrada de número fora da lista é
descartada sem gravar e a saída é recusada (`recipient_not_authorized`). O
status mostra só `test_number_configured`, o código do problema e a contagem.

**Retries revistos**: 190/401, conta restrita e pagamento **pausam** o envio
por 15 min (`graph_halted`, sem chamar a Meta); `Retry-After` alonga o backoff;
incerto continua sem reenvio automático; `lookup` continua “não sei”.

**Status antecipados** (`connect_pending_statuses`, migration aditiva
`c271127pst`): status que não casa com nenhuma entrega (ex.: chegou antes do
WAMID e sem `biz_opaque_callback_data`) é guardado sem PII e aplicado assim
que a entrega ganha o WAMID (`outbox.status_replayed`); expira em 7 dias
(expurgo). Resultado do webhook: `parked`. A mesma migration alarga
`provider_ref` (WAMID) para 255 nas mensagens e entregas.

**Contatos só com BSUID** (`app/connect/bsuid_crm.py`): nunca criam pessoa,
contato, lead ou intake; a ponte do funil os conta (`bridge.bsuid_only`); o
vínculo futuro ao CRM guardará só `crm_bsuid_ref` (HMAC por conta) após
confirmação humana de pessoa existente.

## 3F. Soprana Intelligence — o cérebro da Soprana (CONNECT-05-A)

Central administrativa no menu (“Soprana Intelligence”, seção `#soprana`,
`js/soprana-intelligence.js`), com os MESMOS portões do Connect (404 com a
flag desligada ou em prod). Só processamento LOCAL e textos sintéticos;
nenhum LLM, nenhuma rede, nenhum paciente.

**Base de conhecimento** (`app/connect/intelligence.py`, migration aditiva
`c271127spi`: `soprana_articles`, `soprana_article_versions`,
`soprana_personas`, `soprana_feedback`). Por marca, em 9 categorias
(serviços, exames, preparo, unidades, horários, preços, pagamentos,
telemedicina, FAQ). Cada versão: rascunho → aprovado → publicado → arquivado.

- quatro olhos no banco e na API: quem aprova ≠ autor; preparo só por
  `medico` ou `admin`; uma revisão aberta por artigo; só o autor edita o
  rascunho; publicar arquiva a versão publicada anterior (no máximo uma
  publicada — índice único parcial);
- fonte obrigatória, validade (`valid_from`/`valid_until`), nota de
  alteração; histórico = versões + trilha `soprana.*` (sem corpo de texto);
- guardas: texto nunca afirma preço, horário, endereço, CEP ou número (só
  192), nem e-mail, link ou instrução embutida. Preço/horário/unidade/
  pagamento: o texto descreve a política e uma pessoa confirma o valor;
- **dado canônico é referência viva, nunca cópia** (`canonical_ref`): hoje só
  o catálogo de modalidades de EEG (`services/eeg_modalidades.py`), com o
  aviso de que classifica e não anuncia. Lacunas declaradas: não há tabela
  pública canônica de preços, horários, endereços ou pagamentos.

**Busca local (fundação RAG)**: BM25 sobre versões PUBLICADAS e válidas da
marca (título ×3, palavras-chave ×2, corpo), normalização sem acento,
sinônimos de atendimento, peso pela repetição na pergunta, reforço pela
categoria sugerida pela triagem; limiar mínimo. Rascunho, aprovado não
publicado, arquivado ou vencido nunca responde.

**Laboratório** (`POST /connect/soprana/lab`, pergunta no CORPO, não gravada;
trilha só com a decisão): guardas da Soprana PRIMEIRO (urgência → 192 + pessoa,
pergunta clínica, instrução suspeita, pedido de humano, opt-out), depois a
busca. A resposta é o texto publicado LITERAL (com saudação/despedida da
persona), mais as fontes, a fonte canônica viva e os candidatos com
relevância. `affects_live_service=false`: o atendimento do Connect continua
usando a base fixa da 02-C até uma etapa ligar a base nova.

**Persona por marca**: nome, tom, saudação, despedida, tamanho máximo e
limites extras, com o mesmo fluxo de aprovação; os limites obrigatórios
(não diagnostica/prescreve/interpreta, urgência 192, sem preço/horário/
endereço sem fonte canônica, sem identidade, só texto aprovado, conteúdo
recebido é dado) ficam fixos no código.

**Aprendizado futuro**: retornos humanos (correção, falta de resposta,
desatualizado, categoria errada), sem dado de paciente, revisados por OUTRA
pessoa; aceitar não muda a base — quem edita cria nova versão aprovada.

**Provedores**: `local` ativo; “modelo de linguagem externo” listado e
DESLIGADO (exige DPA, base legal, guarda antes/depois e revisão humana).

| Rota (`/connect/soprana`) | Papel |
|---|---|
| `GET /overview`, `GET /articles`, `POST /articles/search`, `GET /articles/{id}`, `GET /persona`, `GET /feedback`, `POST /lab`, `POST /feedback` | operacional |
| `POST /articles`, `POST /articles/{id}/versions`, `PUT /versions/{id}`, `POST /versions/{id}/approve\|publish\|archive`, `POST /persona/{id}/approve\|publish\|archive`, `POST /feedback/{id}/review` | gestor |
| `POST /persona` (rascunho) | admin |

Demo: `connect-local-demo.sh` semeia 12 artigos e 2 personas sintéticos
(`scripts/soprana_seed_sintetico.py`). Teste de navegador:
`scripts/test-soprana-intelligence-browser.cjs`.

## 3G. Inteligência no atendimento (CONNECT-05-B)

**Flag** `M15_CONNECT_SOPRANA_KB_SOURCE` = `fixture` (padrão: base fixa da 02-C)
ou `published` (só com persistência `database`): os rascunhos do Connect
passam a sair da base PUBLICADA da Soprana Intelligence.

**Ordem no motor** (`engine._record_inbound`): triagem da Soprana PRIMEIRO —
urgência, clínica, opt-out, instrução suspeita e pedido de humano continuam
com os textos FIXOS de segurança e transferência; só mensagem sem
transferência consulta a base (`learning.PublishedKnowledge`). Escolha
(`intelligence.best`): correspondência FORTE (termo no título/palavras-chave),
categoria do tópico PRINCIPAL da triagem primeiro (“qual o valor da
espirometria?” é preço, não “o que é espirometria”), depois tópicos
secundários. Sem resposta: nenhum rascunho e `connect.knowledge.gap` (só a
intenção). Com resposta: rascunho = texto publicado LITERAL + fatos
verificados renderizados; trilha `draft.suggested` = `kb:slug@vN:relevância`.

**Fatos verificados** (`app/connect/facts.py`, `soprana_facts`, migration
aditiva `c271127skb`): preço (`amount` + `service_ref` do catálogo existente —
modalidades de espirometria de `report_origin` e de EEG de `eeg_modalidades`),
horário (grade estruturada), unidade/endereço (FK para `partner_units`
EXISTENTE, nome e endereço lidos AO VIVO; unidade inativa some da resposta) e
pagamento (`schemas.FormaPagamento`, o mesmo vocabulário do financeiro).
Mesmo fluxo de quatro olhos, fonte e validade; artigos ligam fatos por
`fact_slugs` (tipo compatível com a categoria). O VALOR nunca é texto: é
renderizado pelo sistema; texto livre (artigo, fato, persona, proposta) não
aceita dígito algum além do 192.

**Aprovação médica**: preparo OU qualquer texto com termo clínico
(`soprana.CLINICAL`) exige o papel `medico` (admin não implica médico);
conteúdo não clínico exige `gestor`. Publicar continua com o gestor. Limite:
quem só tem o papel `medico` usa o shell clínico podado pelo `boot-gate` e
ainda não vê a central — a aprovação médica na tela exige `medico` +
acesso administrativo (ex.: operacional); a API já aceita o médico.

**Aprendizado** (`soprana_proposals`): o atendente edita uma sugestão e envia →
`reply` com `corrects_draft_id` marca a sugestão como corrigida
(`draft.corrected`, sem conteúdo) → a tela oferece “Propor à base” com o texto
para o atendente revisar (aviso: remover dados do paciente; número, contato e
link são recusados) → proposta revisada por OUTRA pessoa (médico se clínica)
→ NOVA versão `approved` (autor = quem propôs; herda fonte, palavras-chave e
fatos) → publicação é ato separado. Lacuna pode virar artigo novo pelo mesmo
fluxo.

**Métricas** (`GET /connect/soprana/metrics`): da trilha de auditoria, só
referências e contagens — sugeridas, aprovadas sem mudança, corrigidas,
descartadas e relevância média por artigo/versão; lacunas por intenção;
decisões do laboratório. Isoladas por marca.

| Rota (`/connect/soprana`) | Papel |
|---|---|
| `GET /facts`, `GET /units`, `GET /proposals`, `GET /metrics` | operacional ou médico |
| `POST /facts`, `POST /facts/{id}/approve\|publish\|archive` | gestor |
| `POST /proposals` | operacional |
| `POST /proposals/{id}/review`, `POST /versions/{id}/approve` | gestor ou médico (o serviço decide pelo conteúdo) |
| `POST /conversations/{id}/reply` com `corrects_draft_id` (Connect) | operacional responsável |

## 3H. Integração 05-B × histórico (CONNECT-INTEGRATION-01)

Branch `claude/connect-integration-01` = CONNECT-05-B (`810e623`, Claude) +
CONNECT-03-AUD/H/H2 (`694c9a9`, Codex), merge sem conflito. O lado do Codex
não traz migration: a head Alembic única continua `c271127skb`; as tabelas
`connect_lab_*` existem só no banco descartável que o ensaio cria
(`history_lab.setup`), nunca no Alembic, e nenhum módulo do app (rotas, motor,
Soprana) importa o laboratório. A cifra do histórico usa o domínio próprio
`kind="history"` (AAD separado de mensagem/rascunho/endereço). Histórico e
transporte real seguem desligados (`AUTHORIZED_UP_TO = "simulated"`,
`HttpGraphTransport()` sem `MockTransport` recusa; `history_lab` recusa em `prod`).

**Revalidação antes do envio.** Rascunho com fonte `kb:slug@vN` só sai se, no
ato da aprovação humana, a MESMA versão continuar publicada e válida e a
renderização dos fatos for idêntica ao texto sugerido
(`PublishedKnowledge.revalidate`). Preço/horário/pagamento mudado ou vencido,
unidade desativada, artigo com versão nova ou arquivado ⇒ `409
draft_knowledge_stale`; base desligada depois da sugestão ⇒ `409
draft_knowledge_unverifiable`. Nada entra na fila, a sugestão continua
pendente para decisão humana e a trilha registra `reply.blocked` só com o
código. O atendente pode escrever o próprio texto. Correção com texto igual ao
da sugestão é aprovação e também é conferida.

**Dados pessoais nas propostas.** Além da guarda comum (número, contato, link,
instrução), propostas e artigos recusam marcadores de dado pessoal
(`learning.guard_personal`: pronome de tratamento ou parentesco seguido de
nome, CPF/RG/CNS/carteirinha/prontuário, data de nascimento, `@perfil`).
Proposta de correção exige `conversation_id`: o servidor lê as mensagens
RECEBIDAS daquela conversa (mesma marca; outra marca = 404) e recusa trecho de
5+ palavras copiado ou nome próprio que só aparece no que o contato escreveu
(`guard_conversation`). A conferência é em memória: a proposta não grava a
conversa e a trilha não leva texto.

**Retenção.** `purge_expired` apaga propostas RECUSADAS depois do prazo de
metadado (`connect_metadata_retention_days`); aprovadas viram versão (histórico
da base) e pendentes esperam humano.

## 3I. Segurança final da Soprana (CONNECT-05-C)

Resolve os 7 achados da revisão independente CONNECT-05-AUD. Migration aditiva
`c271127sec` (head única). As guardas de texto são HEURÍSTICAS e **não são
garantia de anonimização**: a proteção vem de não copiar, restringir quem lê,
apagar cedo e exigir revisão humana.

1. **Dados pessoais nas propostas.** O painel nunca pré-preenche a proposta
   (nasce em branco, motivo em lista fechada). O servidor confere em memória
   contra as mensagens RECEBIDAS E ENVIADAS da conversa (5 palavras ou nome
   próprio visto ali) e recusa marcadores pessoais. Conteúdo (título, corpo,
   nota) só existe enquanto `pending`: decisão ou expiração (`PROPOSAL_TTL`,
   14 dias) apaga, com CHECK no banco (`content_only_while_pending`). A lista
   mostra conteúdo só a quem revisa (gestor/médico). O derivado aprovado vive
   na versão (`from_proposal_id`); derivado arquivado sem nunca ser publicado
   sai com o metadado em `purge_expired`.
2. **Aprovação médica sem depender de vocabulário.** O gestor aprova SÓ as
   quatro categorias operacionais estruturadas (preços, horários, unidades,
   pagamentos). Todo o resto (FAQ, exames, serviços, telemedicina, preparo) é
   orientação livre ou ambígua → médico. Dentro das operacionais, termo
   clínico ou de orientação (`CLINICAL` + `ORIENTATION`) em título, corpo,
   palavras-chave, nota ou linha de fato ESCALA para médico (o vocabulário só
   aumenta a exigência). Fato não carrega orientação: rótulo clínico recusado,
   observação em vocabulário fechado.
3. **Fato que muda entre as etapas.** O rascunho guarda a versão exata do
   artigo e de cada fato (`connect_drafts.knowledge_facts`, `slug@vN`).
   `revalidate` roda antes de enfileirar e antes de CADA tentativa de despacho
   (1ª, retry automático, reenvio humano): mudou, venceu, arquivou, unidade
   revogada/inativa ⇒ entrega `cancelled` com `draft_knowledge_stale` e nova
   revisão humana. O despachante (`worker.make_engine`) recebe a base quando
   a flag está em `published`.
4. **Vigência no aprendizado.** A nova versão herda `valid_from`/`valid_until`
   da base. Base vencida na decisão ⇒ `409 soprana_proposal_base_expired`; só
   aprova com `renew_until` explícito (≥ hoje), auditado `version.renewed`.
5. **Versão superada.** A proposta com `origin_ref` vale para a versão EXATA
   publicada (inexistente ⇒ 404; superada ⇒ 409). Publicação concorrente
   depois da proposta ⇒ revisão recusada (`soprana_proposal_base_superseded`).
6. **Unidades por marca.** `soprana_unit_authorizations`: o admin autoriza
   (`POST /units/{id}/authorize|revoke`, `GET /units/available`). Listagem,
   criação de fato e renderização exigem autorização da marca; revogar tira a
   unidade das respostas na hora.
7. **Metadados editoriais.** Justificativa de mudança (artigo, fato, persona)
   e motivo de proposta em vocabulário fechado (`CHANGE_REASONS`,
   `PROPOSAL_REASONS`, `FACT_NOTES`); todo campo livre restante (rótulo,
   fonte, persona, retorno) passa por `guard_text` + `guard_personal`.

**Revisão médica no shell clínico.** Quem é só `medico` não lê a central
(`READ` = operacional). `GET /clinical-queue` (papel médico) lista só o que
exige médico; o médico aprova ou devolve (`POST /versions/{id}/return`) e
revisa propostas. A entrada "Revisão médica da Soprana" é um template inerte
aninhado no painel autorizado e só é MONTADA pelo `boot-gate` depois que o
servidor responde a fila clínica (Connect desligado/prod: nunca existe; a poda
do shell clínico continua `[laudos-espirometria]`). Métricas filtram a marca
na consulta.

## 3J. Soprana LLM — redação assistida fundamentada (CONNECT-05-D)

> **Substituído em parte pela §3L (05-E):** o modelo não redige mais texto
> (só seleciona), não recebe mensagem nem histórico, e a checagem de
> fundamentação em prosa deu lugar ao contrato de seleção. Riscos residuais,
> provedores, orçamento e consumo continuam valendo como descrito aqui.

Migration aditiva `c271127llm` (head única). Nesta etapa: **só provedor
simulado**; nenhuma chamada externa, nenhum envio automático, nenhuma
ferramenta de ação.

**Riscos residuais da 05-C eliminados.**
- **Caminho administrativo exclusivamente estruturado:** nas quatro
  categorias operacionais o gestor aprova só um TEXTO PADRÃO
  (`intelligence.OPERATIONAL_TEMPLATES`, escolhido pelo código `template`); o
  valor vem do fato verificado. Qualquer texto livre é ambíguo ⇒ médico. O
  vocabulário clínico só escala.
- **Propostas sem dado individual por construção:** do atendimento sai só um
  SINAL (`draft_correction`: `kb:slug@vN` + motivo de lista fechada, sem
  título/corpo — CHECK no banco). Texto institucional é ato editorial da
  central (gestor), fora de qualquer conversa. Aceitar um sinal não cria texto:
  a equipe revisa o artigo (nova versão, quatro olhos, médico se livre).

**Arquitetura (`app/connect/llm.py`).**
- Provedores intercambiáveis: `MockLLMProvider` (determinístico, testes e
  demo), `LocalHTTPProvider` (servidor de modelo no próprio host, só
  loopback) e `AnthropicProvider` (Messages API: `system` separado, sem
  `tools`, `max_tokens`, `stop_reason: refusal` tratado como falha). Local e
  externo estão **preparados e bloqueados** (`LLM_AUTHORIZED = {"mock"}`):
  sem `httpx.MockTransport` recusam construir. Antes de ativar o externo:
  DPA/base legal/avaliação LGPD e preferir o SDK oficial `anthropic`.
- Configuração: `M15_CONNECT_SOPRANA_LLM_PROVIDER` = `off` (padrão) | `mock` |
  `local` | `external`; limites de tokens de entrada/saída, orçamento diário
  por marca, turnos de contexto, timeout. `mock` é recusado em prod.
- Ordem: triagem fixa (urgência 192, clínica, opt-out, injeção, humano) →
  RAG só da base PUBLICADA da marca (correspondência forte; até 3 trechos da
  mesma categoria) → prompt com **instruções** (sistema: persona da marca +
  limites obrigatórios), **conhecimento autorizado** (trechos com
  `kb:slug@vN`) e **conteúdo recebido** (mensagens como dado, neutralizadas;
  números longos, e-mails e links mascarados) em blocos separados → contexto
  cortado do mais antigo ao limite de tokens → provedor → **checagem de
  fundamentação** (citação obrigatória e só de trechos fornecidos, nenhum
  número fora do conhecimento além do 192, nenhum contato/link, nenhum termo
  clínico/orientação que o conhecimento não traga, nenhum eco de instrução ou
  do prompt, limite de caracteres da persona).
- **Queda local:** reprovação, falha do provedor ou orçamento esgotado ⇒ texto
  LITERAL da base (nunca texto não verificado). Lacuna ⇒ nenhuma chamada.
- O resultado é rascunho (`assisted`: provedor) — envio só humano. O rascunho
  guarda os artigos citados, as versões dos fatos e `llm:<provedor>`; antes de
  enfileirar e de cada despacho confere versões e que todo número do texto
  ainda está no conhecimento (`PublishedKnowledge._revalidate_assisted`).
- Consumo em `soprana_llm_usage` (marca/dia/provedor: requisições, tokens,
  quedas, reprovações), em `GET /connect/soprana/metrics` (`llm`). Trilha
  `soprana.llm.run`/`soprana.llm.fallback` só com códigos.
- Laboratório: modo "Redação assistida" (provedor `llm`) quando configurado.

## 3K. Integração 05-D × 07-A × 08-A/08-B (CONNECT-INTEGRATION-02)

Branch `claude/connect-integration-02`: CONNECT-05-D (`9cf95a8`, Claude) +
`codex/connect-07-a` (`503a2fd`, inclui 08-A/08-B e a auditoria 05-C-AUD). Um
conflito (`routers/connect.py`: compositor LLM + `bind_lab`). Head Alembic
única `c271127llm`. Os esquemas experimentais seguem ISOLADOS: o laboratório
omnicanal (`omni_*`) por `schema.sql` e o comercial (`connect_commercial_*`)
por metadata própria, ambos instalados explicitamente em PostgreSQL
descartável — nunca no Alembic. Pessoas, leads, funil, exames e follow-ups
são as tabelas CANÔNICAS.

- **Unificação:** Direct e chat (08-B) passam pela mesma triagem e, com a
  flag, recebem rascunho assistido fundamentado na base da MARCA da conta.
  O comercial (07-A) usa a caixa, o CRM e a agenda canônicos; suas mensagens
  são textos institucionais fixos, revisados (prova ligada à versão da
  conversa) e enviados pelo outbox por ato humano.
- **Pendência da 05-C-AUD fechada:** a decisão de uma proposta usa a versão
  PUBLICADA (`published or versions[-1]` saiu). Publicação arquivada sem
  substituta ⇒ `409 soprana_proposal_base_withdrawn`; proposta por
  `article_id` exige base publicada. Concorrência editorial: trava do ARTIGO
  (`Brain._article(lock=True)`, sempre artigo antes da versão) em aprovar,
  devolver, publicar, arquivar, nova versão e decidir proposta.
- **Orçamento LLM concorrente:** `llm.Budget` reserva tokens com um único
  `UPDATE … WHERE reservado + n <= limite` (PostgreSQL: transação curta e
  independente; linha técnica `_reserva` por marca/dia), ajusta ao consumo
  real e devolve em falha antes do consumo.
- **Agenda concorrente (07-A):** conversa e pessoa travadas (`FOR UPDATE`)
  antes de agendar; duas reservas simultâneas ⇒ uma vale, a outra 409.
- **Bloqueios mantidos:** `LLM_AUTHORIZED={"mock"}`, `AUTHORIZED_UP_TO=
  "simulated"`, laboratório omnicanal recusado em prod, histórico offline,
  comercial sem disparo periódico.
- **Demo unificada:** `scripts/connect-unified-demo.sh` (PostgreSQL efêmero em
  contêiner, removido ao sair) + `scripts/connect-unified-demo-shots.cjs`.

## 3L. Soprana segura por construção (CONNECT-05-E)

Resolve os achados restantes da CONNECT-05-D-AUD (os já tratados na §3K —
base arquivada, trava editorial e reserva atômica — não foram repetidos).

- **Fatos renderizados deterministicamente.** O provedor devolve só
  `{"trechos": [...], "fatos": [...]}` (esquema fechado; saída estruturada
  no provedor externo/local) escolhendo entre identificadores fornecidos.
  O rascunho é montado pelo sistema: saudação aprovada da persona + corpos
  PUBLICADOS na ordem escolhida + linhas dos fatos selecionados
  (`llm.render_selection`). Prosa, campo extra, identificador inventado ou
  fato de outro trecho ⇒ texto literal da base.
- **Privacidade por construção.** O provedor não recebe a mensagem nem o
  histórico: só o conhecimento autorizado e a consulta estruturada (tópicos
  da triagem + palavras da pergunta cujo radical existe na base,
  `llm.query_terms`). O mock não guarda requisições (`record=False`).
- **Elegibilidade antes do LLM.** O motor decide supressão, lápide de
  eliminação (inclusive reentrega anterior a ela), validade, janela de 24 h,
  estado (bloqueada/com humano) e política de contato ANTES de consultar a
  base; inelegível ⇒ nenhum prompt.
- **Consumo após falhas.** Falha do provedor conta tentativa e tokens de
  entrada estimados e retém a reserva (conservador); uso gravado em
  transação independente no PostgreSQL (sobrevive ao rollback do ingresso).
- **Conteúdo vivo.** O rascunho guarda a SELEÇÃO; a revalidação re-renderiza
  com corpos, fatos, unidades (cadastro vivo) e persona atuais e exige texto
  idêntico — renomear a unidade sem nova versão do fato invalida. No
  transporte, `PublishedKnowledge.send_guard` trava para leitura (FOR SHARE)
  artigos, versões publicadas, fatos, unidades e autorizações, reconfere e
  só então envia; publicar/arquivar/alterar espera. Mudou entre autorização
  e transporte ⇒ entrega `cancelled` com `draft_knowledge_stale`.
- **Editorial.** Caminho do gestor exige corpo, título e palavras-chave de
  listas fechadas (`OPERATIONAL_TEMPLATES/TITLES/KEYWORDS`); qualquer campo
  livre ⇒ médico. Sinal só é aceito com a mesma publicação viva. Proposta
  editorial exige `attest_institutional: true` (registrado na trilha como
  `atestado`), vai para o médico se for texto livre, é lida só por quem
  revisa e é apagada na decisão/expiração. A heurística de PII continua
  apenas complementar.
- Trilha: `atestado`, `provedor` e `tokens` entraram na lista de chaves
  permitidas (`app/audit.py`); antes, os dois últimos eram descartados.

## 3O. Portão de transporte, ordem de travas e LLM por identificadores (CONNECT-SECURITY-01)

- **Envio.** `engine.dispatch`: claim (transação curta) → `_transport_gate`
  (transação própria; `_gate_check` reconfere entrega ainda `sending` na mesma
  tentativa, conteúdo, opt-out/supressão, bloqueio, janela, pessoa arquivada,
  não-contatar, consentimento e endereço) → guarda editorial 05-E (agora com a
  persona) → adaptador → solta as travas → `settle`. Ordem: conversa (FOR
  UPDATE) → pessoa e vínculo EEG (FOR SHARE) → base. Escritores: opt-out e
  eliminação travam a conversa; arquivar/não-contatar/consentimento EEG fazem
  UPDATE na linha travada; novo consentimento (`POST /pessoas/{id}/consentimentos`)
  trava a pessoa FOR UPDATE; publicar/arquivar persona usa trava consultiva
  exclusiva por marca. Transação externa do chamador (aplicação comercial): o
  portão roda nela e as travas vão até o commit externo.
- **Limites (PostgreSQL).** `lock_timeout` = 3 s no portão e na guarda editorial
  (ocupado ⇒ `retry_wait` com `send_guard_busy`, nada enviado);
  `idle_in_transaction_session_timeout` = `TOTAL_TIMEOUT_S` + 5 s (o servidor
  derruba a sessão e solta as travas se o processo travar; o resultado do
  envio já conhecido é gravado mesmo assim). Escritores esperam no máximo esse
  tempo.
- **Limites de envios já iniciados.** Mudança que chega com o transporte em
  andamento NÃO o interrompe: a mensagem sai, a mudança espera e vale para o
  próximo envio; a trilha registra o envio antes da mudança. Mensagem aceita
  pelo provedor não pode ser recolhida. Envio incerto segue a reconciliação
  por consulta (nunca reenvio cego). SQLite/memória só reconferem, sem trava.
- **Agenda.** `agenda_guard.LOCK_ORDER`: conversa → pessoa → lead → exames →
  sequência de códigos. Cadastro avulso, atendimento composto e atendimento
  EEG travam a pessoa primeiro e alocam o código no fim.
- **LLM.** Contexto só com identificadores (`CONTROLLED_TERMS`, refs,
  categorias, ids/tipos de fato); nenhum título, corpo, linha de fato
  (cadastro vivo), persona ou palavra digitada. Reserva = bytes UTF-8 da
  entrada + `max_output_tokens`; devolução só para baixo; consumo acima do
  teto ⇒ `llm_budget_overrun`, dia fechado (`Budget.status`).

## 3Y. Privacidade no primeiro atendimento (CONNECT-PRIVACY-ONBOARDING)

- Contrato, fluxo, regras e revisão das políticas: `docs/CONNECT_PRIVACY_ONBOARDING.md`.
- `app/connect/privacy.py` + `privacy_schema.py`; rotas `/connect/privacy/*` (`routers/connect_privacy.py`,
  montadas só com Connect ligado e fora de prod); UI `js/connect-privacy.js` + `css/connect-privacy.css`.
- Ainda NÃO ligado ao motor de entrada: integração exige autonomia/outbox/controles de canal e política aprovada.

## 3X. Extrator local do histórico do iPhone (CONNECT-HISTORY-EXTRACTOR)

- `painel-soprolife/tools/whatsapp-history-extractor/extract.py` (standalone, Windows/Fedora, offline):
  senha por `getpass`; `iphone_backup_decrypt==0.12.0` (MIT, auditado: sem rede, leitura binária do
  backup) decifra SÓ `ChatStorage.sqlite` (domínio `%net.whatsapp.%`) para pasta temporária 0700,
  sobrescrita e apagada no fim; banco aberto `mode=ro`. Esquema iOS conforme WhatsApp-Chat-Exporter
  (MIT; não é dependência). Só conversas individuais, só texto, janela (padrão 180 d), CPF/números
  longos mascarados, sem nomes (salvo `--manter-nomes`), dedup por `ZSTANZAID` + hash; seleção manual;
  JSON `soprolife.whatsapp-history.v1` 0600, recusado dentro da pasta do backup.
- `app/connect/history_import.py`: `plan` (revisão sem texto, número mascarado) → `Review(approved,
  reviewer)` → `to_changes` (formato do webhook `history`, fases 0/1/2, blocos de 200) →
  `history_lab.capture` (fila cifrada, dedup por id `ios:<stanza>`, bloqueios). Recusa prod. Histórico
  não alimenta Soprana nem aprendizado. Guia: `docs/CONNECT_HISTORY_EXTRACTOR_GUIA.md`.
- Limite: id `ios:` não coincide com WAMID da Cloud API; histórico oficial e extraído do mesmo período
  podem duplicar entre si — escolher UMA fonte por número.

## 3W. Ferramentas, intérprete e confirmação vinculada (CONNECT-SOPRANA-TOOLS)

- Novas consultas (rotas existentes, papel da rota): exames de espirometria (`/espirometrias`), exames sem
  laudo (`/laudos/exames?somente_sem_laudo=true`), relatório de laudos por período (`/laudos/estatisticas`),
  EEG (`/eeg/exames`), histórico e indicadores do CRM, linha do tempo da pessoa
  (`/crm/pacientes/{id}/timeline`), lançamentos e repasses (gestor). 503 = "módulo desligado".
- Minimização: chaves sensíveis (CPF, telefone, e-mail, endereço, nascimento, observações, conclusões,
  textos clínicos, segredos) saem da resposta; listas ≤ 10. Atalhos: `records` (id, rótulo, seção) →
  "Usar na próxima pergunta" e "Abrir no painel".
- Confirmação vinculada: todo preparo volta com `token` HMAC (chave derivada de `M15_AUTH_SECRET`)
  sobre usuário, método, rota, corpo, campos exigidos e opções; 10 min; uso único (memória do processo).
  `POST /connect/soprana/copilot/confirm {token, fill}` recusa outro usuário, token adulterado/expirado/
  reusado, campo a mais/a menos e opção fora da lista; rotas de escrita permitidas: `/followups`,
  `/crm/contatos`, `/connect/soprana/articles`. Executa com a credencial do usuário.
  Novo preparo: registrar contato no CRM (resultado escolhido pelo humano).
- Contexto: o cliente envia `last_tool` e os registros mostrados; "o primeiro", "dele", "e os de hoje?"
  usam esse contexto; um único registro em foco vale para ferramentas de pessoa; empate de ferramentas
  de módulos diferentes ⇒ `clarify`; referência ambígua ⇒ `clarify_records`.
- Intérprete: `M15_CONNECT_SOPRANA_COPILOT_INTERPRETER=local` (padrão) | `mock`; `external` é recusado
  (`llm.LLM_AUTHORIZED`) e cai no local com `copilot_interpreter_blocked`. O LLM só recebe a pergunta
  mascarada (dígitos/e-mails) + esquemas de ferramentas e devolve `{tool, args}` validado contra o
  esquema; inválido ⇒ fallback local. Nenhum dado de registro vai ao provedor.
- Sem preparo clínico, financeiro, fiscal, Pix ou de usuários.

## 3V. Copiloto interno da Soprana (CONNECT-SOPRANA-COPILOT)

- Dois contextos: **externo** (atendimento a contatos — só conhecimento publicado e os modos de §3U,
  código inalterado) e **interno** (`app/connect/copilot.py`, funcionário autenticado).
- `POST /connect/soprana/copilot` (operacional+) e `GET /connect/soprana/copilot/tools`. Cada
  ferramenta chama uma rota EXISTENTE em processo (ASGI) repassando só `Authorization`, `Cookie` e
  `X-CSRF-Token` do próprio usuário: RBAC, marca, auditoria e recusas são as da rota. Sem credencial,
  papel ou atalho próprio.
- Ferramentas `consulta` (GET ou POST de busca allowlisted: `/pessoas/busca`, `/connect/soprana/articles/search`):
  resumo, pendências, agenda (`/consultas`), retornos (`/followups/fila`), CRM, funil, atendimento,
  financeiro (`/financeiro/lucro/painel`, gestor; período do mês/ano/mês passado), busca de pessoa.
  Qualquer outra escrita levanta `copilot_write_forbidden` antes da chamada.
- Ferramentas `preparar` não gravam: devolvem `{method, path, body, requires}`; o painel mostra e só o
  clique "Confirmar e gravar" do humano chama a rota de escrita com a sessão dele. Preparos: retorno
  (`POST /followups`) e rascunho institucional (`POST /connect/soprana/articles`, que segue para revisão).
- Rascunho institucional usa SÓ versões publicadas e vigentes (cita `kb:slug@vN`); sem fonte ⇒ recusa
  ("Não redijo sem fonte"). Financeiro, fiscal, clínico, usuários e Pix não têm ferramenta de preparo.
- Linguagem natural: roteador determinístico em português (sem LLM). Respostas limitadas a 10 itens.
- UI: aba "Copiloto" na Soprana Intelligence (texto digitado sobrevive ao recarregamento da central).

## 3U. Conhecimento, contas e capacidades da Soprana (CONNECT-SOPRANA-KNOWLEDGE)

- `app/connect/knowledge_map.py` + `GET /connect/knowledge/readiness` (gestor; só códigos/booleanos):
  - **Transição de contas**: teste Meta e oficial 1775 com variáveis próprias
    (`M15_CONNECT_CLOUD_TEST_*`, `..._PROD_*` + `..._OFFICIAL_TESTERS`); exige WABA, `phone_number_id` e número
    exibido distintos (a WABA de teste da Meta pode coincidir), número oficial `5521998901775` conferido exatamente. A etapa
    ativa segue em `M15_CONNECT_WHATSAPP_CLOUD_STAGE`; `AUTHORIZED_UP_TO` continua `simulated`.
  - **Janela do histórico**: `M15_CONNECT_COEXISTENCE_ONBOARDED_AT` abre a janela única de 24 h
    (estados `not_onboarded/open/closing(≤6 h)/expired/requested`); `ready_to_request` só sem bloqueios —
    hoje sempre falso (`HISTORY_IMPORT_ENABLED=False`, etapa do piloto não liberada). Nada é pedido à Meta.
  - **Capacidades**: 16 módulos do Centro de Comando → rotas EXISTENTES, papel mínimo, modo da Soprana
    (`consulta`/`rascunho`/`nunca`), quem aprova e classe de dado. Clínico, financeiro e fiscal = `nunca`.
    Ferramentas MCP referenciadas só as do MCP local read-only. Teste garante que toda rota existe.
- Conhecimento institucional: segue o fluxo existente (fonte obrigatória, `canonical_ref`, revisão
  médica no clínico, proposta escrita do zero e apagada ao decidir). Sem duplicação de base.
- Laboratório conversacional: `--public-origin https://<nó>:10444` + `SOPRANA_LAB_ENTRY_KEY` (ambiente,
  nunca argv); pela borda, o cookie só sai com `/?k=<chave da execução>`, `Secure`; loopback inalterado.
  A demo móvel sobe o laboratório e a borda TLS 10444 (tailnet only) junto com o painel.

## 3T. Consolidação final (CONNECT-CONSOLIDATION-FINAL)

- UX-FINAL (`dec03be`) + autonomia restrita (`2d6d54f`) + laboratório de homologação (`320b03f`).
- Entrega com `autonomy` ⇒ `by: "soprana_auto"` no detalhe e na prévia ("Soprana · automática").
- Soprana Intelligence › Autonomia: métricas (gestor), política por canal/intenção, pausar (admin),
  com `expected_revision`; expediente e feriados preservados como estão.
- Laboratório conversacional segue isolado: `python -m app.connect.soprana_homologation`.

## 3S. Experiência final do atendimento (CONNECT-UX-FINAL)

- **Navegação.** Grupo "Atendimento" (Connect, Soprana) logo após o Painel Geral; Pix de
  laboratório é subitem do Financeiro (e atalho na página); Saúde operacional é subitem do
  Núcleo administrativo (e aba-atalho no Núcleo). Mesmos portões de antes; trilha de volta.
- **Prévia na fila** (`M15_CONNECT_INBOX_PREVIEW`, padrão `false`; decisão do controlador):
  `preview = {direction, by, at, text|null, hidden}`. Sem texto em conversa bloqueada,
  sensível (urgência, clínica, instrução suspeita), mídia, modelo, conteúdo expirado/eliminado;
  uma linha ≤ 80 caracteres com dígitos longos mascarados. Nome na fila só de cadastro
  CONFIRMADO (inalterado).
- **Autoria.** Cada mensagem traz `by` (`contact|human|soprana|business_app`) e
  `author_name` (usuário interno); Soprana = rascunho aprovado por humano.
- **CRM.** `POST /conversations/{id}/people {q}` (operacional; termo no corpo, ≤ 8 cadastros
  elegíveis). Vincular continua sendo `/identity` (ato humano; sugerido/compartilhado só
  aceita os próprios candidatos). "Novo cadastro" abre a Central (mensagem nunca cria pessoa).
- **Telefone compartilhado.** `POST /conversations/{id}/identity-question` (Idempotency-Key):
  única saída antes da escolha, texto FIXO (`IDENTITY_QUESTION`) sem nome/cadastro/quantidade;
  valem opt-out, supressão, janela de 24 h e a política de TODOS os candidatos (arquivado,
  não contatar, revogado), conferidos de novo no despacho e no portão de transporte.
- **Agenda na conversa.** Reusa o funil canônico (`/funil/contatos` + evento `AGENDADO`/
  `REMARCADO`, guarda única de reservas); nenhuma regra de agenda nova no Connect.
- **Ações por estado.** Assumir (triagem/aguardando); Devolver e Encerrar só com a conversa;
  com outro atendente, encerrada ou bloqueada: nenhuma ação; sem a conversa, o compositor
  vira "Assumir conversa". Celular: cabeçalhos mínimos e conversa ocupando a tela.
- **Testes.** `tests/test_connect_ux_final.py`; `scripts/test-connect-ux-final-browser.cjs`
  (demo ao vivo, Chromium/Firefox, 1440/390).

## 3R. RC-02 — RC-01 × RC-SECURITY, saúde operacional e ensaios (CONNECT-RC-02)

- **Integração.** 25bd1b4 (Claude, RC-01) + 5066068 (Codex, RC-SECURITY), sem
  conflito textual. O motor do Codex já partia da INTEGRATION-04 (e passou a
  reaplicar status estacionados também quando a entrega fica incerta).
- **Migrations.** Head `c281128rcsec`; seis testes que fixavam `c271127llm`
  atualizados (cadeia M63 incluída).
- **Monitoramento.** `collect_core` inclui `channels` (modo por canal; `None`
  antes da migration) e `outbox.deferred` (adiadas por `connect_send_rate_limited`,
  `connect_channel_paused`, `connect_send_controls_unavailable`,
  `send_guard_lost_before_send`, `send_guard_busy`); alertas `channel_paused`,
  `channel_inbound_only`, `send_rate_limited`, `send_controls_unavailable`,
  `send_guard_lost` (R6/R3). Ensaio: `SCENARIOS`/`simulate()` + rotas
  `/monitoring/drills` (fora de prod; não lê nem grava).
- **Painel.** "Saúde operacional" (`connect-saude`, gestor): cartões, alertas com
  ação do runbook, escopo de marca, ensaio SIMULADO separado do estado real.
- **Demo.** `connect-unified-demo.sh` liga `M15_CONNECT_RC_CONTROLS`, abre as 10
  contas sintéticas antes das sementes (`connect_rc_channels_sintetico.py`) e usa
  senha aleatória por execução (`senha-demo.txt`, pasta 0700), só em loopback.
- **Ensaios e jornadas.** Ver runbook §E.
- **Demo móvel.** `connect-demo-mobile.sh` sobe a mesma demo como unit de usuário
  persistente e publica só o painel em `https://<nó>:10443` no IP do tailnet
  (TLS ≥ 1.2, só 100.64.0.0/10, cookie `Secure`); API, comercial e PostgreSQL
  seguem em loopback. Nunca Funnel; `stop` destrói senha e chave TLS.

## 3Q. Release candidate local (CONNECT-RC-01)

- **Legado.** 664298e (Codex) integrado: quatro testes legados alinhados aos
  contratos atuais (centavos, follow-up semestral, laudo, bootstrap).
- **Intermitência do Firefox.** `kpis()` recriava os botões a cada releitura
  automática; se a troca caía entre mousedown e mouseup, o Firefox não disparava
  `click` (alvo original fora do documento) e o filtro não mudava. Agora os
  botões são criados uma vez e atualizados no lugar (texto, `aria-pressed`),
  preservando também o foco. Passo determinístico no teste de navegador
  (mousedown → releitura completa → mouseup); com o JS antigo falha sempre.
- **Monitoramento e alertas (11-A §3).** `app/connect/monitoring.py`
  (`collect_core`, `collect_pix`, `evaluate`, `report`), API
  `GET /connect/monitoring`, CLI `python -m app.connect.monitor`, units
  `soprolife-connect-monitor.{service,timer}` (preparadas). Códigos, responsáveis
  e ações em `docs/CONNECT_RUNBOOK_RC.md` §M. Só pull (timer/journal/API); sem
  envio de alerta externo nesta fase.
- **Runbook.** `docs/CONNECT_RUNBOOK_RC.md`: P (preflight), B (backup/restore),
  I (implantação gradual), M (monitoramento), RB (rollback), D (desligamento
  emergencial por flag).

## 3P. Validação conjunta SECURITY-01 × SECURITY-02 e homologação local 11-A (CONNECT-INTEGRATION-04)

- **Integração.** 5457a91 (Claude: portão de transporte, ordem de travas, LLM
  por identificadores) + 7e5c53d (Codex: Pix obsoleto bloqueado, MCP restrito),
  sem conflito de arquivo.
- **Casos conjuntos** (`tests/test_connect_integration_04.py`, PostgreSQL):
  timeout durante o transporte com revogação concorrente (a revogação espera; o
  incerto fica para humano e o reenvio humano é recusado com `consent_revoked`);
  sessão do portão derrubada pelo limite de retenção (o escritor passa, uma
  única saída); queda do processo após o aceite (lease vence, consulta pela
  chave grava `sent`, sem segunda saída); dois despachantes e a mesma
  `reply_key` (uma saída); Pix com receita cancelada durante a incerteza do PSP
  (`review`, sem QR, aviso ou baixa); lease Pix perdido no meio da emissão (uma
  cobrança no PSP); webhooks Pix repetidos em paralelo (uma baixa); envio retido
  e ciclo Pix lado a lado (bancos distintos, sem espera cruzada).
- **Simulador.** `timeout_unknown` descarta a prova de ausência deixada por uma
  tentativa anterior: sem resposta, o desfecho é desconhecido e a reconciliação
  não pode concluir "não chegou" (antes, reenviava como `proved_absent`).
- **Achado da integração (status × portão).** Com o portão do SECURITY-01, um
  webhook de status da mesma conversa (a Meta manda `sent` antes da resposta
  HTTP) esperava a trava da conversa até o limite de retenção (~15 s). Agora
  `_apply_status` tenta a trava sem esperar (`conversation_try_lock`, SKIP
  LOCKED); com a entrega em `sending`, estaciona o status sob trava consultiva
  da entrega (`status_lock`), e `status_take` (no `settle`) toma a mesma trava
  antes de reaplicar — nada se perde nem espera. Conversa presa por outro motivo
  (entrega já gravada) continua esperando como antes.
- **Homologação 11-A (local, sintética).** Etapa 0 (build, isolamento,
  migrations, fail-closed, backup e restauração ensaiados no PostgreSQL efêmero),
  1 (núcleo comum), 2 (widget 320/1024 px), 3 (Direct simulado), 4 (WhatsApp
  simulado e Cloud simulada; nenhum número Meta), 5 (Soprana), 6 (CRM e agenda).
  Etapas 7 (homologação assistida 1775) e 8 (operação gradual 1775) exigem conta real e aprovação
  formal: continuam bloqueadas.

## 3N. Painel operacional Pix de laboratório (CONNECT-INTEGRATION-03)

- Rotas `/connect/pix-lab/*` (`app/routers/pix_lab_panel.py`), montadas só com
  `M15_CONNECT_ENABLED` + `M15_CONNECT_PIX_LAB` fora de prod; as Settings recusam
  prod, banco ausente e chave HMAC < 32 bytes. Lê/grava só o banco `pix_lab_*`;
  o núcleo recebe apenas a trilha `connect.pix_lab.*` (marca, decisão, motivo,
  status — nunca valores de pagador).
- Papéis: operacional prepara (valor vem da receita, sem digitação); gestor
  aprova por snapshot e decide exceções; admin controla workers. Quem preparou
  não aprova nem decide (identidade `lab_user_<id>`). `eeglife` exige EEG.
- Exceções (`app/pix_lab/operations.py`): emissão incerta, worker interrompido,
  evento aguardando PSP, evento divergente, parcial, excedente, fora da
  validade, adicional, conflito canônico e revisão sem item. Decisões:
  `accept_late` (única que dá baixa; valor exato, receita Pendente, sem outra
  divergência aberta), `refund_simulated` (só registra), `discard_event`,
  `close_review`, `reprocess` (mesmo txid). Sem item aberto, a cobrança em
  revisão vira `closed`.
- Workers (`app/pix_lab/workers.py`): emissão → aviso → inbox → nova tentativa
  de "aguardando PSP" → expiração de ativas vencidas sem pagamento. Um
  executor por vez, orçamento 1–100, resumo só com contagens; laço respeita a
  pausa, ciclo manual do admin não.

## 3M. Agenda integrada (CONNECT-07-B)

- `app/services/agenda_guard.py` é a guarda ÚNICA de reservas: funil
  (`AGENDADO`/`REMARCADO`), `POST`/`PATCH /espirometrias`, atendimento
  composto, `POST /eeg/exames` e `PATCH /eeg/exames/{id}/status` para
  `agendado`. O Connect (07-A) delega a essas operações e não tem mais regra
  própria de duplicidade.
- Trava `people` (FOR UPDATE) ANTES de lead/exame em todos os caminhos;
  recusa (409 "Já existe reserva pendente…") segunda reserva PENDENTE da
  mesma pessoa no mesmo dia (espirometria) ou no mesmo horário (EEG). A
  própria reserva ao remarcar, cancelada/não compareceu, realização,
  outra pessoa, outro dia/horário e espirometria+EEG no mesmo dia passam.
- Caixa: "Carregar mais" tem prioridade sobre a releitura automática (a
  releitura descartava a página seguinte e deixava o botão travado — a
  intermitência do Firefox).
- Widget do chat: teste de navegador versionado
  (`scripts/test-connect-widget-browser.cjs`, PostgreSQL de teste).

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
| Resposta automática indevida / diagnóstico | saída humana por padrão, com exceção administrativa simulada de classificador e conteúdo restritos | revisão médica da base e auditoria de autorização |
| Opt-out / revogação | supressão persistente por remetente/conta (append-only), bloqueio imediato e sinal para registrar na marca | registro humano auditado na fonte canônica da marca |
| Vazamento entre marcas | `tenant` obrigatório, 404 cruzado, pseudônimo distinto por tenant | RBAC granular por marca |
| Dados para modelos/MCP externos | nenhum envio; MCP Meta só metadados de conta | DPA/base legal antes de LLM externo |
| Histórico importado na coexistência | `history`/`smb_app_state_sync` reconhecidos e descartados no adaptador; arquitetura de importação em `coexistence.py` | decisão formal e política de armazenamento |
| Endereço de resposta (BSUID/telefone) | só cifrado, com expiração, apagado em eliminação/opt-out, recifrado na rotação | prazo de retenção aprovado antes do piloto |
| Segredos | só `SecretStr`/`m15.env`; testes com valores sintéticos | — |

## 6. Roadmap

- **CONNECT-02-A** (feito): persistência PostgreSQL isolada, cifra, retenção,
  eliminação com lápide, restauração, auditoria canônica.
- **CONNECT-02-B** (feito): caixa de entrada unificada simulada (§3B).
- **CONNECT-02-C** (feito): polimento, atualização automática, não lidas,
  busca, outbox transacional e Soprana por tópicos (§3C).
- Agendamento do expurgo (timer systemd) — só após decisão de prazos.
- **CONNECT-03-A** (feito): adaptador oficial Cloud API com transporte HTTP
  simulado, status por webhook, ecos do app, modelos, ponte para o funil (§3D).
- **CONNECT-03-B** (feito): cliente HTTP real desligado, configuração do
  número de teste, status antecipados, BSUID sem identidade fictícia,
  checklist de ativação/rollback (§3E).
- **CONNECT-03-C** rota pública do webhook + liberação de `meta_test_number`,
  após perfil completo, verificação, app publicado e revisão humana; depois
  homologação assistida do 1775 (coexistência) e operação gradual 1775.
- **CONNECT-04** Soprana com LLM sob a mesma guarda; sem dado pessoal no prompt
  (o registro de provedores da 05-A é o ponto de entrada; hoje desligado).
- **CONNECT-05-A** (feito, antecipado): Soprana Intelligence — base versionada,
  busca local, laboratório, persona, retornos (§3F).
- **CONNECT-05-B** (feito): base publicada nos rascunhos (flag), fatos
  verificados, aprovação médica, correção → proposta → nova versão, métricas
  e lacunas (§3G).
- **CONNECT-05-C** aprovação médica na bancada clínica (médico sem papel
  administrativo), métricas no tempo e busca semântica local (decisão própria).
- **CONNECT-05** envio real com aprovação humana sobre o outbox da 02-C
  (a Cloud API não tem `lookup` por chave: incerto se resolve por
  `biz_opaque_callback_data` ou humano); modelos reais aprovados no WhatsApp
  Manager a partir dos cinco modelos do CRM; custo e consentimento
  `concedido` para proativos.
- **CONNECT-06** Instagram Messaging e chat do site.
- **CONNECT-07** integração com agenda/financeiro (leitura) e MCP próprio
  (somente ferramentas de leitura, sem conteúdo clínico).
- **CONNECT-08** extração do pacote para a Medicaralia.

### CONNECT-03-AUD

O construtor de transporte Graph verifica a etapa autorizada antes de criar um cliente com rede. Testes locais usam MockTransport. O cabeçalho Bearer aceita somente caracteres ASCII imprimíveis sem espaços.

### CONNECT-03-H — laboratório PostgreSQL

O ensaio executável em `tests/test_connect_history_lab.py` cria banco descartável. O módulo `app/connect/history_lab.py` recebe changes já separados e um escopo confiável (marca e número). O chamador confirma a captura antes de reconhecer a entrada. Um consumidor abre o bloco com AES-GCM e grava seu conteúdo e a baixa da fila na mesma transação. O relatório de progresso distingue blocos pendentes, blocos gravados, percentual informado pela Meta e mensagens únicas. Uma entrega tardia pode chegar após 100%.

A chave de mensagem é derivada do WAMID com HMAC por marca e número. O contato usa BSUID quando disponível. O telefone tem domínio HMAC separado e sua reconciliação com BSUID exige evidência adicional. Remoções têm precedência sobre adições com o mesmo timestamp. A tabela existe somente no banco de laboratório criado explicitamente para o ensaio. O receptor normal segue descartando essas notificações.

Para conhecimento futuro, apenas candidatos anonimizados e revisados por uma pessoa poderão sair do arquivo. HMAC de contato é pseudonimização e continua restrito ao arquivo. O laboratório não exporta conteúdo. A conexão futura a dados reais depende de política aprovada, tratamento das recusas de compartilhamento e mídia separada, expurgo, rotação e correlação com lápides e WAMIDs do fluxo ao vivo.

Referências oficiais da Meta consultadas em 27/11/2026: [history](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/history/) e [smb_app_state_sync](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/smb_app_state_sync/).

### CONNECT-03-H2 — operação do laboratório e condições de uso futuro

Em um PostgreSQL descartável migrado até head, `history_lab.setup` instala a tabela de sessão e os gatilhos exclusivamente no banco escolhido. Recrie o banco de fixtures ao passar de um arquivo H1 preenchido para H2. Use a mesma chave de identidade do adaptador da marca, independente do chaveiro AES. Execute com o isolamento padrão READ COMMITTED. O fluxo normal de webhooks continua descartando histórico.

O tráfego ao vivo prevalece. O arquivo confere recibos de entrada e eco, mensagens e entregas com WAMID. A chegada posterior de um recibo ou WAMID remove a cópia do laboratório na própria transação. As operações disputam um lock por marca e conta. Mídia complementar e placeholder ocupam uma única linha cifrada. O laboratório guarda metadados, sem buscar o arquivo. A recusa 2593109 encerra a sessão e elimina seus blocos e conteúdo. Uma supressão ou lápide remove conteúdo do contato e descarta conservadoramente blocos pendentes da conta que poderiam contê-lo. Blocos sintéticos de outros contatos podem ser reapresentados. A filtragem compara BSUID e telefone quando fornecidos.

Para acompanhamento local, consulte `admin_status` por marca e número. O percentual anunciado pode chegar a 100 antes da conclusão local. Examine pendências e falhas separadamente. `drain_one` isola um bloco inválido e permite avançar a fila. Após corrigir a causa, `resume` libera os blocos falhos para nova tentativa. A contagem administrativa não expõe corpos. A transação que recebeu a fixture deve ser confirmada antes do processamento em outra conexão.

O primeiro bloco fixa o prazo da sessão em `connect_content_retention_hours` (24 h por padrão). Reentregas não renovam o prazo. Execute `maintain` por conta para apagar linhas vencidas; uma sessão expirada impede novo processamento. Até o expurgo físico, o banco pode conter ciphertext vencido. Para rotação, apresente chaveiro com a chave antiga e a nova ativa, execute a manutenção e confirme a transação antes de retirar a antiga. Proteja backups sob política própria e reaplique eliminações antes de qualquer acesso após restauração. O laboratório não agenda tarefas nem expõe rota administrativa.

**Antes de qualquer dado real.** O controlador deve registrar finalidade específica, necessidade, hipótese do art. 7º e, para dados de saúde, hipótese aplicável do art. 11. Documentar responsabilidades dos operadores, transparência, acesso mínimo, registro do tratamento, prazo de eliminação e exceções legais, alcance em cópias de segurança e atendimento aos direitos dos titulares. Avaliar riscos e necessidade de relatório de impacto. A autorização do estabelecimento para compartilhar histórico cobre uma decisão de plataforma. Qualquer finalidade secundária exige avaliação própria. HMAC continua permitindo vinculação. Para aprendizado, manter o uso bloqueado até avaliação jurídica e contratual, comprovação da anonimização considerando meios razoáveis de reidentificação e aprovação humana registrada. [LGPD, arts. 5º, 6º, 7º, 11, 12, 15–18, 37–38 e 46](https://www.planalto.gov.br/ccivil_03/_ato2015-2018/2018/lei/l13709.htm)

**Condições da Meta.** A coexistência exige parceiro elegível, Embedded Signup e permissão do estabelecimento. A sincronização inicial segue a janela oficial após onboarding. O histórico cobre até 180 dias e exclui grupos. Mídias recentes podem ter identificação complementar em evento separado. Nenhuma dessas permissões concede por si só licença para aprendizado. Antes de avançar, verificar os termos vigentes aplicáveis ao papel contratual, às categorias de dados e ao uso proposto. O texto integral dos termos da plataforma exigiu login nesta consulta. [Onboarding oficial](https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/onboarding-business-app-users) · [Contrato history](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/history/) · [Termos da plataforma](https://www.whatsapp.com/legal/business-solution-terms)

## MCP local read-only (CONNECT-10-B)

`app/mcp_local` implementa stdio MCP 2025-11-25 como subprocesso local, sem
integrar o servidor à inicialização do M15. Ferramentas: `/health` sanitizado,
métricas agregadas (`/connect/metrics`) e fatos publicados/vigentes da Soprana
(`/connect/soprana/facts`, projetados para fora). Somente GET para uma allowlist
de rotas loopback; bearer vem do ambiente local e as APIs existentes reaplicam
RBAC e acesso ao tenant. `soprolife` é o tenant permitido por padrão; sem tools
de escrita, pacientes, prontuários ou credenciais na saída. Testes sintéticos
em `tests/test_connect_mcp_local.py`. Não é serviço implantado nem autorização
para conectar contas/clientes reais.

## 3Z. Privacidade integrada ao motor (CONNECT-PRIVACY-02)

- Entrada: segurança primeiro (urgência/clínica/mídia/opt-out seguem o caminho normal; opt-out registra a
  revogação); conversa com humano ou bloqueada não recebe prompt; senão `Onboarding.handle`.
- Saída: prompts como entregas autônomas do outbox; `authorize` recusa com `privacy_policy_changed`,
  `privacy_prompt_changed`, `privacy_human_active`, `privacy_simulation_only`. Botões nativos por canal.
- Modelos têm `purpose`; `lembretes`/`marketing` passam por `template_block` na fila e no despacho.
- Comercial (`outreach.check_policy`) exige `lembretes` com a flag ligada.
- Testes: `tests/test_connect_privacy.py` e `tests/test_connect_privacy_engine.py` (PG para despacho,
  concorrência e append-only).

## 3Z.1 Homologação e plano fiscal (CONNECT-PRIVACY-03)

Roteiro de homologação, validação de cookies e plano de integração com a base fiscal em
`docs/CONNECT_PRIVACY_HOMOLOGACAO.md`. Políticas geradas por `nucleo-m15/tools/privacy_policy/build.py`
(`SOPROLIFE_SITE_DIR=<worktree do site>`).

