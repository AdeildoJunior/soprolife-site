---
name: soprolife-nfse-documentos
description: Manter a guarda, visualização, recuperação histórica, DANFSe e conciliação de NFS-e no Fiscal do SoproLife.
---

# Documentos da NFS-e

## Relatórios

- Salve o relatório de cada entrega fiscal em `~/Documentos/Relatorios-IA/`.
  Mantenha na raiz a versão vigente da missão e arquive versões anteriores
  em `~/Documentos/Relatorios-IA/Arquivados/`, com nome datado e sem
  sobrescrever arquivos existentes. Preserve referências históricas do Git.
- Exiba o relatório integral na conversa somente quando o usuário informar
  que está pelo celular. No computador, responda apenas com o caminho salvo.

## Operação

- Consulte o [MASTER](../../../docs/SOPROLIFE_MASTER_CONTEXT.md), a revisão de
  produção e o proxy em serviço. Preserve o HOTFIX-413 ao preparar uma candidata.
- `FiscalArtifact(kind='nfse_xml')` é a evidência do XML recebido da SEFIN.
  `xml_gzip` guarda os bytes originais compactados e `sha256` e `size_bytes`
  descrevem os bytes descompactados. O índice parcial admite uma guarda
  compactada por documento. Leia o arquivo privado legado pelo worker e
  compare hash e chave antes de gravar o original no banco. A linha e o arquivo
  legados são evidência histórica.
- Use `scripts/nfse_archive_legacy_xml.py` para o inventário de arquivos
  indexados. O plano é leitura. O apply é auditado, exige administrador ativo
  e guarda apenas os XMLs que conferem com a evidência. O inventário diferencia
  ausência de índice, arquivo indisponível e divergência de conteúdo.
- Em E0008, compare `dhEmi`, `dhProc` e o intervalo local da chamada antes de
  atribuir a diferença ao host. O `Date` da borda HTTP é uma referência
  separada. Verifique `timedatectl` e o serviço NTP ativo. Preserve a guarda
  que revalida sincronismo após assinar e antes de abrir o socket.
- O Fiscal localiza pela chave vinculada ao documento. Uma nota externa
  sem vínculo passa pela importação fiscal existente. A consulta autorizada
  usa o worker M66, no máximo dois GETs, e o A1 do systemd. Consulta de
  chave conhecida dispensa montar uma DPS ou alocar número. Um GET sem
  evidência suficiente deixa o resultado da consulta inconclusivo.
- A pesquisa de notas arquivadas usa POST local com resposta `private, no-store`.
  Combine número, chave, paciente vinculado e período de emissão do XML.
  Respeite a segregação de EEG, paginação e auditoria só da contagem.
- Registre somente estados fechados observados no portal. Separe a rejeição de
  uma DPS da manifestação posterior vinculada a uma NFS-e autorizada. Para
  conferir o evento informado, valide chave, ambiente, tipo e sequência no
  retorno autenticado da SEFIN. Registre código e SHA-256 na trilha fiscal.
- A prévia HTML usa `GET /fiscal/documentos/{id}/visualizacao` e exige XML
  compactado verificado e perfil gestor/admin. Preserve a máscara de CPF,
  a renderização como texto e a trilha `fiscal.nfse_visual_viewed`.
  Confirme `private, no-store` e `nosniff` na API e nos dois proxies, com
  teste do GET exato. Decodifique o QR da amostra e compare seu destino
  com a consulta oficial. Use dados sintéticos para validar a interface.
- Mantenha `M15_NFSE_DANFSE_ENABLED=false` na etapa XML. A API informa a
  configuração no status, bloqueia a rota de geração e a entrega de antigos
  PDFs locais. O painel oculta o botão DANFSe e mantém as ações de XML e
  o link para a Consulta Pública. Emissão, consulta e guarda independem das fontes.
- A pesquisa fiscal pode ser liberada com a mesma flag em `false`, mesmo
  sem fontes configuradas. Confirme no preflight que API e proxies entregam
  pesquisa e HTML com `no-store`, que o XML preserva o SHA-256 e que as
  rotas de PDF retornam 503 ao perfil autorizado. Valide perfil sem acesso
  e HOTFIX-413. A obtenção manual de DANFSe permanece no Portal Nacional.
- Antes de publicar a pesquisa, confira via SSH o HEAD em serviço, o diff
  do proxy, a fila e o acervo, e verifique o backup privado da janela. Se
  o Tailnet exigir reautenticação, aguarde a confirmação de acesso. O health
  do painel confirma a resposta da API e do banco, enquanto as verificações
  de implantação dependem da sessão SSH.
- Habilite o DANFSe local em etapa aprovada separadamente, com licença das
  três faces para instalação no ambiente de execução e incorporação no PDF.
  Confira as permissões de incorporação e subsetting dos TTFs licenciados.
  O renderizador `nt008-1.02-r1` aceita `fsType` 0 ou 8 neste fluxo, que
  gera PDF comum com subconjuntos. A licença de implantação é requisito separado.
  O DANFSe é gerado em memória com o leiaute da NT 008/2026 v1.02 e os
  campos do XML conferido. Consulte as atualizações oficiais para acompanhar
  o modelo normal e as operações que exigem modelo especial. A API usa
  `M15_NFSE_DANFSE_FONTS_DIR` (`arial.ttf`, `arialbd.ttf`, `micross.ttf`).
  Use `tests/visual/nfse_danfse_release.py` para conferir incorporação das
  três faces, página A4, link e marca d'água. Confira a leitura do QR da
  página renderizada com as fontes finais. Confirme que o proxy carregou
  a regra do GET exato do DANFSe antes de habilitar o botão.
- `nfse_danfse.generate` consome nota já autorizada pelo chamador e devolve
  bytes em memória e SHA-256 de origem. Preserve a versão nos metadados e
  auditoria. No painel, a aba fornece a impressão nativa e o blob é revogado
  no fechamento, fim da sessão ou após 15 minutos. Mantenha o envio pelo
  Connect separado e condicionado a autorização explícita, conforme
  [FISCAL-NFSE-DANFSE-FINAL](../../../docs/FISCAL-NFSE-DANFSE-FINAL.md).
- Rode a regressão fiscal, o proxy e a migração em PostgreSQL descartável.
  Use dados e retornos sintéticos. A proposta de implantação inclui dump e
  restauração testada do PostgreSQL, cópia privada de artefatos anteriores,
  verificação do proxy e consulta histórica observada com zero POST.
- Em recuperação coordenada na VPS, pause o path do worker após drenar a
  fila e retire o spool da configuração efetiva da API durante a janela.
  Autorize uma consulta `reconcile` por vez. Inicie o worker somente com a
  campainha do pedido verificado. Confira método, chave, ambiente, hash,
  ledger e zero POST antes de continuar. Restaure o spool da API e o path
  original após o smoke. Use o modelo de autorização auditada e mantenha o
  acesso ao acervo pelo usuário e grupo do worker.

Em 04/12/2026, a etapa XML entrou em produção no commit `a94db0b`.
O [relatório de implantação](../../../docs/FISCAL-NFSE-DEPLOY-01.md)
registra 38 XMLs íntegros, o schema, os backups e o restabelecimento da fila.
A [implantação da prévia HTML](../../../docs/FISCAL-NFSE-VISUAL-DEPLOY.md)
registra o commit `6103878`, a correção do cache e o smoke pós-deploy.
A pesquisa por número, chave, paciente e período entrou em produção no
commit `bbfc243`. O relatório em
`~/Documentos/Relatorios-IA/FISCAL-NFSE-SEARCH-DEPLOY.md` registra a
paginação, as verificações nos dois proxies e o DANFSe desligado.

[Documentação de produção](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual) · [NT 008 v1.02](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/rtc/nt-008-se-cgnfse-danfse-20260714-v1-02.pdf) · [Relatório e implantação](../../../docs/FISCAL-NFSE-DOCUMENTOS.md)

[Licenciamento das fontes Microsoft](https://learn.microsoft.com/en-us/typography/fonts/font-faq) · [Termos da Monotype para servidor](https://www.monotype.com/terms-and-conditions) · [DANFSe no Portal Nacional](https://www.gov.br/pt-br/servicos/consultar-nota-fiscal-de-servico-eletronica)

Consulte o [preflight da etapa XML](../../../docs/FISCAL-NFSE-RELEASE-02.md)
para a operação e o [ensaio de release](../../../docs/FISCAL-NFSE-RELEASE.md)
para backup, recuperação M65 e rollback com o schema preservado.
