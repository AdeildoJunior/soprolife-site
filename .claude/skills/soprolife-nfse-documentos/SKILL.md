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
- O DANFSe é gerado em memória com o leiaute da NT 008/2026 v1.02 e os
  campos do XML conferido. Consulte as atualizações oficiais antes de mudar
  o mapeamento, incluindo versões futuras para operações que exigem modelo
  especial. A API web usa fontes licenciadas em
  `M15_NFSE_DANFSE_FONTS_DIR` (`arial.ttf`, `arialbd.ttf`, `micross.ttf`).
  Use `tests/visual/nfse_danfse_release.py` para conferir incorporação das
  três faces, página A4, link e marca d'água. Confira a leitura do QR da
  página renderizada com as fontes finais.
- Rode a regressão fiscal, o proxy e a migração em PostgreSQL descartável.
  Use dados e retornos sintéticos. A proposta de implantação inclui dump e
  restauração testada do PostgreSQL, cópia privada de artefatos anteriores,
  verificação do proxy e consulta histórica observada com zero POST.

[Documentação de produção](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual) · [NT 008 v1.02](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/rtc/nt-008-se-cgnfse-danfse-20260714-v1-02.pdf) · [Relatório e implantação](../../../docs/FISCAL-NFSE-DOCUMENTOS.md)

Consulte o [preflight de release](../../../docs/FISCAL-NFSE-RELEASE.md) para
o ensaio de backup, recuperação M65 e rollback com o schema preservado.
