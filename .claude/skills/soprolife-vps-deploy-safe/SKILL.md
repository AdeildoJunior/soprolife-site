---
name: soprolife-vps-deploy-safe
description: Deploy seguro do Painel SoproLife na VPS via Tailscale — conferir branch/commit local e remoto antes, sincronizar dados que não vêm pelo git, e nunca reiniciar serviço ou sobrescrever a VPS sem checar o estado dela antes.
---

# soprolife-vps-deploy-safe

## Objetivo
Padronizar o deploy do painel na VPS via Tailscale de forma segura: sem expor segredos, sem sobrescrever dado real não versionado, e sem derrubar o painel ao vivo sem aviso.

## Quando usar
- Quando o usuário pedir explicitamente para "mandar pra VPS", "atualizar a VPS", "subir pro painel oficial", "sincronizar com a VPS".

## Quando não usar
- Nunca proativamente — deploy só acontece quando solicitado explicitamente.
- Não usar para o site público (GitHub Pages), que tem fluxo de publicação próprio e não passa pela VPS do painel.
- Não usar para editar a planilha real ou o Apps Script — isso é `soprolife-sheets-sync`.

## Arquivos e pastas relevantes
- Repositório remoto na VPS: `/opt/soprolife/soprolife-site` (caminho ilustrativo — confirmar o real antes de assumir).
- `painel-soprolife/scripts/command-center-local-server.py` — servidor local/proxy do painel na VPS.
- Serviço systemd do painel (nome ilustrativo: `soprolife-painel.service`).
- `painel-soprolife/data/*.local.json` — **não versionados**, precisam ser copiados manualmente quando o código depende deles.
- `painel-soprolife/scripts/check-access.sh` — rodar também na VPS depois do deploy.

## Fluxo padrão
1. Local: `git status --short` (deve estar limpo ou só com o que será commitado nesta tarefa).
2. Local: `git log --oneline -5` e confirmar branch `painel-soprolife-v01`.
3. Commit + push **só com aprovação explícita** do usuário.
4. Conectar via Tailscale SSH: `ssh <TAILSCALE_USER>@<TAILSCALE_IP>`.
5. Na VPS: `cd /opt/soprolife/soprolife-site && git status --short && git log --oneline -3` — checar se há mudança local não commitada na VPS antes de mexer.
6. `git fetch origin painel-soprolife-v01 && git log HEAD..origin/painel-soprolife-v01 --oneline` — mostrar exatamente o que vai entrar antes de aplicar.
7. `git pull --ff-only origin painel-soprolife-v01` — nunca `reset --hard` sem checar o status antes.
8. Se o código novo depende de campos novos em `*.local.json` (ex.: mudança em Custos & Investimentos), comparar e copiar os dados também via `scp`, preservando dono/permissão dos arquivos existentes.
9. `curl -s -o /dev/null -w "%{http_code}"` no endpoint servido, pra confirmar HTTP 200.
10. Rodar `check-access.sh` também na VPS.
11. Só reiniciar o serviço systemd se for estritamente necessário, e avisar o impacto (queda momentânea) antes de fazer.

## Comandos seguros
```
ssh -o ConnectTimeout=8 <TAILSCALE_USER>@<TAILSCALE_IP> "cd /opt/soprolife/soprolife-site && git status --short"
git fetch origin painel-soprolife-v01
git log HEAD..origin/painel-soprolife-v01 --oneline
git pull --ff-only origin painel-soprolife-v01
curl -s -o /dev/null -w "%{http_code}\n" http://<TAILSCALE_IP>:<PAINEL_PORT>/painel-soprolife/
scp <arquivo_local> <TAILSCALE_USER>@<TAILSCALE_IP>:<CAMINHO_REMOTO>
```

## Preservar o hotfix de upload na próxima integração

O commit local `3fdb2254e0a572b6081bdd89e7c9b73c66df2108`
(`codex/hotfix-http-413-producao`, base `77c8a5f`) corresponde ao
HOTFIX-413 aplicado em 28/11/2026. No [MASTER](../../../docs/SOPROLIFE_MASTER_CONTEXT.md)
constam o diagnóstico e os SHA-256 do proxy anterior e do corrigido.

1. Na candidata do Connect, incorporar o hotfix com merge ou cherry-pick e
   rodar `python3 painel-soprolife/scripts/test_command_center_m15_proxy.py`.
   A regressão exige que só o POST multipart em
   `/laudos/assinatura-externa/enviar` ganhe o teto existente de 26 MiB
   em relação à base. JSON e rotas sem exceção seguem no teto comum de 1 MiB.
2. Antes de atualizar a VPS, conferir `git status`, o diff do proxy ativo e
   a candidata. O checkout produtivo contém a correção aplicada localmente.
   Preservar essa cópia até a candidata passar pelo teste e a reconciliação
   estar pronta. Se houver outras diferenças, preservar e revisar cada uma
   antes de substituir o arquivo.
3. Para rollback do HOTFIX-413 na base em que foi instalado, verificar
   `SHA256SUMS` em `/var/backups/soprolife-hotfix-http413-20261128T214207Z-h3dqz_vx/`.
   Restaurar apenas `proxy-original.py` sobre
   `painel-soprolife/scripts/command-center-local-server.py`, preservando modo
   e proprietário. Reiniciar `soprolife-painel-loopback.service` e
   `soprolife-painel.service` sequencialmente e confirmar HTTP 200 no painel
   e no health pelo Tailscale. O rollback preserva FastAPI, Nginx, banco e
   laudos. Se o proxy tiver recebido outra mudança, reverter somente o patch
   sobre a versão vigente, com validação e aprovação antes do reinício.

## Checks obrigatórios
- Branch e commit locais conferidos antes do push.
- `git log HEAD..origin/painel-soprolife-v01 --oneline` mostrado ao usuário antes do `pull` na VPS.
- HTTP 200 confirmado depois do deploy.
- `check-access.sh` rodado na VPS depois do deploy.
- Se o painel depende de `*.local.json`, comparar dado local x dado da VPS antes de considerar o deploy completo.

## Proibições
- Não fazer `git reset --hard` na VPS sem checar `git status --short` antes — pode apagar dado real não versionado.
- Não expor a porta do painel publicamente (bind em `0.0.0.0` sem Tailscale) — o painel deve continuar acessível só via Tailscale.
- Não reiniciar o serviço systemd sem explicar o impacto (o painel fica fora do ar por alguns segundos).
- Não commitar, dar push ou fazer deploy sem autorização explícita.
- Nunca escrever o IP real da VPS, usuário SSH real ou porta real em texto — usar `<TAILSCALE_IP>`, `<TAILSCALE_USER>`, `<PAINEL_PORT>`.
- Não sobrescrever um patch/mudança que já esteja na VPS sem antes conferir `git status`/`git log` de lá.

## Erros já observados
- `app.js` atualizado e enviado via git, mas os arquivos `*.local.json` (gitignored) nunca sincronizados manualmente — o painel na VPS continuou mostrando dado antigo (ou pior, número zerado / "dado não disponível") mesmo depois do "deploy" estar tecnicamente completo do lado do código.
- Cache do navegador servindo uma versão antiga de um JSON local mesmo depois do dado já ter sido corrigido na VPS — resolvido com cache-busting (`?_cb=timestamp` + `cache: "no-store"`) nas leituras de dados locais do painel.

## Exemplos de prompts
- "Suba essa correção pra VPS depois que eu aprovar o commit."
- "Verifique se a VPS está com a mesma versão do GitHub antes de mexer em mais alguma coisa."
- "Não reinicia o serviço sem me avisar antes."

## Comando de revisão após a tarefa
```
ssh <TAILSCALE_USER>@<TAILSCALE_IP> "cd /opt/soprolife/soprolife-site && git log --oneline -3 && git status --short"
```

## Aprendizado — timer automático da VPS para atualizar dados reais

Depois de corrigir autenticação Google/ADC/quota project, validar a atualização automática na VPS:

1. Conferir timer:
   - `systemctl status soprolife-update-data.timer --no-pager`
   - sucesso esperado: `enabled` e `active (waiting)`.

2. Conferir serviço:
   - `systemctl status soprolife-update-data.service --no-pager`
   - sucesso esperado: `code=exited, status=0/SUCCESS`.

3. Conferir logs:
   - `journalctl -u soprolife-update-data.service -n 120 --no-pager`

4. Conferir próximas execuções:
   - `systemctl list-timers | grep -i soprolife || true`

5. Se o timer não estiver ativo:
   - `systemctl enable --now soprolife-update-data.timer`

6. Critério de aceite:
   - update executa 11/11 etapas;
   - `check-access.sh` passa sem vazamento de token;
   - Marketing & SEO mostra Search Console e GA4 com dados reais;
   - arquivos privados continuam gitignored.

## Aprendizado — ADC da VPS e summaries locais

Se `update-local-data.sh` falhar com:
- `Reauthentication is needed`;
- `ACCESS_TOKEN_SCOPE_INSUFFICIENT`;
- `acesso negado`;
- `Insufficient Permission`;

o problema pode ser ADC expirado ou autenticado com escopos insuficientes.

Procedimento validado:
1. `gcloud auth application-default revoke -q`
2. Reautenticar com escopos explícitos para Sheets, Drive, Search Console e GA4.
3. Rodar `update-local-data.sh`.
4. Confirmar que Search Console, GA4 e Sheets voltaram a OK.

Além disso:
- summaries seguros em `painel-soprolife/data/*.local.json` precisam ser legíveis pelo serviço web quando forem consumidos no navegador;
- usar `chmod 644` nesses summaries seguros quando necessário;
- arquivos em `data-private/` continuam protegidos, preferencialmente `600`.
