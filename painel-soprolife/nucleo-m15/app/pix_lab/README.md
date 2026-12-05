# Pix Lab

## Variante em memória (CONNECT-09-B)

Laboratório local com provedor simulado. O QR codifica o texto `PIX-LAB-NOT-PAYABLE` e exibe a marca “TESTE - NAO PAGAVEL”. A chamada ao webhook e a consulta ao provedor ocorrem dentro do processo.

`SyntheticFinancialLedger` cria uma base SQLite privada em memória com o modelo canônico `FinancialEntry` e carrega apenas receitas sintéticas. Cada baixa condicional atualiza a receita existente com `Recebido`, `Pix` e a data de recebimento no fuso de São Paulo. O adaptador resolve o tenant pela associação definida nas fixtures. A porta financeira é `FinancialLedger`.

O fluxo recebe o identificador de um aprovador sintético e vincula a aprovação ao valor, tenant e receita na chave idempotente. Timeout após aceite deixa a cobrança `uncertain` e a conciliação consulta o mesmo txid. A baixa exige HMAC de teste, correspondência de conta, txid, moeda, valor exato, validade e confirmação no provedor simulado. A deduplicação cobre o ID do evento e o ID de liquidação.

Use esta variante em testes unitários. Seu estado e suas travas são por processo.

## PostgreSQL descartável (CONNECT-09-C)

Use um PostgreSQL 16 dedicado em loopback, com porta e credenciais próprias
do laboratório e base vazia chamada `pix_lab_*`. O teste aplica as migrações
canônicas, instala `schema.sql` separadamente e semeia receitas `lab_fin_*`.
Configure `M15_PIX_LAB_POSTGRES_URL` com o DSN desse banco e, a partir de
`nucleo-m15`, execute:

```sh
python -m pytest -q tests/test_pix_lab.py tests/test_pix_lab_postgres.py
```

Para uso local, instancie `LabDatabase`, execute `install()` depois das
migrações canônicas e associe as receitas sintéticas às marcas em
`pix_lab_finance_scope`. Passe uma chave HMAC de laboratório e operadores
sintéticos à fábrica `http.create_lab_app`. A API roda de forma independente.

1. O operador de preparação envia `POST /charges` com receita, valor, destino
   `lab_recipient_*` e chave `lab_idem_*`. A resposta inclui o snapshot.
2. Outro operador da mesma marca confere os dados e envia
   `POST /charges/{id}/approve` com o snapshot. A emissão entra no outbox.
3. `issue_once()` e `notify_once()` consomem o outbox. A emissão usa lease e
   mantém o txid em tentativas posteriores. A notificação gera um recibo
   interno simulado. `GET /charges/{id}` exibe o QR de laboratório enquanto ativo.
4. O PSP simulado grava os próprios eventos em uma transação separada.
   `POST /webhook` registra o evento autenticado e devolve 202 após commit.
   `process_inbox()` consome o inbox. O aprovador pode acionar
   `POST /charges/{id}/reconcile` para comparar com o histórico do PSP.
5. A receita só recebe baixa automática quando a primeira liquidação confirmada
   iguala o valor aprovado e ocorreu dentro da validade. O instante usado é o
   do pagamento, de modo que o atraso na entrega do webhook não invalida um
   pagamento tempestivo. Divergências ficam no histórico de liquidações para
   revisão. A política do laboratório reserva uma única cobrança por receita.

O PSP e a aplicação compartilham a base descartável com commits separados.
Os workers são invocados explicitamente no laboratório. Filas, aprovações,
webhooks e baixas operacionais ficam restritos à API e ao banco de laboratório.

## Painel operacional e workers (CONNECT-INTEGRATION-03)

O Núcleo expõe o laboratório em `/connect/pix-lab/*` com o RBAC do painel
(operacional prepara, gestor aprova e decide exceções, admin controla workers)
quando `M15_CONNECT_ENABLED=true`, `M15_CONNECT_PIX_LAB=true`,
`M15_PIX_LAB_DATABASE_URL` (banco `pix_lab_*` em loopback) e
`M15_PIX_LAB_SIGNING_KEY` (≥ 32 bytes) estão definidos, fora de prod. Exceções
e decisões estão em `operations.py`; workers controlados em `workers.py` e na
CLI `python -m app.pix_lab.worker --once|--loop` (`M15_PIX_LAB_WORKERS=true`).
Semente da demonstração: `scripts/pix_lab_seed_sintetico.py`.
