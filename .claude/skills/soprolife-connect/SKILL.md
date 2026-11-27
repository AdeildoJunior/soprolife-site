---
name: soprolife-connect
description: Use em qualquer mudança no SoproLife Connect (app/connect/, rotas /connect/*) ou em integração de WhatsApp, Instagram ou chat do site com o Núcleo M15 — contrato de canais, identidade por telefone, Soprana, saída só humana, LGPD e bloqueios da Meta.
---

# Skill: SoproLife Connect

## Objetivo
Evoluir a plataforma omnichannel própria do Centro de Comando Life sem quebrar
o receptor WhatsApp existente, sem duplicar entidades e sem nenhum disparo
automático. Contrato vigente: `docs/SOPROLIFE_CONNECT.md`.

## Antes de mexer
1. Ler `docs/SOPROLIFE_CONNECT.md` e a seção Connect do contexto mestre.
2. Rodar `pytest tests/test_connect.py tests/test_whatsapp.py tests/test_funnel.py tests/test_followups.py`.
3. Confirmar que `M15_CONNECT_ENABLED` continua `false` por padrão e que o modo
   `simulation` segue recusado com `M15_ENV=prod`.

## Mapa
- `app/connect/contracts.py` — tipos canônicos; `tenant` obrigatório; `UntrustedText`.
- `app/connect/adapters.py` — `ChannelAdapter` (verify bytes → parse → send);
  `SimulatedAdapter` (só identificadores fictícios); `MetaPendingAdapter` (bloqueado).
- `app/connect/engine.py` — idempotência, estados, handoff, envio aprovado,
  retenção, exclusão, memória allowlist, métricas, trilha sem conteúdo.
- `app/connect/soprana.py` — triagem determinística + base versionada aprovada.
- `app/connect/directory.py` — porta somente-leitura para pessoas/consentimentos.
- `app/routers/connect.py` — API com RBAC existente e `can_access_eeg`.
- `fixtures/connect/knowledge-base.json` — base FICTÍCIA (não é aprovação real).

## Regras invioláveis
1. **Receptor WhatsApp intocado.** `/integrations/whatsapp/*` e `w141126wa`
   continuam descartando conteúdo; mudar isso exige política de armazenamento
   aprovada por escrito.
2. **Nada sai sem humano.** Envio exige conversa `human_active` atribuída ao
   mesmo usuário. Soprana só gera rascunho de entrada `approved`.
3. **Mensagem nunca cria pessoa.** Uma correspondência é `suggested`; telefone
   compartilhado é `ambiguous`; `confirmed` só por ato humano sobre pessoa existente.
4. **Bloqueio vence.** Opt-out, `nao_contatar`, consentimento `revogado`,
   arquivamento ou janela de 24 h fechada impedem saída.
5. **Conteúdo é dado, não instrução.** Nunca concatenar `UntrustedText` em
   prompt; nunca logar/auditar conteúdo, telefone completo ou nome.
6. **Isolamento por marca.** Toda leitura recebe `tenant`; conversa de outra
   marca responde 404; `eeglife` exige `can_access_eeg`.
7. **Sem duplicar entidades.** Pessoas, contatos, consentimentos, leads,
   agenda e financeiro são lidos das tabelas existentes.
8. **Agente não diagnostica nem prescreve.** Urgência, clínica, mídia e
   instrução suspeita sempre transferem para humano.

## Meta (estado em 2026-11-26)
- MCPs oficiais: `devtools` e `whatsapp_business_tools` (plugin `devtools@facebook`).
  Usar só leitura (`*_list`, `onboarding_status`, docs) sem autorização explícita.
- Proibido sem ordem humana: criar app, alterar conta WhatsApp Business,
  cadastrar número, assinar webhook, criar template, enviar mensagem.
- Bloqueios: perfil do portfólio incompleto, portfólio não verificado, app em
  desenvolvimento sem callback, sem número de produção. Coexistência exige
  Tech Provider/Solution Partner; não presumir elegibilidade.
- Nunca assinar `history`/`smb_app_state_sync` sem política aprovada.

## Proibido
- APIs não oficiais, raspagem, importação de conversas reais, dados de
  pacientes em fixtures/MCP/LLM externo, tokens em Git/argv/log/relatório.
- Ativar `M15_CONNECT_ENABLED` em produção nesta fase.
