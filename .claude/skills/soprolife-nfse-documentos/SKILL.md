---
name: soprolife-nfse-documentos
description: Manter a guarda, visualização, recuperação histórica, DANFSe e conciliação de NFS-e no Fiscal do SoproLife.
---

# Documentos da NFS-e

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
- Registre somente estados fechados observados no portal. Separe a rejeição de
  uma DPS da manifestação posterior vinculada a uma NFS-e autorizada. Para
  conferir o evento informado, valide chave, ambiente, tipo e sequência no
  retorno autenticado da SEFIN. Registre código e SHA-256 na trilha fiscal.
- Mantenha `M15_NFSE_DANFSE_ENABLED=false` na etapa XML. A API informa a
  configuração no status, bloqueia a rota de geração e a entrega de antigos
  PDFs locais. O painel oculta o botão DANFSe e mantém as ações de XML e
  o link para a Consulta Pública. Emissão, consulta e guarda independem das fontes.
- Habilite o DANFSe local em etapa aprovada separadamente, com licença das
  três faces para instalação no ambiente de execução e incorporação no PDF.
  Confira as permissões de incorporação e subsetting dos TTFs licenciados.
  O DANFSe é gerado em memória com o leiaute da NT 008/2026 v1.02 e os
  campos do XML conferido. Consulte as atualizações oficiais para acompanhar
  o modelo normal e as operações que exigem modelo especial. A API usa
  `M15_NFSE_DANFSE_FONTS_DIR` (`arial.ttf`, `arialbd.ttf`, `micross.ttf`).
  Use `tests/visual/nfse_danfse_release.py` para conferir incorporação das
  três faces, página A4, link e marca d'água. Confira a leitura do QR da
  página renderizada com as fontes finais.
- Rode a regressão fiscal, o proxy e a migração em PostgreSQL descartável.
  Use dados e retornos sintéticos. A proposta de implantação inclui dump e
  restauração testada do PostgreSQL, cópia privada de artefatos anteriores,
  verificação do proxy e consulta histórica observada com zero POST.

[Documentação de produção](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual) · [NT 008 v1.02](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/rtc/nt-008-se-cgnfse-danfse-20260714-v1-02.pdf) · [Relatório e implantação](../../../docs/FISCAL-NFSE-DOCUMENTOS.md)

[Licenciamento das fontes Microsoft](https://learn.microsoft.com/en-us/typography/fonts/font-faq) · [Termos da Monotype para servidor](https://www.monotype.com/terms-and-conditions) · [DANFSe no Portal Nacional](https://www.gov.br/pt-br/servicos/consultar-nota-fiscal-de-servico-eletronica)

Consulte o [preflight da etapa XML](../../../docs/FISCAL-NFSE-RELEASE-02.md)
para a operação e o [ensaio de release](../../../docs/FISCAL-NFSE-RELEASE.md)
para backup, recuperação M65 e rollback com o schema preservado.
