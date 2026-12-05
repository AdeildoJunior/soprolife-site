# CONNECT-07-A · CRM e automação comercial · 27/11/2026

Base `40f9c0a`. Branch local `codex/connect-07-a`, na worktree `connect-commercial`. O código fica em `app/connect/commercial_lab/`. A aplicação comercial é um processo local opcional e compartilha o PostgreSQL descartável do laboratório 08-B. O commit contém somente arquivos novos. A Soprana e os arquivos existentes mantiveram o conteúdo da base.

## Operações

- O operador assume a conversa na caixa. A aplicação comercial usa a sugestão de identidade do Connect ou pesquisa o diretório por nome ou código. O operador confirma uma pessoa existente e sintética. Na EEGLife, a pessoa precisa ter vínculo ativo.
- A oportunidade usa `leads` e `funnel_events`. Um lead novo usa o instante da primeira entrada no Connect. Na SoproLife, o operador também pode vincular um lead aberto do mesmo paciente e canal. Os estados aguardando retorno e perdido usam as transições do funil. A primeira resposta vem do aceite persistido no outbox.
- Agendar, remarcar e cancelar usam `spirometry_exams` na SoproLife e `eeg_exams` na EEGLife. O reagendamento e o cancelamento operam sobre a reserva original. A primeira marca mantém a granularidade por dia e a segunda preserva data e hora. O escopo de agenda cobre exames de espirometria e EEG.
- O agendamento cria um lembrete na estrutura canônica de follow-up. A remarcação atualiza o lembrete pendente e o cancelamento o encerra. A fila de leads aponta recuperações elegíveis aos operadores atribuídos. O intervalo usado no laboratório é de duas horas no Direct e no WhatsApp e dez minutos no chat. O CRM aceita uma tarefa de recuperação por oportunidade e follow-up com data indicada pelo operador.
- A aprovação humana usa uma versão da prévia vinculada à conversa, ao operador, à tarefa e à etapa do atendimento. Cada aprovação reconfere opt-out, bloqueio, janela, consentimento e sessão quando aplicável. O WhatsApp exige consentimento concedido na marca. Direct exige entrada recente para atendimento e chat exige sessão aceita e ativa. O texto é institucional e transacional.
- O aceite no adaptador simulado, a interação do CRM e a conclusão da tarefa são atômicos. As chaves de comando têm escopo de conversa e rejeitam reuso com outro conteúdo. As duas tabelas adicionais guardam somente vínculos e recibos.
- As métricas reutilizam os cálculos do funil para a coorte de primeiro contato. A consulta filtra marca e agrupa por canal, unidade pretendida e unidade parceira. Os denominadores incluem as oportunidades vinculadas ao Connect. A métrica de realização de EEG lê o exame canônico.

## Escopo operacional do laboratório

A API local é acionada por requisições explícitas de operadores. A revisão de cada mensagem faz parte desse fluxo e a API entrega as conversões por marca aos gestores. A 07-A não introduz disparo periódico, marketing, cadastro automático de pessoas ou reconhecimento automático de marca em leads legados da EEGLife. A aplicação comercial e a caixa podem ser executadas em portas independentes. O README do módulo documenta configuração, instalação do esquema e contratos.

## Evidência local

| Ensaio | Resultado |
|---|---|
| Regressão | 154 testes passaram com PostgreSQL 16 disponível. O conjunto inclui a 07-A, Connect, omnicanal, outbox, funil, follow-ups e fluxos EEG. |
| Identidade e CRM | Busca por nome no Direct, sugestão no WhatsApp, confirmação manual, recusa de abrir lead sem confirmação e reutilização do mesmo lead canônico. |
| Agenda e unidade | Agendamento, remarcação e cancelamento na mesma reserva nas duas marcas. Modalidade de EEG inválida recusada. Lembrete atualizado e encerrado com a reserva. |
| Concorrência | Duas requisições concorrentes para abrir lead e duas para aprovar recuperação tiveram um efeito por chave. A chave repetida com conteúdo diferente recebeu conflito. |
| Aprovação e rollback | Prova incorreta, revogação posterior à revisão, sessão encerrada e janela vencida impediram o aceite. Falha injetada após o aceite reverteu o outbox e manteve a tarefa pendente. A mesma chave pôde ser repetida após a falha. |
| Segmentação | A permissão, o tenant da conversa e as métricas foram verificados para SoproLife e EEGLife. |
| Inicialização | PostgreSQL 16 exclusivo na porta de loopback 34597. O processo da API subiu na porta de loopback 32897 e respondeu 401 à solicitação anônima. |

O PostgreSQL foi usado com registros sintéticos. Os testes de integração exercitaram a API da caixa 08-B e a aplicação comercial sobre o mesmo banco de laboratório. As ações de canal foram simuladas. Nenhum envio real, push ou deploy foi realizado.
