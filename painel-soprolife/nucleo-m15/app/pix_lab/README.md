# Pix Lab

Laboratório local com provedor simulado. O QR codifica o texto `PIX-LAB-NOT-PAYABLE` e exibe a marca “TESTE - NAO PAGAVEL”. A chamada ao webhook e a consulta ao provedor ocorrem dentro do processo.

`SyntheticFinancialLedger` cria uma base SQLite privada em memória com o modelo canônico `FinancialEntry` e carrega apenas receitas sintéticas. Cada baixa condicional atualiza a receita existente com `Recebido`, `Pix` e a data de recebimento no fuso de São Paulo. O adaptador resolve o tenant pela associação definida nas fixtures. A porta financeira é `FinancialLedger`.

O fluxo recebe o identificador de um aprovador sintético e vincula a aprovação ao valor, tenant e receita na chave idempotente. Timeout após aceite deixa a cobrança `uncertain` e a conciliação consulta o mesmo txid. A baixa exige HMAC de teste, correspondência de conta, txid, moeda, valor exato, validade e confirmação no provedor simulado. A deduplicação cobre o ID do evento e o ID de liquidação.

O estado e as travas são por processo. Persistência transacional de cobrança e inbox, autorização humana no painel, outbox e pagamento parcial ficam para as etapas seguintes.
