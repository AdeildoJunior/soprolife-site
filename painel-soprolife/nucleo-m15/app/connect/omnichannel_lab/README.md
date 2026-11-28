# CONNECT-08-B — laboratório omnicanal persistente

O laboratório usa as rotas autenticadas existentes da caixa para assumir, confirmar uma pessoa do CRM e responder. O adaptador recebe os eventos de chat e Direct e grava o aceite do outbox no PostgreSQL. O histórico do widget lê a mensagem cifrada da caixa por referência ao aceite. A expiração e o expurgo existentes também se aplicam a essa leitura.

## Executar em ambiente isolado

1. Em um PostgreSQL local descartável e exclusivo, configure `M15_DATABASE_URL`, aplique `alembic upgrade head` e execute `app/connect/omnichannel_lab/schema.sql` nesse mesmo banco.
2. Configure `M15_CONNECT_ENABLED=true`, `M15_CONNECT_OMNICHANNEL_LAB=true`, persistência `database` e transporte `simulated`. Use duas chaves sintéticas distintas de pelo menos 32 bytes para `M15_CONNECT_SIM_SECRET` e `M15_CONNECT_IDENTITY_KEY`, além da chave de conteúdo independente exigida pelo Connect.
3. O widget fica em `/api/v1/connect/lab/widget`. No navegador, sirva a aplicação por HTTPS local sob uma das duas origens reservadas de SITES. Cookie, Origin e host devem corresponder. Os testes usam TestClient com a origem HTTPS fictícia e dispensam DNS, proxy e porta HTTP.
4. Para exercitar o fluxo completo, defina `M15_TEST_POSTGRES_URL` apontando ao servidor PostgreSQL **de testes** e rode `python -m pytest -q tests/test_connect_omnichannel_database.py tests/test_connect_omnichannel_lab.py` no diretório nucleo-m15. A fixture cria um banco próprio nesse servidor.

O POST em `/api/v1/connect/lab/instagram` recebe o envelope sintético assinado. As operações do widget são POST no mesmo prefixo (`open`, `message`, `poll`, `close`). As sessões duram 30 minutos, registram a finalidade de atendimento, a versão do aviso e o encerramento. O banco guarda os verificadores HMAC do cookie e do CSRF. A triagem e a identificação usam os controles do Connect. O atendimento iniciado no canal não concede consentimento de marketing.

---

## Histórico da 08-A — contrato original em memória

Laboratório invocado em memória, com relógio injetado e contas fictícias. Não há cadastro de adaptador no Connect, endpoint público, cliente HTTP ou widget instalado. Cada instância simula ambas as marcas.

## Instagram Direct

O caminho escolhido é Instagram API with Instagram Login para contas profissionais. Antes de qualquer ativação, determinar versão suportada da Graph, nível de acesso e App Review conforme as contas atendidas, confirmar permissões (incluindo instagram_business_manage_messages), inscrever o campo messages e manter token e segredo por configuração protegida. Uma conexão de atendimento depende de a pessoa iniciar a conversa. O ingresso em produção precisaria atender o desafio GET com verify token e verificar X-Hub-Signature-256 sobre os bytes originais do POST. O laboratório implementa a segunda verificação. Destinatário e perfil devem coincidir com a conta registrada pelo servidor. Entradas de texto viram eventos; ecos e notificações sem texto não criam conversas.

O contrato futuro de saída é POST em graph.instagram.com/{versão}/{ig_user_id}/messages com recipient.id igual ao IGSID da conversa e message.text igual ao texto aprovado. O IGSID deverá ser obtido de endereço cifrado vinculado à conta, nunca de um nome pesquisado. A simulação devolve um recibo local. Repetição da mesma chave do outbox recupera o recibo. A API real exigirá classificação de falha antes e depois do envio e reconciliação de resultados incertos. A idempotência local não implica garantia de idempotência da Graph.

A política local aceita somente respostas na janela de 24 horas desde a mensagem do usuário. A Meta documenta extensões específicas, inclusive para certas conversas iniciadas por anúncio e para atendimento humano autorizado; ambas ficam fora do laboratório. [Coleção oficial Meta](https://www.postman.com/meta/instagram/documentation/6yqw8pt/instagram-api) · [Changelog oficial](https://developers.facebook.com/documentation/business-messaging/instagram-messaging/changelog)

## Chat próprio dos dois sites

Contrato previsto para uma rota same-origin em cada site. O servidor resolve marca e conta a partir do host configurado, valida Origin exata e não aceita tenant, papel ou remetente fornecidos pelo navegador. Os dois domínios .example simulam os sites. A camada HTTP futura deve emitir cookie __Host-connect com Secure, HttpOnly, SameSite=Strict, Path=/ e sem Domain; o token CSRF separado vai em cabeçalho. Aplicar Cache-Control: no-store, HTTPS e renderização como texto. [OWASP Session Management](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html)

| Operação proposta | Protótipo | Contrato |
|---|---|---|
| Abrir | open_chat | Aceite explícito do atendimento, origem configurada e chave de origem de tráfego calculada pelo servidor. Sessão de 30 minutos. |
| Escrever | chat | Cookie e CSRF válidos, ID de mensagem para reentrega, texto limitado. |
| Ler respostas | poll | Mesmas provas de sessão, cursor por sessão e página de até 20 respostas humanas. |
| Encerrar | close_chat | Revoga a sessão e bloqueia novos envios ao visitante. |

A abertura autoriza apenas atendimento naquela sessão. A mensagem iniciada pelo usuário no Instagram também não concede permissão de marketing. Na integração futura registrar finalidade, versão do aviso, instante e revogação; revalidar consentimento e bloqueios do CRM no despacho. O laboratório mantém apenas o estado volátil de sessão e bloqueio.

## Caixa, identidade, Soprana e outbox

ParsedInbound contém InboundEvent com marca, canal, conta, referência HMAC e UntrustedText. O identificador transitório tem tipo igsid ou session. Sessão do navegador e IGSID não provam identidade civil; não pesquisar pacientes por nome, fundir canais nem criar vínculo automático. O diretório do CRM só poderá sugerir vínculo dentro da marca, com confirmação humana. A caixa existente será dona da conversa, atribuição e bloqueios. A Soprana receberá o evento pelas guardas do motor; o teste exercita a triagem real de pedido de atendente. A decisão e a resposta humana retornam pelo contrato OutboundMessage. Nenhum desses componentes recebe gravação do laboratório.

Os limites locais por conta, remetente, origem de tráfego e leitura precedem o aceite. O serviço usa lock e limites de capacidade de sessão, recibos e entregas. Campos de controle e chaves são gerados ou conferidos pelo servidor. São limites de simulação em processo único. Antes de servir tráfego público, implementar limites distribuídos também na borda antes da leitura do corpo, armazenamento transacional com expiração, tratamento de payload inválido com erros HTTP sanitizados, índices de endereço cifrado e reautorização no despacho. O ambiente de ensaio usa apenas fixtures e reiniciar a instância apaga seu estado.
