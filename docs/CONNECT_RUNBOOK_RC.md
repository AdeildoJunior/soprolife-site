# SoproLife Connect — Runbook do Release Candidate (CONNECT-RC-01)

Implantação, backup, monitoramento, rollback e desligamento emergencial do
Connect (Claude + Codex), conforme o plano 11-A. **Nada aqui foi executado na
VPS.** Cada passo marcado HUMANO exige decisão explícita de quem opera; a
ativação de canal real segue `CONNECT_CLOUD_ATIVACAO.md` e
`WHATSAPP_COEXISTENCE_ACTIVATION.md`, que este runbook não substitui.

Regras que valem em todo o documento:
- Um canal/etapa por vez. Configuração ausente = canal fechado.
- Nunca colar segredo em comando, argv, log, relatório ou chat. Segredos só em
  `/opt/soprolife/secrets/m15.env` (0600, dono `soprolife`).
- Nunca apagar inbox, outbox, trilha de auditoria ou livro de eliminações.
- Nunca reenviar mensagem "à mão" nem emitir Pix de novo fora do fluxo.
- Logs e evidências: só contagens, códigos e IDs técnicos; nunca conteúdo,
  telefone ou nome.

## Estado de partida (RC)

| Item | Valor no RC |
|---|---|
| Rotas `/connect/*` | `M15_CONNECT_ENABLED=false` (404); recusa com `M15_ENV=prod` |
| Transporte WhatsApp | `activation.AUTHORIZED_UP_TO="simulated"`; `M15_CONNECT_CLOUD_TRANSPORT=simulated` |
| Soprana LLM | `M15_CONNECT_SOPRANA_LLM_PROVIDER=off` |
| Pix | laboratório (`M15_CONNECT_PIX_LAB`), proibido em prod; nenhum PSP real |
| Direct / chat | laboratório 08-B (`M15_CONNECT_OMNICHANNEL_LAB`), fora de prod |
| Migration head | `c271127llm` (aditivas; downgrade recusa apagar evidência) |

## P. Preflight (antes de qualquer etapa)

1. Commit exato, branch e árvore limpa conferidos no checkout da VPS; bundle
   igual ao commit revisado. Não misturar outra entrega no mesmo release.
2. `alembic current` = head esperado; `alembic heads` com um único head.
3. Flags lidas do `m15.env` (sem imprimir valores secretos):
   `grep -E '^M15_(ENV|CONNECT_[A-Z_]+|PIX_LAB_WORKERS)=' m15.env | cut -d= -f1`
   e conferência dos valores não secretos com a tabela acima.
4. Relógio (`timedatectl`), disco livre, `systemctl status soprolife-m15-api`,
   health `/api/v1/health` (API) e do proxy.
5. Quality gate e `check-access.sh` verdes no commit; regressão PostgreSQL do
   release registrada no relatório.

## B. Backup recuperável

1. **Antes de todo release** (HUMANO, terminal interativo):
   `bash painel-soprolife/nucleo-m15/scripts/backup-postgresql-m15.sh`
   — gera dump `--format=custom`, valida com `pg_restore --list` e grava SHA-256.
2. **Livro de eliminações** fora do banco (não-prod nesta fase):
   `python -m app.cli connect exportar-eliminacoes <arquivo>` — guardar junto
   do procedimento de restore, 0600.
3. **Chaves de cifra** (`M15_CONNECT_CONTENT_KEYS`) guardadas fora do Git e
   fora do dump; sem elas o conteúdo restaurado é ilegível por construção.
4. **Ensaio de restauração** em instância isolada (nunca sobre produção):
   `createdb <nome>_restore && pg_restore -d <nome>_restore --exit-on-error <dump>`,
   depois comparar contagem de todas as tabelas e `alembic_version`
   (ensaiado na CONNECT-INTEGRATION-04 com os dois bancos da demo: idênticos).
5. Restauração real (só no rollback de dados, HUMANO): restaurar, e **antes de
   reabrir acesso** reaplicar eliminações:
   `python -m app.cli connect reaplicar-eliminacoes <arquivo>`.

## I. Implantação gradual

1. Preflight (P) e backup (B) concluídos e registrados.
2. Release pelo runbook do Centro de Comando (`CENTRO_COMANDO_2.md`):
   fast-forward exclusivo, `alembic upgrade head`, restart de
   `soprolife-m15-api`, health de API/proxy/portal, smoke, `check-access.sh`,
   leitura de logs redigidos.
3. Ligar o monitoramento (M) **antes** de ligar qualquer canal.
4. Canário na ordem documentada: `simulated` → `meta_test_number` →
   `pilot_business_7192` → `production_1775`. Cada promoção exige mudança de
   código revisada (`AUTHORIZED_UP_TO`) e os critérios do 11-A §1; o gate 7192 é
   obrigatório e anterior ao 1775.
5. Liberação por canal: só com callback/assinatura, conta e número, consentimento,
   suporte humano, monitoramento e desligamento (D) **testados**. WhatsApp,
   Direct e chat têm flags próprias; um canal com falha não habilita outro.
6. Registro: janela, volume, aprovadores, commit, resultado de cada gate.

## M. Monitoramento e alertas

Implementação: `app/connect/monitoring.py` (agregados), API
`GET /api/v1/connect/monitoring` (gestor; EEGLife só com `can_access_eeg`) e
CLI `python -m app.connect.monitor [--json]` (sai 0 ok, 1 aviso, 2 crítico).

Instalação (HUMANO, VPS, depois do release):
```
sudo install -m 0644 painel-soprolife/systemd/soprolife-connect-monitor.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start soprolife-connect-monitor.service   # 1ª leitura manual
journalctl -u soprolife-connect-monitor -n 20 --no-pager
sudo systemctl enable --now soprolife-connect-monitor.timer
```
Remoção: `systemctl disable --now soprolife-connect-monitor.timer` e apagar as
duas units de `/etc/systemd/system`.

Limiares: `M15_CONNECT_ALERT_<NOME>` no `m15.env` (inteiros; valor inválido mantém
o padrão). Padrões em `monitoring.DEFAULTS`.

| Código | Sev. | Responsável | Ação |
|---|---|---|---|
| `db_unavailable` / `db_slow` | crít./aviso | técnico | R1 |
| `queue_backlog`, `unanswered_too_long` | aviso | operações | R2 |
| `urgent_open` | crítico | operações | R2 — assumir agora |
| `outbox_stalled` | crítico | técnico | R3 |
| `outbox_failed`, `outbox_uncertain` | aviso/crít. | operações | R3 |
| `outbox_lease_expired`, `status_parked_expired` | aviso | técnico | R3 |
| `llm_budget_high` / `llm_budget_closed` / `llm_rejected` | aviso/crít./aviso | produto | R4 |
| `pix_unavailable`, `pix_uncertain`, `pix_inbox_stalled` | crítico | técnico/financeiro | R5 |
| `pix_review`, `pix_exceptions` | aviso | financeiro | R5 |
| `pix_worker_paused` / `pix_worker_stale` | info/aviso | técnico | R5 |

### Respostas

- **R1 Banco.** `systemctl status postgresql`, disco, `pg_stat_activity`
  (travas longas: o portão de transporte segura no máximo ~15 s). Banco fora →
  D1 até voltar.
- **R2 Filas.** Reforçar atendentes; urgência sempre por humano. Não afrouxar
  verificações para "esvaziar" a fila.
- **R3 Entregas.** Despachante parado: health da API, `journalctl -u
  soprolife-m15-api`, restart. Falha: decisão humana na conversa. Incerto:
  aguardar a reconciliação; reenviar só por decisão humana com a MESMA chave
  (botão da conversa). Nunca reenvio cego.
- **R4 LLM.** Teto atingido: Soprana já cai no fallback local; se recusas
  subirem, D4.
- **R5 Pix (laboratório).** Revisão/exceção: decidir no painel (gestor ≠
  preparador). Emissão incerta: "Reprocessar" no painel. Worker parado: ver
  `control`/último ciclo; retomar só por decisão. Banco Pix fora: D5.

## RB. Rollback

Gatilhos (11-A §4): incidente de privacidade/segurança, mistura entre marcas,
duplicidade de ação, confirmação incorreta, backlog sem drenagem no SLO, perda
de health, divergência de schema/backup.

1. **Canal primeiro:** desligar a flag/etapa do canal afetado (D2) e confirmar
   que callbacks não processam novas entradas. Atendimento humano continua.
2. **Aplicação:** voltar ao commit/bundle anterior conhecido pelo runbook do
   Centro de Comando (fast-forward para trás proibido: checkout do commit
   anterior registrado + restart). As migrations do Connect são aditivas: o
   código anterior convive com elas; **não** fazer downgrade de schema.
3. **Dados:** só se houver corrupção comprovada. Restaurar (B5) em janela,
   reaplicar eliminações antes de reabrir, conferir filas e reconciliação.
4. **Retorno:** causa resolvida, consistência validada, gates da etapa refeitos.
   Registrar janela, decisão e IDs técnicos.

## D. Desligamento emergencial

Do mais amplo ao mais fino. Todos editam só o `m15.env` (HUMANO) e reiniciam a
API: `sudo systemctl restart soprolife-m15-api`; conferir com health e
`GET /api/v1/connect/monitoring` (404 em D1).

| # | O quê | Como | Efeito |
|---|---|---|---|
| D1 | Connect inteiro | `M15_CONNECT_ENABLED=false` | rotas `/connect/*` 404; nada entra nem sai; dados preservados |
| D2 | Canal WhatsApp real | `M15_CONNECT_WHATSAPP_CLOUD_STAGE=simulated` e `M15_CONNECT_CLOUD_TRANSPORT=simulated` | volta ao simulado; Meta reentrega webhooks depois (idempotência absorve) |
| D3 | Saída automática | `M15_CONNECT_OUTBOX_WORKER=false` | nada é despachado; itens ficam na fila para decisão posterior |
| D4 | Soprana LLM | `M15_CONNECT_SOPRANA_LLM_PROVIDER=off` | só seleção local; nenhum provedor chamado |
| D5 | Pix laboratório | `M15_CONNECT_PIX_LAB=false` e `M15_PIX_LAB_WORKERS=false` | painel e workers somem; banco Pix intacto |
| D6 | Direct / chat (lab) | `M15_CONNECT_OMNICHANNEL_LAB=false` | laboratório 08-B fora |

Sem reinício possível: parar a API (`systemctl stop soprolife-m15-api`) — o
proxy responde erro e a Meta reentrega depois; nenhuma mensagem sai.

Do lado da Meta (HUMANO, só se o canal real estiver ativo): seguir o rollback
da etapa em `CONNECT_CLOUD_ATIVACAO.md`; na coexistência, o procedimento próprio
de `WHATSAPP_COEXISTENCE_ACTIVATION.md`. Não apagar o app nem o número.

Depois de qualquer D: registrar hora, motivo, quem decidiu e o estado das filas
(`python -m app.connect.monitor --json`, só agregados).

## Limites conhecidos

- Envio já no transporte sai; mudanças esperam até ~15 s e valem para o próximo
  envio (SECURITY-01).
- Status de webhook durante o transporte é estacionado e reaplicado ao gravar o
  envio; em envio incerto, só quando a reconciliação achar o envio
  (INTEGRATION-04).
- Monitoramento é só por pull (timer + journal + API); não há envio de alerta
  externo (e-mail, chat) nesta fase.
