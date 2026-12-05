# Privacidade — revisão final, homologação e plano fiscal (CONNECT-PRIVACY-03)

Estado em 04/12/2026: tudo em simulação. Nenhuma política publicada, nada pushado, nada ativado.

## 1. Revisão final das políticas (rascunho-3)

Fonte única: `painel-soprolife/nucleo-m15/tools/privacy_policy/` (`policy_text.py` + `build.py`).
Ela gera a fixture do Connect e a página do site SoproLife. A página EEGLife é mantida no próprio
eeglife-site.

| Item | SoproLife | EEGLife | Fonte / situação |
|---|---|---|---|
| Controlador (razão social, CNPJ) | ✔ | ✔ | `site.config.json` da EEGLife, conferido em 18/10/2026 contra o cartão CNPJ |
| Contato | e-mail `contato@soprolife.com.br` + WhatsApp | WhatsApp (e-mail `null` na config) | rodapé/JSON-LD do site; config EEGLife |
| Encarregado (art. 41) | **[a confirmar]** | **[a confirmar]** | Config EEGLife marca `dispensado`, mas o próprio comentário aponta que dado sensível (art. 4º, II, “d”) pode afastar a dispensa. **Decisão jurídica.** |
| Bases legais por finalidade | ✔ | ✔ | art. 7º, V; art. 11, II, “a” e “f”; consentimento para lembretes/marketing |
| Cookies / GA4 | GA4 só após “Aceitar”, revogável | site sem cookies, analytics ou script de terceiro | validado (seção 2) |
| Fornecedores | Meta, Hostinger, GitHub, Tailscale, Google (só GA4 com aceite) | Meta, Hostinger, GitHub, Tailscale | MASTER (infra); `analytics.js` |
| Assinatura ICP-Brasil | **[a confirmar fornecedor]** | — | sem registro no repositório |
| Transferência internacional (art. 33) | ✔ novo | ✔ novo | hipótese aplicável a cada fornecedor **[a confirmar jurídico]** |
| Retenção | clínica: normas CFM; conversas: conteúdo 24 h e metadados 30 dias (padrão de `config.py`); livro de escolhas mantido | idem | prazo fiscal: “prazo legal” (sem número inventado) |
| Direitos (art. 18) + canais | ✔ PRIVACIDADE / SAIR / ATENDENTE / e-mail / ANPD | ✔ | — |
| Menores, telefone compartilhado | ✔ | ✔ | — |
| Portal de resultados | ✔ novo | — | o portal não usa analytics (validado: sem banner) |
| IA | não treina; opção desabilitada | idem | `DISABLED={"aprendizado_ia"}` |

Riscos observados:
- `assets/analytics.js` ainda tem campo `META_PIXEL_ID` (placeholder, inativo). Preencher o ID muda a
  política (“não usamos pixel”) — exigir revisão antes.
- O endereço do JSON-LD (Av. das Américas 500…) é de unidade de atendimento; a política diz só
  “Rio de Janeiro/RJ” até haver confirmação da sede.

## 2. Cookies e analytics — validação

`tools/validar-consentimento-cookies.cjs` (site), Playwright com Google/Meta interceptados.
Resultado: 22 páginas, 0 falha.
- Antes da escolha: **0** requisições a googletagmanager, google-analytics ou facebook.
- Recusar e recarregar: 0.
- “Preferências de cookies” (rodapé ou página da política) → Aceitar: GA carrega e grava `_ga`.
- Revogar: `_ga` apagado e GA desligado na página (`ga-disable-<id>`); 0 requisições ao recarregar.
- `/resultados/` e `/verificar/` não carregam analytics.

Corrigido nesta missão: não havia como mudar a escolha depois (não existia link), e a recusa
não apagava cookies já gravados.

## 3. Homologação (demo móvel)

`painel-soprolife/scripts/connect-demo-mobile.sh start` liga a demo com
`M15_CONNECT_PRIVACY_ONBOARDING=true` (só simulação, PG descartável, URL só no tailnet).

Roteiro para quem homologa (perfil `admin`, CRM › Central de Privacidade):
1. WhatsApp: escrever “Quero marcar espirometria” → mensagem retida + política com 3 botões e 192.
2. “Concordo e sigo” → pergunta de lembretes → “Sim, quero” → pronto.
3. Escrever PRIVACIDADE → menu sem IA e sem novidades (pessoa não confirmada) → revogar lembretes.
4. “Nova conversa” → “Não concordo” → atendimento humano, automação desligada.
5. “Nova conversa” → “Estou com falta de ar” → sem botões; urgência segue o caminho normal.
6. Repetir 1–2 em Direct e Chat do site (botões nativos de cada canal).
7. Marcar “Cadastro de menor” / “Telefone compartilhado” e ver os bloqueios no detalhe.
8. Trocar a marca para EEGLife: contadores zerados, política EEGLife.
9. Selecionar um interlocutor: histórico, permissões e registro de revogação pela equipe.

Revisão visual (390 px e 1280/1440 px, 0 erro de console). Corrigido nesta missão:
- o chat não acompanhava a última mensagem;
- a regra global `table { min-width: 860px }` do style.css cortava a tabela;
- a linha da IA desabilitada mostrava “pendente” (agora “—”);
- o rótulo da etapa dizia “bloqueada”; agora diz “aguardando o primeiro atendimento”.

## 4. Plano de integração com a base fiscal de produção (sem executar)

Fatos em 04/12/2026 (só leitura):
- `origin/painel-soprolife-v01` = `bbfc243` (fiscal do Codex), head Alembic `3de261203nf1`.
- Esta linha: `092709a`/CONNECT-PRIVACY-03, head `c041204prv`; base comum `77c8a5f`; 52 commits à frente, 9 atrás.
- `git merge-tree` mostra 7 conflitos: o MASTER e os 6 testes que fixam o head. Nenhum conflito em código
  fiscal ou de app.
- O Codex tem a worktree `connect-production-sync` (em `bbfc243`), com a linha Connect sendo levada à
  produção (staged, 198 arquivos). **Não tocar.**

Ordem proposta:
1. Esperar o Codex concluir `connect-production-sync`. A privacidade entra depois, nunca em paralelo.
2. Rebase/merge de `claude/connect-privacy-03` sobre o resultado. A migration `c041204prv` passa a ter
   `down_revision` = head resultante (uma linha só, sem dois heads). Sem merge revision vazia, se o Codex
   já unificou.
3. Atualizar os testes que fixam o head (a lista acima) para o novo head. Nada mais muda nos testes
   fiscais.
4. Testes: privacidade (unit + motor em PG), migrações (`test_migrations`, `test_nfse_m63_postgres_migrations`),
   NFS-e afetadas por head. Upgrade/downgrade em PG descartável **com o schema de produção** (sem dados).
5. Deploy só com autorização explícita, flag `M15_CONNECT_PRIVACY_ONBOARDING` desligada (é recusada em
   prod de qualquer forma). As tabelas nascem vazias.

Regras de convivência fiscal × privacidade:
- Emissão/guarda de NFS-e é obrigação legal: **nunca** depende de consentimento nem é bloqueada por
  revogação ou SAIR.
- Envio de documento fiscal/Pix ao paciente é finalidade `atendimento`. Os modelos de NFS-e/Pix devem ter
  `purpose: "atendimento"` e não podem ser marcados como `lembretes`/`marketing`.
- O módulo de privacidade lê só `person_id`. Não importa código fiscal; o fiscal não lê
  `consent_purposes`.
- O pedido de eliminação (art. 18, VI) não apaga documento fiscal nem prontuário (art. 16, I); a Central
  deve registrar a recusa parcial com o motivo. Pendente: UI desse caso.
- `consent_purposes.person_id` → `people.id`. A tabela é a mesma na produção.

## 5. Pendências humanas
Revisão jurídica e aprovação; encarregado; fornecedor ICP-Brasil; sede/endereço do controlador; hipóteses
do art. 33 por fornecedor; e-mail da EEGLife; publicação das páginas; janela de merge após o Codex.
