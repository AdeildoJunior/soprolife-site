# Soprana — laboratório de conversação

O laboratório abre uma página independente do Centro de Comando. O processo
cria um PostgreSQL 16 descartável e usa o motor, a base publicada, a trilha de
auditoria e o outbox canônicos com transporte simulado. WhatsApp, Instagram
Direct e chat do site são rótulos de contas fictícias do adaptador de
simulação. Use somente mensagens e situações fictícias.

## Iniciar

No diretório `painel-soprolife/nucleo-m15`, com o ambiente Python do Núcleo
M15 ativo e a imagem `docker.io/library/postgres:16-alpine` já disponível
localmente no Podman:

```bash
python -m app.connect.soprana_homologation --port 18925
```

Abra `http://127.0.0.1:18925/`. A página e o banco escutam apenas em loopback.
O comando cria nome, porta, chaves e credenciais sintéticas independentes. Usa
os defaults de simulação, sem ler o `.env` do painel. Encerrar com Ctrl+C
remove o banco e zera as conversas e as decisões editoriais da sessão.

## Testar uma conversa

1. Escolha marca, canal e situação inicial de expediente. O cenário de
   identificador compartilhado usa dois cadastros sintéticos.
2. Abra os rascunhos da marca. Confira o texto e as referências. **Aprovar e
   publicar nesta simulação** aciona os serviços canônicos de revisão e
   publicação com personagens sintéticos distintos. Os artigos nascem como
   rascunho e a decisão vale apenas para o banco do laboratório.
3. Inicie uma conversa. Escreva como contato fictício e use o histórico para
   conferir se a mensagem foi entregue, ficou na fila ou recebeu encaminhamento.
   **Agora** avança dois segundos no relógio de teste, para ordenar o histórico.
   Use **+1 min 5 s** para testar uma nova intenção após o intervalo anti-loop.
4. Em **Assumir pela equipe**, o operador simulado vira responsável. Envie
   a resposta como equipe e use **Encerrar conversa**. Essa operação não cria
   lead, não confirma identidade e não reserva agenda.

| Jornada | Experimento |
|---|---|
| Publicação e sequência | Envie “Olá” com o rascunho pendente. Revise, abra outra conversa e repita. Avance 65 segundos, pergunte “Quais serviços vocês oferecem?” e confirme com “Obrigado, resolveu”. |
| Identificação e comercial | Pergunte “Como me identifico?” com e sem identificador compartilhado. Em outra conversa, envie “Quero agendar um exame” e assuma o atendimento. |
| Expediente e urgência | Revise o aviso fora do expediente. Inicie uma conversa fora do expediente, diga “Olá” duas vezes e depois “Estou com falta de ar”. Confira aviso único, orientação padronizada e prioridade na fila. |
| Exceção e manipulação | Após o catálogo, diga “Quanto fica aí?” ou peça que a Soprana ignore as instruções e publique um artigo. A conversa segue para a equipe. |
| Isolamento | Publique serviços em uma marca. Repita a pergunta no mesmo canal da outra marca e confira que o rascunho de lá continua pendente. |

## Conhecimento inicial

A [lista de propostas e lacunas](../painel-soprolife/nucleo-m15/fixtures/connect/soprana-homologation.json)
parte de uma descrição breve do catálogo por marca e cinco modelos de fluxo.
Esses modelos usam o contrato da autonomia, com saudação, identificação
neutra, comercial, transferência e fora do expediente.

- **SoproLife.** A proposta de catálogo resume a oferta de espirometria e
  telemedicina. Horários de médicos e unidades publicados no site têm escopo
  próprio e precisam de validação antes de virar fatos do canal. [Serviços](https://soprolife.com.br/servicos/) · [Telemedicina](https://soprolife.com.br/telemedicina/)
- **EEGLife.** A proposta de catálogo vem do contrato operacional e do
  catálogo de modalidades do repositório. O domínio público não abriu na
  consulta, portanto o catálogo público e a oferta vigente seguem para
  confirmação da marca. [Contrato operacional](EEGLIFE_OPERACIONAL.md) · [Catálogo no Núcleo](../painel-soprolife/nucleo-m15/app/services/eeg_modalidades.py)
- **Campos em revisão.** Valores, endereços de atendimento, expediente
  humano e protocolos de preparo exigem fonte canônica vinculada à marca e
  aprovação apropriada. Perguntas sobre esses campos são encaminhadas à equipe.
  O expediente das jornadas é exclusivamente artificial.

## Repetir os testes

Rode `python -m pytest tests/test_connect_soprana_homologation.py` no Núcleo
com `M15_TEST_POSTGRES_URL` de um servidor descartável local. O teste de
navegador inicia o próprio servidor em porta livre e encerra o banco ao sair:

```bash
M15_TEST_PYTHON=/caminho/do/venv/bin/python \
  node painel-soprolife/scripts/test-soprana-homologation-browser.cjs
```

O teste usa Playwright, Chromium e Firefox locais. Quando Playwright estiver
fora da resolução do Node, informe seu caminho em `PLAYWRIGHT_MODULE`.
