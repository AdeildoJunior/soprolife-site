# Soprana — autonomia restrita em simulação

A autonomia começa desligada. O laboratório requer `M15_CONNECT_SOPRANA_AUTONOMY=true`, Connect em `dev`, PostgreSQL descartável, fonte `published`, outbox ativo com polling de até cinco segundos, etapa e transporte `simulated` e callbacks externos desativados. Direct e webchat usam o laboratório omnicanal de sempre. O receptor legado e os portões da Meta seguem com os contratos vigentes.

## Política

Em `/api/v1/connect/autonomy/policy/{whatsapp|instagram|webchat}?tenant=...`, o GET e o PATCH usam papel admin e a regra de marca do Connect. O PATCH substitui a política inteira e exige `expected_revision` da leitura anterior. Para criar uma política nova, use `expected_revision: null`. Revisão conflitante retorna 409. Exemplo de preparação assistida com dados sintéticos:

```json
{
  "expected_revision": null,
  "paused": false,
  "schedule": {
    "seg": [{"opens": "08:00", "closes": "18:00"}]
  },
  "closed_dates": [],
  "max_per_minute": 5,
  "rules": {
    "saudacao": {"mode": "assistido", "article": "saudacao-aprovada"},
    "fora_expediente": {"mode": "assistido", "article": "fora-expediente"},
    "urgencia": {"mode": "automatico_restrito"}
  }
}
```

Uma regra ausente equivale a `desligado`. `assistido` cria rascunho revisável. `automatico_restrito` coloca no outbox somente uma resposta literal autorizada. A grade local usa `America/Sao_Paulo`, fim de intervalo exclusivo e datas fechadas explícitas. Cada marca e canal tem uma política independente. O horário da política dirige o atendimento e é separado dos fatos de expediente publicados para consulta.

## Intenções e saídas

| Intenção | Saída autorizada |
|---|---|
| Saudação e serviços | Saudação institucional padronizada e catálogo de serviços em formato fechado, ambos publicados. |
| Unidades, horários e preços | Artigo da categoria correspondente e fatos canônicos publicados, vigentes e vinculados à marca. No automático, o corpo segue o padrão operacional existente. A tabela de preços pode ser exibida. Cotação pessoal, modalidade ou unidade ambígua seguem para humano. |
| Preparo | Artigo publicado da marca e do exame com aprovação médica. Automático só para o texto logístico fixo de `PREP` em `app/connect/autonomy.py`. Outro preparo publicado pode entrar no modo assistido. Caso individual segue para a equipe. |
| Identificação e comercial | Mensagem fixa publicada que pode pedir apenas o serviço procurado. O contato entra na fila humana usando o canal atual. |
| Transferência e fora do expediente | Aviso institucional publicado, com a conversa na fila. A regra de fora do expediente é independente. |
| Urgência | Orientação fixa para acionar o SAMU 192 em emergência e procurar ajuda sem esperar o canal. A conversa ganha prioridade e segue para a fila humana. [Ministério da Saúde](https://www.gov.br/saude/pt-br/composicao/saes/samu-192) |

A classificação automática usa frases completas de um repertório fechado. Preparo personalizado, sintomas fora da orientação de urgência, mídia, instruções suspeitas, agenda, dados de cadastro e ações financeiras seguem pelo fluxo humano com as permissões vigentes. O usuário já atendido por uma pessoa continua com essa pessoa. A automação usa a mensagem como sinal de intenção e sempre obtém a resposta do artigo publicado, dos fatos vinculados ou da mensagem fixa de segurança. Para publicar os avisos fixos de simulação, usar os textos de `FIXED` e o fluxo editorial existente, com categoria `faq`. A Soprana jamais solicita CPF, confirma por inferência, cria cadastro ou baixa financeira.

## Limites, desligamento e evidências

- O outbox conhece a origem `soprana`, sem atribuição humana fictícia. Configuração, conversa, consentimento, janela do canal e publicação são reconferidos antes de transportar. A autorização contém referências técnicas, com revisão da política e das fontes. Texto fica cifrado no repositório canônico. O portão editorial impede saída de versão arquivada, vencida ou trocada durante a autorização.
- A mesma intenção gera no máximo uma saída por conversa em 24 h. Para o fluxo administrativo, há intervalo de um minuto e teto de três itens por hora por conversa. O teto distribuído é por marca/canal e há reserva de urgência separada, limitada a cinco por minuto e ao teto configurado. A urgência tem prioridade no despachante. Autorizações de urgência vencem em 30 s e as demais em dois minutos.
- Pausa de emergência em `POST /api/v1/connect/autonomy/policy/{canal}/pause?tenant=...`. O ACK confirma a gravação da pausa e invalida autorizações anteriores, inclusive após reativar a política. A confirmação da pausa pode aguardar um transporte já em curso. Se falhar, aplicar o portão do canal ou desligar o Connect pelo runbook vigente. Atendimento humano permanece disponível na pausa restrita da Soprana.
- `GET /api/v1/connect/autonomy/metrics?tenant=...` exige gestor e a regra de marca. Mostra agregados de 30 dias por canal, incluindo rascunhos, enfileiramentos, transferências, supressões e estados do outbox. Resolução só conta após reconhecimento explícito do contato depois de uma resposta administrativa enviada, sem transferência pendente.
- Alembic `c291129auto` é aditiva. O downgrade recusa apagar políticas ou autorizações persistidas. Para rollback da aplicação, desligar Connect e despachante antes de voltar ao binário anterior, preservar schema, recibos e trilha e deixar o HOTFIX-413 no bundle.
