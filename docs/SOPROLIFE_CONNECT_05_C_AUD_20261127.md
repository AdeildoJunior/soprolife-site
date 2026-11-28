# Revisão independente da CONNECT-05-C · 27/11/2026

Objeto 01d141b. Confrontei os sete critérios do parecer 05-AUD com os caminhos de gravação, decisão e despacho e executei test_soprana_security_05c.py. O módulo Soprana não recebeu alterações nesta revisão.

| Achado | Parecer e evidência |
|---|---|
| Dados individuais | Parcial. O painel abre em branco, a listagem restringe o conteúdo e a decisão apaga os campos. Em learning.guard_personal/guard_conversation o reconhecimento de nomes depende de marcadores, capitalização e trechos coincidentes. Uma narrativa manual inédita ainda pode chegar à proposta pendente. |
| Aprovação médica | Parcial. requires_medical exige médico para FAQ e demais categorias livres. Nas quatro categorias operacionais, título e corpo continuam como texto livre e o encaminhamento ainda depende do vocabulário. Restringir esses campos a construções estruturadas ou encaminhá-los para revisão médica. |
| Fato entre sugestão e envio | A fila conserva as referências e _knowledge_block reconfere na aprovação e na reivindicação de cada tentativa. A mudança cancela a entrega. A conferência antecede o transporte, que ocorre fora da transação. |
| Vigência | Learning.review copia os dois extremos e requer renew_until explícito para a base vencida. Há casos de início futuro e renovação na suíte. |
| Versão divergente | A criação exige a versão publicada indicada e a decisão compara base_version. Pendência: a decisão usa published or versions[-1]. Se a publicação for arquivada sem substituta, a mesma versão pode satisfazer a comparação. A trava observada é na proposta. Validar também a concorrência com publicação e arquivamento. |
| Unidades entre marcas | FactBook usa autorização explícita de unidade por marca. A suíte cobre listagem, vínculo e renderização, além do papel administrativo. |
| Nota de alteração | A justificativa é escolha fechada. Os testes verificam rejeição de metadados livres e gravação dos rótulos permitidos. |

A primeira execução em SQLite teve 29 aprovações e 11 parametrizações PostgreSQL omitidas. Os testes de regressão usam dados fictícios e não demonstram que toda narrativa pessoal ou clínica será detectada. Manter o escopo simulado.
Na repetição com PostgreSQL 16 exclusivo em loopback, as 40 parametrizações passaram.
