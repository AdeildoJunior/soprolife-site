# FISCAL-NFSE-VISUAL-DEPLOY — 04/12/2026

**Resultado.** Visualização HTML informativa em produção em `6103878ce5ca6927c2dd37ff2425cf4681b136ab`, confirmado na VPS e em `origin/painel-soprolife-v01`. Push e implantação por fast-forward, sem migração. DANFSe local desabilitado.

**Correção na janela.** O primeiro smoke de `e41bb09` mostrou que o proxy descartava o `no-store` da resposta JSON da prévia. Foi feito rollback de código para `a94db0b`. A correção `6103878` acrescentou os cabeçalhos privados ao GET exato e desativou o cache na chamada do navegador. A API e os dois proxies foram recarregados. O HOTFIX-413 passou na regressão, junto com os 64 testes do proxy e o quality gate.

**Smoke final.** Health, prévia e download HTTP 200 na API e nos proxies loopback e Tailnet. `no-store`, `nosniff` e auditoria conferidos. Acesso anônimo HTTP 401, perfil médico HTTP 403 e DANFSe local HTTP 503. Dois documentos foram conferidos nos três caminhos e os seis QRs decodificaram para a consulta oficial com as chaves esperadas. O pacote HTML, JavaScript e CSS da VPS conferiu byte a byte com a versão testada em Chromium e Firefox usando dados sintéticos.

**Acervo e backups.** Os 38 XMLs passaram na validação de chave, ambiente e SHA-256. Schema, registros fiscais e arquivos privados conferiram com a linha de base. Dump, bundle, proxy, configuração e arquivo fiscal verificados em `/opt/soprolife/backups/fiscal-nfse-visual-deploy-20261204T115302Z.8HbepZ`, incluindo o dump suplementar antes da correção. Diretórios 0700 e arquivos 0600. `check-access.sh` passou com dois avisos preexistentes.

**Operação.** Fila vazia, worker disponível e timer de backup ativo. Sem nova tentativa fiscal, emissão, cancelamento ou substituição. Connect ficou fora da implantação.
