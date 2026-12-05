# Primeiro atendimento com política de privacidade e Central de Privacidade (CONNECT-PRIVACY-ONBOARDING)

Estado em 04/12/2026: laboratório. Nada foi ativado, publicado ou enviado a Meta, Instagram ou sites.
Rota montada só com `M15_CONNECT_ENABLED=true` e `M15_ENV != prod`.

## Referência de mercado

O fluxo segue o padrão de laboratórios grandes no WhatsApp, como o do Grupo DB: a primeira resposta do
assistente apresenta a política e pede uma escolha por botão antes de qualquer atendimento automático.
Os textos, a estrutura e as decisões abaixo são próprios. Diferenças deliberadas:

- Recusar a política não encerra o atendimento. Desliga a automação e transfere para uma pessoa, porque o
  atendimento de saúde tem base legal própria (art. 11, II, f e art. 7º, V da LGPD).
- A ciência da política não vale como consentimento. Lembretes, marketing e aprendizado de IA são
  perguntados separadamente, um de cada vez, sem opção pré-marcada.

## Fluxo

1. Primeira mensagem. O texto livre fica retido na caixa para a equipe (`held_message`). O assistente
   envia o resumo da política com três botões: **Concordo e sigo**, **Ver política** e **Não concordo**.
2. **Ver política** mostra o texto integral e os botões Concordo, Não concordo e Falar c/ atendente.
3. Na ciência ficam registrados `ciencia_politica:ciente` e `atendimento:base_legal`.
4. Uma única pergunta: lembretes. Marketing só pelo menu PRIVACIDADE e só para pessoa confirmada adulta;
   aprendizado de IA DESABILITADO (nem oferecido, nem gravável).
5. Na etapa `pronto`, a triagem normal da Soprana segue com `automation_allowed=true`.

Comandos aceitos em qualquer etapa:

- **PRIVACIDADE** abre o menu de escolhas. Com mais de 3 opções, o WhatsApp usa mensagem de lista.
- **SAIR** revoga lembretes e marketing. O aprendizado de IA continua separado.
- **ATENDENTE** passa a conversa para uma pessoa.

## Modelo

- `app/connect/privacy.py` contém `PolicyCatalog`, `Event`, `MemoryLedger`, `SqlLedger`, `snapshot`,
  `allows`, `Onboarding`, `render` e `PrivacyCenter`.
- O livro `connect_privacy_events` é append-only. No PostgreSQL, um gatilho recusa UPDATE e DELETE. A
  tabela tem MetaData própria, fora do head Alembic, e por isso a migração ainda precisa ser aprovada.
  A criação é recusada em produção.
- O sujeito é o `subject_ref`, um HMAC do remetente do canal. O livro nunca guarda telefone, IGSID, nome
  ou conteúdo, e `Event.validate` recusa valores que não sejam hex.
- Versões: a política tem `version` e cada finalidade tem a sua. Se a política mudou, o assistente pede
  nova ciência. Um consentimento dado sob versão antiga da finalidade passa a `reconsentir` e deixa de
  valer. Botão de versão antiga não registra nada e reabre a pergunta.
- A política só pode ser ativada (`assert_activatable`) com `status=aprovada`, `approved_by` e
  `policy_url` preenchidos. As duas políticas atuais são rascunho.

## Regras de permissão (`allows`)

| Uso | Regra |
|---|---|
| Atendimento humano | Sempre permitido. |
| Automação (Soprana) | Só com ciência da versão vigente. |
| Lembretes | Consentimento concedido na versão vigente da finalidade. |
| Marketing e aprendizado de IA | Igual a lembretes. Bloqueados para menor. Em telefone compartilhado, exigem vínculo humano a um cadastro. |

## Equipe (Central de Privacidade, CRM › Central de Privacidade)

- O papel `operacional` vê o painel e registra **recusa ou revogação** pedida por telefone, presencialmente,
  por e-mail ou na conversa. A equipe nunca concede em nome do titular (`staff_cannot_grant`).
- O papel `gestor` vincula o interlocutor a um cadastro existente depois de conferir a identidade, e vê as
  propostas de reflexo em `consents`. O módulo nunca escreve na tabela canônica.
- O simulador de celular (WhatsApp, Direct e chat do site) é só para `admin`, com remetentes `sim-*`.
- EEGLife exige `can_access_eeg`. As ações da equipe entram em `audit_logs` (`connect.privacy.*`) só
  com códigos.

## Canais

| Canal | Formato |
|---|---|
| WhatsApp | `interactive.button` com até 3 botões e título de até 20 caracteres. Com mais opções, `interactive.list` com até 10 linhas. |
| Instagram Direct | `quick_replies` com até 13 respostas e título de até 20 caracteres. Texto de até 1000 caracteres. |
| Chat do site | `{text, buttons[{id,label}]}`. |

O payload do botão tem a forma `prv|<etapa>|<escolha>|<versão>` e é validado com `fullmatch`. Payload
forjado ou malformado não registra nada.

## Revisão das políticas vigentes (04/12/2026)

- **SoproLife (site público).** Não existe página de política de privacidade, embora o site use GA4 com
  consentimento desde o commit 72ce71c. É preciso publicar a página antes de qualquer ativação.
- **EEGLife (eeglife-site, `politica-de-privacidade.mjs`).** A base é boa: controlador, finalidades,
  bases legais, direitos, menores e WhatsApp como terceiro. Falta cobrir:
  - o assistente automático e o fato de que ele não diagnostica;
  - o uso de conversas para treinar IA;
  - Instagram e chat do site;
  - lembretes e marketing como consentimentos separados e revogáveis no canal;
  - telefone compartilhado.

  A página afirma "sem formulário, sem analytics". Um chat no site torna essa frase falsa, e a política
  precisa ser revista antes do widget.
- Os rascunhos de texto estão em `fixtures/connect/privacy-policies.json`, com status `rascunho`. Eles
  precisam de revisão jurídica e de nome, CNPJ e encarregado reais.

## Para ativar de verdade (fora desta entrega)

1. Revisão jurídica, aprovação registrada e URL pública de cada política (`status=aprovada`).
2. Migração Alembic da tabela `connect_privacy_events`, incluindo os TRUNCATE dos testes PostgreSQL.
3. Ligar `Onboarding.handle` ao processamento de entrada do motor. A primeira resposta é automática e por
   isso precisa passar pelo portão de autonomia, pelo outbox e pelos controles de canal (pausa e cota). Nos
   envios de modelo de marketing e na captura de aprendizado, consultar `allows`.
4. Decidir como as revogações se refletem em `consents`, que hoje não tem finalidade, só canal.
5. Na Meta: botões interativos dentro da janela de 24 h. Fora dela, só modelo aprovado.

## CONNECT-PRIVACY-02 (04/12/2026)

Itens 2–4 da lista acima feitos em simulação: migration `c041204prv`, onboarding no motor/outbox
(`privacy_engine.py`), projeção canônica `consent_purposes` e bloqueio de modelos por finalidade.
Restam: revisão jurídica, encarregado, fornecedor de assinatura ICP-Brasil e publicação das páginas.
