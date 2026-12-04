# FISCAL-NFSE-RELEASE

O [preflight vigente](FISCAL-NFSE-RELEASE-02.md) separa XML e DANFSe em
etapas independentes. O plano e o texto de aprovação abaixo são históricos.

Preflight de 04/12/2026 para a branch `codex/nfse-documentos`. A entrega anterior
é `9047413`. Este relatório acompanha o commit local de preparação do release.
A VPS foi consultada em leitura. Os ensaios de escrita usaram dados sintéticos.

## Versão produtiva e relógios

| Verificação | Evidência |
|---|---|
| Checkout da VPS e branch produtiva no Git remoto | `77c8a5f` em ambos |
| Schema ativo | `e231126msol`, alvo `3de261203nf1` |
| Alteração produtiva fora do checkout | Só o proxy do HOTFIX-413, SHA-256 `288aaee01c19c8ebc76e02d07ca76c0eb0b41befc5c2a1d4c925cac9f4a1536e` |
| API e fila | Health 200 e zero pedidos autorizados ou em execução no momento da consulta |
| Relógio da VPS | `America/Sao_Paulo`, NTP e sincronização ativos, `systemd-timesyncd` ativo, chrony inativo |
| Amostra NTP | Estrato 2, offset de −1,372 ms, distância da raiz de 3,936 ms, erro máximo do kernel de 0,2575 s |
| Backup diário | Serviço finalizado com sucesso às 02:00 BRT. Manifesto SHA-256 e catálogo `pg_restore --list` conferidos. Dump com modo 0600. |

No E0008 de 30/11, o `dhEmi` ficou **7,576976 s à frente do `dhProc` da
SEFIN**. O início e o fim do POST registrados pela VPS ficaram respectivamente
9,069707 e 9,286925 s à frente do `dhProc`. A chamada levou 217 ms. Nas
31 emissões autorizadas com os dois registros comparáveis, o `dhEmi`
precedeu o `dhProc` em 0,103 a 2,361 s. O `Date` de três respostas HTTP 403
da borda pública ficou cerca de 1 a 2,6 s atrás da VPS e tem resolução de
um segundo. O horário de processamento fiscal atual exigiria evidência
do backend. [Documentação de produção e Anexo I](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual) · [systemd-timesyncd](https://www.freedesktop.org/software/systemd/man/250/systemd-timesyncd.service.html)

A divergência temporal explica o E0008. A origem da divergência histórica
permanece indeterminada. Com o NTP atual saudável, a VPS ficou em leitura.
A candidata revalida a disciplina do relógio após assinar a DPS e recusa
timestamp futuro antes do socket de emissão. A data de emissão continua
expressa no instante observado, em horário de São Paulo. A mudança trata
perda de sincronização local detectável. Se houver outro E0008, conservar
`dhEmi`, intervalo observado do POST, `dhProc` e os dados NTP do mesmo horário
para comparar os relógios antes de intervir.

## Fontes e DANFSe

A NT 008/2026 v1.02 usa Arial, Arial Bold e Microsoft Sans Serif no DANFSe
normal. Os três TTFs com licença para uso no Linux do servidor seguem
pendentes de fornecimento. As fontes estavam ausentes dos diretórios
locais consultados. A API exige o diretório privado
`M15_NFSE_DANFSE_FONTS_DIR` e as faces `ArialMT`, `Arial-BoldMT` e
`MicrosoftSansSerif`. Solicitar ao titular a licença que cubra o uso no
servidor e a incorporação nos PDFs. O nome da face e os metadados do TTF
são validações técnicas. A comprovação da licença fica fora do Git.
[NT 008 v1.02](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/rtc/nt-008-se-cgnfse-danfse-20260714-v1-02.pdf) · [Licenciamento e incorporação de fontes da Microsoft](https://learn.microsoft.com/en-us/typography/fonts/font-faq) · [Microsoft Sans Serif](https://learn.microsoft.com/en-us/typography/font-list/microsoft-sans-serif)

A bancada visual confirmou A4 em uma página e leu o QR da amostra
rasterizada com fontes de teste. A validação final com as faces exigidas
está preparada em `tests/visual/nfse_danfse_release.py`. Ela gera duas
amostras sintéticas privadas, confere as fontes incorporadas e verifica
o destino do QR e a marca d'água. Execute no Núcleo M15 quando receber os arquivos.

```bash
umask 077
out="$(mktemp -d)"
python tests/visual/nfse_danfse_release.py --fonts-dir '<DIRETORIO_PRIVADO_COM_TTFS_LICENCIADOS>' --output-dir "$out"
pdffonts "$out/danfse-sintetico.pdf"
pdffonts "$out/danfse-sintetico-cancelado.pdf"
pdftoppm -f 1 -l 1 -r 220 -png -singlefile "$out/danfse-sintetico.pdf" "$out/danfse-qr"
```

Conferir visualmente as amostras e ler o QR rasterizado. Seu endereço
deve apontar para a consulta pública nacional com a chave sintética.
O diretório final da VPS pode ser `root:soprolife` 0750, com
`arial.ttf`, `arialbd.ttf` e `micross.ttf` em 0640. Conferir leitura
pelo usuário da API na janela aprovada.

## XML histórico e novas autorizações

- Dos **38 documentos**, **31 XMLs** estão íntegros na raiz privada da VPS.
  O inventário conferiu hash, tamanho, chave e ambiente. O comando
  `scripts/nfse_archive_legacy_xml.py` faz plano sem escrita por padrão.
  Após aprovação, `--apply --actor-id <UUID_ADMIN>` arquiva os originais
  com a auditoria do administrador. O processo precisa de acesso à raiz
  de artefatos e PostgreSQL explícito. Cada documento usa sua própria
  transação, e uma reaplicação reconhece o XML já arquivado.
- Das **sete indisponíveis na VPS**, uma tem cópia local no acervo legado
  M65, fora do Git. Tamanho, SHA-256, chave e ambiente conferem com a
  evidência fiscal da VPS. A transferência aprovada deve restaurar só
  esse arquivo no caminho indexado, com dono do worker, diretórios 0700
  e arquivo 0600. Se o destino reaparecer, conferir o hash antes de
  qualquer cópia. Repetir o inventário para arquivá-lo. As outras **seis**
  são notas importadas sem índice de XML. Para elas, usar
  **Fiscal → Documentos NFS-e → Consultar SEFIN (GET)**, uma chave por
  pedido. Conferir o XML e os contadores do worker. Um retorno inconclusivo
  mantém o pedido no diagnóstico.
- Novas autorizações gravam o XML original em gzip e seu SHA-256.
  Quando o primeiro arquivamento falha, o worker tenta de novo com os
  exatos bytes da resposta já sincronizada em disco e confere hash e
  chave. Se a falha persistir, a autorização é preservada junto com a
  resposta privada e o pedido sinaliza `issued_xml_pending`. A recuperação
  usa a trilha existente de consulta. O worker mantém o limite de um
  POST por emissão e zero POST em pedidos de consulta.

Na janela aprovada, executar no Núcleo M15, com o usuário que lê a raiz
privada fiscal e a conexão PostgreSQL do painel carregada no ambiente.

```bash
python scripts/nfse_archive_legacy_xml.py
python scripts/nfse_archive_legacy_xml.py --apply --actor-id '<UUID_ADMIN>'
python scripts/nfse_archive_legacy_xml.py
```

A opção `--list-pending` inclui UUIDs técnicos dos casos para acompanhamento.
Usar somente em relatório de acesso restrito.

## Ensaio de backup, restore, migration e rollback

- PostgreSQL 16 descartável com **38 registros sintéticos**, 31 arquivos
  disponíveis, um original ausente e seis registros sem XML. Backup
  `pg_dump -Fc` e tar de artefatos com SHA-256. Restore do banco e dos
  arquivos em destinos separados.
- Upgrade de `e231126msol` a `3de261203nf1`, downgrade e novo upgrade
  antes da guarda. `alembic check` sem drift. Primeiro plano encontrou
  31 prontos e sete pendentes. Primeiro apply gravou 31. A reaplicação
  reconheceu os 31 e gravou zero duplicatas. O restore pós-migração
  conferiu os 31 hashes. A restituição sintética do arquivo ausente elevou
  o total recuperável local para 32, com seis consultas pendentes.
- XMLs e backups em 0600. Diretório privado em 0700. Um processo com
  usuário sem acesso foi recusado no ensaio. No PostgreSQL, a guarda em
  gzip dispensa compartilhar o diretório privado com a API.
- Após gravar evidência, o downgrade do schema foi recusado. O código
  anterior com HOTFIX-413 (`c077603`) iniciou com health 200 sobre o
  schema novo restaurado. Os 38 documentos e os 31 XMLs compactados
  permaneceram no banco. O proxy de rollback tem o mesmo SHA-256 do proxy
  produtivo. O rollback operacional usa código anterior aprovado com
  o schema preservado e fila de consultas drenada.
- Passaram **81 testes fiscais** da regressão de release e **63 testes
  do proxy**, incluindo o HOTFIX-413. `check-access.sh` retornou 0.
  Os testes sintéticos conferiram nova tentativa de guarda a partir da
  resposta íntegra, falha persistente sinalizada, perda de NTP após
  assinar, RBAC, integridade e reconciliação somente por GET. O ensaio de
  guarda e restore criou zero pedidos fiscais.

## Decisão e autorização de implantação

**Preflight condicionado às fontes licenciadas e à conferência final do
DANFSe.** Com esses itens concluídos, aprovar explicitamente a revisão
candidata e a janela. Reconferir nessa janela o HEAD, o proxy efetivo e
as mudanças produtivas surgidas desde esta consulta.

Texto copiável para aprovação depois dos itens pendentes

> Autorizo o push da revisão `<COMMIT_RELEASE>` e a implantação fiscal
> na janela `<JANELA>`, após validação das fontes licenciadas, do DANFSe
> e do QR. Autorizo o backup privado do banco e dos artefatos, a migração
> `3de261203nf1`, a instalação das fontes e a atualização do painel
> preservando o HOTFIX-413 e alterações produtivas posteriores.
> Autorizo arquivar os XMLs íntegros, transferir o original M65 conferido
> e usar somente GET para as seis notas importadas ainda sem XML.
> Emissão, cancelamento, substituição de notas reais e integração com
> Connect ficam fora desta janela.

Depois da aprovação, drenar a fila, conferir backup manual e cópia privada
do proxy e dos artefatos e aplicar a migração antes de iniciar a candidata.
Validar health, proxy e RBAC. Executar primeiro o plano de guarda, depois
o arquivamento autorizado. Pilotar uma consulta por chave e conferir zero
POST, hash e trilha antes de avançar para as demais. Manter o rollback de
código disponível com a evidência no banco.
