# Connect — pacote de homologação externa

Base `5066068`. Referência operacional: etapas e rollback do 11-A arquivado, [ativação Cloud](CONNECT_CLOUD_ATIVACAO.md), [coexistência](WHATSAPP_COEXISTENCE_ACTIVATION.md) e os planos 09-A e 10-A arquivados. Este pacote valida um plano sintético. A homologação externa depende de autorização posterior e de evidências da conta e do ambiente aprovados.

## Checklist administrativo para a janela Work

Use a tabela para distribuir tarefas. Registre titular e suplente, prazo, estado, decisão e referência opaca à evidência em espaço privado. Os papéis abaixo são propostos. A aprovação se refere a uma única marca, conta ou superfície por vez.

| Frente | Responsável e aprovadores | Evidência antes de liberar |
|---|---|---|
| WhatsApp Cloud | Administrador Meta + Operações + responsável técnico | App e empresa sob titularidade da organização, autorização de acesso mínima, conta de teste isolada, Webhooks e templates utility aprovados. Encerrar o número de teste antes de levar o número oficial 1775 à homologação assistida. Registrar elegibilidade de coexistência com o parceiro, plano da caixa humana, proprietário do receptor legado e janela/volume do piloto. |
| Instagram Direct | Administrador Meta + equipe de atendimento | Conta profissional, vínculo titular/tenant, escopos e acesso efetivos, App Review quando exigido, inscrição de mensagens e roteamento sem duas caixas concorrentes. Documentar como devolver o atendimento ao Instagram. |
| Chat público | Responsável pelos dois sites + Segurança + Operações | Domínios por marca, política de privacidade vinculada, instrução de uso e retenção, tratamento de urgência, responsável humano por turno e mecanismo independente para desligar o widget. |
| LLM | Dono da Soprana + Privacidade + Financeiro | Workspace de API separado, modelo e versão aprovados, teto diário por marca e mensal de conta, orçamento/suporte, regiões, retenção, subprocessadores e termos aplicáveis. Anexar resultado sintético e revisão médica/editorial do uso. |
| Pix | Financeiro + Segurança + Privacidade | Cotação comparável para o mesmo CNPJ/produto, titularidade da conta recebedora por marca, recursos do sandbox, certificado, autenticação do webhook, extrato, prazo de liquidação, devolução e SLA. Aprovar dupla conferência e exceções da conciliação. |
| MCP | Responsável técnico + Segurança + Privacidade | Host/cliente e versão compatíveis, três ferramentas de leitura aprovadas, matriz de usuários/marcas, catálogo público e revogação. Acesso remoto exige revisão própria e aprovação da arquitetura OAuth. |
| Operação e dados | Controlador designado + Encarregado + Segurança + Operações | Inventário por fluxo, decisões sobre base legal, retenção e transferência internacional, DPA e suboperadores, canais de titulares/incidentes, plantão e suplentes, SLO, restore e rollback ensaiados. |

### Registro de decisão para copiar no Work

```text
Canal, marca e etapa
Responsável, suplente e aprovadores
Janela, volume autorizado e critério de suspensão
Evidências redigidas e lacunas abertas
Decisão (pendente, aprovada para a etapa, suspensa), data e decisão de rollback
```

A ata guarda apenas contagens e referências redigidas. Segredos, payloads, prontuários, IDs de pacientes e documentos de fornecedores ficam nos repositórios privados apropriados. O controlador documenta finalidade, minimização, direitos, retenção e base legal por fluxo, inclusive a base aplicável a dados de saúde e a distinção entre atendimento e marketing. Classificar cada destinatário ou fornecedor conforme sua atuação efetiva. DPA deve cobrir instruções, confidencialidade, segurança, subprocessadores, localização, retenção/eliminação, incidentes, auditoria e devolução de dados. Documentar o mecanismo aplicável quando houver transferência internacional. Em incidente que possa acarretar risco ou dano relevante, o controlador avalia e comunica ANPD e titulares no prazo regulamentar de três dias úteis a partir do conhecimento, ressalvado prazo de legislação específica. [LGPD](https://planalto.gov.br/ccivil_03/_ato2015-2018/2018/lei/l13709compilado.htm) · [Transferência internacional e Resolução 19](https://www.gov.br/anpd/pt-br/assuntos/assuntos-internacionais/transferencia-internacional-de-dados) · [Incidentes e Resolução 15](https://www.gov.br/anpd/pt-br/canais_atendimento/agente-de-tratamento/comunicado-de-incidente-de-seguranca-cis)

## Checklist técnico para implantação

- [ ] Registrar HEAD, migrations, configuração, marcas e responsáveis. Segregar VPS de homologação, banco, credenciais e rotas da produção. Secret store por serviço/ambiente, menor privilégio, expiração e rotação. Configuração e evidências só com referências, sem valores de segredo ou payloads nos logs.
- [ ] Executar os ensaios offline deste pacote e os testes existentes do canal. Exercitar assinatura/sessão inválida, tenant errado, duplicata, timeout/reinício, fila sem duplicidade, opt-out, entrega ao humano e restauração antes de qualquer janela externa.
- [ ] Verificar health da API e banco, alerta de indisponibilidade/backlog/429/entrega incerta, idade da fila, revisão de erros sem PII, backup privado restaurável e reaplicação de eliminações antes de reabrir acesso. Ensaiar revogação de credenciais, pausa por canal e continuidade fora do Connect.
- [ ] Revisar os bloqueios técnicos do `GET /api/v1/connect/rc/official-1775` no ambiente autorizado. Este preflight não verifica aprovações na Meta, contratos, consentimento real ou evidência operacional externa.
- [ ] Só abrir a etapa autorizada, inicialmente para a conta/origem e participantes aprovados. Registrar início e término, observar saúde, erros, resposta humana, supressão e incidentes. A autorização de um canal não libera os demais.

### WhatsApp Cloud API e número oficial 1775

Decisão de 07/12/2026: único número empresarial do Connect e da Soprana = **+55 21 99890-1775** (`+5521998901775`). O piloto no WhatsApp pessoal final 7192 foi eliminado.

1. **Número de teste Meta.** Usar app e WABA de teste. Confirmar a versão Graph suportada pelo ambiente e pelo app, ativos e inscrever o app no WABA. Separar `whatsapp_business_messaging` para mensagens e `whatsapp_business_management` para gestão de ativos/templates conforme o fluxo. Confirmar nível de acesso e App Review no Dashboard. Usar destinatários aprovados no número de teste. O token de serviço, App Secret e verify token são credenciais distintas. [Plataforma WhatsApp](https://developers.facebook.com/documentation/business-messaging/whatsapp/overview/) · [Referência WABA](https://developers.facebook.com/docs/graph-api/reference/whats-app-business-account/)
2. **Webhook.** O GET de verificação valida o token e retorna o challenge. O POST verifica `X-Hub-Signature-256` sobre os bytes originais, WABA/número cadastrados e tamanho do corpo. Remover query e cabeçalhos dos logs da borda e API. Fazer ACK após persistência idempotente. Testar assinatura errada, conta indevida, WAMID redeliverado, status fora de ordem e resultado incerto antes de autorizar saída. [Webhooks Meta](https://developers.facebook.com/docs/graph-api/webhooks/getting-started/)
3. **Templates e custos.** Usar apenas utility aprovado para finalidade, idioma e marca no catálogo privado. Fora da janela de atendimento de 24 h, respeitar a política de templates. Proibir nome de exame, diagnóstico, resultado e identificadores sensíveis no template. Usar tabela de preços Meta para Brasil por categoria de template entregue, considerando regras da janela, volume, eventual tarifa do parceiro e tributos. A Meta documenta gratuidade para mensagens de serviço e para mensagens utility em resposta ao usuário na janela aplicável. [Templates](https://developers.facebook.com/docs/graph-api/reference/whats-app-business-hsm/) · [Preços Meta](https://whatsappbusiness.com/products/platform-pricing/)
4. **Homologação assistida do 1775.** Somente após a etapa de teste Meta (quando necessária), a confirmação da elegibilidade/compliance da coexistência pela Meta/parceiro e a autorização específica para registrar o número. Atendimento só humano, lista fechada de testadores, pausa imediata e fallback para o app Business. Usar WABA e Phone Number ID corretos, escopo limitado a participantes aprovados (até cinco no RC), sem importar histórico. Ensaiar `messages` e `smb_message_echoes`, opt-out e atendimento pelo Business App, e confirmar um intake/lead por evento no funil. Abrir em modo só de entrada, observar eco/status e fazer um envio humano controlado somente com autorização da etapa. Voltar a só entrada/pausado se o gate falhar. A operação gradual só começa após a homologação assistida assinada. [Onboarding para coexistência](https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/onboarding-business-app-users/) · [Runbook do RC](CONNECT_CLOUD_ATIVACAO.md)

### Instagram Direct e chat público

| Frente | Contrato e provas | Sequência e desligamento |
|---|---|---|
| Direct | Instagram API with Instagram Login, conta profissional, `instagram_business_basic` e `instagram_business_manage_messages`, acesso adequado à conta e App Review conforme o caso. Inscrever o evento de mensagens, verificar challenge/HMAC, resolver conta/tenant no servidor, deduplicar por MID e cifrar IGSID. Responder a conversa iniciada pelo usuário na janela padrão de 24 h. Excluir extensões Human Agent da primeira janela. Validar opt-out, handoff e ausência de retransmissão após timeout ambíguo. [Instagram Messaging](https://developers.facebook.com/documentation/business-messaging/instagram-messaging) · [Escopos e janela](https://developers.facebook.com/documentation/business-messaging/instagram-messaging/changelog/) | Laboratório → perfil de teste → só entrada em um tenant → saída com aprovação humana. Pausar conta e voltar à caixa nativa se perder roteamento, assinatura ou continuidade. |
| Chat | Same-origin HTTPS, host e Origin exatos por marca e proxy confiável. Cookie `__Host-` com `Secure`, `HttpOnly`, `Path=/`, sem `Domain` e `SameSite=Strict`; CSRF separado para operações de sessão. CSP restritiva, `no-store`, texto renderizado com escape, limites por origem/IP pseudonimizado e por sessão antes de ler corpo. Aviso versionado, expiração, exclusão e fallback para atendimento humano. Testar 320/1024 px, acessibilidade, sessão expirada, CSRF, isolamento e renovação. [OWASP CSRF](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html) · [Cookies MDN](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie) | Prévia privada → canário de um domínio e horário → segundo domínio após aprovação própria. Pausar novas sessões e envios, preservar rota de contato humano e dados retidos pela política. |

Os dois laboratórios atuais continuam simulados. O adaptador real de Direct e a borda do chat exigem trabalho e revisão próprios antes da janela externa.

### LLM oficial da Anthropic

Ensaiar primeiro Haiku 5.5 para seleção de IDs. Medir Sonnet 5.5 nas falhas de qualidade e usar Opus 5.5 só como referência de custo. Registrar o ID exato do modelo no workspace e revalidar catálogo, cobrança e capacidades antes da etapa. O adapter futuro deve usar `anthropic==2.14.0` revisado, Messages API, `max_retries=0`, limite explícito de saída, deadline cancelável sobre os timeouts do cliente, sem redirecionamento/proxy implícito, sem ferramentas, caching ou streaming no primeiro ensaio. Reserva diária continua canônica no Connect. Verificar consumo de entrada/saída, fallback determinístico, dedupe e teto por marca. Credencial de projeto segregada no servidor e rotação testada, sem chave em browser, CLI, log ou fixture. A instalação isolada deste SDK usa `httpx2` e o ensaio observou a autenticação Bearer produzida pelo SDK. A aplicação mantém suas dependências atuais. [SDK Python](https://platform.claude.com/docs/en/api/sdks/python) · [Modelos e IDs](https://platform.claude.com/docs/en/models/overview) · [Erros da API](https://platform.claude.com/docs/en/api/errors)

Enviar ao modelo apenas IDs e vocabulário controlado já autorizados. Fixar fixtures para recusa de dado pessoal, resultado livre, edição fora da versão publicada, timeout, 429 e falha do provedor. Resposta estruturada continua sujeita às guardas locais e revisão humana. Validar DPA, retenção efetiva do workspace/modelo e eventual ZDR em contrato antes de qualquer processamento aplicável. Em degradação ou estouro, voltar ao fluxo determinístico. [Retenção da API](https://platform.claude.com/docs/en/build-with-claude/api-and-data-retention) · [Termos comerciais e DPA](https://www.anthropic.com/legal/commercial-terms)

| Modelo | US$/milhão, entrada / saída | Cenário ilustrativo mensal |
|---|---:|---:|
| `claude-haiku-5-5` | 0,10 / 0,50 no patamar de entrada até 100 mil tokens | US$ 2 |
| `claude-sonnet-5-5` | 2 / 10 | US$ 40 |
| `claude-opus-5-5` | 4 / 20 | US$ 80 |

Tabela consultada em 28/11/2026. Cenário de 10 mil chamadas com 1.000 tokens de entrada e 200 de saída cada, sem cache, ferramentas, adicionais de região, impostos ou câmbio. O consumo real varia por modelo e mensagem. [Preços Claude API](https://platform.claude.com/docs/en/about-claude/pricing)

### Pix e conciliação

| PSP / produto | API, prova e certificado | Tarifa pública consultada em 28/11/2026 |
|---|---|---|
| Efí API Pix | Cob/CobV e QR/copia e cola, `txid`, consulta por `endToEndId`, OAuth2 e certificado cliente PEM/P12 por ambiente. Webhook mTLS com CA do provedor. [Credenciais](https://dev.efipay.com.br/docs/api-pix/credenciais/) · [Webhook](https://dev.efipay.com.br/docs/api-pix/webhooks/) · [Consulta Pix](https://dev.efipay.com.br/docs/api-pix/gestao-de-pix/) | 1,19% para Cob/CobV dinâmicos via API. [Tarifas Efí](https://sejaefi.com.br/tarifas) |
| Asaas cobranças | ID de cobrança `PIX`, endpoint de QR e copia e cola, API key por ambiente. Webhook com `asaas-access-token` separado e dedupe por ID do evento. Exigir consulta do pagamento e relação com o extrato. O fluxo documentado usa TLS e token. [Cobrança](https://docs.asaas.com/docs/cobrancas-via-pix) · [Webhook](https://docs.asaas.com/docs/receba-eventos-do-asaas-no-seu-endpoint-de-webhook) | R$ 1,99 por recebimento de cobrança após a promoção publicada. Confirmar condições, franquias por produto e conta. [Pix PJ Asaas](https://www.asaas.com/pix-asaas) |
| Mercado Pago Checkout Transparente via Orders | QR/copia e cola, token, order/transaction ID e `X-Idempotency-Key`. Verificar webhook de `orders` e confirmar a ordem na API. A variante de integrações QR Code tem exceção documentada de assinatura. Homologar o produto exato e manter consulta como prova. [Pix Orders](https://www.mercadopago.com.br/developers/pt/docs/checkout-api-orders/payment-integration/websites/pix) · [Webhooks](https://www.mercadopago.com.br/developers/en/docs/checkout-api-orders/resources/notifications/webhooks) | 0,99% Pix no Checkout divulgado. Confirmar aplicabilidade ao produto e conta. [Checkout](https://www.mercadopago.com.br/ferramentas-para-vender/check-out) |
| Inter Empresas API Pix | Cob/CobV por `txid`, integração com certificado e chave, OAuth2 e webhook correspondente à API contratada. Confirmar autenticação do callback, ambiente sandbox e extrato/granularidade de conciliação. [Portal do Inter](https://developers.inter.co/duvidas-frequentes) | Cotação necessária para Cob/CobV, liquidação e manutenção. |

Para 1.000 cobranças pagas de R$ 120, o comparador estima R$ 1.428 (Efí), R$ 1.990 (Asaas) e R$ 1.188 (Mercado Pago), antes de arredondamento por operação, mínimos, adicionais, transferência, suporte e custos de certificados/processos. O Financeiro deve cotar cenários baixo/base/pico, verificar prazo líquido e devolução, impostos, conta de destino, renovação/teste de chaves e trabalho de exceções. Certificados e chaves são exclusivos por ambiente/recebedor, com validade monitorada, armazenamento restrito e rotação ensaiada. [Manual Pix BCB](https://www.bcb.gov.br/content/estabilidadefinanceira/pix/Regulamento_Pix/II_ManualdePadroesparaIniciacaodoPix.pdf)

Usar obrigação e receita canônicas do 09-A, aprovação humana antes da cobrança, QR/copia e cola com expiração. Conciliar webhook durável com consulta PSP e extrato por conta, referência persistente/txid, endToEndId ou ID equivalente, valor/moeda e estado. Só uma baixa por liquidação válida, preservando vínculo já existente com paciente/exame/NFS-e. Testar duplicata, desordem, timeout, reversão, parcial, excedente e tardio. Pausar emissão/aviso em incidente e seguir recebendo para conciliação segura. Revisar exceções sem repetir cobrança ou devolver automaticamente.

### MCP local e acesso remoto futuro

O cliente local pode iniciar `python -m app.mcp_local.server` via stdio, compatível com `2025-11-25`. Use um cliente compatível ou Inspector validado para essa revisão. Exercitar `initialize`, `tools/list`, `tools/call`, negação de escrita e do tenant errado, projeção de conteúdo realmente público e token sem permissão. A API simulada do teste escuta apenas loopback, em porta efêmera. Para um ensaio local com API M15 de homologação, reutilizar o bearer individual com menor papel e catálogo público revisado. [Protótipo MCP](../painel-soprolife/nucleo-m15/app/mcp_local/README.md) · [Cliente/Inspector oficial](https://py.sdk.modelcontextprotocol.io/run/)

Para acesso remoto planejar gateway separado via **Streamable HTTP** sobre TLS, alvo atual `2026-07-28` stateless. Verificar compatibilidade de cada host antes de aprovar o protocolo remoto. OAuth 2.1 com metadados de recurso protegido (RFC 9728), descoberta do authorization server e fluxo com PKCE. Validar emissor, audience/recurso, escopos, expiração, revogação, Origin e tenant no servidor, com 401/403 distintos e sem repasse de tokens do host. RBAC das APIs canônicas e as três ferramentas GET permanecem a fronteira funcional. Ensaiar escopo mínimo, token de outra audiência, substituição de tenant, auditoria agregada e revogação em todas as instâncias. Nunca combinar este endpoint com a porta do stdio ou publicar MCP de escrita. [Versões MCP](https://modelcontextprotocol.io/docs/2026-07-28/learn/versioning) · [Autorização](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) · [Revisão stateless](https://blog.modelcontextprotocol.io/posts/2026-07-28/)

### Critérios de aprovação e rollback

- **Proposta inicial para a homologação assistida do 1775.** Observar 48 h e pelo menos 20 callbacks legítimos de participantes aprovados, ACK P95 até 2 s, item elegível mais antigo do outbox até 300 s e erros técnicos até 1% (100 pontos-base, excluir bloqueios intencionais). Zero incidente crítico de privacidade/segurança, cruzamento de marca e duplicidade confirmada. A janela de observação não amplia a janela de mensagem. Se faltar amostra, manter o gate pendente ou aprovar formalmente extensão em vez de presumir sucesso.
- **Demais frentes.** Direct/chat exigem continuidade humana/opt-out e isolamento antes de ampliar. LLM exige zero publicação sem revisão, zero vazamento no conjunto sintético e conformidade com teto. Pix exige zero baixa/cobrança duplicada e tratamento explícito de todas as divergências. MCP exige zero leitura fora do papel/tenant e zero escrita. Operações e responsável técnico aprovam cada avanço, com Privacidade/Segurança e Financeiro quando aplicável.
- **Suspensão.** Falha em isolamento, consentimento, baixa, duplicidade, privacidade, saúde ou fila fora do SLO pausa o canal. Para WhatsApp usar só entrada ou pausa total conforme o incidente, manter Business App e evidência, drenar após reconciliação. Desligar widget/Direct por origem/conta, LLM volta ao determinístico, Pix suspende emissão sem apagar conciliação, MCP revoga acesso. Se precisar reverter binário, seguir bundle/HEAD anterior e schema compatível. Preservar outbox/trilha e restaurar backup segregado, com reaplicação das eliminações antes de reabrir. Reaprovar o gate após correção.

## Validação offline reproduzível

A partir de `painel-soprolife/nucleo-m15`, usar o venv de testes e os comandos abaixo. O manifesto aceita somente a topologia sintética, calcula cenários e confere amostras agregadas. `sample: null` deixa a medição pendente. Saída 0 indica manifesto válido, 1 indica amostra sintética fora da meta e 2 indica manifesto inválido. Todos os resultados mantêm a liberação externa bloqueada.

```bash
python scripts/check_connect_external_readiness.py fixtures/connect/external_readiness/offline.json
python -m pytest -q tests/test_connect_external_readiness.py
# Em venv descartável dedicado ao SDK, com o pacote oficial anthropic==2.14.0 já preparado.
python scripts/check_connect_llm_sdk.py
```

O ensaio do SDK usa `MockTransport`, bloqueia conexões de socket e não lê credenciais do ambiente. Nenhum dos validadores modifica configuração de execução, chama provedor ou autoriza uma etapa.
