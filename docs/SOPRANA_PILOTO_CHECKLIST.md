# Soprana + Connect — checklist do piloto real (atualizado em LIFE-SOPRANA-CLOSURE-01)

Cada etapa só começa com a anterior concluída e registrada. Nenhum número é migrado ou desconectado pelo sistema.

## Controles que valem em todas as etapas
- **Pausa imediata do canal:** Connect › Saúde operacional (admin) ou `POST /api/v1/connect/rc/channels/whatsapp/{id}` `{"mode":"paused"}`. `inbound_only` = recebe e não envia.
- **Pausa da autonomia:** Soprana › Autonomia › Pausar (por canal). Tudo vai para a fila humana.
- **IA pausada na hora (sem reiniciar):** Connect › Saúde operacional › Integrações › "Pausar IA agora" (admin) ou `POST /api/v1/connect/soprana/llm/pause`. Desligar de vez: `M15_CONNECT_SOPRANA_LLM_PROVIDER=off` e `M15_CONNECT_SOPRANA_COPILOT_INTERPRETER=local` + reiniciar a API. O atendimento continua com texto literal publicado.
- **Corte de orçamento:** automático (diário/mensal por marca; teto em USD vira teto de tokens). Esgotado ⇒ texto literal.
- **Fallback humano:** mensagem não compreendida, clínica, urgência, pedido de humano, menor, telefone compartilhado ⇒ fila humana.
- **Rollback:** `M15_CONNECT_CLOUD_TRANSPORT=simulated` + reiniciar; remover assinatura do webhook no app Meta (humano); `M15_CONNECT_ENABLED=false` desliga tudo. Migração `s261206prvg` é aditiva (downgrade só remove as 2 tabelas novas).

## 1. Políticas e fornecedores
- [ ] Carregar `docs/connect/RASCUNHO_GOVERNANCA_PRIVACIDADE.json` no formulário de governança como **rascunho**. Ele traz só a razão social e o CNPJ oficiais; o resto é decisão humana.
- [ ] Preencher pelo formulário da Central de Privacidade (Decisões institucionais, admin): controlador, encarregado, contatos, prazo de resposta, base legal e prazo FINITO de retenção de cada categoria retida (com referência legal), ação para CRM. Salvar rascunho e **aprovar com nome e referência** (só a aprovação vale; o JSON do repositório segue como base).
- [ ] Fornecedores (Meta, Anthropic, VPS, Pix): papel, país, contrato/DPA ⇒ `status: aprovado`. A Central mostra o que falta.
- [ ] Política por marca: criar versão, revisão, **aprovação por admin com nome e referência**; publicar só com `M15_CONNECT_PRIVACY_POLICY_PUBLISH=true`.

## 2. API Anthropic
- [ ] Conta e chave próprias, em cofre/`m15.env` (0600), nunca no Git, em argv ou em log. Limite de gasto também no Console.
- [ ] Conferir modelos e preços vigentes na documentação oficial; preencher `M15_CONNECT_SOPRANA_LLM_EXTERNAL_MODEL`, `..._MODEL_COPILOTO`, `M15_CONNECT_SOPRANA_LLM_PRICES`, tetos diário/mensal/USD.
- [ ] Rodar `scripts/soprana_llm_homologacao.py --report homolog.md` (simulado) e revisar: nenhum dado do paciente sai, só identificadores.
- [ ] Etapa de código revisada: `LLM_EXTERNAL_AUTHORIZED_UP_TO = "homologation_synthetic"`. Credencial SEPARADA em `M15_CONNECT_SOPRANA_LLM_HOMOLOG_API_KEY`; rodar `--real --max-total-tokens 20000 --report …` só com perguntas sintéticas; conferir custo e qualidade.
- [ ] Configurar `M15_CONNECT_SOPRANA_LLM_PAUSE_FILE` (pausa imediata pelo botão em Saúde operacional).
- [ ] Só depois, outra etapa revisada: `"external"` em `LLM_AUTHORIZED` (atendimento).

## 3a. Instagram e chat do site (homologação)
- [ ] Conta profissional do Instagram de TESTE ligada ao app, permissão de mensagens aprovada, ≤ 5 testadores.
- [ ] Etapa de código revisada: `CHANNEL_AUTHORIZED_UP_TO["instagram"] = "homologation"` (e `webchat`, com origem HTTPS do site e convites).
- [ ] Caminho público do widget (Codex) repassando `Origin` e `X-Connect-Session`.
- [ ] `m15.env`: `M15_CONNECT_INSTAGRAM_*` (conta e IGSIDs de TESTE) e `M15_CONNECT_WEBCHAT_*` (origem do ambiente isolado, chave de sessão exclusiva, 1–5 convites). Sem a etapa de código, o núcleo responde `503 channel_stage_not_authorized`, e isso é o esperado.
- [ ] Chat: confirmar que a resposta reaparece depois de reiniciar a API e que o recebimento fica `delivered` (caixa persistente, CLOSURE-01).

## 3. Número de teste Meta
- [ ] App Meta com WhatsApp, destinatários de teste verificados, token de usuário do sistema fora do Git.
- [ ] `AUTHORIZED_UP_TO = "meta_test_number"` (etapa de código), `M15_CONNECT_CLOUD_TRANSPORT=graph_http`.

## 4. Webhook e templates (Codex)
- [ ] Infra conforme `docs/CONNECT_CONTRATO_WEBHOOKS.md` (HTTPS, corpo intacto, assinatura, 1 MiB, `no-store`).
- [ ] Templates utility aprovados no WhatsApp Manager e registrados (lembrete de exame, preparo, retorno).
- [ ] Teste: verificação do webhook, mensagem recebida, resposta dentro da janela de 24 h, template fora dela, pausa (503) e cota (429).

## 5. Homologação assistida — número oficial +55 21 99890-1775
O piloto no WhatsApp pessoal final 7192 foi eliminado (07/12/2026). O 1775 é o único número empresarial.
- [ ] Elegibilidade da coexistência do 1775 confirmada pela Meta (o app continua no celular).
- [ ] Autorização específica e escrita para registrar/conectar o 1775. Sem ela, nada é migrado, registrado, desconectado ou ativado.
- [ ] `M15_CONNECT_CLOUD_OFFICIAL_TESTERS` com 1–5 testadores autorizados; atendimento só humano (`M15_CONNECT_SOPRANA_AUTONOMY=false`).
- [ ] Pausa imediata ensaiada (canal `paused` + "Pausar IA agora") e fallback para o app Business.
- [ ] Receptor legado sem dupla entrada no mesmo número. Assinaturas só `messages` e `smb_message_echoes`.
- [ ] Equipe interna como testadores; sem autonomia automática; feriados do ano aplicados (sugestão em `/connect/autonomy/holidays/{ano}`).
- [ ] 1–2 semanas acompanhando Saúde operacional, não compreendidas, consumo de IA e solicitações de privacidade.

## 6. Operação gradual — número oficial 1775
- [ ] Homologação assistida aprovada por escrito; política publicada; fornecedores aprovados; cobrança configurada.
- [ ] `AUTHORIZED_UP_TO = "production_1775"` (etapa de código revisada). Ativação gradual: `inbound_only` → `active`; autonomia automática só com decisão própria e posterior.
