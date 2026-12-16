# SoproLife — Contexto Mestre

> Memória técnica humana do projeto. Uma sessão nova deve ler `CLAUDE.md`, este
> arquivo e as skills pertinentes (§12) e conseguir operar sem abrir relatórios.
> Os relatórios antigos estão em `docs/archive/reports/` e são **evidência
> histórica**, não especificação. Quando código e este documento divergirem, o
> código vence — e este documento deve ser corrigido no mesmo commit.
>
> Sem PII, senhas, tokens, IPs de tailnet ou identificadores privados. Use
> placeholders (`<VPS_TAILSCALE_IP>`, `<TOKEN>`).

Última atualização em 2026-12-10 (destino Laudo Online).

## Laudo externo e NFS-e rejeitada — 09/12/2026 (LIFE-OPERATIONAL-HOTFIX-20261209)

- Laudos de Espirometria registra o encaminhamento com fornecedor e motivo. O
  encerramento operacional retira o exame das filas internas. Em Históricos
  encerrados, registre a conclusão com médico e data. Administradores podem
  anexar os bytes originais após verificar identidade, autoria e assinatura,
  baixar o PDF privado e registrar a entrega confirmada separadamente. A revisão
  aditiva x261209ext guarda o original com hash e mantém os eventos auditados.
- Em Novo PDF original, selecione Laudo Online como destino para registrar
  fornecedor, motivo e PDF técnico em uma operação. A revisão y261209tec
  preserva o PDF técnico e o hash. A fila “Aguardando laudo externo” acompanha
  os encaminhamentos até a anexação do laudo final. O PDF técnico pode ser
  baixado pela operação para envio ao fornecedor. Identidade, assinatura e
  entrega continuam sob o fluxo administrativo. Com o PDF externo anexado,
  a fila de laudos exibe “Pronto para entrega”. Após a confirmação explícita
  pelo administrador, o laudo aparece em “Entregue”.

- Uma DPS rejeitada com E0008 chegou à SEFIN com horário 3,66 segundos à frente
  do processamento informado pelo órgão. O emissor nacional de produção aplica
  margem de 15 segundos no mesmo dia civil, com as guardas de XSD, XMLDSig,
  sincronização e envio único. O painel mostra o código fiscal da tentativa e
  explica E0008 sem repassar o corpo da resposta.
- Depois de uma rejeição HTTP 400 seguida de consulta GET 404 da DPS original,
  os detalhes fiscais permitem a um administrador vincular o XML original de
  uma nota manual já autorizada no portal. O fluxo confere ambiente, emitente,
  tomador, competência, local, código do serviço e valor. O vínculo usa o
  mesmo documento e a preparação ligada à receita. A tentativa rejeitada e
  a consulta permanecem no histórico. A operação é local e usa zero POSTs
  fiscais. Chaves fiscais com série da DPS e quatro caracteres alfanuméricos
  no código aleatório seguem a NT 009 v1.02 e também podem ser conciliadas.
  A consulta oficial de documentos 1.02 usa a rota SEFIN v2.

## Consolidação final — 07/12/2026 (LIFE-FINAL-CONSOLIDATION-01)

Duas candidatas locais, sem push nem deploy, sobre a produção `1abb658` (que inclui as
correções do Codex) unida à linha Connect `ddd2444` (que contém `6fbd5c8`):

- **`claude/final-consolidation-prod-01` — candidata produtiva.** Tem tudo integrado: múltiplas espirometrias, MIR,
  posição, Connect, Soprana, Central de Privacidade, chat persistente, copiloto e o 1775 como
  número único. As travas estão congeladas: `activation.AUTHORIZED_UP_TO="simulated"`,
  `CHANNEL_AUTHORIZED_UP_TO` em `simulated` nos dois canais e `LLM_EXTERNAL_AUTHORIZED_UP_TO="blocked"`.
  As autorizações experimentais de `a59d809` NÃO entram aqui.
- **`claude/final-consolidation-homolog-01` — candidata exclusiva de homologação.** É a produtiva mais um único
  commit que reaplica as etapas aprovadas: `meta_test_number`, `homologation` para Instagram e chat
  e `homologation_synthetic`. Esse commit nunca vai para `painel-soprolife-v01`.
- **Alembic:** `m261207fin` é uma revisão vazia de união com pais `t261207spx` (produção) e
  `p261206plt` (Connect). Nenhum ID foi reescrito. O upgrade foi validado em PostgreSQL descartável
  a partir da base `s261206prvg`, de cada ponta e do banco vazio.
- Ficam preservadas as travas de coexistência, privacidade, testadores autorizados, orçamento e pausa.

## Múltiplas espirometrias do mesmo paciente — 07/12/2026 (LIFE-SPIROMETRY-MULTI-EXAM-01)

- Head Alembic `t261207spx` (sobre `s261206prvg`): `spirometry_exams.posicao_realizacao`
  (`sentada|decubito_dorsal|em_pe|outra|nao_informada`; NULL = histórico, nunca presumido) e
  `identificador_externo_original` (identificador como o MIR recebeu, ex.: CPF + traço).
- CPF cadastral = `people.cpf`, inalterado. `services/spirometry_external_id.py`: CPF válido +
  traço(s) = alternativo do mesmo CPF, exige `confirmar_vinculo_identificador`; CPF divergente
  bloqueia mesmo com confirmação. Corrija eventual erro pelo fluxo cadastral. CPF de outra
  pessoa também bloqueia. O vínculo ao identificador nunca cria pessoa nem preenche CPF.
- CPF+data não são chave de exame; idempotência segue por `idempotency_key`. Agenda: duas
  reservas pendentes no mesmo dia só coexistem com posições concretas distintas.
- Na Central, copie o identificador do PDF MIR para o atendimento. Em Laudos, selecione pelo
  código ESP e pela posição antes de anexar o original. O upload guarda o PDF byte a byte.
- Laudo nativo imprime "Posição" quando informada; laudos assinados são bytes gravados e não mudam.
- Atendimento aceita `reteste_sem_cobranca` (recusa financeiro do exame); pré/pós-BD = um exame.
- Uma nova tentativa com o mesmo conteúdo no formulário reutiliza a chave após falha
  de envio. Um atendimento salvo limpa a chave para o exame seguinte.
- Na futura integração do Connect, traga a produção com `t261207spx`. Se houver head
  independente, como `p261206plt`, crie uma nova revisão de união com ambas como pais.
  Preserve as revisões já aplicadas e teste no PostgreSQL isolado a partir dos dois caminhos.
- A reversão operacional usa o código anterior com o schema aditivo preservado.
  Evidências e instruções em `~/Documentos/Relatorios-IA/LIFE_SPIROMETRY_MULTI_EXAM_DEPLOY.md`.

## Encerramento — 06/12/2026 (LIFE-SOPRANA-CLOSURE-01)

Branch local `claude/soprana-closure-01` sobre `caf319f`, sem push nem deploy. A candidata `1a0e745` do Codex ficou intacta.

- **Teste herdado:** a asserção estava desatualizada e não havia falha de segurança. `history_import.py` (importador
  supervisionado) cita `history_lab` por desenho, recusa prod e não tem importadores. Os dois testes foram ajustados,
  e o patch de teste para `1a0e745` está em `~/Documentos/Relatorios-IA/`.
- **Chat persistente:** a caixa do widget é a outbox (`engine.webchat_mailbox`), com itens `sent` e texto cifrado.
  A ref `web-<24 hex>` é determinística; o `ack` grava `provider_status=delivered`. Não há estado em memória e
  não houve migration nova (head `p261206plt`).
- **Homologação configurável:** `app/connect/channel_config.py` lê `M15_CONNECT_INSTAGRAM_*` e
  `M15_CONNECT_WEBCHAT_*` em modo fail-closed. A configuração fica inerte enquanto `CHANNEL_AUTHORIZED_UP_TO`
  estiver em `simulated`. `HttpGraphTransport(stage="instagram_homologation")` usa a trava do próprio canal.
- **Contrato e requisitos do Codex:** `docs/CONNECT_CONTRATO_WEBHOOKS.md` §2a e §4.
- **Privacidade:** `docs/connect/RASCUNHO_GOVERNANCA_PRIVACIDADE.json` traz só a razão social e o CNPJ oficiais.

## Piloto final — 07/12/2026 (LIFE-SOPRANA-PILOT-FINAL-01)

Branch local `claude/soprana-pilot-final-01` sobre a candidata congelada `1a0e745` (intacta).

- **Adaptadores reais** em `app/connect/meta_channels.py`: `InstagramAdapter` (payload oficial
  `object=instagram`, `X-Hub-Signature-256`, eco/leitura/anexos, envio `/{IG_ID}/messages`,
  idempotência por `mid`) e `WebchatAdapter` (sessão HMAC de 12 h, `Origin` autorizado por marca,
  caixa de saída por sessão consultada pelo widget). Etapas por canal `simulated → homologation →
  production`; `CHANNEL_AUTHORIZED_UP_TO` = `simulated` nos dois (homologação ≤ 5 testadores).
- **Rotas:** `/connect/callback/instagram/{ig_id}` (GET verificação, POST eventos; fechadas até a
  etapa sair de `simulated`), `/connect/callback/webchat/{conta}/{session|messages|inbox}` (POST;
  `M15_CONNECT_WEBCHAT_WIDGET`, simulado só fora de prod), `/connect/sim/instagram/{ig}/fixture`.
- **Migração aditiva `p261206plt`** (nova head sobre `s261206prvg`): endereços `igsid`/`session` e
  `privacy_governance_drafts`.
- **Anthropic:** etapa `LLM_EXTERNAL_AUTHORIZED_UP_TO = "blocked"` (seguinte: `homologation_synthetic`,
  só o script, credencial separada `M15_CONNECT_SOPRANA_LLM_HOMOLOG_API_KEY`, teto ≤ 100 000 tokens,
  relatório `--report`). Guarda de dado pessoal antes de qualquer envio externo; pausa imediata
  por arquivo (`M15_CONNECT_SOPRANA_LLM_PAUSE_FILE`, botão em Saúde operacional).
- **Governança:** formulário na Central de Privacidade (`/connect/privacy/governance/draft`). Rascunho
  NUNCA vale; aprovação admin com nome + referência sobrepõe o JSON. Prazo de retenção sempre finito
  e estruturado; fiscal/clínico só `reter` e exigem referência legal.
- **Integrações:** `GET /connect/monitoring` devolve `integrations` (WhatsApp, Instagram, chat,
  Anthropic, Pix, webhooks), mostradas na Saúde operacional (sem painel novo).
- **Demo:** widget em `/painel-soprolife/connect-chat-demo.html`; guia `docs/CONNECT_PILOTO_GUIA_DEMO.md`.

## Soprana operacional — 06/12/2026 (LIFE-SOPRANA-OPERATIONAL-01)

Branch local `claude/soprana-operational-01` a partir da candidata congelada `1e02bee`
(que segue intacta e foi homologada: 34 testes de segurança com PG e ux-final no navegador).

- **Provedor externo pelo SDK oficial** `anthropic==2.14.0` (cliente `httpx2`), modelo por
  finalidade (`atendimento`/`copiloto`), timeout e tentativas limitados, fallback de servidor
  opcional, códigos fechados de falha. Continua BLOQUEADO em `LLM_AUTHORIZED` (só `mock`).
- **Orçamento:** diário + mensal por marca, atômicos (linhas técnicas `_reserva` e
  `_reserva_mes`); teto em USD vira teto de tokens conservador e FECHA sem preço configurado.
  Consumo gravado como `provedor[:finalidade]`; custo só com `M15_CONNECT_SOPRANA_LLM_PRICES`.
  Nenhum preço ou modelo é verdade do código: conferir a documentação vigente.
- **Copiloto:** intérprete externo com o mesmo orçamento da marca; ferramentas novas
  `info_marca` (só publicado) e `pendencias_operacionais` (panorama com as permissões do usuário).
- **Autonomia:** mensagem não compreendida ⇒ aviso literal de encaminhamento (se `transferencia`
  ativa) + fila humana + métrica `not_understood`; sugestão de feriados em
  `/connect/autonomy/holidays/{ano}` (nada é gravado sozinho).
- **Central de Privacidade:** migração aditiva `s261206prvg` (nova head, sobre `m261205prvx`):
  `privacy_requests` e `privacy_policy_versions`. Fiscal e clínico nunca são eliminados;
  categoria retida sem base legal configurada ⇒ `pendente_decisao_juridica`. Decisões jurídicas
  em `fixtures/connect/privacy-governance.json` (todas pendentes). Publicação de política exige
  aprovação humana (admin, nome e referência) e `M15_CONNECT_PRIVACY_POLICY_PUBLISH=true`.
- **Contrato de webhooks** para a infraestrutura do Codex: `docs/CONNECT_CONTRATO_WEBHOOKS.md`.
- **Piloto:** `docs/SOPRANA_PILOTO_CHECKLIST.md` (políticas → API → teste Meta → webhook/templates
  → homologação assistida do 1775 → operação gradual), com pausa, fallback humano e rollback.
- **Número oficial único (LIFE-OFFICIAL-WHATSAPP-FINAL, 07/12/2026):** +55 21 99890-1775 é o
  único número empresarial do Connect e da Soprana. Piloto 7192 eliminado; etapa
  `official_homologation_1775` (testadores autorizados, só humano, pausa imediata, fallback no app
  Business em coexistência) → `production_1775` (operação gradual). Preflight
  `GET /connect/rc/official-1775`. Nada é registrado/migrado na Meta sem autorização específica.

## Connect sobre a pesquisa fiscal — 04/12/2026

A branch local `codex/connect-production-sync` integra a consolidação
`cd8f6b7` sobre a produção `bbfc243`. A pesquisa fiscal, a prévia HTML
com QR, a guarda do XML e o HOTFIX-413 ficam preservados. O DANFSe local
permanece desabilitado. O proxy é idêntico ao do commit produtivo.

No Alembic, `3de261203nf1` (produção fiscal) e `c291129auto` (candidata
Connect) partem de `e231126msol` e convergem em `m261204cnxf`. A revisão
de união só reconcilia o versionamento. Os scripts originais aplicam as
mudanças de cada ramo. Preserve essas revisões ao integrar trabalhos futuros.
Em reversão operacional, desligue o Connect e volte ao código de `bbfc243`
com o schema preservado. O downgrade pode recusar perda de evidência fiscal
ou do Connect. Em restore do Connect, reaplique o livro de eliminações
antes de liberar acesso.

WhatsApp Cloud, Instagram, chat real, Pix real, callbacks externos e LLM
real continuam bloqueados. Mantenha `M15_CONNECT_ENABLED=false`,
`M15_CONNECT_RC_EXTERNAL_CALLBACKS=false` e `M15_NFSE_DANFSE_ENABLED=false`.
As branches posteriores de conhecimento, copiloto, ferramentas, histórico e
privacidade ficam fora desta candidata. A PRIVACY-03 permanece na worktree
do Claude. Relatório em `~/Documentos/Relatorios-IA/SOPROLIFE_CONNECT_CODEX.md`.

## Pesquisa fiscal em produção — 04/12/2026

A VPS e `origin/painel-soprolife-v01` estão em
`bbfc243deea75963a1111fda81a9a20e8cddc3b7` após fast-forward sobre
`6103878`. A pesquisa por número, chave, paciente e período retornou os
38 documentos em páginas de 25 e 13 na API e nos proxies loopback e Tailnet.
Cache privado, RBAC, prévia HTML, QR e XML com SHA-256 foram confirmados.
O DANFSe local segue desligado e respondeu HTTP 503 nos dois modos.
Schema `3de261203nf1`, HOTFIX-413, acervo, worker e timer preservados.
Os contadores fiscais conferiram com o backup pré-janela. Relatório em
`~/Documentos/Relatorios-IA/FISCAL-NFSE-SEARCH-DEPLOY.md`.

## DANFSe e pesquisa de notas arquivadas

A versão em produção inclui pesquisa local por número, chave,
paciente vinculado e data de emissão do XML. Os resultados são paginados.
A trilha registra a contagem e mantém fora dela os filtros informados.
O gerador `nt008-1.02-r1` usa SHA-256, chave e ambiente do original,
confere eventos fiscais e gera PDF em memória para visualização,
impressão e download. O PDF identifica o renderizador nos metadados.

A VPS continua com o PDF desabilitado. A ativação depende de direito
documentado para uso das três fontes na VPS e incorporação no PDF, validação
visual com essas fontes e autorização. Até lá, o Portal Nacional é a opção
para obtenção manual. A prévia HTML, o XML e a pesquisa funcionam sem fontes.
Preflight, licenciamento e contrato futuro de envio autorizado em
[FISCAL-NFSE-DANFSE-FINAL](FISCAL-NFSE-DANFSE-FINAL.md).

## Visualização informativa da NFS-e em produção — 04/12/2026

A visualização informativa foi implantada inicialmente em
`6103878ce5ca6927c2dd37ff2425cf4681b136ab`. O botão **Visualizar nota**
abre a prévia HTML para gestor/admin a partir do XML arquivado. Prestador,
tomador, serviço, valores, tributos, situação, chave e QR são montados sob
demanda. As ações de XML são separadas e o DANFSe local segue desabilitado.

O primeiro smoke detectou que o proxy omitia `Cache-Control: private, no-store`
da resposta JSON. Após rollback para `a94db0b`, a regra foi corrigida para
o GET exato da prévia. O cache do navegador também foi desativado na chamada.
Os dois proxies foram recarregados e o smoke confirmou saúde, RBAC, auditoria,
prévia, QR, integridade do download e bloqueio do PDF.
O schema `3de261203nf1`, o acervo de 38 XMLs e o HOTFIX-413 foram preservados.
Evidências e backups em [FISCAL-NFSE-VISUAL-DEPLOY](FISCAL-NFSE-VISUAL-DEPLOY.md).

## Etapa XML da NFS-e em produção — 04/12/2026

A etapa XML foi implantada inicialmente em
`a94db0b6372f9fc36d18d04d3c68bf5d23aefa0e`. A migração
`e231126msol` → `3de261203nf1` foi aplicada. O HOTFIX-413 foi incorporado
à branch produtiva, com a cópia do proxy anterior preservada no backup.
API, proxy e painel responderam HTTP 200. A operação fiscal voltou ao modo
normal com o path do worker ativo, a fila vazia e DANFSe local desabilitado.

Os 38 documentos emitidos têm XML original íntegro e auditado no
PostgreSQL. A guarda local aproveitou 31 XMLs legados e a cópia M65
verificada. Os outros seis entraram por chave, com seis GETs e zero POST
na SEFIN. Backup pré-deploy e backup pós-recuperação foram verificados
e mantidos. Em eventual rollback de código, preservar o schema e as
evidências no banco. Evidências e resultado em
[FISCAL-NFSE-DEPLOY-01](FISCAL-NFSE-DEPLOY-01.md).

Na VPS, o `systemd-timesyncd` estava sincronizado e o chrony inativo. O
E0008 histórico decorreu da diferença entre os carimbos da DPS e da SEFIN.
A origem da diferença histórica permanece indeterminada. O worker
revalida NTP imediatamente antes do envio e recusa `dhEmi` futuro.
Uma falha inicial ao guardar o XML dispara uma tentativa de gravação
com a mesma resposta privada e verificada do worker.

O DANFSe local fica desabilitado por padrão
(`M15_NFSE_DANFSE_ENABLED=false`). A ativação em etapa separada depende
de licença das fontes, conferência do leiaute e leitura do QR. A Consulta
Pública continua disponível por link. O
[preflight](FISCAL-NFSE-RELEASE-02.md) documenta o licenciamento, e o
[ensaio anterior](FISCAL-NFSE-RELEASE.md) registra relógios, backup e rollback.

## Documentos da NFS-e — 04/12/2026

O XML autorizado passa a ser guardado em gzip no próprio `FiscalArtifact`.
SHA-256 e tamanho correspondem aos bytes originais. O PostgreSQL compartilhado
resolve a leitura pelo processo web sem abrir o diretório privado do worker.
Os arquivos fiscais legados continuam sendo evidência e a recuperação
pelo worker pode aproveitar seus bytes quando o hash confere. O renderizador
do DANFSe v2.0 gera o PDF em memória a partir do XML conforme NT 008/2026
v1.02 quando habilitado e com as fontes exigidas provisionadas na API.

Gestor/admin localiza documentos do histórico pela chave e consulta a
SEFIN pelo worker existente. Uma DPS incerta é consultada pelo identificador
durável. Divergências observadas no portal entram na auditoria com vocabulário
fechado. A confirmação de evento vinculado usa GET por chave, tipo e
sequência. O arquivo original e a evidência da autorização permanecem
disponíveis no histórico de uma nota com cancelamento ou substituição
confirmados.

O diagnóstico, os testes e as estimativas de guarda estão em
[FISCAL-NFSE-DOCUMENTOS](FISCAL-NFSE-DOCUMENTOS.md).

## Hotfix HTTP 413 da assinatura externa — 28/11/2026

O proxy M15 aplicava o teto genérico de 1 MiB ao envio de laudos assinados em
lote. O commit `3fdb2254e0a572b6081bdd89e7c9b73c66df2108`, na branch
`codex/hotfix-http-413-producao` baseada em `77c8a5f`, coloca apenas
`POST /painel-soprolife/api/m15/laudos/assinatura-externa/enviar` multipart
no teto de upload de 26 MiB por requisição. O FastAPI mantém 25 MiB por
arquivo enviado. O commit inclui regressões de encaminhamento do corpo e
da resposta da API, excesso de tamanho e rotas, métodos e formatos fora
da exceção.

O arquivo do proxy corresponde ao hotfix aplicado diretamente na VPS em
28/11/2026 às 21:42 UTC. Seu SHA-256 é
`288aaee01c19c8ebc76e02d07ca76c0eb0b41befc5c2a1d4c925cac9f4a1536e`.
O checkout produtivo foi deixado com essa alteração local sobre `77c8a5f`.
Painel e health retornaram HTTP 200 pelo Tailscale. Multipart sintético acima
de 1 MiB sem credenciais chegou à autenticação e recebeu HTTP 401.

**Incorporado à candidata CONNECT-RC-02** (`claude/connect-rc-02`) por cherry-pick
`-x` de `3fdb225` e `77c50fb`, sobre `c7e1a9b`; preservação permanente no
invariante 17 (§13) e na regressão de rota exata do proxy.

**Integração do Connect e próximo deploy.** Trazer o commit do hotfix para
a candidata com merge ou cherry-pick, rodar
`python3 painel-soprolife/scripts/test_command_center_m15_proxy.py` e
confirmar a exceção exata da rota antes de reconciliar a alteração local na
VPS. Preservar uma cópia do proxy em serviço durante a transição. Se o
commit for reaplicado com outro hash ou o proxy receber mudanças adicionais,
validar a rota e os limites pelos testes, além do diff. O cherry-pick
foi ensaiado em cópia descartável do RC-02 `c7e1a9b`, sem conflitos,
com os 62 testes do proxy aprovados.

O backup anterior ao hotfix fica em
`/var/backups/soprolife-hotfix-http413-20261128T214207Z-h3dqz_vx/proxy-original.py`,
SHA-256
`e76233c725f426aac4781b977aa1b7980fe85affbe3198aa233b9ca9225cdda7`.
Para rollback deste hotfix, conferir o backup com o manifesto do diretório,
restaurar somente o proxy com seu modo e proprietário e reiniciar, em
sequência, `soprolife-painel-loopback.service` e `soprolife-painel.service`.
Confirmar painel e health HTTP 200 pelo Tailscale. Se já houver mudanças
posteriores no proxy, preparar a reversão apenas do hotfix sobre a versão
em uso antes de qualquer restauração. Procedimento de liberação na
[skill de deploy da VPS](../.claude/skills/soprolife-vps-deploy-safe/SKILL.md).

## Regra permanente de testes e economia (CONNECT-CONSOLIDATION-FINAL)
- Rodar SOMENTE os testes diretamente afetados pela mudança.
- Conferir a coleta antes de executar (`pytest --collect-only -q <arquivos>`): nenhum diretório solto.
- PROIBIDO executar a suíte completa sem autorização explícita do usuário.
- Não repetir testes já aprovados na mesma entrega.
- Toda execução com limite de duração (`timeout`) e progresso gravado em arquivo, para detectar travamento.
- Evitar consultas repetitivas, documentação redundante e desperdício de tokens.

## SoproLife Connect — estado vigente (30/11/2026, CONNECT-CONSOLIDATION-FINAL)

**Candidata final (06/12/2026, LIFE-CONNECT-RELEASE-FINAL-01):** branch
`claude/connect-integration-final` = `4be222e` (Soprana + privacidade 01-03 sobre
produção fiscal) + patch do Codex `75c2e4a` (proxy devolve `private, no-store` +
`nosniff` em todo `/api/m15/connect` e `/connect/*`, inclusive em erro, sem vazar
para `/connectivity`). Head Alembic única `m261205prvx`; fiscal e HOTFIX-413
intactos; flags Connect seguem desligadas. Sem push/deploy.

A candidata local `codex/connect-rc-final` parte de `d9aa12d` e integra
EXTERNAL-READINESS (`b4b87fc`, incorporado como `436966e`). O índice de
evidências, os impedimentos e os portões para a próxima janela autorizada
estão em [CONNECT_RC_FINAL_READINESS.md](CONNECT_RC_FINAL_READINESS.md).
No rollback do primeiro release, o bundle equivalente à produção inclui
o proxy de `3fdb225`. Fechar primeiro por flag, manter o schema aditivo e
reaplicar o livro de eliminações antes de reabrir após restore.

Branch de trabalho `claude/connect-integration-02` (Claude 01→05-E integrado
com o Codex 03-H/H2, 07-A, 08-A/08-B). **Tudo simulado e desligado:**
`M15_CONNECT_ENABLED=false` (rotas `/connect/*` 404 e recusa com
`M15_ENV=prod`), transporte Graph inalcançável
(`activation.AUTHORIZED_UP_TO="simulated"`), LLM `off`
(`LLM_AUTHORIZED={"mock"}`), laboratórios omnicanal/comercial desligados,
histórico de coexistência offline. A revisão `c291129auto` é a ponta do ramo
Connect antes da união `m261204cnxf`. Esquemas
de laboratório (`omni_*`, `connect_commercial_*`) fora do Alembic. Contrato
completo e histórico por etapa: [SoproLife Connect](SOPROLIFE_CONNECT.md)
(§3A–§3L). Skill: `soprolife-connect`.

- **Núcleo** (`nucleo-m15/app/connect/`): contrato canônico, adaptadores
  (simulado, Cloud API com transporte simulado, Direct/chat de laboratório),
  motor com estados, handoff, identidade só por ato humano (telefone
  compartilhado ⇒ candidato explícito), saída por humano atribuído por padrão.
  A [autonomia restrita](CONNECT_SOPRANA_AUTONOMY.md) é opcional no laboratório
  PostgreSQL, com política por marca/canal/intenção, revisão da fonte no
  transporte e pausa própria. Portões reais seguem fechados.
  Receptor `/integrations/whatsapp/*` (`w141126wa`) intocado.
- **Homologação da Soprana:** [laboratório interativo independente](CONNECT_SOPRANA_HOMOLOGATION.md)
  em loopback com banco efêmero e relógio sintético. Catálogos por marca
  entram em rascunho. Revisão e publicação canônicas valem apenas para o
  laboratório, que demonstra sequência de turnos, urgência e atendimento
  humano sem carregar o painel.
- **Persistência:** tabelas `connect_*`, conteúdo só cifrado (AES-256-GCM,
  AAD marca/classe/id), supressões e lápides permanentes, expurgo, rotação e
  reaplicação de eliminações após restauração (`app.cli connect`).
- **Outbox:** resposta e entrega na mesma transação, `Idempotency-Key`,
  envio sob lease fora da transação, incerto ⇒ consulta ou humano (nunca
  reenvio cego). WAMID/`biz_opaque_callback_data`, status fora de ordem,
  janela de 24 h e modelos aprovados.
- **Caixa** (`#connect`): fila unificada WhatsApp/Instagram/chat, marcas
  isoladas, consentimento e bloqueios visíveis, atualização por carimbo.
- **Soprana Intelligence** (`#soprana`): base versionada por marca com quatro
  olhos; gestor aprova SÓ conteúdo operacional estruturado (corpo, título e
  palavras-chave de listas fechadas); todo o resto exige papel `medico`.
  Fatos verificados (preço, horário, unidade autorizada por marca,
  pagamento) renderizados pelo sistema. Atendimento envia só SINAL sem texto;
  proposta editorial (gestor, com atestado) só sobre a versão publicada viva;
  trava editorial do artigo em toda decisão. Revisão médica no shell clínico
  (`/clinical-queue`).
- **Rascunhos da base:** triagem fixa e ELEGIBILIDADE (supressão, lápide,
  validade, janela, estado, política de contato) antes de qualquer consulta.
  Com LLM, o provedor só recebe conhecimento autorizado e termos da pergunta
  presentes na base (sem mensagem, sem histórico) e só devolve uma SELEÇÃO de
  trechos/fatos; o texto é renderizado deterministicamente. Revalidação por
  re-renderização do conteúdo vivo antes de enfileirar e no transporte (base
  travada FOR SHARE durante o envio). Orçamento por marca com reserva
  atômica; consumo registrado também em falha e fora da transação do
  atendimento.
- **Comercial (07-A, laboratório):** CRM, lead, agenda (espirometria/EEG) e
  follow-up canônicos; textos institucionais fixos revisados; sem disparo.
- **Agenda integrada (07-B):** guarda ÚNICA `services/agenda_guard.py` em todo
  caminho que cria/move reserva pendente (funil AGENDADO/REMARCADO, cadastro e
  edição de espirometria, atendimento composto, exame EEG e remarcação EEG — e o
  Connect por delegação). Trava a agenda da PESSOA antes do lead/exame (ordem
  única); recusa 2ª reserva pendente da mesma pessoa no mesmo dia
  (espirometria) ou horário (EEG); outra pessoa, outro dia/horário,
  espirometria+EEG no mesmo dia, cancelada e realização seguem livres.
- **Heurísticas não são garantia:** guardas de PII e de conteúdo são
  defesa em profundidade; a garantia vem da construção (sinal sem texto,
  seleção sem texto livre, revisão humana, provedores reais bloqueados).
- **Portão de transporte (SECURITY-01):** todo envio reconfere, numa
  transação própria, conversa (FOR UPDATE) → pessoa/vínculo (FOR SHARE) e, no
  rascunho da base, artigos/fatos/unidades/persona (FOR SHARE + trava
  consultiva da persona), e SEGURA as travas até o adaptador voltar.
  Revogação, opt-out, eliminação, não-contatar e troca de persona feitas antes
  cancelam; feitas durante ESPERAM e valem para o próximo envio (o que já está
  no transporte sai). Espera de trava ≤ 3 s (senão retry sem enviar); sessão
  derrubada pelo servidor após 15 s ocioso em transação. Novo consentimento
  trava a pessoa FOR UPDATE.
- **Ordem única de travas da agenda:** conversa → pessoa → lead → exames →
  sequência de códigos (sempre por último; `agenda_guard.LOCK_ORDER`).
- **LLM (SECURITY-01):** o provedor recebe só identificadores (ref, categoria,
  termos do vocabulário fechado `CONTROLLED_TERMS`, id e tipo de fato) e
  instruções fixas sem persona; reserva = teto verificável (bytes da entrada
  + saída máxima); consumo acima do teto fecha o dia da marca.
- **Pix de laboratório (09-C + INTEGRATION-03):** `app/pix_lab/`, banco
  PRÓPRIO `pix_lab_*` em loopback, PSP simulado, QR "NÃO PAGÁVEL", receitas
  `lab_fin_*`. Aprovação por outra pessoa sobre snapshot; txid estável; baixa em
  `FinancialEntry` só na mesma transação do inbox. Painel no Núcleo
  (`M15_CONNECT_PIX_LAB`, fora de prod): exceções derivadas do estado e decididas
  por gestor que não preparou, com motivo fechado (`pix_lab_resolutions`, uma por
  item); baixa manual só para valor exato. Workers com um executor por vez
  (advisory lock), interruptor persistido (nasce pausado), orçamento por ciclo e
  CLI `python -m app.pix_lab.worker` (`M15_PIX_LAB_WORKERS`). Nenhum PSP real.
  SECURITY-02: a emissão revalida a receita sob trava até o aceite simulado
  (`_authorize_issue`, lease conferido); obrigação divergente ⇒ `review`
  (`canonical_obligation_mismatch`) sem QR, copia e cola ou aviso; o worker
  retoma eventos `waiting_provider` só quando o PSP já confirmou.
- **MCP local (10-B + SECURITY-02):** `app/mcp_local`, stdio, somente leitura
  (health, métricas agregadas, fatos publicados); recusa tenant ausente ou
  divergente; fato só sai se aprovado no catálogo local (`public_facts.py`,
  marca + versão + texto exato) E publicado na Soprana. Catálogo começa vazio.
  Não implantado.
- **Validação conjunta (INTEGRATION-04):** `tests/test_connect_integration_04.py`
  combina timeout no transporte, perda de trava (sessão derrubada, lease vencido,
  queda após o aceite), revogação, idempotência e concorrência nos dois lados;
  o simulador agora descarta a prova de ausência antiga quando o timeout é sem
  resposta. Status de webhook que chega com o envio no transporte é estacionado
  sem esperar a trava do portão e reaplicado no `settle` (antes esperava ~15 s). Homologação local 11-A: etapas 0–6 em simulação; 7 (homologação assistida 1775; antes piloto 7192, eliminado) e
  8 (operação gradual 1775) continuam bloqueadas.
- **Monitoramento (RC-01):** `app/connect/monitoring.py` — só agregados por
  marca: disponibilidade (latência do banco), filas (aguardando humano, urgentes,
  mais antiga sem resposta), falhas do outbox (vencido parado, falha, incerto,
  lease vencido, status estacionado vencido), consumo LLM × teto e Pix de
  laboratório (revisão, incerta, exceções, inbox parado, worker). Alertas com
  severidade, responsável e ação do runbook; API `GET /connect/monitoring`
  (gestor; EEGLife com `can_access_eeg`), CLI `python -m app.connect.monitor`
  (0/1/2) e units `soprolife-connect-monitor.{service,timer}` PREPARADAS, não
  instaladas. Limiares `M15_CONNECT_ALERT_*`.
- **RC-SECURITY (Codex, integrado na RC-02):** migration `c281128rcsec`
  (`connect_channel_controls`, `connect_channel_quota`); modos por conta
  `active`/`inbound_only`/`paused` (sem linha = pausado) via
  `POST /connect/rc/channels/{canal}/{conta}` (admin, auditado); cotas
  distribuídas no PostgreSQL; prova de vida da transação de autorização antes do
  envio (`send_guard.require_send_lock`); preflight `GET /connect/rc/official-1775` (era `pilot-7192`).
  Tudo atrás de `M15_CONNECT_RC_CONTROLS` (homologação).
- **Saúde operacional (RC-02):** seção do Centro de Comando (gestor/admin,
  `js/connect-health.js`) sobre `/connect/monitoring`, que agora inclui modo dos
  canais e entregas adiadas (cota/canal/trava); ensaio de alertas SIMULADOS em
  `/connect/monitoring/drills` (fora de prod, sem tocar dados).
- **Ensaios (RC-02):** `tests/test_connect_rc02_drills.py` e
  `scripts/connect-rc-drill.sh`; rollback para código anterior ao RC-SECURITY
  ignora a pausa por canal — fechar por flag antes.
- **Extrator do histórico do iPhone (CONNECT-HISTORY-EXTRACTOR):** ferramenta local
  `tools/whatsapp-history-extractor` (só ChatStorage.sqlite, senha local, backup só leitura, seleção
  manual, minimização) + `history_import` (revisão por conversa → fila cifrada do history_lab). §3X.
- **Privacidade no primeiro atendimento (CONNECT-PRIVACY-ONBOARDING, 04/12/2026):** `app/connect/privacy.py`
  — política versionada por marca (rascunhos, não aprovados), botões por canal, ciência ≠ consentimento,
  finalidades separadas (lembretes/marketing/aprendizado_ia), livro append-only `connect_privacy_events`
  (fora do Alembic, recusado em prod), menores e telefone compartilhado. Central em CRM › Central de
  Privacidade + simulador de celular (admin). Recusar a política só desliga a automação. §3Y e
  `docs/CONNECT_PRIVACY_ONBOARDING.md`. Site SoproLife sem página de política: publicar antes de ativar.
- **Privacidade integrada (CONNECT-PRIVACY-02, 04/12/2026):** onboarding ligado ao motor/outbox/portões
  (`privacy_engine.py`, flag só simulação), migration `c041204prv` (`connect_privacy_events` append-only +
  `consent_purposes` canônico por pessoa×marca×finalidade), revogação bloqueia modelos com finalidade em
  todos os canais, fluxo simplificado (política → lembretes), IA desabilitada, urgência/humano sem aceite.
  Políticas completas em rascunho (fixture + `politica-de-privacidade/` no site, `noindex`, não publicado;
  EEGLife revisada) — dependem de revisão jurídica e encarregado. §3Z.
- **Privacidade pronta para homologação (CONNECT-PRIVACY-03, 04/12/2026):** políticas rascunho-3 (art. 33,
  retenção concreta, portal), cookies do site revogáveis com limpeza do `_ga` (22 páginas validadas), demo
  móvel com a flag ligada, revisão visual da Central. Plano de integração fiscal em
  `docs/CONNECT_PRIVACY_HOMOLOGACAO.md`: entra DEPOIS do `connect-production-sync` do Codex; head de produção
  `3de261203nf1`. NFS-e nunca depende de consentimento.
- **Ferramentas do copiloto (CONNECT-SOPRANA-TOOLS):** exames, laudos, relatórios, CRM, financeiro
  (leitura, papel da rota); minimização de campos sensíveis; atalhos para registros; contexto e
  esclarecimento; confirmação por token HMAC de uso único vinculado à ação exata
  (`/connect/soprana/copilot/confirm`); intérprete LLM estruturado só `mock` (reais bloqueados) com
  fallback local. Contrato §3W.
- **Copiloto interno (CONNECT-SOPRANA-COPILOT):** aba "Copiloto" + `POST /connect/soprana/copilot`;
  ferramentas executam rotas existentes com a credencial do próprio funcionário (nunca mais que o
  painel); consultas só leitura; ações apenas preparadas e gravadas por confirmação humana; rascunho
  institucional só de conteúdo publicado. Atendimento externo segue restrito. Contrato §3V.
- **Conhecimento e capacidades (CONNECT-SOPRANA-KNOWLEDGE):** `GET /connect/knowledge/readiness`
  (gestor) — contas teste Meta e oficial 1775 independentes (variáveis próprias, sem liberar etapa), janela única
  de 24 h do histórico da coexistência (`M15_CONNECT_COEXISTENCE_ONBOARDED_AT`, importação segue
  recusada) e mapa de capacidades da Soprana sobre 16 módulos reaproveitando rotas/MCP/papéis
  (clínico/financeiro/fiscal = nunca). Laboratório conversacional acessível pela demo do tailnet
  (porta 10444, chave de entrada por execução). Contrato §3U.
- **Consolidação (CONNECT-CONSOLIDATION-FINAL):** UX-FINAL + autonomia restrita do Codex
  (`2d6d54f`, head `c291129auto`, só simulação, nasce pausada) + laboratório de homologação
  (`320b03f`, isolado em loopback). Autoria `soprana_auto` para entrega com autonomia; aba
  "Autonomia" na Soprana Intelligence (gestor vê, admin configura/pausa).
- **UX final (CONNECT-UX-FINAL):** menu "Atendimento" (Connect, Soprana); Pix sob Financeiro e
  Saúde sob o Núcleo; prévia da fila só com `M15_CONNECT_INBOX_PREVIEW` (padrão false; sem texto
  sensível); autoria por mensagem; busca/vínculo ao CRM; pergunta NEUTRA fixa para telefone
  compartilhado (`/identity-question`); agenda na conversa pelo funil canônico; ações por
  estado; celular compacto. Contrato §3S.
- **Demo móvel (DEMO-MOBILE):** `scripts/connect-demo-mobile.sh start|status|stop`
  — demo sintética em units de usuário (`soprolife-connect-demo-mobile` + borda
  `soprolife-connect-demo-edge`), HTTPS só no IP do tailnet (:10443, socat TLS,
  só pares 100.64.0.0/10, certificado autoassinado por execução), sem root, sem
  Funnel e sem tocar o Serve :8443; desliga sozinha em 12 h.
- **Runbook do RC:** `docs/CONNECT_RUNBOOK_RC.md` — preflight, backup e restore
  (com reaplicação do livro de eliminações), implantação gradual, monitoramento,
  rollback e desligamento emergencial D1–D6 por flag.
- **Caixa (RC-01):** indicadores atualizados no lugar (recriar no meio do clique
  perdia o clique no Firefox — a intermitência do teste de navegador).
- **Pendências para ativação real:** DPA/LGPD, App Review Meta, SDK oficial
  `anthropic`, borda HTTPS/limites distribuídos.

## Home operacional — 21/11/2026

Painel Geral organiza **Hoje**, **Precisa de atenção** e **Próximos**, com
contagens clicáveis para a fila existente. `/comando/resumo?operacional=true`
reutiliza `/comando/pendencias`, sem calcular o BI mensal. Os parâmetros
`janela=hoje|atencao|proximos` recortam os mesmos itens no servidor; próximos
acompanhamentos (7 dias, com data explícita e guardas de contato) não inflam o
contador global. O contrato padrão do resumo e a composição de Pendências
permanecem disponíveis. Datas de laudos/notas/acertos não viram vencimentos.

`#ccLegacy` e seus quatro canvas foram retirados após validar `renderCharts`,
`createChart` e `chartGradient` sem DOM alvo. Os módulos de CRM/Leads/Marketing
continuam lazy e seus gráficos próprios permanecem disponíveis. Templates
legados já aposentados seguem inertes. Resumo do mês, valores históricos e
detalhes técnicos não ocupam a home; diagnóstico continua no Núcleo.
Sem tabela, migration, automação, dado de produção ou regra de negócio nova.
Contrato e validação: [Centro de Comando 2](CENTRO_COMANDO_2.md).

## Auditoria de vínculos históricos de parceiros — 20/11/2026

Ferramenta operacional de lote revisado, dry-run por padrão, sem endpoint ou
backfill automático. Reutiliza catálogo canônico; corrige apenas IDs ausentes
em exames com evidência inequívoca, sem alterar modalidade, datas, updated_at,
financeiro, fiscal, laudos, bases ou partilhas. Hash/locks, transação
serializável, backup verificado, administrador ativo e fingerprints integrais
recusam alterações concorrentes ou fora do plano. Conflitos ficam pendentes;
repetição idêntica não escreve. Não existe partnership_id no exame e nenhuma
partilha é criada para suprir essa ausência. Procedimento e contrato:
[Auditoria de vínculos](AUDITORIA_VINCULOS_HISTORICOS_PARCEIROS.md).

## Central de Parcerias — 20/11/2026

A entrada lateral Parcerias abre consolidado/cards Pastore, Maclin e Alergocare.
Pastore mantém sua seção anterior por inteiro, acessível pelo card; gate navega
`parcerias-pastore` pela entrada `parcerias`, sem outro item de menu. Detalhes
Maclin/Alergocare compartilham componente somente leitura sobre partilhas e lucro
canônicos, com links aos acertos existentes. Busca mantém destino original e
acrescenta “Ver parceria”, com revalidação de ID/marca/RBAC.

GET `/parcerias/central` e `/{codigo}` derivam período e paginação, sem novos fatos
ou tabelas. Partner IDs vêm dos resolvedores existentes, sem inferir por nome de
local/exame e sem Alergo Life. Dinheiro só para gestor; laudador não recebe API ou
JS da central. Totais desconhecidos são nulos, não subtotais disfarçados de total.
Pastore usa fechamentos conferidos completos, sem ratear conjunto parcial nem
assumir bruto/parcela parceira a partir de sua receita líquida. Regra 70/30 e
DIRECT Maclin/Alergocare são consumidas, sem alteração ou retroatividade.

Apresentação premium de 20/11: vocabulário SVG local `SoproIcons`, ícones
decorativos com rótulos preservados, sem fonte de emojis/dependência externa.
`premium-ui.css` refina hierarquia, contraste, espaçamento e reflow; barras do
funil usam apenas a coorte já retornada. Calendário conserva DOM seguro e contrato
de datas. Navegação mobile recolhe menu após escolher módulo. Sem mudança de
permissões, modelos médicos ou regras fiscais/financeiras.

Contrato: [Central de Parcerias](CENTRAL_PARCERIAS.md). Report externo registra
commits, testes, backup/deploy e health efetivamente concluídos.

## Centro de Comando 2.0 — 19/11/2026

O Painel Geral existente consome uma projeção compacta em `/comando/resumo`.
Pendências são derivadas dos fatos e filas atuais, sem tabela de notificações:
`GET /comando/pendencias` filtra/pagina e também abre os exames de hoje. Dados
financeiros só são serializados para gestão autorizada; parcial e ausência
permanecem explícitos. Resultado vem da projeção canônica de lucro por exame;
receita/despesa EEG só usa vínculo explícito, sem inferir despesas por marca.
Fiscal conta documentos de produção já preparados; elegibilidade de novos
exames continua no Fiscal. A home não chama rotinas que expiram pedidos.

Busca por `POST /comando/busca` tem limite, rate limit por usuário, normalização,
FTS/prefixos indexados PostgreSQL e identificação exata por telefone/CPF (CPF
somente conforme `can_edit_patient_registration`). Termos não vão à URL,
histórico ou auditoria. Resultados mínimos e contatos mascarados. Médicos só
localizam laudos/exames atribuídos ao perfil verificado, inclusive quando a
mesma pessoa tem outro exame. EEG reutiliza o escopo clínico próprio existente.
`POST /comando/registro` revalida marca, papel e ID antes de qualquer navegação;
links `#cc/marca/tipo/UUID` sobrevivem ao refresh sem carregar termos pessoais.

O gate de autenticação anterior continua deny by default: template inerte,
publicação atômica após usuário/sessão/contexto e home/fila inicial. Loading é
somente “Carregando…”. Scripts dos módulos são lazy, compartilhados por promessa;
laudadores SoproLife não baixam os módulos administrativos. A fila clínica
existente continua a home do laudador. Gráficos históricos ficam sob demanda;
briefings e filas heurísticas antigos ficam inertes, sem segunda fila na home.
Cache da projeção é somente em memória, até 30 s por marca; voltar à home,
atualização e cadastro invalidam/recarregam conforme o evento.

Migração `c191126cc2` (pai `a191126direct`) cria apenas quatro índices de busca;
nenhum fato, backfill ou regra fiscal/econômica/clínica. Queries de seleção de
entrega/assinatura e de visibilidade EEG foram extraídas para compartilhamento,
preservando os endpoints e suas regras. Deploy exige modo `full` do runbook
versionado (backup, fingerprints antes/depois, migração/check, restart API,
health e validação autenticada). Publicação efetiva e evidências ficam no
relatório externo `CENTRO_COMANDO_2_20261119.md`.

Detalhes: [arquitetura CC2](CENTRO_COMANDO_2.md).

## Correção fiscal Alergocare — 18/11/2026

Autorização explícita: Alergocare passa ao mesmo DIRECT da Maclin, NFS-e pela
SoproLife sobre o bruto confirmado, com confirmação fiscal humana. A divisão
70/30 continua somente econômica. Motor fiscal, políticas, emissor, base do
razão e gates de confirmação são compartilhados, sem cópia de lógica fiscal.
Ambos os cards usam o mesmo texto fiscal. Pastore e Alergo Life não mudam.

Configuração anterior é imutável: `approve-alergocare-direct` no administrador
existente anexa uma versão da regra, com os mesmos IDs/percentuais/vigência.
`a191126direct` (pai `u181126ux`) permite versões no mesmo dia por `created_at`;
resolução por data desempata pela criação mais recente. Unicidade/append-only
permanecem, sem update/backfill de fatos. Partilhas anteriores mantêm sua regra
e enquadramento originais. Bootstrap de novos ambientes já usa DIRECT para
ambas. Aplicação produtiva exige dry-run/hash; não cria parceiro ou unidade e
não emite nota. Contrato operacional em `docs/PARCERIAS_COMERCIAIS.md`.

## UX espirometria por parceiro — 18/11/2026

Novo atendimento oferece seis cards: SoproLife, Pastore, Maclin, Alergocare,
Consulta SoproLife e Espirometria + Consulta SoproLife. Cards Maclin/Alergocare
resolvem a parceria comercial por código e vigência, com parceiro/unidade IDs
canônicos, Clínica parceira, município inicial Rio e origem operacional própria
(`Maclin`/`Alergocare`, independente do sufixo institucional). Sem seleção
repetida de parceria/local. Ausência/expiração da configuração bloqueia o novo
cadastro dessa parceria, sem tentar outra entidade. Bruto é editável; parcelas
vêm da regra versionada, inclusive centavos, sem segunda receita no acerto.

SoproLife oferece coworkings e domiciliar; locais rápidos são Coworking
Downtown e Coworking Nova América, com opção manual. Modalidade domiciliar
preenche Domicílio do paciente e não recebe vínculo de clínica. Origem inicial
vazia, nunca SITE por escolher coworking. Trocas preservam rascunhos do formulário
e defaults comuns da Pastore; regra fiscal, fechamento e valores Pastore intactos.
Nenhuma mudança de Alergo Life, nenhum backfill ou reinterpretação histórica.

Migração `u181126ux`, pai `p151126share`, valida a soma em centavos inteiros:
evita falsa rejeição de R$123,45 no SQLite dev e mantém exatidão PostgreSQL.
Não atualiza fatos. Downgrade com partilhas é recusado. Deploy deve seguir
o contrato de parcerias (inclusive o deploy anterior ainda pendente se a VPS
estiver em `w141126wa`). Configuração institucional, quando ausente, usa o
administrador existente e vigência prospectiva explícita, sem confirmar exame
antigo. Estado produtivo e evidências ficam no relatório externo da missão.

---

## Parcerias Maclin e Alergocare — 15/11/2026

`PartnerCommercialRule` versiona percentuais/unidade/modalidade/vigência sobre
`Partnership` existente. Nova versão vale pela maior vigência inicial elegível;
`ExamPartnerShare` congela os fatos de cada exame. Sem backfill automático.
`PartnerShareMovement` aponta a `FinancialEntry(tipo='movimentacao')`: valor fica
no razão canônico, separado de receita/despesa. Migração aditiva `p151126share`,
pai `w141126wa`, sem reescrever dados; evidências imutáveis em ORM/PostgreSQL e
downgrade bloqueado com fatos. Pastore mantém sua regra e fechamento mensal.

Maclin e Alergocare: 30% clínica/70% SoproLife sobre bruto; cadastro deriva
parceiro/unidade/modalidade da configuração e exige quem recebeu do paciente.
Recebedor SoproLife gera a pagar à clínica; parceiro gera a receber da clínica;
já dividido não gera obrigação. Acerto baixa obrigação sem receita adicional;
regularização deposita parcela própria sem criar obrigação. Financeiro tem
painel próprio das partilhas, movimentações e saldos. Projeção de lucro não
confunde bruto recebido pela clínica com recebimento da SoproLife.

Históricos `ESP-000059/69/72` não ganham partilha nova nem mudança da base
consolidada. Nenhum registro/regra de Alergo Life é reutilizado ou alterado.
Custos Alergocare não vêm de defaults de combustível/estacionamento: somente
sessão explícita ou despesa individual; a sessão histórica de 27/10 permanece.
Maclin conserva fiscal DIRECT pelo bruto confirmado e confirmação humana;
Alergocare estava bloqueada nesta etapa; a autorização posterior está descrita
na seção Correção fiscal Alergocare, acima, sem reescrever partilhas anteriores.
Nenhuma política tributária é criada por esta configuração comercial.

Operação, implantação e rollback: [contrato de parcerias](PARCERIAS_COMERCIAIS.md).
Evidências de produção e confirmação do exame existente ficam no relatório
externo da missão, sem PII no Git. Funil, WhatsApp desligado, EEGLife e fiscal
conservam seus contratos e permissões.

## Funil comercial prospectivo — 13/11/2026

`leads` conserva pessoa corporativa e ganha timestamps/dimensões controladas.
`spirometry_exams.lead_id` integra a agenda existente; completar atendimento
reutiliza a reserva. `funnel_events` é append-only e não guarda conversa.
Migration aditiva `f131126funil`, pai `a04f1c202611`, sem backfill histórico;
downgrade recusa perder fatos. Leitura/escrita usa RBAC existente em `/funil/*`.
Ação + Novo contato na Central; Funil Comercial em Leads e Agendamentos.
Conversões são por coorte de primeiro contato, com cobertura separada de
produção e semanas PARCIAL. Tempo de realização é confirmação operacional.
Contratos: [operação](FUNIL_COMERCIAL_OPERACAO.md),
[técnico, métricas e rollback](FUNIL_COMERCIAL_TECNICO.md).
Estado de deploy e evidências ficam no relatório externo da missão.

Correção UX de 14/11/2026: salvar exame/atendimento não consulta nem abre modal
de contato na UI. Servidor vincula um único contato elegível por pessoa/data;
ausência/ambiguidade salva sem vínculo, com complementação posterior. Pastore
usa os mesmos defaults comuns de município/BD e acompanhamento do formulário
SoproLife; troca inicial preserva os dados comuns do exame. Atribuição
operacional continua no exame/parceiro/unidade, separada da aquisição do lead.
Sem migration, backfill, contato fabricado ou mudança nas regras fiscais.

## Preparação WhatsApp / funil — 14/11/2026

Receptor oficial GET/POST `/api/v1/integrations/whatsapp/webhook`, desligado por
`WHATSAPP_INTEGRATION_ENABLED=false`. Sem cliente de envio, conversa, mídia,
credenciais ou onboarding. Assinatura Meta HMAC-SHA256, WABA/Phone ID permitidos,
limites e transação curta; configurações ausentes bloqueiam só o receptor.
Migration aditiva `w141126wa` sobre `f131126funil`: remetentes pseudonimizados,
intakes e deduplicação, sem backfill. Usa normalizador existente; telefone exato
único pode vincular pessoa, desconhecido/ambíguo exige identificação explícita.
Nunca cria pessoa pelo webhook. Alimenta o mesmo funil, canal WhatsApp, aquisição
independente; Pastore permanece separado. Echo oficial pode registrar resposta
por timestamp sem sobrescrever. UI no funil, estado administrativo só admin.
Segredos futuros no EnvironmentFile já existente; chave HMAC própria e estável.
A rota pública nginx fica preparada como snippet, sem instalação nesta etapa.
Ativação, limites, segurança, backups e rollback em
[runbook de coexistência](WHATSAPP_COEXISTENCE_ACTIVATION.md).
Evidências de deploy ficam no relatório externo da missão.

## Lucro gerencial por competência — 05/11/2026

Uma confirmação administrativa de custo médico histórico pode ser registrada
como versão imutável `exam.<UUID>.physician` em `ProfitCostRule`, por plano
auditável com decisão humana, vigência e perfil médico na evidência. A projeção
aplica esse valor somente ao exame identificado, substituindo (sem somar) o
valor mensal quando ambos existem. Não cria autoria clínica, laudo, lançamento
ou pagamento, nem altera o fechamento de repasse médico. O backfill geral
ignora essas regras individuais e não antecipa sua vigência.

ALERGOCARE tem classificação própria, separada de AlergoLife. A regra confirmada
é 30% parceiro / 70% SoproLife. Os R$10 de combustível e R$10 de estacionamento
da ida de 27/10 são custos exclusivos daquela sessão, sem defaults para outros
exames e sem sala horária adicional. Base bruta precisa ser confirmada em
`ProfitRevenueBasis`; a projeção separa os 30% uma única vez e usa o bruto no
cartão. Sessão exclusiva confirmada conserva seus overrides e não compartilha
custos com exame sem vínculo, mesmo na mesma data. Não cria pagamento ao parceiro
nem modifica lançamentos, documentos fiscais ou evidência clínica.

Maclin distingue histórico líquido confirmado e novos atendimentos com bruto
informado. `ProfitRevenueBasis` congela a base e o vínculo com a receita; não
reescreve `FinancialEntry`. Líquido histórico não sofre outra dedução do parceiro,
mesmo com saída de caixa registrada. Bruto desconhecido fica NULL: Pix não exige
bruto para lucro gerencial; cartão exige a base efetivamente processada. Fluxo
novo seleciona explicitamente a parceria Maclin, registra o bruto no livro-caixa
e calcula 30% arredondado + restante de 70%, conservando centavos. Receita
econômica e imposto gerencial usam a parcela SoproLife; taxa de cartão usa o bruto.
O cálculo não cria pagamento Maclin. NFS-e nova usa o bruto com base confirmada,
mesma política DIRECT e confirmação humana; histórico líquido exige revisão
fiscal separada, preservando notas já emitidas. Nenhuma conversão automática do
histórico. Reconfirmação idêntica de base é idempotente e auditável.

O painel de lucro separa receita reconhecida, recebimento comprovado e situação
fiscal. Imposto gerencial estimado de 6% usa receita reconhecida sem exigir
NFS-e; isso não cria nem modifica documento fiscal. Técnico explicitamente zero
é completo. Pastore usa a parcela contratual líquida, sem segunda dedução do
parceiro, e calcula competência sem comprovação de recebimento; taxa de cartão
só é aplicada com evidência de cartão. Forma desconhecida em receita direta
continua pendente. O indicador realizado usa apenas exames com recebimento
integral comprovado e conserva custos econômicos, sem afirmar quitação de despesas.

Local fixo inequívoco + data exata agrupa uma ida, salvo sessões explícitas.
Domiciliar usa uma ida por exame salvo sessão compartilhada explicitamente
registrada. Sala usa horas/override da sessão ou regra versionada
`<local>.minimum_hours`, quando aprovada; não há duração histórica presumida.
Valores de referência em `DEFAULT_RULES` nunca substituem vigências no banco.

`append_profit_history.py` produz dry-run e exige hash do plano para executar;
só insere versões de custos e auditoria. Preserva valores/versões existentes.
O banco contém exames antigos com precisão mensal: o dia do primeiro exame
não pode ser afirmado a partir de `data_exame` quando o dia é assumido. A política
para limite técnico mensal ou primeira data exata exige escolha explícita.
Estado de produção, data efetiva autorizada e números finais: relatório externo
da missão, sem PII e fora do Git.

## Integração local EEGLife + MIR/FET — 30/10/2026

A worktree isolada de integração combina `bb7566a` (incluindo `fa728d0` MIR/FET)
e `d6faf57` (Central EEG), sem modificar a oficial ou as worktrees de origem.
O campo `equipamento_fonte` permanece exclusivo da espirometria; identidade e
atendimento EEG continuam separados. Cache de ambas as interfaces preservado.
Head Alembic única `d7b2f3a9c1e0`, sem nova migration da integração.
Plano e limites de publicação/backup/rollback/health em
[EEGLIFE_INTEGRACAO_PUBLICACAO.md](EEGLIFE_INTEGRACAO_PUBLICACAO.md).
Integração local não equivale a deploy, aprovação tributária ou emissão EEG.

## Central EEGLife — ajuste local de UX iniciado em 29/10 e retomado em 30/10/2026

O commit local `d6faf57`, incorporado à integração acima, abre Novo
Atendimento EEG inline (paciente, modalidade, atendimento),
com busca People e cadastro novo na própria tela. O endpoint de atendimento
agora aceita vínculo, pessoa existente ou pessoa nova e grava toda a cadeia
na mesma transação idempotente. Sem migration. Mantém defaults Rio/Direto,
pagamento pendente, catálogo técnico pendente e fiscal fail-closed. Datas usam
o calendário brasileiro compartilhado; nenhum campo clínico respiratório foi
copiado. Contrato em [EEGLIFE_OPERACIONAL.md](EEGLIFE_OPERACIONAL.md).

## Operação EEGLife — extensão de 29/10/2026

Contrato vigente: [EEGLIFE_OPERACIONAL.md](EEGLIFE_OPERACIONAL.md). A missão
preserva os commits `5b042f3` e `2d5ca4d` e acrescenta oito tabelas aditivas
(`a291029eeg01`), sem backfill ou concessão de papéis reais. Central/atendimento,
CRM, leads/agenda, tarefas, importação manual privada Nano, conferência, redação
médica EEG, PDF final, assinatura externa, portal/entrega, parceiros/documentos,
fontes e indicadores agora possuem operação própria. Custos usam o livro-caixa
existente; marketing aguarda integração; fiscal EEG continua bloqueado sem
classificação formal. Não há API iCelera nem conclusão clínica por IA.

A política provisória admin-only e a restrição a referências externas da Fase
2A, descritas abaixo como contexto anterior, são substituídas pelo contrato
vigente: `eeg_operador`, `eeg_tecnico`, `medical_eeg`, `eeg_financeiro` são
capacidades independentes, sem herdar autorização respiratória. Admin não
herda autoria clínica. Traçados PDF/EDF/ZIP até 64 MiB podem ficar no storage
privado Life, com hash, RBAC e histórico. Laudo só é publicado após recebimento
operacional do PDF assinado. Deploy/HEADs e evidências constam do relatório
externo da missão, sem equivaler a habilitação técnica ou fiscal dos serviços.

## Fundação Centro de Comando Life (decisão de 18/10/2026)

Consultar [CENTRO_COMANDO_LIFE_ARCHITECTURE.md](CENTRO_COMANDO_LIFE_ARCHITECTURE.md)
para a evolução futura. Uma pessoa jurídica, duas marcas (`soprolife`,
`eeglife`) — e **nenhum terceiro contexto**: o "Life Geral" previsto antes foi
revogado em 18/10/2026, e consolidação entre marcas, quando existir, será
relatório administrativo dentro de um módulo. Acesso à EEGLife depende do
papel `admin` da sessão; demais papéis, inclusive `medico`, ficam na
SoproLife.
Paciente corporativo compartilhado, autorização clínica por capacidade e
operação, razão financeiro compartilhado e consolidação por entidades/eventos.
Fase 2A: `eeg_enrollments` vincula a pessoa corporativa; `eeg_exams`,
`eeg_technical_files`, `eeg_report_dispatches`, `eeg_report_documents` formam o
fluxo próprio EEG. Central, agenda, realização, referência técnica, envio manual
para empresa/médico e recebimento/publicação do PDF possuem interface operacional.
Todas as rotas `/eeg/*` exigem `admin` no servidor; o CRM SoproLife não resolve
códigos EEG/LEG. Laudos respiratórios e regras comerciais existentes são preservados.

Migrations aditivas `c3f0a7b12e45` e `e2a0b6c719af`: sem classificação histórica,
sem backfill, downgrade só com tabelas EEG vazias. O portal usa acessos/sessões
EEG próprios, nascimento, expiração, revogação e releitura validada do PDF final.
A página própria vive em `/p/v1/eeg/`; configurar `M15_PORTAL_EEG_PUBLIC_BASE_URL`
na API interna com a URL HTTPS dessa página. Aplicar os grants mínimos de
`scripts/sql/m26-4-portal-db-role.sql` (bloco Fase 2A) após o upgrade. Substituir o PDF revoga o
link anterior. Esta fase não afirma verificação criptográfica de assinatura.

Traçado bruto permanece no equipamento/plataforma externa; só metadados e
referência no painel. PDF final fica no filesystem privado `eeg/laudos/`.
A extensão local de 29/10 (ainda sem deploy) acrescenta busca corporativa
explícita por POST, Novo Atendimento EEG e receita no razão compartilhado.
`FinancialEntry.eeg_exam_id` determina a marca EEGLife; as projeções e rotas
financeiras SoproLife excluem esse vínculo. Não há backfill de marca.
Consentimento operacional EEG fica no vínculo e em auditoria, sem alterar
`Consent`/permissão de contato SoproLife. Repasses e Marketing EEG continuam fora.

Fiscal EEG preparado no **mesmo motor** (`FiscalDocument.kind='eeg'`, vínculo
único por EEG/ambiente), mesma confirmação, spool, worker, credenciais e DPS.
**Nenhuma política EEG real foi criada e nenhuma transmissão foi habilitada.**
Exige política `service='eeg'/flow='EEG'` validada, modalidades explicitamente
aprovadas e referência ao perfil tributário corporativo imutável. Códigos de
serviço nacional/municipal e NBS vêm da aprovação EEG; nunca são copiados como
default da espirometria. Sem isso, prepara bloqueado. Nome legal informado:
SOPRO LIFE DIAGNÓSTICO E SOLUÇÕES EM SAÚDE LTDA, CNPJ 63.544.026/0001-10.
O emitente na DPS continua derivado do perfil corporativo referenciado.
PDF/XML só ficam disponíveis quando já existem no acervo privado; não há
busca de DANFSe nem cancelamento real novos. Rotas fiscais compartilhadas
aplicam admin a documentos EEG também no acesso por ID.

Migrations locais `e9c4a1b72029` (consentimento operacional no vínculo,
local/município/origem/idempotência e razão) e `f1e4a2b72029` (documento fiscal
EEG e identidade protegida). Downgrade recusa perder fatos novos. Catálogo
preserva os códigos anteriores, soma modalidades solicitadas e informa a
validação técnica Nano/iCelera pendente em todos; hospitalar, vídeo e especial
estão inativos. Detalhes: [contrato EEG de cadastro/fiscal](EEGLIFE_CADASTROS_FISCAL.md).
Estado de deploy e evidências: relatório da Fase 2A em Downloads (fora do Git).

Inicialização: `start-local.sh` exige o proxy autenticado em loopback;
`start-tailscale.sh` recusa o servidor estático antigo. Usar o acesso HTTPS
privado já provisionado para operação remota. A fundação da Fase 1 não alterou serviços na VPS.
As seções históricas abaixo não atestam o estado atual do ambiente remoto.

## 1. O que é a SoproLife

- **Empresa:** SoproLife Diagnósticos e Soluções em Saúde LTDA, Rio de Janeiro.
  Foco em **espirometria** (com e sem broncodilatador), laudo médico, atendimento
  domiciliar, teleconsulta, parcerias com clínicas (hoje a principal é a
  **Pastore**, Ipanema) e prospecção B2B/PCMSO.
- **Site público:** `soprolife.com.br`, GitHub Pages servindo a branch **`main`**
  (páginas estáticas: home, espirometria por região, telemedicina, `resultados/`
  do portal do paciente). **`main` não contém o painel.**
- **Command Center (painel privado):** `painel-soprolife/` na branch
  **`painel-soprolife-v01`**. Front-end estático (HTML/CSS/JS sem build) + núcleo
  **M15** (FastAPI + PostgreSQL) em `painel-soprolife/nucleo-m15/`.
- **Arquitetura geral:**

```
Navegador ──Tailscale HTTPS──► command-center-local-server.py (:8765, portão de sessão + proxy same-origin)
                                   ├── estáticos do painel (lidos do disco a cada request)
                                   └── /api/v1/* ──► soprolife-m15-api (FastAPI, 127.0.0.1:8015) ──► PostgreSQL (loopback)
Paciente ──HTTPS público──► nginx ──► soprolife-portal-resultados (app.portal_serve, papel de banco restrito)
Timer 10 min ──► update-local-data.sh ──► snapshots data/*.local.json (gerados do PostgreSQL)
Botão NFS-e ──► spool ──► soprolife-nfse-production-worker (oneshot, A1 cifrado) ──► SEFIN Nacional
```

## 2. Repositórios e ambientes

| Item | Valor |
|---|---|
| GitHub | `AdeildoJunior/soprolife-site` |
| Branch produtiva do painel | `painel-soprolife-v01` (fast-forward only) |
| Branch do site público | `main` (Pages). Nunca fundir as duas. |
| Repo local | `~/soprolife-site` (hoje com checkout em `main`; o painel é trabalhado em worktree) |
| Worktrees | só em `~/soprolife-worktrees/<missao>`, criados de `origin/painel-soprolife-v01` |
| VPS | Hostinger, Ubuntu 24.04, host `soprolife-painel-01`, acesso **só via Tailscale** (`ssh root@<VPS_TAILSCALE_IP>`; o check do Tailscale expira em ~30 min — peça o clique antes) |
| Repo na VPS | `/opt/soprolife/soprolife-site` (pull como **`soprolife`**; `.git` inteiro de `soprolife` desde 21/10/2026 — nunca rodar git como root ali) |
| Venv da API | `/opt/soprolife/venvs/m15` (exige `PYTHONPATH`/cwd `nucleo-m15`) |
| Segredos | `/opt/soprolife/secrets/m15.env` (root 0600; nunca impresso) |
| Banco | PostgreSQL 16 em loopback (SQLite só em dev/teste); tabela de auditoria `audit_logs` (`ts_utc`) |
| Health | **`GET http://127.0.0.1:8015/api/v1/health`** → 200 + `{"status":"ok"}` |
| Painel | `:8765`, publicado no tailnet por `tailscale serve` (HTTPS). Sem sessão, os `.js` respondem **401** — é o portão, não erro |
| Portal do paciente | nginx 443 só nos IPs públicos (o `tailscaled` ocupa a 443 do tailnet) |
| PDFs de laudo | `/opt/soprolife/private/reports` (0600 `soprolife`) |
| Artefatos NFS-e | `/opt/soprolife/private/nfse-production/` (worker `soprolife-nfse`) |
| Backups | `/opt/soprolife/backups/<missao>/` (root 0700/0600: `pg_dump -Fc`, `git bundle`) |

Consulta read-only em produção: script por stdin para
`sudo -u soprolife bash -c "set -a; . /opt/soprolife/secrets/m15.env; set +a; /opt/soprolife/venvs/m15/bin/python -"`
com cwd `nucleo-m15`, `app.db.get_engine()` e `SET TRANSACTION READ ONLY`.

## 3. Fonte canônica de dados

- **PostgreSQL é a única fonte operacional** (M23, julho/2026). Google Sheets e
  Apps Script são histórico/migração/rollback; não recriar fluxo de escrita neles.
- **Snapshots:** `scripts/update-local-data.sh` (serviço `soprolife-update-data`,
  timer de 10 min) gera `painel-soprolife/data/*.local.json` a partir do
  PostgreSQL (`nucleo-m15/app/snapshots.py`). Se a API/banco falhar, **não**
  sobrescreve snapshot válido. Os `*.local.json` são gitignored e **não** são
  revertidos por `git reset` — conte com isso num rollback.
- **Contrato de auditoria dos snapshots:** `scripts/audit_summary_contract.py`,
  compartilhado entre o exportador e `scripts/check-access.sh`.
- **`data/`:** públicos/seguros e o manifesto de boot `m15-config.json`
  (`enabled`, `reports_enabled`, `api_base`). Todo `data/*.json` novo nasce
  protegido pelo portão.
- **`data-private/`:** gitignored inteiro; nunca commitar, copiar para docs ou
  exibir. O checkout local `~/soprolife-site/painel-soprolife/` guarda a cópia
  local real (não versionada) — não apagar.
- **Integrações externas legítimas:** SEFIN Nacional (NFS-e), SERPRO Consulta
  CPF v3 (preparada, desligada), Search Console/GA4 (Marketing, venv próprio
  `/opt/soprolife/venvs/marketing`), IntegraICP/VIDaaS (assinatura), Instagram
  Graph API (convite ao paciente, preparada e desligada). WhatsApp mantém
  link `wa.me` para revisão humana e receptor Cloud API preparado/desligado
  (runbook acima) — **não existe** envio automático.
  Scraping de rede social é proibido: o Instagram só é lido por API oficial.

## 4. Command Center — módulos

| Seção (`data-section`) | O que faz |
|---|---|
| Painel Geral (`overview`) | KPIs, briefing do dia, gráfico "Evolução mensal" (de mai/2026 em diante; leads + agendamentos = etapa atual) |
| Central de Cadastros | Pessoas, novo atendimento (CPF+nascimento), edição cadastral sem tocar conteúdo clínico, prontidão NFS-e por campo |
| CRM | Clínicas/contatos B2B; origem ≠ etapa; pessoa ≠ clínica |
| Leads e Agendamentos | Funil; conversão só por `isLeadConvertido()` |
| Tarefas | Follow-ups com consentimento e "não contatar" |
| Laudos (`laudos-espirometria`) | Fluxo técnico → médica → assinatura → entrega; estatísticas read-only; entrada visível só com `reports_enabled` |
| Marketing & SEO | Search Console e GA4 na **mesma janela móvel de 60 dias encerrada ontem** (America/Sao_Paulo; `lookbackDays` do config privado, padrão 60, faixa 7–480), frescor operacional, tendência diária de impressões |
| Financeiro | `FinancialEntry`, conciliação, repasses médicos por competência, gráficos |
| Fiscal | Fila de produção NFS-e (gestor/admin), modal de confirmação, histórico |
| Parcerias | Pastore: fechamentos mensais, recebimento, regra de valor por vigência |
| Custos e Investimentos | Rateio entre sócios por campos estruturados (nunca inferir de texto) |
| Documentos | Documentos institucionais/POP |
| Automação CRM / Fontes de dados (`automacoes`) | Estado das automações e do frescor de cada fonte |
| Últimos lançamentos | Timeline derivada dos snapshots |
| Núcleo administrativo | Usuários, papéis, sessões (M15.3A); só admin |

Front-end: `index.html` + `js/*.js` com cache-buster `?v=AAAAMMDDNN` —
**toda mudança de JS/CSS exige bump** no `index.html`, senão o deploy não chega.

## 5. Pessoas, pacientes e atendimentos

**Novo atendimento (28/10/2026):** entrada normal na Central abre Atendimento;
Lead fica depois de Financeiro, preservados deep links explícitos. Somente o
formulário novo de espirometria SoproLife sugere Rio/RJ (pelo catálogo IBGE),
com broncodilatador, origem SITE e cowork. Todos editáveis; a API não aplica
esses defaults a registros históricos ou campos omitidos. Município fica
visível para conferência; local textual continua independente. Recebimento
sugere a data exata do exame só com pagamento Recebido; acompanhamento sugere
seis meses calendários (clamp no fim do mês), depois a primeira segunda-feira.
Edição/limpeza manual das datas impede nova sugestão. Locais rápidos vêm da
configuração do atendimento, com alternativa manual; não criam unidades.

**CRM de relacionamento (29/10/2026):** entrada pela lista de pacientes, resumo
compacto e ordenação de próximo contato no servidor antes da paginação
(atrasados cronológicos, futuros crescentes, sem data ao fim). Automáticos
pós-exame são projetados em leitura por `services/crm_schedule.py`: último
exame realizado com data exata, incluindo reteste sem cobrança, +6 meses
calendários, primeira segunda-feira. Nenhuma data histórica é regravada.
Pendente manual prevalece sobre sugestões automáticas; datas importadas ou
sem proveniência não são corrigidas por inferência. Payload informa fonte,
data armazenada e data-base. Telefone pessoal permanece separado de contato
responsável explicitamente vinculado; pagador não cria vínculo nem telefone.
Lista usa ações primárias e menu secundário; relatórios anteriores continuam
acessíveis sob seção expansível. Agendar usa `/followups` existente, com RBAC
e auditoria; reagendar continua pelo serviço de contato, sem emissão fiscal.

- **`Person`**: uma pessoa, muitos exames/consultas. Identidade estável por
  `id` (UUID) + `public_code`. Nome sozinho **nunca** liga registros; telefone é
  só candidato; ambiguidade exige decisão humana registrada.
- **CPF** (`people.cpf`, único, opcional): criar pessoa com CPF existente →
  `409 cpf_ja_cadastrado` (sem "criar mesmo assim").
- **Busca local:** `POST /api/v1/pessoas/busca-cpf` (CPF só no corpo, nunca em URL).
- **Fluxo CPF + nascimento:** `POST /api/v1/pessoas/identificacao-assistida` →
  local primeiro; depois SERPRO (se configurado); grava só comprovante HMAC
  (confirmado/alterado), nunca CPF/nome em auditoria.
- **SERPRO:** provider `app/services/serpro_cpf.py`, endpoints fixos de produção,
  timeout finito, limite por usuário. **Estado: pronto e desligado**
  (`M15_SERPRO_CPF_ENABLED=false`, sem Consumer Key/Secret contratados).
- **Convite de Instagram (M26.31/M26.32):** `GET /laudos/{id}/convite-instagram`
  monta a mensagem de relacionamento e o `wa.me` do paciente. O perfil
  (`patient_results.INSTAGRAM_URL`) é fonte única; a publicação mais recente vem
  de `app/services/instagram_feed.py` (Instagram API with Instagram Login, host
  fixo `graph.instagram.com`, token no cabeçalho, cache de 45 min em memória).
  Fail-**safe**, não fail-closed: sem credencial, com a Meta fora ou com token
  vencido o convite cai para o perfil e o operador não vê erro. **Estado: pronto
  e desligado** (`M15_INSTAGRAM_FEED_ENABLED=false`, sem token).
- Datas: preservar texto original e precisão (mês/ano com dia assumido marcado).
- Exames reais nunca são usados em teste, fixture, screenshot ou demo.

## 6. Espirometria

- **Fluxos/locais:** `DIRECT` (SoproLife direto), `HOME` (domiciliar),
  `PASTORE` (clínica parceira). Modalidade no banco:
  `residencial | cowork | clinica_parceira`; o local do laudo deriva do exame.
- **Broncodilatador** (`broncodilatador` bool/None): obrigatório para fatos
  fiscais Pastore; nunca entrou em cálculo financeiro DIRECT.
- **Equipamento:** `SpirometryExam.equipamento_fonte` é opcional e pertence ao
  exame: `MIR_SPIROBANK_SMART_II`, `KOKO`, `OUTRO` ou `NULL`. Históricos ficam
  `NULL`, sem backfill ou inferência. Somente o valor MIR imprime “Observação
  técnica sobre o FET” no laudo nativo, após a nota técnica e antes da
  assinatura, separada da conclusão médica. O PDF técnico do equipamento é o
  "documento 1", intocado, baixado separadamente. Migration `d7b2f3a9c1e0`
  aditiva sobre `a291029eeg01`; nenhuma versão histórica é regenerada.
- **Médico solicitante (23/11/2026):** `medico_solicitante_nome/_crm`, opcional
  e por exame, sem padrão nem backfill (migration `e231126msol`). Cadastro do
  atendimento ou Laudos → Acompanhamento operacional
  (`POST /laudos/exames/{ESP}/medico-solicitante`, operacional+, só antes da
  conclusão, sem tocar follow-up/financeiro). Sai no PDF quando preenchido; a
  versão congela `medico_solicitante_snapshot` e mudança após a prévia exige
  nova prévia.
- **Laudo:** gerado pelo núcleo (`report_native_pdf.py`), conclusão da médica,
  selo "Assinatura digital" institucional; rótulo ICP-Brasil só com prova
  criptográfica.
- **Assinatura:** externa (médica baixa, assina no VIDaaS, devolve);
  aceite automático com guardas documentais (`signature_acceptance.py`).
- **Portal de resultados:** token HMAC no fragmento da URL; banco guarda só
  `sha256(token)`; papel PostgreSQL `soprolife_portal` com GRANT por coluna.
  Bloqueio progressivo por link (z261214blq): tentativa reservada por UPDATE
  atômico antes da comparação; 5 erros por janela; resfriamentos 15/60/240 min;
  4º degrau trava até nova emissão (regenerate, auditado); nível só zera em
  acesso bem-sucedido ou reemissão; resposta 429 única para todos os degraus.
  Toda restauração do banco passa por `recuperacao-portal-resultados.sh`
  (`bloquear` antes, `liberar` depois): o portal só liga com todos os links e
  sessões anteriores revogados. Release isolada: `deploy-portal-bloqueio-vps.sh`.
- **QR/verificação pública** do laudo e nomes de download determinísticos.

**Reteste de controle (M26.36).** `spirometry_exams.reteste_sem_cobranca`
declara que o exame foi refeito só para conferência, sem cobrar nada: exclui
do repasse médico e de nada mais. Não impede laudar, não altera PDF técnico,
não tem efeito retroativo (`server_default false`) e nunca é inferido da
ausência de receita — exame sem `LAN-…` pode ser apenas cadastro pendente.
Edita-se por `PATCH /espirometrias/{id}` (trilha `espirometria.atualizada`);
ainda **sem controle na interface**.

## 7. NFS-e (M27–M72, M26.34–M26.35)

**Arquitetura.** `FiscalDocument` → `FiscalPreparation` (snapshot imutável com
fingerprint, valor, tomador, fonte do valor) → `FiscalIssuanceRequest` (pedido
humano, TTL 15 min) → `FiscalAttempt` (durável, gravada **antes** da fronteira)
→ `FiscalArtifact` (DPS assinada no armazenamento privado, NFS-e XML
original em gzip no PostgreSQL e arquivos históricos por caminho + hash).
Numeração de DPS append-only (`DpsNumberAllocation`).

**Duas naturezas de documento (M26.34).** `FiscalDocument.kind`:
- `single` — UM exame, tomador derivado do paciente. `spirometry_exam_id`
  preenchido, `uq_fiscal_exam_environment` valendo, `recipient_person_id` NULL.
  É o fluxo de M27–M71, inalterado.
- `grouped` — VÁRIOS exames (`FiscalDocumentItem`) e tomador **escolhido por
  humano**, que pode não ser paciente de nenhum deles. `spirometry_exam_id`
  NULL por construção; `recipient_person_id` obrigatório. Total = **soma dos
  itens** em `Decimal` (`amount_source='grouped_items.sum'`). CHECK
  `fiscal_document_shape` torna as duas formas mutuamente exclusivas.

**Ocupação de exame (M26.34).** "Este exame já foi faturado neste ambiente?" é
respondido por **`uq_fiscal_item_exam_environment`** em `fiscal_document_items`,
não mais pela coluna de `fiscal_documents` (NULL nos agrupados). Todo caminho
que cria documento reclama a ocupação — `nfse.prepare`, `prepare_group` e
`register_external_issuance` —, e a migration criou item de ocupação (valor
NULL, de propósito) para cada documento histórico.

**Emissão:**
1. Gestor/admin clica **"Emitir NFS-e"** na aba Fiscal (sem lote em produção;
   endpoints mock/lote respondem 409 em produção). Para o documento
   **agrupado (M26.35)** o botão fica no cartão do documento preparado e abre
   duas confirmações (o que será emitido → a consequência fiscal); depois disso
   é **o mesmo caminho**: `GET /producao/documentos/{id}/confirmacao`,
   `POST …/confirmar-emissao`, mesma campainha, mesmo worker. Não existe rota
   nem provider próprio do agrupado. Na prontidão, "Provedor no processo web:
   unavailable" é o processo web (nunca tem A1); quem emite é o executor.
2. Modal mostra dados com CPF mascarado; o segundo botão diz exatamente
   **"Confirmar emissão de R$ X"** — o servidor exige a mesma preparação, valor,
   frase e hash do tomador.
3. A API grava o pedido e cria a campainha `var/nfse-production-spool/<uuid>.issue`.
   **O processo web não tem certificado, senha nem gate de rede.**
4. `soprolife-nfse-production-worker.path` → `.service` **oneshot**, usuário
   `soprolife-nfse`, A1 e senha via **`LoadCredentialEncrypted=`**
   (`/etc/credstore.encrypted/*.cred`, chave do host).
5. Worker apaga a campainha, reivindica o pedido (UPDATE condicional + índice
   único), revalida tudo, faz **no máximo 1 POST**. Resultado incerto ⇒
   **reconciliação só por GET**. Rejeição é final (zero retry). Worker morto ⇒
   `interrupted`, conta como enviado, só reconcilia.

**Guard M69:** o credential do systemd chega com ACL POSIX (aparenta 0440); o
guard de permissão reconhece exatamente esse formato. `--self-check` abre o A1
sem rede e exige ≥ 30 dias de validade.

**Séries:** automação usa **série `00001`** com allocator durável. A série
**`70000`** é a do emissor manual do Portal e **nunca** é usada pela automação.

**Fluxos:**
- **DIRECT/HOME:** valor = exatamente um `FinancialEntry` de receita própria de
  espirometria, Recebido, BRL, > 0. Nunca o repasse médico.
- **PASTORE:** valor = parcela SoproLife **R$ 109,50**, lida só por
  `partner_pricing.resolve_regra_fiscal_por_exame` (por dia de serviço; regra
  mais recente vigente; empate ⇒ bloqueio). Só **com broncodilatador**.
  Política `SOPROLIFE-PRODUCTION-PASTORE-v1` **prospectiva desde 2026-10-02**:
  exames anteriores ficam bloqueados ("conferir nota manual"). Nenhum
  `FinancialEntry` é criado e nenhum settlement é alterado.
- **Tomador = paciente** (CPF válido, nome fiscal completo) em todo documento
  `single`. Descrição fiscal canônica, sem "Pastore", "50%", "repasse".
- **Tomador ≠ paciente** só em documento `grouped`: a identidade fiscal exigida
  passa a ser a do **tomador** (os bloqueios de identidade do paciente não se
  aplicam — `evaluate(recipient_identity=False)`), e o paciente segue tendo de
  existir e não estar arquivado. **PASTORE não agrupa**: ali o valor é repasse
  de parceria e o tomador é a clínica. Grupo exige coerência de data,
  município, política, fluxo e broncodilatador; incoerente é **recusado sem
  escrever nada**, porque o item ocupa o exame. A política fiscal continua
  declarando `recipient: 'service_person'` — descreve o fluxo individual e não
  foi alterada; terceiro pagador é decisão humana registrada no documento.

**Anti-duplicidade:** notas emitidas fora do sistema entram por
`register_external_issuance` (`scripts/nfse_m61_import_manual_nfse.py`, status
`import/external_manual`) e nunca ganham botão. NFS-e históricas já protegidas:
5 manuais importadas + 3 emitidas pela automação (8 `issued` em 02/10/2026);
em 12/10/2026, 12 documentos de produção `issued` e nenhum `pending` (a nº 15 de
ESP-000063 importada pelo M71). Em 21/10/2026: **20 documentos de produção
`issued`** (19 `single` + 1 `grouped`; 14 emitidos pela automação + 6
importados), nenhum `pending`, última DPS automática nº 14.

**Primeira NFS-e agrupada (21/10/2026, M26.35):** documento `38aa9324`,
ESP-000077 + ESP-000078 (R$ 250,00 cada), tomadora terceira pagadora (não é
paciente de nenhum item), serviço em 20/10/2026, total **R$ 500,00**. Emitida
por clique humano no cartão do documento agrupado: pedido `bcc3e0a9`,
**1 POST / 0 GET**, DPS nº 14 série `00001`, artefatos `dps_signed_xml` +
`nfse_xml`, `fiscal_validity=True`. Os dois exames ficaram com 0 documento
individual e 1 item cada (ocupação pelo agrupado). Prova de que o agrupado
usa a mesma rota, o mesmo pedido e o mesmo worker das notas individuais.
**Exceção M71 (nota manual depois de recusa pré-envio):** se o botão já criou o
documento de produção e o worker recusou **antes** da fronteira, a importação
reaproveita esse documento `pending` (mesmo id, sem segundo documento) — só se
`never_sent_blockers` provar que nunca saiu: zero attempt/artifact/número de DPS,
todo pedido `kind=issue` em `refused`/`expired` com 0 POST e 0 GET, sem
`operation_id`/`external_id`, sem campainha no spool nem `post-intent.json` no
runtime do worker (diretório ilegível ou não configurado = recusa). Os pedidos
recusados ficam intactos; entra uma `FiscalPreparation` `EXTERNAL` nova + a
attempt `import`. O M61 aceita `issued_on` por nota (data real de emissão;
sem ele, cai na data do serviço).
**Nunca emitir no cadastro** — o cadastro só mostra prontidão (M67).

## 8. Financeiro

- `FinancialEntry` (`LAN-…`) é a **única fonte monetária**. CRM, clínico e
  parcerias referenciam só por IDs técnicos; sem PII em descrição/summary.
- **DIRECT/HOME:** `POST /atendimentos` cria a receita na mesma transação do
  exame com o valor digitado (não há tabela de preço).
- **PASTORE:** exame Pastore com bloco financeiro ⇒ 422
  `pagamento_direto_pastore_proibido`. Receita entra só por
  `POST /pastore/fechamentos/{id}/receber` (fechamento mensal → recibo).
- **Recebimento ≠ repasse:** `partnerships.modelo_recebimento /
  valor_recebido_por_exame / vigencia_inicio` = dinheiro que entra (único leitor:
  `partner_pricing.py`, há teste). `modelo_repasse / percentual_repasse /
  valor_repasse_fixo` = dinheiro que sai. Mudança de valor = **nova vigência**.
- **Repasses médicos** por competência, baseados em laudos efetivos (M26.9/M26.10).
  Conta o documento-RAIZ liberado na competência; **não** contam corretivas
  (M26.13) nem exames marcados `spirometry_exams.reteste_sem_cobranca`
  (M26.36). `eligible_report_count` e `physician_production_summary` usam o
  MESMO predicado — divergir faria a tela explicar um total diferente do pago.
- Retestes sem cobrança aparecem na conciliação com esse rótulo, em lista
  própria sem ações financeiras. Não integram pendências nem contagem de
  exames remuneráveis. POST individual e em lote recusam novo lançamento
  para exame marcado; histórico clínico e laudos permanecem inalterados.
- **Settlements** (`PartnerSettlement`) com sequência por competência.
- Correção monetária = novo lançamento auditável; nunca sobrescrever valor.
- Competência exibida usa `today_local()` (fuso de Brasília), nunca UTC.

### Lucro por exame — histórico (05/11/2026)

O painel privado `/financeiro/lucro/*` mantém fatos conhecidos de exames
incompletos nos KPIs e gráficos; lucro, margem e custo final calculados usam
somente exames completos, com cobertura explícita. Desconhecido é `null`,
exibido como “—”; não vira zero nem barra de zero. Base fiscal não é inferida
da receita. Sem backfill ou nova migration; exceção histórica de deslocamento
Pastore desde 01/07/2026 preservada. Contrato e fontes em
[semântica de lucro](FINANCEIRO_LUCRO_REAL_SEMANTICA_20261104.md).

### 8.1 Custos & Investimentos / rateio dos sócios (M26.21 · marcas na M26.37)

- Fonte: `painel-soprolife/data-private/custos-investimentos.local.json` —
  **livro-caixa único por item** (`movimentos`), gitignored, fora do PostgreSQL.
- **Uma marca por arquivo (M26.37).** Cada item declara `marca` e o gerador
  escreve **um resumo por marca**: `data/custos-investimentos-summary.local.json`
  (SoproLife, nome inalterado — é o que o `app.js` lê) e
  `data/custos-investimentos-eeglife.local.json` (EEGLife, lido pelo módulo
  `custos` de `js/eeg-operacao.js`). Marca é o **escopo do arquivo**, não uma
  coluna: nenhum ativo pode ser contado duas vezes porque existe em um arquivo
  só. `marca` ausente lê como `soprolife`; marca desconhecida é **erro duro**
  (item que some dos dois resumos é pior do que item no lugar errado).
- Não existe arquivo consolidado: "Life Geral" foi revogado como contexto.
  Consolidação entre marcas, se voltar, é relatório dentro de um módulo.
- O resumo é **gerado**, nunca editado à mão:
  `python3 painel-soprolife/scripts/generate-custos-investimentos.py`.
  Todo agregado (totais, rateio por sócio, rateio por item, parcelamentos) é
  **derivado** dos movimentos. Mudou um movimento ⇒ rodar o gerador.
- **Parcela é posição (`ref`), não movimento.** Item rateado tem uma linha por
  pagador no mesmo mês; contar movimento diria "0/20" num plano de 10 parcelas.
  Uma posição só está paga quando **todos** os seus movimentos foram pagos.
  `planos_por_pagador` expõe o plano de cada sócio (10 × R$ 1.200,00 e
  10 × R$ 1.229,00 do Nano EEG), já que a parcela combinada não é o que
  nenhum dos dois paga.
- `compromisso_mensal` por sócio vem do **livro-caixa** quando toda posição em
  aberto tem pagador declarado; a regra do `responsavel` é o último recurso, e
  responsabilidade compartilhada vai para o bucket comum em vez de ser rachada.
- Categoria `insumo` (M26.37) = consumível do exame. **Não** entra em
  `total_investido_equipamentos`: filtro de espirometria se gasta, não se
  imobiliza.
- Status de movimento: `pago` (saída de caixa confirmada), `pendente`,
  `vencido_aguardando_confirmacao` (o vencimento passou e **ninguém confirmou o
  débito** — nunca "pago" por ter chegado o dia do vencimento) e
  `baixada_por_desconto` (posição liquidada **sem** saída de caixa).
- `responsavel` = quem administra o item; **quem pagou** vem do `pagador` de
  cada movimento. Nunca inferir pagador do responsável nem de texto livre.
- Bonificação/desconto **não é pagamento**: vai para
  `desconto_ou_baixa_sem_saida_caixa`, derivado do `valor_nominal` dos
  movimentos `baixada_por_desconto` (cuja saída de caixa é 0,00).
- Item com `historico_confirmado: false` emite `null` em `pago` **e** em
  `pendente` — o painel mostra "—". `R$ 0,00` só quando o zero é fato confirmado.
- Os `.local.json` são gitignored: o deploy do Git **não** os atualiza. Na VPS,
  enviar o livro-caixa privado e **rodar o gerador lá** depois do pull — ele
  produz os dois resumos a partir do livro-caixa de produção.
- Dado sanitário/regulatório de equipamento **não** mora aqui: um registro de
  11 dígitos corridos tem forma de documento pessoal e `check-access.sh` o
  recusa até no arquivo privado, corretamente. Vai para o cadastro de
  equipamento (pendência `pend-007`).

## 9. Laudos

- **Fluxo:** técnico registra exame + PDF MIR → atribuição à médica → médica
  escreve conclusões (conclusões rápidas + texto livre) → laudo liberado →
  assinatura externa → aceite → pronto para entrega → entregue / portal.
- **Estado:** `report_documents.status` **fica `liberado` para sempre**; rotule
  por `estado_entrega` (`_estado_de_entrega_do_documento`). Fila ativa da médica
  = não superado e sem `_tem_assinado_vigente()`.
- **Versões:** corretivas criam nova versão; a anterior vira "superada";
  substituir PDF técnico gera versão vigente nova (M26.13–M26.16).
- **Devolver e desfazer:** "Retornar para laudadora"
  (`/retornar-para-correcao`, M26.12) **não** altera o predecessor — cria um
  documento corretivo novo e revoga o acesso do paciente. Desfazer um clique
  equivocado é `POST /laudos/{id}/cancelar-devolucao` (admin, M26.36):
  **CANCELA** a corretiva — nunca a apaga — e só se ela continuar
  exatamente como nasceu (status `atribuido`, uma única versão `original`,
  sem adendo/assinatura/PDF assinado/acesso/corretiva própria); restaura o
  acesso do paciente **só** se a revogação tiver vindo daquele fluxo
  (`MOTIVO_REVOGACAO_DEVOLUCAO`). O cancelamento marca
  `devolucao_cancelada_em/_por_user_id` e ENCERRA a atribuição
  (`active=false` + `ended_at`) — a única mutação que
  `m24c_guard_assignment_history` aceita. A corretiva cancelada não aparece
  nas filas de trabalho (entra no par `incluir_superados`/
  `somente_superados`) — em **todas** elas: `/laudos`, `/laudos/meus`,
  `/laudos/assinatura-externa/fila` (a "Fila de laudos", com os chips
  contadores) e `/laudos/estatisticas`. A M26.36 só tinha feito a metade de
  cima — devolver o PREDECESSOR à fila —, e a corretiva cancelada seguia
  contada como "Aguardando laudo" na fila de entrega (M26.36C). **Não
  supera** o predecessor e **não ocupa** a vaga
  do índice único, que passou a ser parcial
  (`uq_report_documents_corretiva_viva WHERE devolucao_cancelada_em IS
  NULL`) — logo uma correção legítima posterior continua possível. A trilha
  nunca é apagada: `laudo_corretivo_aberto` + `laudo_devolvido_para_correcao`
  + `laudo_devolucao_cancelada`.
- **Evidência clínica é append-only NO BANCO:** gatilhos M24C recusam
  DELETE/UPDATE em `report_assignment_events`, `report_document_versions`,
  `report_addenda` e `report_templates`, e em `report_assignments` só
  permitem `active` true→false com `ended_at`. **A suíte roda em SQLite, que
  não tem esses gatilhos** — por isso `tests/test_m26_36_postgres_cancelamento.py`
  existe e roda contra PostgreSQL de verdade (`M15_TEST_POSTGRES_URL`).
  Qualquer mudança que escreva nessas tabelas precisa de prova lá.
- **Downloads:** nomes determinísticos; proxy do painel serve PDF com
  `Content-Disposition` correto.
- **Permissões:** papel `medico` vê só a própria fila; admin/gestor conferem;
  texto clínico não vai para logs nem para o navegador fora da bancada.

## 10. Segurança

- **Autenticação:** sessão do núcleo (M21/M25.23); portão em
  `scripts/panel_access_gate.py` — `.md`, `.py`, `.env`, `.pfx`, `nucleo-m15/`,
  `data-private/`, `scripts/` e `systemd/` nunca saem por HTTP.
- **RBAC:** `admin ⊃ gestor ⊃ operacional ⊃ leitura`; `medico` é separado e
  admin **não** implica médico (autoria clínica exige a linha explícita de papel médico).
  UI escondida não é autorização; o servidor decide.
- **Rede:** API e banco só em loopback; acesso remoto só pelo tailnet; dado
  clínico real só sob HTTPS.
- **PII:** guardas tudo-ou-nada nos snapshots; `audit.py::ALLOWED_KEYS` descarta
  chave fora do vocabulário e trunca valores (~128 chars).
- **Credenciais:** A1 só como credential cifrado do systemd; senha digitada
  pelo humano; SERPRO/IntegraICP via `SecretStr` no `m15.env`. Nunca em Git,
  argv, log ou relatório.
- **Backups:** privados, validados (`pg_restore -l`, `git bundle verify`), fora do Git.
- **Fail-closed** em tudo: credencial ausente ⇒ recusa; health exige 200 + `status=ok`
  com espera finita; ambiguidade ⇒ bloqueio, não palpite.

## 11. Deploy

1. Implementar em worktree próprio; gates da área tocada
   (`pytest`, `node --check`, `scripts/quality-gate-safe.sh`, `scripts/check-access.sh`).
2. `git fetch origin`; o commit deve estar **diretamente por cima** de
   `origin/painel-soprolife-v01`; push **fast-forward** apenas. Nunca
   `--force`, nunca `reset --hard` destrutivo, nunca reescrever histórico publicado.
3. Na VPS (com autorização explícita): conferir HEAD e worktree limpo, health,
   estado do worker/spool; **backup** em `/opt/soprolife/backups/<missao>/`
   (`pg_dump -Fc` + `git bundle`).
4. `git pull --ff-only origin painel-soprolife-v01` como `soprolife`, depois de
   conferir `find .git ! -user soprolife | wc -l` = 0 e escrita nos diretórios tocados.
5. Se houver migration: `alembic upgrade head` como `soprolife` com `m15.env`.
6. **Reiniciar `soprolife-m15-api` só se mudou Python/modelo/migration.**
   Front-end puro **não** precisa de restart (o servidor `:8765` lê do disco),
   basta o cache-buster. O worker NFS-e é oneshot: carrega o código novo sozinho.
7. Verificar `/api/v1/health` (200, `status=ok`), journal limpo, e o conteúdo
   servido (CSS ou arquivo em disco, já que `.js` dá 401 sem sessão).

## 12. Skills

Skills do repositório (`.claude/skills/`, permanentes — não apagar/renomear):

| Skill | Finalidade | Quando usar |
|---|---|---|
| `soprolife-painel-command-center` | Autoridade de arquitetura, dados, segurança, migração e deploy do painel/M15 | Qualquer mudança de backend, modelo, identidade, finanças, auth ou deploy |
| `soprolife-ux-premium` | Qualidade visual e de interação (grids, formulários, acessibilidade, datas) | Redesign/CSS/layout; combine com a anterior se tocar lógica |
| `soprolife-etapa-segura` | Protocolo de etapa única: diagnóstico, escopo fechado, checks, diff, parar | Toda tarefa técnica executada por IA |
| `soprolife-safe-dev` | O que nunca commitar, separação site/painel, checks obrigatórios | Antes de considerar qualquer mudança pronta |
| `soprolife-audit-patterns` | Auditoria append-only, uma linha por ação de negócio | Funcionalidade que escreve dados/trilha |
| `soprolife-finance-costs` | Custos & Investimentos, rateio entre sócios por campos estruturados | Telas/cálculos de custos e rateio |
| `soprolife-b2b-pcmso-crm` | Funil B2B: origem vs etapa, lead ativo vs convertido, pessoa vs clínica | CRM, leads, contatos B2B |
| `soprolife-marketing-seo` | SEO, Search Console, GA4, páginas locais | Marketing e site público |
| `soprolife-medical-docs-pop` | POPs, protocolos, textos médicos institucionais | Documentos operacionais/médicos |
| `soprolife-sheets-sync` | Sheets/Apps Script/ADC com dry-run e sem PII | Só tarefas legadas com Google Sheets |
| `soprolife-systemd-safe` | Criar/alterar units e timers com backup e rollback | Qualquer unit/timer local ou da VPS |
| `soprolife-vps-safe` | O que roda sem pedir (read-only) na VPS e o que exige aprovação | Qualquer acesso à VPS |
| `soprolife-nfse-documentos` | Guarda fiscal, DANFSe, recuperação e conciliação da NFS-e | Documentos e eventos fiscais |
| `soprolife-vps-deploy-safe` | Deploy seguro via Tailscale, conferindo estado antes | Deploy na VPS |
| `soprolife-review-pack` | Pacote de revisão para o GPT em `~/Documents/SoproLife/_REVISOES_GPT` | Ao fechar etapa que vai para revisão externa |
| `soprolife-ai-orchestrator` | Divisão de papéis entre IAs; nunca duas IAs no mesmo diff | Ao decidir qual IA executa/revisa |
| `soprolife-connect` | Connect omnichannel: contrato de canais, identidade, Soprana, saída humana, bloqueios Meta | Qualquer mudança em `app/connect/`, `/connect/*`, WhatsApp/Instagram/chat |

Na branch `main` (site) existe também `soprolife-site-html-repair`, para
reparo estrutural de HTML do site público.

Skills de usuário (`~/.claude/skills/`, fora do repo): `soprolife-router`,
`soprolife-painel-command-center`, `soprolife-ux-premium`,
`soprolife-ai-operacao-segura`, `soprolife-orquestracao-ias`,
`soprolife-google-sheets-seguro`, `terminal-first-safe-agent`.

## 13. Invariantes — não quebrar

1. PostgreSQL é a fonte operacional única; `FinancialEntry` é a fonte monetária única.
2. Nunca PII, segredo, `data-private/`, dump, `.env`, `.pfx` ou banco no Git.
3. API e banco só em loopback; painel só via tailnet; dado clínico só em HTTPS.
4. Push só fast-forward em `painel-soprolife-v01`; `main` (site) e painel nunca se fundem.
5. NFS-e: só por clique humano com confirmação exata; no máximo 1 POST por
   documento; incerto ⇒ GET; rejeição é final; nunca emitir no cadastro; nunca lote em produção.
6. O processo web nunca tem A1, senha nem gate de rede.
7. Série automática `00001`; série `70000` é manual e intocável.
8. Pastore: valor fiscal só da regra da parceria (R$ 109,50 vigente), só com BD,
   tomador = paciente, política prospectiva desde 2026-10-02.
9. Notas importadas/manuais nunca ganham botão; NFS-e emitida nunca volta a `pending`.
10. Recebimento ≠ repasse; mudança de valor = nova vigência.
11. Nome não liga pessoas; CPF duplicado não é criado.
12. `report_documents.status` não descreve a etapa — use `estado_entrega`.
13. Auditoria append-only com vocabulário fechado; nunca CPF/nome/token nela.
14. Migrations com downgrade que recusa apagar evidência fiscal; backup antes de upgrade em produção.
15. Fail-closed: credencial ausente, regra ambígua ou fato mudado ⇒ bloqueio.
16. Mudança de JS/CSS ⇒ bump de cache-buster.
17. HOTFIX-413 permanente: no proxy do painel, `POST .../laudos/assinatura-externa/enviar`
    multipart tem o teto de upload (26 MiB); JSON e demais rotas ficam em 1 MiB. Toda
    release preserva a regra e roda `test_command_center_m15_proxy.py` (no quality gate).

## 14. Pendências atuais

- **Certificado A1 vence em 2026-11-07.** A margem do worker foi reduzida para
  **2 dias, temporariamente** (M72, 14/10/2026: drop-in
  `certificate-margin.conf` + `/opt/soprolife/secrets/nfse-certificate-margin.env`,
  fora do `m15.env` de propósito). A emissão **para em 2026-11-05**: renovar o A1
  e reinstalar os `.cred` antes disso; depois, voltar a margem para 30 dias.
- **`.git` da VPS com objetos do root:** em 21/10/2026, 640 objetos `root:root`
  0400 (fetches como root em 19/10) impediram o `git fetch` como `soprolife`;
  corrigido com `chown -R soprolife:soprolife .git`. Antes de cada deploy,
  `find .git ! -user soprolife | wc -l` deve dar 0. Git na VPS roda como
  `soprolife` (§2, §11).
- **SERPRO:** contratar Consumer Key/Secret e configurar no `m15.env` para ativar.
- **Instagram (M26.32):** conectar a conta `@soprolife` como profissional a um app
  Business da Meta e gerar o token de longa duração (escopo
  `instagram_business_basic`); configurar `M15_INSTAGRAM_ACCESS_TOKEN` +
  `M15_INSTAGRAM_FEED_ENABLED=true` no `m15.env`. O token vence em 60 dias e
  precisa de renovação (`/refresh_access_token`) — vencido, o convite volta ao
  perfil sozinho, sem erro na tela.
- **Primeiro clique Pastore:** aguarda o primeiro exame Pastore elegível
  (≥ 2026-10-02, com BD, CPF e município) e autorização humana.
- **NFS-e manual nº 3 (18/08, Pastore):** não importada; conferir o tomador e
  registrar via `nfse_m61_import_manual_nfse.py`.
- **Leads históricos:** sem cobertura após julho até a implantação do funil prospectivo; não inferir origem ou agendamento de exames anteriores.
- **Falhas herdadas do quality gate:** `test-m21-auth-crm-nav` (cache-buster de
  Marketing) e `test-m25-26-fluxo-espirometria`; pytest
  `test_rubrica_real_nao_esta_versionada` (falso positivo) e
  `test_live_multisheet_reader` (sem `googleapiclient` no venv).
- **Backup cifrado (`age`) dos artefatos NFS-e** na VPS: planejado, não implementado.
- **Local:** worktrees com trabalho não integrado listados em §17.

## 15. Estado atual (2026-10-21)

| Item | Estado |
|---|---|
| `origin/painel-soprolife-v01` / VPS | VPS em `a51bd74` (M26.35 — botão "Emitir NFS-e" do documento agrupado), worktree limpo, `.git` 100% `soprolife`, health 200 |
| `origin/main` (site) | `ac0a1a8` |
| Alembic | `d7b2c4e86a91` (M26.36b) |
| Serviços | `soprolife-m15-api`, `soprolife-painel-loopback` (:8765), `soprolife-portal-resultados`, `soprolife-update-data.timer` (10 min), `soprolife-nfse-production-worker.path` ativos. **`soprolife-operational-refresh.timer` nunca foi instalado** (conferido em 21/10: sem unit, sem `/etc/soprolife/`); as units em `painel-soprolife/systemd/` são "preparado, não instalado" (M14.3A.1) e o frescor de Marketing/SEO já é feito pelo `update-data` (passo 3/6 de `update-local-data.sh`, Search Console e GA4 `ok`). A menção "(6 h)" das versões anteriores deste quadro estava errada |
| A1 | instalado como credential cifrado; vence 2026-11-07; margem temporária de 2 dias (M72) ⇒ emissão até 2026-11-05 |
| SERPRO | integrado, desligado (sem credenciais) |
| Instagram (último post) | integrado, desligado (sem token Meta) — convite usa o perfil |
| NFS-e | DIRECT/HOME/PASTORE e **agrupada** em produção por botão; 20 documentos `issued` (19 single + 1 grouped), 0 `pending`; última DPS nº 14 |

## 16. Histórico arquitetural resumido

| Marco | Commit | O que mudou |
|---|---|---|
| M15.1–M15.3B (jul) | `692a80e`, `14da85b`, `2f87cf8` | Núcleo FastAPI+PostgreSQL, admin/RBAC, hardening loopback |
| M15.5–M15.7 (jul) | `6159916`, `7346c31` | Go-live controlado, migração multiaba Sheets → PostgreSQL |
| M20 (jul) | `7c32222` | Atendimento único, canônico Pastore |
| M23 (jul) | `6e18fff`…`9a1d4e5` | PostgreSQL como fonte exclusiva; contrato de auditoria único |
| M24–M25 (ago) | — | Laudos online, assinatura externa, portão de autenticação (M25.23), regularização histórica |
| M26.1–M26.5 (ago–set) | `6e965db`, `bb90b06`, `0ea720d`, `89a7a36` | Selo de assinatura, financeiro automático, regra Pastore, portal do paciente + hardening |
| M26.9–M26.29 (set) | `31ccded`, `fa3de29`, `f7b159c`, `d0709c9`, `1f8801e` | Repasses médicos, versões de laudo, status pós-assinatura |
| M27–M62 (set) | merge `72546e6` | Subsistema NFS-e: restrito, DPS, mTLS, numeração durável, `fiscal_validity` |
| M64–M65 (23/09) | `55c7bb7`, `d280aad` | Primeira NFS-e real de produção (1 POST, série 00001 nº 1) |
| M66–M69 (set) | `3ce038c`, `dd8c65a`, `13e474a`, `e087615` | Botão no Command Center + worker oneshot, prontidão no cadastro, CPF/SERPRO, guard ACL do A1 |
| M70 (02/10) | `1a35d4a` | NFS-e Pastore (parcela R$ 109,50), migration `b70c4a2e9d15` |
| M71 (12/10) | `65c0092` | Importação da NFS-e manual nº 15 (ESP-000063) sobre documento `pending` provadamente nunca enviado |
| M72 (14/10) | — (só VPS) | Margem do A1 reduzida para 2 dias, temporária, por drop-in fora do Git |
| M26.34 (21/10) | `c5fb870` | NFS-e agrupada: `kind='grouped'`, `fiscal_document_items`, tomador próprio, total = soma dos itens, migration `b5e2f7a91c38` |
| M26.35 (21/10) | `a51bd74` | Botão "Emitir NFS-e" no documento agrupado com confirmação dupla, pelo mesmo endpoint/worker; primeira nota agrupada emitida (R$ 500,00, DPS nº 14) |
| M26.36 (23/10) | `55cbf83` | `reteste_sem_cobranca` fora do repasse médico; migration `c3f8a1d7e529` |
| M26.36b (23/10) | — | Desfazer "Retornar para laudadora": a corretiva é CANCELADA (não apagada — gatilhos M24C), índice único parcial, testes contra PostgreSQL real; migration `d7b2c4e86a91` |
| M26.36C (23/10) | — | A corretiva cancelada sai da fila de ENTREGA e das estatísticas; `devolucao_cancelada_em` no payload da fila; "Históricos operacionais" deixa de dizer "Entregue ao paciente" sobre ela. Sem migration |
| Painel (out) | `498c216`, `6aad6db`, `1e36d4c` | Refino visual, estatísticas de laudos, evolução mensal real |
| Marketing (04/10) | `140f0e3` | Search Console + GA4 de 28 para 60 dias, subtítulo da tendência pelo período real |

## 17. Organização do ambiente (registro de 2026-10-03)

- Relatórios versionados: 51 `RELATORIO_*.md` saíram da raiz para
  `docs/archive/reports/` (ver o README de lá).
- Pasta humana `~/SoproLife_Programacao/`: `README.md`, `RELATORIOS/`
  (`INDEX.md`, `ULTIMO_RELATORIO.md`, `CRITICOS/`), `ARQUIVO/` (tar.gz +
  `SHA256SUMS` de `~/soprolife-relatorios`), `ARQUIVO_LEGADO/` (dados únicos de
  worktrees removidos). Relatórios versionados são lidos pelo Git
  (`git -C ~/soprolife-site show origin/painel-soprolife-v01:docs/archive/reports/<arquivo>`),
  sem checkout de referência.
- Worktrees que ficaram e por quê: ver `~/SoproLife_Programacao/README.md`.
