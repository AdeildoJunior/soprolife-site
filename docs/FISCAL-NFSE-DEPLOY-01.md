# FISCAL-NFSE-DEPLOY-01 — 04/12/2026

**Resultado.** Etapa XML implantada por fast-forward em `painel-soprolife-v01`, da base `77c8a5f` ao commit `a94db0b6372f9fc36d18d04d3c68bf5d23aefa0e`. HEAD da VPS e do remoto conferidos. Migração `e231126msol` → `3de261203nf1` aplicada. HOTFIX-413 incorporado e cópia do proxy anterior preservada.

**Acervo.** 38 de 38 notas emitidas com XML íntegro. Foram arquivados 31 originais da VPS e a cópia M65 verificada. As seis notas restantes foram recuperadas por chave com um GET por nota e zero POST na SEFIN. O total é de 350.736 bytes originais e 200.232 bytes em gzip, antes dos custos de banco e backup. Chave, ambiente, tamanho e SHA-256 foram conferidos nos 38 XMLs.

**Smoke.** API e proxy entregaram prévia e download com HTTP 200, SHA-256 idêntico, cabeçalhos privados e auditoria. Sem sessão, HTTP 401. Perfil médico, HTTP 403. DANFSe local, HTTP 503. Em Chrome com dados sintéticos e o mesmo JavaScript da VPS, a prévia exibiu texto, o download funcionou e o botão PDF ficou oculto. `check-access.sh` passou com dois avisos preexistentes da heurística de token do proxy.

**Backups.** Dumps pré-deploy e pós-recuperação, artefatos fiscais, bundle Git, proxy e configuração privada verificados no diretório `/opt/soprolife/backups/fiscal-nfse-deploy-01-20261204T112023Z.jDVKc0`. SHA-256, catálogo e leitura integral dos dumps conferidos. Diretórios 0700 e arquivos 0600. Timer diário ativo. Rollback preparado com `c077603`, preservando schema e evidências. A implantação terminou sem rollback.

**Operação.** Pedidos pelo painel ficaram suspensos durante os testes. API e proxy voltaram a responder HTTP 200, o path original do worker foi reativado e a fila final estava vazia. O proxy seguiu em execução com o HOTFIX-413. A nova regra de encaminhamento do DANFSe no checkout será carregada com o reinício planejado para a etapa PDF, após validação das fontes e do QR. Durante a janela houve zero emissão, cancelamento ou substituição de notas reais. Connect ficou fora da implantação.
