# CONNECT-07-A · Laboratório comercial

O laboratório usa o mesmo PostgreSQL descartável do laboratório 08-B. A caixa existente recebe e atribui as conversas. A aplicação comercial fornece operações autenticadas sobre as conversas já atribuídas ao operador. As contas são as duas contas fictícias do Direct, os dois chats em domínios `.example` e os WhatsApps de simulação registrados no Connect.

## Inicialização local

1. Aponte `M15_DATABASE_URL` para um banco PostgreSQL descartável em loopback. Aplique `alembic upgrade head` e o SQL de `app/connect/omnichannel_lab/schema.sql` nesse banco.
2. Nesse mesmo banco, configure o laboratório 08-B com chaves sintéticas e uma chave independente para conteúdo. Use cadastros `seed_demo` com contato não discável que o Connect reconheça. Para EEGLife, vincule a pessoa à operação EEG pelos fluxos canônicos.
3. Exporte o mesmo endereço em `M15_COMMERCIAL_LAB_DATABASE_URL`. Execute `python -m app.connect.commercial_lab --install` para instalar as duas tabelas da integração. Use as mesmas chaves e configuração de autenticação dos dois serviços.
4. Execute `python -m app.connect.commercial_lab --port PORTA_LOCAL` com uma porta livre distinta da API da caixa. O servidor escuta em loopback. A própria caixa continua sendo o ponto de entrada e atribuição.

## API

Prefixo `/api/v1/connect/commercial/{tenant}`, com `soprolife` ou `eeglife`. Use o bearer de um operador da marca. A fila e os comandos usam o vínculo do operador com a conversa.

| Rota | Uso |
|---|---|
| `GET /leads` | Lista oportunidades abertas atribuídas ao operador e sinaliza elegibilidade para recuperação. A próxima página usa `next_offset`. |
| `GET /conversations/{cid}` | Consulta a pessoa confirmada, o lead, a reserva e as tarefas do CRM. |
| `POST /conversations/{cid}/patients/search` | Lista sugestões de identidade da conversa ou busca por nome/código, com termo no corpo. |
| `POST /conversations/{cid}/commands` | Executa um comando explícito com UUID em `key` e o nome em `action`. A mesma chave e o mesmo pedido devolvem o recibo anterior. |
| `GET /conversations/{cid}/review/{task_id}` | Retorna o texto institucional da tarefa elegível e o comprovante a ser usado na aprovação. |
| `GET /metrics?start=AAAA-MM-DD&end=AAAA-MM-DD` | Entrega ao gestor as conversões da coorte de primeiro contato. Agrupa por canal, unidade pretendida e unidade parceira dentro da marca solicitada. |

| Comando | Campos e efeito |
|---|---|
| `confirm` | `person_id`. Confirma um paciente sintético existente usando as regras do diretório e as sugestões de identidade do Connect. |
| `open_lead` | `unit` e, quando houver, `partner_id` e `partner_unit_id`. Registra o primeiro contato a partir da entrada canônica no Connect. Na SoproLife, `lead_id` pode selecionar um lead existente, aberto, do mesmo paciente e canal, disponível para vínculo. |
| `sync_reply` | Atualiza a primeira resposta a partir do primeiro aceite do outbox no período do lead. |
| `schedule` | `when` com fuso e, para EEG, `modality`. A espirometria usa a data local da agenda. O EEG conserva dia e horário. |
| `reschedule` e `cancel` | Reutilizam a reserva já vinculada. A remarcação usa `when`. O cancelamento admite `reason` do funil. |
| `waiting` e `lost` | Acompanham a oportunidade no funil. Aceitam `reason` do vocabulário existente. |
| `plan_recovery` | Cria uma tarefa canônica por oportunidade elegível. A espera é de duas horas no Direct e WhatsApp e dez minutos no chat, dentro da janela ativa. Uma nova entrada após a última resposta interrompe a recuperação planejada. |
| `plan_followup` | Usa `due` para criar a tarefa manual do CRM. |
| `approve` | Usa `task_id` e `review`. O aceite simulado do outbox, a interação e a conclusão do follow-up são gravados na mesma transação. |

O agendamento cria a tarefa de lembrete para a véspera, com vencimento mínimo no dia da operação. Remarcações atualizam o lembrete pendente e cancelamentos o encerram. As mensagens são exclusivamente transacionais e passam por revisão humana. O WhatsApp requer consentimento concedido na marca, o Direct requer entrada recente no atendimento e o chat requer uma sessão ativa com aceite. Opt-out, revogação, bloqueios cadastrais, parceiro responsável e contato de terceiro impedem a aprovação. A revisão e a aprovação conferem a janela e a etapa atual.

O escopo de agenda cobre espirometria e EEG. A agenda de espirometria trabalha por dia. A integração pode vincular um lead existente na SoproLife. Na EEGLife, a atribuição de marca dos novos leads fica no vínculo da integração. As métricas cobrem oportunidades vinculadas e contam somente aceites e desfechos persistidos.

Para repetir a verificação, execute `python -m pytest -q tests/test_connect_commercial_lab.py` com `M15_TEST_POSTGRES_URL` apontando ao servidor descartável de testes. A fixture cria um banco próprio.
