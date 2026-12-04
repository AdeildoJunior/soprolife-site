# FISCAL-NFSE-DOCUMENTOS

## Diagnóstico de 04/12/2026

- VPS via Tailscale, somente leitura. Checkout `77c8a5f`, banco
  `e231126msol`, API e proxy ativos, health HTTP 200 e worker fiscal .path
  ativo. A única alteração local do checkout era o proxy do HOTFIX-413.
  Seu SHA-256 era `288aaee01c19c8ebc76e02d07ca76c0eb0b41befc5c2a1d4c925cac9f4a1536e`.
  O serviço do proxy estava ativo desde 02/12, após a alteração do
  arquivo em 28/11. Os commits do hotfix foram reaplicados na candidata
  sobre a base produtiva.
- O banco tinha 38 documentos emitidos (37 individuais e 1 agrupado),
  1 DPS rejeitada, 1 documento pendente e 0 incertos. Das 38 notas
  registradas, 32 tiveram XML indexado e seis eram importações sem XML.
  O worker leu 31 arquivos, todos com tamanho e hash corretos. Um arquivo
  indexado estava ausente no diretório ativo. O usuário do processo web
  não tinha acesso de leitura a essa raiz privada.
- A única rejeição fiscal registrada foi HTTP 400 com código `E0008`, em
  30/11. O `dhEmi` do envio superou em **7,577 segundos** o `dhProc` informado
  pela SEFIN, violando a regra temporal do Anexo I. Os 7 pedidos recusados
  antes do envio registraram zero POST. O diagnóstico indica verificar o
  desvio do relógio do host e compará-lo ao relógio do provedor antes de
  alterar a lógica de timestamp. [Anexo I e documentação de produção](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual)
- As 32 emissões bem-sucedidas foram concluídas em 0,62 a 2,59 s no worker
  (média 1,04 s). A VPS registra o processamento da SEFIN, mas a janela
  até a primeira visualização no portal ainda não é medida. A documentação
  oficial distingue disponibilidade da consulta, compartilhamento e
  renderização do DANFSe. Os agregados do painel não permitem identificar
  a causa ou duração do incidente de visualização relatado. Uma rejeição
  vinculada por um ator é manifestação sobre nota já autorizada.
  [Perguntas frequentes oficiais](https://www.gov.br/nfse/pt-br/perguntas-frequentes/teste-do-perguntas) · [Manual do Emissor Público](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual/manual-contribuintes-emissor-publico-api-snnfse-v1.0-20250317.pdf)

## Entrega

- **Fiscal → Documentos NFS-e**. Gestor/admin pode localizar pela chave ou
  abrir **Documentos** na linha histórica. O painel oferece visualização
  em texto, download do XML original, PDF sob demanda, consulta pública
  e registro da situação vista no portal. O acesso a EEG conserva a
  exigência de papel explícito de administrador.
- **Guarda**. O worker grava um `FiscalArtifact` compactado por documento
  em PostgreSQL, com tamanho e SHA-256 dos bytes originais. O download
  confere integridade, chave e escopo antes de responder. A cópia fiscal
  legada e a evidência pré/pós-envio do worker têm retenção independente.
  O PDF é transitório. XML, PDF e chave pesquisada não entram em snapshots,
  parâmetros de URL da API, logs da aplicação ou armazenamento do navegador.
  A trilha de acesso grava o ID técnico e o hash. Os registros fiscais
  anteriores que já continham chave de acesso conservam seu formato.
- **Recuperação e conciliação**. A chave precisa de vínculo fiscal conhecido.
  Uma nota externa que ainda não está vinculada segue a importação M61.
  A recuperação reaproveita o arquivo legado íntegro, se disponível, e
  consulta a SEFIN por GET. Uma resposta 404, timeout, corpo inválido ou
  hash divergente não apaga a autorização anterior. Uma DPS incerta
  só é confirmada mediante XML da autoridade. O GET de uma DPS rejeitada
  mantém a rejeição original quando a consulta é inconclusiva. Para
  divergências com evento informado, a consulta confere a primeira
  sequência daquele tipo. Uma observação manual é registrada com
  horário e autor. Um evento de cancelamento ou substituição confirmado
  é refletido na validade fiscal e na marca d’água, com a autorização
  histórica preservada.
- **DANFSe**. Mapeamento do modelo normal da NT 008/2026 v1.02, A4,
  página única e QR para consulta pública. A API oficial antiga de PDF
  foi desativada em 03/08/2026. Provisionar Arial, Arial Bold e Microsoft
  Sans Serif licenciadas no ambiente da API. O leiaute especial anunciado
  para 99.02 a 99.05 precisa de implementação própria. O PDF exige as fontes
  e campos essenciais. [NT 008 v1.02](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/rtc/nt-008-se-cgnfse-danfse-20260714-v1-02.pdf) · [Atualizações de produção](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/atualizacoes-e-implantacoes) · [Release 2 da NT 009](https://www.gov.br/nfse/pt-br/noticias/cgnfs-e-informa-disponibilizado-no-ambiente-de-testes-o-release-2-das-evolucoes-da-nota-tecnica-009)
- **Ativos públicos**. A logomarca horizontal provém do Portal Nacional e
  a tabela local de municípios e países deriva do Anexo A v1.00, com
  siglas de UF obtidas pela API de Localidades do IBGE. O renderizador funciona sem buscar fontes, imagens ou domínios externos.
  [Logo oficial](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/logos-da-nfs-e) · [Anexo A de município e país](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual/anexo-a-municipio-ibge-paises-iso2-snnfse-v1.00-20251210.xlsx) · [UFs do IBGE](https://servicodados.ibge.gov.br/api/v1/localidades/estados)

## Consumo de armazenamento

| Medida | Resultado |
|---|---:|
| XML original dos 31 arquivos lidos | 305.043 bytes |
| Gzip dos mesmos 31 arquivos, medido em memória | 173.214 bytes |
| Economia de conteúdo | 43,2% |
| Média / maior gzip medido | 5.588 / 5.680 bytes |
| Estimativa para 38 notas de tamanho semelhante | 212 KB |
| Estimativa para 1.000 notas | 5,59 MB |
| PDFs gerados sob demanda | 0 bytes persistidos |

Estimativas de conteúdo, antes de índice, TOAST, WAL e retenção de backups.
A recuperação dos 31 arquivos existentes adiciona a cópia compactada
ao banco enquanto a evidência antiga permanece na raiz privada. Os
artefatos do worker sustentam o diagnóstico do envio e seguem sua retenção
operacional. O dump diário PostgreSQL inclui a coluna nova. Na consulta
à VPS, `soprolife-backup-postgres.timer` estava ativo e o último serviço
registrava sucesso.

## Testes

- Regressão fiscal, agrupamento e migrações em PostgreSQL 16 descartável.
  **1.134 testes aprovados**. A suíte de documentos foi repetida sobre o
  código final com **10 testes aprovados**.
- Cobertura sintética de emissão com uma única chamada, restauração exata
  do XML, gzip, SHA-256, chave e ambiente divergentes, DTD, permissões,
  consulta por chave, arquivo legado, nota importada sem valor,
  reconciliação depois de rejeição, ausência de resposta e eventos.
- Migração ensaiada em SQLite e PostgreSQL 16 descartáveis. Validado o
  downgrade sem evidência e o bloqueio quando há pedidos de consulta
  sem valor declarado. O proxy passou 63 testes, incluindo o HOTFIX-413
  e a allowlist do PDF. Os testes da interface de NFS-e agrupada e
  `check-access.sh` também passaram.
- Prévia de XML sintético em Chromium e Firefox, com conferência visual
  em 1000 e 390 px e controle de acesso no harness. Validação de foco no
  XML, renderização literal de marcação e escala 200% em Chromium. O DANFSe sintético
  gerou um PDF A4 de uma página. O QR foi decodificado da página
  rasterizada. A conferência tipográfica com as fontes licenciadas
  permanece na etapa de implantação.

## Proposta de implantação

1. Com autorização, comparar o novo checkout e o proxy efetivo com a
   candidata. Guardar uma cópia do proxy ativo, conferir o HOTFIX-413 e
   incorporar qualquer mudança produtiva posterior ao diagnóstico.
2. Ensaiar restauração do dump PostgreSQL em ambiente isolado e salvar
   cópias privadas dos artefatos fiscais legados e do runtime. Conferir
   fila e worker, planejar janela sem pedidos em trânsito e aplicar
   `alembic upgrade 3de261203nf1` antes de iniciar o código novo. O A1
   permanece no worker.
3. Provisionar as três fontes licenciadas na API em diretório absoluto,
   configurar `M15_NFSE_DANFSE_FONTS_DIR` e conferir PDF sintético com as
   fontes finais, o Anexo I e leitura do QR. Validar health, RBAC e proxy.
4. Em piloto autorizado, recuperar por GET uma nota importada e o XML
   com arquivo ausente. Conferir SHA-256, documento original e registro de
   zero POST. Anotar a primeira visualização no portal, quando disponível,
   e comparar com o horário SEFIN. Ampliar a recuperação em pequenos
   grupos de pedidos individuais. Tratar divergências de hash por
   inspeção da evidência e dos backups.
5. Para rollback, drenar pedidos de consulta antes de restaurar a versão
   anterior do código e preservar o proxy com HOTFIX-413. Manter a revisão
   aditiva no banco se já houver XML compactado ou pedidos sem valor
   gravados. A migration recusa downgrade que descartaria essa evidência.
