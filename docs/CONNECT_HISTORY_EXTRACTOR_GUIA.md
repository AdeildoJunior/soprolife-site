# Guia — extrair o histórico do WhatsApp do iPhone (CONNECT-HISTORY-EXTRACTOR)

Objetivo: tirar SÓ as conversas comerciais do WhatsApp de um backup criptografado do iPhone, no
computador, sem custo, sem nuvem e sem LLM, e levá-las ao laboratório de histórico para revisão.

## 0. Antes de começar
- Use apenas o iPhone da empresa e um computador seu. Tempo: 30–60 min (o backup é o mais demorado).
- O extrator só lê `ChatStorage.sqlite` do WhatsApp. Fotos, contatos, SMS, saúde e senhas não são lidos.
- **Criptografia do aparelho:** o extrator exige backup criptografado. Se o backup local do iPhone
  JÁ é criptografado, siga. Se NÃO é, PARE: ligar "Criptografar backup local" altera uma configuração
  do aparelho e precisa de decisão sua (a missão proíbe o extrator de mudar isso).
- A senha do backup é a definida quando a criptografia foi ligada (não é o código do iPhone).

## 1. Fazer o backup (Windows)
1. Instale "Apple Devices" (Microsoft Store) ou iTunes.
2. Conecte o iPhone por cabo, desbloqueie e toque em "Confiar".
3. Em Geral → Backups: "Fazer backup de todos os dados do iPhone neste computador", com a caixa de
   criptografia já marcada. "Fazer backup agora" e aguarde terminar.
4. A pasta fica em `%APPDATA%\Apple Computer\MobileSync\Backup\<código>` (ou `%USERPROFILE%\Apple\MobileSync\Backup`).

No Fedora (alternativa): `sudo dnf install libimobiledevice-utils` e `idevicebackup2 backup ~/iPhoneBackup`
(só se `idevicebackup2 encryption` já estiver ligada; não rode `encryption on` sem decidir).

## 2. Instalar o extrator (uma vez)
- Windows: instale Python 3.10+ (python.org, marque "Add to PATH"). Copie a pasta
  `painel-soprolife\tools\whatsapp-history-extractor` e, nela, no PowerShell:
  `powershell -ExecutionPolicy Bypass -File .\setup-windows.ps1`
- Fedora (já instalado e testado em 30/11):
  `/home/fedorasurf/soprolife-worktrees/connect-history-extractor/painel-soprolife/tools/whatsapp-history-extractor/setup-fedora.sh`

## 3. Extrair (a senha é pedida na tela e não fica salva)
- Windows: `.\.venv\Scripts\python.exe extract.py --listar-backups` e depois
  `.\.venv\Scripts\python.exe extract.py --backup "<pasta>" --saida "$env:USERPROFILE\Documents\historico-whatsapp.json"`
- Fedora: `.venv/bin/python extract.py --backup ~/iPhoneBackup/<código> --saida ~/historico-whatsapp.json`
- Aparece a lista de conversas individuais (número mascarado, nome, total, última data). Digite só as
  COMERCIAIS (ex.: `1,4,7-9`). Grupos e status nunca entram.
- Opções: `--dias 180` (padrão, igual à sincronização oficial), `--manter-nomes` (padrão: sem nomes).
- Resultado: JSON com permissão restrita, só texto, CPF/números longos mascarados, sem duplicatas.

## 4. Levar ao Fedora (se extraiu no Windows)
- Pen drive ou cópia pelo tailnet. Nunca por e-mail, WhatsApp, Google Drive ou similar.
- Depois de importar, apague o JSON e, se não for mais usar, o backup do iPhone no Windows.

## 5. Revisão humana (sem ver texto)
`cd /home/fedorasurf/soprolife-worktrees/connect-history-extractor/painel-soprolife/nucleo-m15`
`/home/fedorasurf/soprolife-site/painel-soprolife/nucleo-m15/.venv/bin/python -m app.connect.history_import ~/historico-whatsapp.json`
Marque quais conversas aprovar e quem aprova. A importação no laboratório (`import_export`) só aceita
as aprovadas, com o nome do revisor, fora de produção, e passa pelos mesmos bloqueios (não contatar,
opt-out) e pela mesma fila cifrada do histórico oficial. Peça ao Claude a carga no laboratório com a
lista aprovada — ela não vai para a caixa de entrada, não aciona a Soprana e não alimenta aprendizado.

## Se algo der errado
- "Não foi possível abrir o backup": senha errada, backup não criptografado ou WhatsApp fora do backup.
- Nada é alterado no backup nem no iPhone; pode repetir quantas vezes precisar.
