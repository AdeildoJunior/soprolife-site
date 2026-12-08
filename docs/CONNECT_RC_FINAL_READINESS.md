# Connect — prontidão da candidata final

Base `d9aa12d` na branch local `codex/connect-rc-final`. O pacote EXTERNAL-READINESS `b4b87fc` entrou como `436966e`. A base já incorpora o HOTFIX-413 em `70081e6`. O proxy confere com os bytes de `3fdb225` e com o SHA-256 registrado no MASTER. O diff da candidata preserva esse arquivo.

A RC-02 já continha ensaios de desligamento, recuperação e restauração. Sem entrega separada da RESILIENCE nos commits e relatórios disponíveis, a RC-FINAL executou os ensaios locais abaixo e acrescentou uma regressão de carga reproduzível.

**Resultado:** candidata qualificada localmente para revisão de implantação. A ativação externa segue bloqueada pelos portões abaixo e pela configuração do build.

## Evidência local

| Frente | Evidência |
|---|---|
| Regressão completa | 4.283 casos coletados no Núcleo M15. 4.282 passaram em cinco grupos com bases independentes. O caso restante só se aplica ao commit específico de ativação do piloto M24D. |
| Carga e segregação | `tests/test_connect_resilience.py` usa PostgreSQL, oito sessões concorrentes na entrada e quatro despachantes simulados. A rajada repetiu IDs e contatos sintéticos nas duas marcas. Foram 96 callbacks, 48 reentregas deduplicadas, 48 saídas com uma tentativa por item e zero cruzamento de marca. O P95 no motor foi 147 ms e a drenagem durou 1,23 s. Esses tempos medem o ensaio local do motor. |
| Recuperação | A mesma instância da API de teste passou de saudável a degradada durante a parada do PostgreSQL e voltou a saudável após o restart. A mensagem e o recibo persistiram e o callback repetido foi deduplicado. `tests/test_connect_rc_security.py` e `tests/test_connect_rc02_drills.py` cobrem queda de processo e conexão, prazo total, status tardio/estacionado, pausa e recuperação do outbox. |
| Migração e retorno | PostgreSQL 16 iniciou no head produtivo `e231126msol` e atualizou a `c281128rcsec`. A API de `3fdb225` (produção com HOTFIX-413) e a de `25bd1b4` (RC-01) voltaram com health 200 e Connect 404 sobre o head novo. Schema e dado sintético permaneceram intactos. |
| Backup e restauração | `CONNECT_DRILL_PREVIOUS=3fdb225 bash painel-soprolife/scripts/connect-rc-drill.sh` validou o dump e comparou 109 tabelas em duas restaurações. Reaplicou o livro de eliminações e confirmou a recusa do downgrade com a pausa persistida. Em outro banco descartável, o restore Pix preservou o `txid` e o callback pendente, com deduplicação e exatamente uma baixa no financeiro canônico. |
| Segurança e isolamento | As regressões cobrem consentimento e aprovação humana, exclusão e reaplicação do livro antes de reabrir, restrições de tenant e RBAC, prazo editorial anterior ao transporte, teto diário da Soprana, Pix idempotente e MCP restrito ao catálogo público aprovado. |
| Jornadas e proteções | Seis jornadas locais, via HTTP em loopback e MCP por stdio, exercitaram atendimento/outbox, agenda, Soprana, Pix, saúde e MCP. Passaram o quality gate, o `check-access.sh`, 62 testes do proxy e três testes do SDK Anthropic 2.14.0 com transporte simulado e sockets bloqueados. |
| Navegadores | Chromium e Firefox passaram na caixa, saúde, Pix, widget, Soprana, bootstrap de acesso, WhatsApp legado e funil. Os dois roteiros legados navegam pelo menu autorizado mesmo com a home vazia. O teste do funil restaura a largura desktop antes de voltar pelo menu lateral. |

Para repetir `python -m pytest -q -ra tests` no `nucleo-m15`, configure
`M15_TEST_POSTGRES_URL`, `M15_TEST_PG_CONTAINER`, `M25_14_TEST_DATABASE_URL`
e um banco vazio `pix_lab_*` via `M15_PIX_LAB_POSTGRES_URL`. Use apenas
PostgreSQL descartável em loopback. Se dividir a suíte, reserve uma base por
grupo, inclusive para Pix. Para repetir apenas a carga e ver os tempos,
execute `python -m pytest -q -s tests/test_connect_resilience.py`.

## Checklist para janela autorizada

- [ ] Registrar o commit final, verificar que o HEAD em serviço é ancestral da candidata e conferir árvore e bundle limpos. Comparar o proxy em serviço com o HOTFIX-413 versionado e reconciliar a alteração local registrada no MASTER. Preservar uma cópia do proxy em serviço e conferir a rota multipart de 26 MiB. O rollback usa um bundle com o mesmo hotfix.
- [ ] Conferir disco, relógio, `alembic current`, head esperado e flags. Validar SHA-256 e restauração dos backups da janela, verificar acesso às chaves e guarda do livro de eliminações. Executar migration e smoke somente na janela aprovada. Conferir saúde do proxy, API, portal e fluxo de laudos. Manter Connect e provedores desligados na primeira etapa.
- [ ] Registrar responsáveis e suplentes de Operações, Técnico, Privacidade/Segurança e Financeiro quando aplicável. Aprovar SLO, critérios de parada, cobertura de atendimento humano e trilhas de evidência sem PII. Validar alertas e rollback antes do primeiro callback externo. [Runbook de implantação](CONNECT_RUNBOOK_RC.md)
- [ ] **Número de teste Meta.** Confirmar verificação empresarial, conta/app, permissões de Cloud API, templates e callback assinado. Em build e ambiente aprovados, verificar challenge, reentrega e dedupe, opt-out, controles distribuídos e uma ação humana controlada. Encerrar e aprovar a etapa antes de avançar.
- [ ] **Homologação assistida do 1775** (substitui o piloto 7192, eliminado em 07/12/2026). Confirmar elegibilidade de coexistência do 1775 pela Meta, obter autorização específica de registro, atribuir responsabilidade pelo receptor legado e registrar testadores autorizados. Começar só com entrada e canal humano disponível. Comprovar eco, status, saída aprovada e continuidade humana. Como proposta a ratificar, observar 48 h e pelo menos 20 callbacks válidos, ACK P95 ≤ 2 s, item elegível no outbox ≤ 300 s, erros técnicos ≤ 1% e zero incidente crítico, cruzamento de marca ou duplicidade. Amostra insuficiente mantém o gate pendente.
- [ ] **Operação gradual 1775.** Somente após a homologação assistida assinada por Operações, Produto, Técnico e Privacidade/Segurança. Revalidar preflight, backup, rollback, métricas e suporte no ambiente 1775. Tratar Direct/chat, LLM, Pix e MCP como liberações independentes. [Checklist administrativo e critérios por frente](CONNECT_EXTERNAL_READINESS.md)

## Impedimentos e rollback

- **Ativação externa bloqueada por código.** `AUTHORIZED_UP_TO` limita a `simulated`. O Connect em produção, os laboratórios e os provedores reais continuam fechados. A primeira homologação externa requer revisão explícita do build, ambiente segregado e aprovação de etapa.
- **Evidência externa pendente.** A aprovação empresarial da Meta permanece sem confirmação. A verificação de permissões, templates e elegibilidade, o teste na conta Meta e a observação da homologação assistida do 1775 ainda são portões. DPA, aprovação de fornecedores e autorização de Direct/chat, LLM, Pix e MCP remoto precedem suas frentes. A implantação também depende de backup da janela e resultado de smoke no ambiente autorizado.
- **Incidente.** Isolamento, privacidade, duplicidade, baixa incorreta, atraso fora do SLO ou perda de health exigem pausa. Manter atendimento humano e preservar trilha, inbox e outbox. Para voltar a um binário anterior, desligar primeiro por flag e manter o schema. Para dano de dados comprovado, restaurar e reaplicar eliminações antes de reabrir. Estado incerto na Graph fica retido à espera de confirmação. [Runbook de rollback](CONNECT_RUNBOOK_RC.md#rb-rollback)
