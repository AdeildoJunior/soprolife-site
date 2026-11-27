# SoproLife Connect — arquitetura e contrato (CONNECT-01)

Plataforma própria de comunicação omnichannel do Centro de Comando Life,
integrada ao Núcleo M15, sobre APIs oficiais da Meta. Este documento é o
contrato vigente; o relatório da missão fica fora do Git.

**Estado em 2026-11-26:** fundação simulada, desligada por padrão
(`M15_CONNECT_ENABLED=false`), só memória de processo, recusada com
`M15_ENV=prod`. Nenhuma tabela, migration, envio, webhook Meta ou dado real.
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
| Auditoria append-only de vocabulário fechado | `app/audit.py` | CONNECT-02 grava a trilha do motor nela |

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
clínica, instrução suspeita, pedido de humano, agendamento e geral.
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
| `GET /inbox` | operacional | conversas ordenadas: urgente, aguardando, triagem… |
| `GET /conversations/{id}` | operacional | mensagens (marcadas `untrusted`), rascunhos, memória, sugestão |
| `POST /conversations/{id}/handoff` | operacional | transferir para humano |
| `POST /conversations/{id}/assign` | operacional | assumir |
| `POST /conversations/{id}/reply` | operacional | texto próprio ou `draft_id`. Se ambos forem informados, o texto precisa corresponder ao rascunho. `Idempotency-Key` opcional (UUID) reapresenta o recibo para o mesmo autor, conversa e pedido com conteúdo ainda disponível. Reuso divergente devolve 409 |
| `POST /conversations/{id}/identity` | operacional | confirmar pessoa **existente** |
| `POST /conversations/{id}/memory` | operacional | preferência por chave e valor de vocabulário fechado |
| `POST /conversations/{id}/resolve` | operacional | encerrar |
| `POST /conversations/{id}/erase` | gestor | eliminação: conteúdo, rascunhos, memória |
| `GET /metrics` | gestor | por estado, urgentes abertas, handoffs por motivo, mediana da 1ª resposta |

Configuração (`m15.env`, nunca em Git): `M15_CONNECT_ENABLED` (false),
`M15_CONNECT_MODE` (`simulation`), `M15_CONNECT_SIM_SECRET` (≥16 bytes),
`M15_CONNECT_IDENTITY_KEY` (≥32 bytes, distinta de `WHATSAPP_IDENTITY_KEY`).
Deduplicação e atribuição são serializadas dentro de um processo. Use um
processo e banco local com fixtures para a simulação. Reiniciar descarta
conversas, recibos, trilha e opt-outs locais.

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
| Conteúdo de saúde em mensagens (dado sensível, art. 11) | simulação em memória, limite de 2000 caracteres na entrada, expiração aplicada no acesso, exclusão de conteúdo e preferências. Adaptador guarda apenas contador de respostas | política aprovada, cifra autenticada em repouso e expurgo periódico antes de uso real |
| Telefone compartilhado | `ambiguous` transfere e impede saída até confirmação de candidato elegível | validação operacional da relação da pessoa com o número em uso real |
| Injeção de instruções | `UntrustedText`, regras fixas, flag + handoff | guarda antes/depois do LLM (CONNECT-04) |
| Resposta automática indevida / diagnóstico | nada sai sem humano; base aprovada | revisão médica da base; logs de aprovação |
| Opt-out / revogação | bloqueio imediato da conversa e sinal para registrar na marca | supressão persistente do canal e registro humano auditado na fonte canônica da marca |
| Vazamento entre marcas | `tenant` obrigatório, 404 cruzado, pseudônimo distinto por tenant | RBAC granular por marca |
| Dados para modelos/MCP externos | nenhum envio; MCP Meta só metadados de conta | DPA/base legal antes de LLM externo |
| Histórico importado na coexistência | não assinar `history`/`smb_app_state_sync` | decisão formal |
| Segredos | só `SecretStr`/`m15.env`; testes com valores sintéticos | — |

## 6. Roadmap

- **CONNECT-02** persistência: tabelas `connect_conversations`, `connect_messages`
  (conteúdo cifrado, `expires_at`), `connect_drafts`, `connect_trail`; migration
  aditiva com downgrade que recusa apagar; trilha em `audit_logs`; job de purga.
- **CONNECT-03** adaptador WhatsApp real **em leitura**: reaproveitar o receptor
  `w141126wa` como fonte (ou adaptador gêmeo com o mesmo HMAC/limites), após
  perfil completo, verificação, número, app publicado e decisão de coexistência.
- **CONNECT-04** Soprana com LLM sob a mesma guarda; sem dado pessoal no prompt.
- **CONNECT-05** envio real com aprovação humana; templates Meta a partir dos
  cinco modelos do CRM; custo e consentimento `concedido` para proativos.
- **CONNECT-06** Instagram Messaging e chat do site.
- **CONNECT-07** integração com agenda/financeiro (leitura) e MCP próprio
  (somente ferramentas de leitura, sem conteúdo clínico).
- **CONNECT-08** extração do pacote para a Medicaralia.
