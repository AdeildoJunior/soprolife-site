# Pix Lab

Laboratório somente em memória para exercitar a fronteira de uma futura integração Pix. Não é instalado no app, não tem router, banco, cliente HTTP nem transporte para PSP. `SimulatedPixProvider` devolve texto `PIX-LAB-NOT-PAYABLE` codificado em um QR válido de teste (byte mode) e marcado “TESTE - NAO PAGAVEL”; o payload não é um BR Code Pix e não pode iniciar pagamento.

`FinancialLedger` é a porta para o lançamento financeiro canônico (ID, tenant, valor e baixa idempotente). `SyntheticFinancialLedger` existe somente para fixtures; qualquer referência de entrada, operador, txid, evento e end-to-end precisa do prefixo `lab_`. Integração com `FinancialEntry` real, persistência, tarifas e cobrança pagável ficam fora deste módulo.

O fluxo exige aprovação sintética, um lançamento pendente, tenant/valor iguais, chave idempotente e ausência de outra cobrança ativa. Timeout após aceite deixa a cobrança `uncertain`; `reconcile()` consulta apenas o provedor simulado. Webhook usa HMAC de teste, dedupe por evento e end-to-end e só baixa a porta financeira fake após verificar conta, txid, BRL e valor exato.
