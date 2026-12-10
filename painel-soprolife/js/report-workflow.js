/* M24C — atribuição médica e workspace clínico controlado.
 *
 * A feature continua default-off em duas camadas. Quando explicitamente
 * habilitada, todo JSON/PDF usa o cliente autenticado window.SoproM15;
 * nenhum documento, identidade de paciente ou interpretação entra em
 * localStorage, URL pública ou snapshot estático.
 */
(function () {
  "use strict";
  function uiIcon(name) { return window.SoproIcons ? window.SoproIcons.svg(name) : ""; }


  const SECTION_ID = "laudos-espirometria";
  const ROOT_ID = "reportWorkflowRoot";
  const CONFIG_URL = "data/m15-config.json";
  // M25.27 — teto da espera pelo núcleo M15, em ciclos de 200 ms (~6 s). Não
  // é polling de dado: é a janela em que um script `defer` legitimamente
  // ainda não executou. Passou disso, é falha — e falha se mostra.
  const CLIENT_MAX_WAITS = 30;
  // M25.18 — a faixa "PILOTO INTERNO — DOCUMENTO NÃO ASSINADO — NÃO LIBERAR
  // AO PACIENTE" saiu.
  //
  // Ela descrevia um protótipo; o fluxo virou operação real, com paciente
  // real e assinatura qualificada aplicada FORA do sistema. Manter um alarme
  // vermelho permanente no topo de uma tela usada todo dia não informa mais
  // nada — vira ruído que se aprende a ignorar, inclusive quando um aviso de
  // verdade aparecer no mesmo lugar.
  //
  // O que substitui NÃO é silêncio: o estado do documento passou a dizer
  // exatamente o que falta ("Concluído — aguardando assinatura qualificada"),
  // no lugar onde a informação é usada.
  const MAX_UPLOAD_BYTES = 25 * 1024 * 1024;
  // M25.12 — o código institucional de espirometria é SEMPRE emitido por
  // `app/ids.py` como `ESP-` + 6 dígitos zero-preenchidos. Nenhum caminho do
  // sistema produz letras depois do hífen. A expressão continua a mesma; o
  // que mudou é que a recusa agora é explicada na tela em vez de bloquear o
  // envio silenciosamente (ver `renderExamLocator`).
  const EXAM_CODE_RE = /^ESP-\d{1,9}$/i;
  const EXAM_CODE_HINT = "ESP- seguido só de números, por exemplo ESP-000001.";
  // M25.15 — o localizador passou a aceitar também o código do LAUDO. Antes
  // digitar um LAU- era um beco sem saída ("formato não reconhecido"), ainda
  // que seja o código que aparece em quase toda conversa sobre um laudo.
  const REPORT_CODE_RE = /^LAU-\d{1,9}$/i;
  const EXAM_SEARCH_HINT =
    "Nome do paciente, código do exame (ESP-000001) ou do laudo (LAU-000001).";
  const UF_VALUES = [
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT",
    "MS", "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN", "RS", "RO",
    "RR", "SC", "SP", "SE", "TO",
  ];
  const ORIGINS = [
    ["pastore", "Pastore"],
    ["coworking", "coworking"],
    ["residencial", "residencial"],
    ["clinica_parceira", "clínica parceira"],
    ["empresa_pcmso", "empresa / PCMSO"],
    ["outro", "outro"],
  ];
  const REASSIGN_REASONS = [
    ["assignment_correction", "Correção de atribuição"],
    ["physician_unavailable", "Médico indisponível"],
    ["profile_suspended", "Perfil suspenso"],
    ["operational_redistribution", "Redistribuição operacional"],
  ];
  // M25.2 — confirmações conscientes exigidas pela API. O texto exato é
  // parte do contrato: nenhum clique isolado assina ou libera um laudo.
  const RELEASE_CONFIRMATION = "ASSINAR E LIBERAR";
  const ADDENDUM_CONFIRMATION = "PUBLICAR ADENDO";

  // ================================ M26.25 — UMA área de conclusões rápidas
  //
  // O QUE HAVIA. Duas listas de botões, visualmente parecidas, com
  // significados diferentes:
  //
  //   1. os chips de CONCLUSÃO, que definem `conclusion_code` — o campo que
  //      o servidor exige em três camadas para concluir um laudo;
  //   2. as "frases frequentes" (M26.12), que só preenchiam o "Texto final".
  //
  // A médica clicava nas frases, o texto final ficava exatamente como ela
  // queria, e o sistema continuava pedindo uma conclusão. A M26.23 passou a
  // EXPLICAR o bloqueio; ela não removeu a duplicidade que o produzia.
  //
  // O INVENTÁRIO, feito nesta etapa, mostrou que a duplicidade era quase
  // total: das 5 frases frequentes, TRÊS eram, caractere por caractere, o
  // `full_text` de uma entrada que já existia no catálogo fechado do
  // servidor (`app/services/report_conclusions.py`):
  //
  //   "Espirometria dentro dos limites da normalidade."  = NORMAL
  //   "Distúrbio ventilatório obstrutivo leve."          = DVO_LEVE
  //   "Sem resposta significativa ao broncodilatador."   = RBD_NEGATIVO
  //
  // Essas três saem da lista de frases: clicar na sigla correspondente já
  // escreve o mesmo texto E define o código. Nada se perdeu — o que sumiu
  // foi o caminho que parecia concluir o laudo e não concluía.
  //
  // As duas restantes NÃO são conclusões autônomas; nenhuma delas descreve
  // um distúrbio ventilatório nem cabe sozinha como conclusão de um exame.
  // Elas continuam disponíveis, mas como COMPLEMENTOS declarados: outro
  // bloco, outro nome, outra forma, e um aviso literal de que complemento
  // nenhum conclui o laudo.
  //
  // A fonte canônica das conclusões continua sendo o servidor, e continua
  // sendo só ele: a sigla e o qualificador são DERIVADOS do rótulo que
  // `catalogo-conclusoes` devolve (ver `siglaDe`, abaixo). Nenhum código,
  // texto clínico ou regra de obrigatoriedade nasce neste arquivo.
  const TEXT_COMPLEMENTS = [
    {
      chave: "volumes-pulmonares",
      rotulo: "Volumes pulmonares",
      texto: "Sugerido complementar com volumes pulmonares.",
    },
    {
      chave: "cvf-vef1-reduzidos",
      rotulo: "CVF e VEF1 reduzidos",
      texto: "Redução de CVF e VEF1 isolados.",
    },
  ];

  // A SIGLA É DERIVADA DO SERVIDOR, não escrita aqui.
  //
  // O catálogo do servidor já nasceu com uma abreviação por entrada
  // (`short_label`, em `report_conclusions.py`), no formato "família +
  // grau". Essas abreviações são boas — e o requisito era preservar as que
  // fossem boas. O que faltava não era inventar siglas novas: era dar
  // FORMA a essas, separando o que se procura (a família) do que qualifica
  // (o grau).
  //
  // Por isso a divisão é mecânica: primeira palavra = sigla, resto =
  // qualificador. Nenhuma palavra clínica é digitada neste arquivo, e é
  // essa a razão de a regra ser assim. Se a sigla e o grau morassem num
  // mapa aqui, o navegador passaria a ter uma SEGUNDA versão do catálogo,
  // livre para divergir da do servidor — e um grau errado ao lado de uma
  // sigla certa é exatamente o tipo de divergência que ninguém percebe até
  // ela já estar num laudo assinado.
  //
  // O mapa de exceções abaixo existe só para o que NÃO é clínico.
  const SIGLA_OVERRIDES = {
    // "Personalizado" tem 13 caracteres: não cabe como sigla, e não
    // descreve nada clínico — é o nome do caminho de texto livre.
    PERSONALIZADO: { sigla: "LIVRE", grau: "texto próprio" },
  };

  function siglaDe(opcao) {
    const forcada = SIGLA_OVERRIDES[opcao.codigo];
    if (forcada) return forcada;
    const partes = String(opcao.rotulo || opcao.codigo).trim().split(/\s+/);
    return { sigla: partes[0].toUpperCase(), grau: partes.slice(1).join(" ") };
  }

  // Ordem das famílias na tela. As chaves são os `grupo` que o servidor
  // devolve em `catalogo-conclusoes` — identificadores, não texto clínico.
  // Um grupo que o servidor invente e que não esteja aqui NÃO some da
  // tela: cai em "Outras", no fim.
  const CONCLUSION_GROUP_ORDER = [
    "normal", "obstrutivo", "restritivo", "misto", "inespecifico",
    "personalizado",
  ];

  // Só o que a capitalização automática não resolve (acento, e o nome do
  // caminho de texto livre).
  const CONCLUSION_GROUP_LABELS = {
    inespecifico: "Inespecífico",
    personalizado: "Texto livre",
  };

  function grupoRotulo(chave) {
    return CONCLUSION_GROUP_LABELS[chave]
      || chave.charAt(0).toUpperCase() + chave.slice(1);
  }

  // NAO_ALTERNA — por que tocar de novo na sigla já escolhida não apaga.
  //
  // Os chips de conclusão e de pós-broncodilatador eram ALTERNADORES: o
  // segundo clique no mesmo código zerava a escolha. Em touchscreen isso é
  // uma armadilha — um toque duplo acidental desfazia `conclusionCode` sem
  // nenhum sinal na tela, e o laudo voltava a ser inconcluível sem que nada
  // parecesse ter mudado. A partir da M26.25 o segundo toque é inerte, e
  // limpar é um ato próprio: o botão "Limpar conclusão" / "Limpar
  // complemento", que só aparece quando existe escolha para desfazer.
  //
  // A semântica de domínio não muda: `conclusionCode` vazio continua
  // significando "sem conclusão" e continua bloqueando a conclusão do
  // laudo, com o mesmo motivo na tela. O que mudou foi só o gesto que leva
  // até lá — de acidental para deliberado.

  // M26.12 — mesmos três motivos fechados que o backend aceita em
  // `ReportCorrectionReason` (`schemas.py`), reaproveitados tanto pelo
  // formulário de auto-serviço da médica (`reportCorrectionForm`, abaixo)
  // quanto pela devolução administrativa (`renderReturnCorrectionAction`).
  const CORRECTION_REASONS = [
    ["clinical_correction", "Correção clínica"],
    ["identification_correction", "Correção de identificação"],
    ["technical_document_correction", "Correção técnica do documento"],
  ];
  const CORRECTION_REASON_LABELS = Object.fromEntries(CORRECTION_REASONS);

  // ------------------------------------------ M25.24 — ajuda contextual
  //
  // Catálogo ÚNICO de explicações da área médica. Cada texto descreve o que
  // o controle faz de fato — nunca o que seria bom que ele fizesse. Se uma
  // regra clínica mudar, o texto muda junto; nenhum destes textos existe
  // para "vender" um comportamento que o servidor não implementa.
  //
  // REGRA DE PRIVACIDADE: só cabe aqui explicação FUNCIONAL. Nenhum nome de
  // paciente, valor, número de negócio ou informação administrativa entra
  // neste catálogo — os textos são estáticos e iguais para todo mundo, e é
  // essa estaticidade que garante que uma bolha de ajuda nunca vaze dado.
  const HELP = {
    "assinatura-externa": {
      rotulo: "Ajuda sobre a assinatura externa",
      texto:
        "Laudos que você já concluiu clinicamente e que ainda precisam da "
        + "sua assinatura qualificada, aplicada fora deste painel. Baixe, "
        + "assine com o seu certificado e devolva os arquivos aqui.",
    },
    "assinatura-contador": {
      rotulo: "Ajuda sobre o número ao lado do título",
      texto:
        "Quantos laudos seus estão aguardando assinatura neste momento. O "
        + "número vem do servidor e some sozinho conforme os assinados "
        + "voltam.",
    },
    "assinatura-selecionar-todos": {
      rotulo: "Ajuda sobre selecionar todos",
      texto:
        "Marca todos os laudos desta lista de uma vez. Com tudo marcado, o "
        + "mesmo botão limpa a seleção.",
    },
    "assinatura-baixar": {
      rotulo: "Ajuda sobre baixar selecionados",
      texto:
        "Um laudo baixa como PDF. Dois ou mais são reunidos num único ZIP. "
        + "Assine os arquivos como eles foram baixados: reimprimir ou "
        + "exportar de novo altera o PDF e o envio de volta é recusado.",
    },
    "assinatura-enviar": {
      rotulo: "Ajuda sobre enviar os PDFs assinados",
      texto:
        "Depois de assinar por fora, envie vários PDFs de uma vez ou um ZIP "
        + "com todos. Nada é gravado antes de você conferir a lista que "
        + "aparece na tela.",
    },
    "meus-laudos": {
      rotulo: "Ajuda sobre Meus laudos",
      texto:
        "Somente os laudos atribuídos ao seu perfil médico que ainda exigem "
        + "alguma ação sua. Exames de outras médicas nunca aparecem aqui. "
        + "Laudos com PDF assinado já recebido, entregues ou substituídos "
        + "por corretiva saem da fila e continuam em “Históricos”; exames "
        + "encerrados como histórico também saem.",
    },
    "status-filtro": {
      rotulo: "Ajuda sobre o filtro de estados",
      texto:
        "Filtra a fila por etapa do laudo. Cada etapa é explicada na frase "
        + "logo abaixo do campo quando você a escolhe.",
    },
    "exame-mir": {
      rotulo: "Ajuda sobre o exame técnico da MIR",
      texto:
        "PDF original produzido pelo equipamento. Ele nunca é alterado, "
        + "assinado por cima nem substituído pelo laudo — fica guardado como "
        + "está e continua disponível junto com o laudo.",
    },
    "laudo-soprolife": {
      rotulo: "Ajuda sobre o laudo SoproLife",
      texto:
        "Documento médico produzido aqui no Centro de Comando, com a sua "
        + "interpretação. É ele que recebe a sua assinatura — o exame do "
        + "equipamento continua sendo anexo.",
    },
    "adendo": {
      rotulo: "Ajuda sobre adendo",
      texto:
        "Cria uma versão complementar do laudo já concluído, sem apagar nem "
        + "reescrever a anterior. As duas versões continuam existindo e "
        + "acessíveis.",
    },
    "documento-corretivo": {
      rotulo: "Ajuda sobre documento corretivo",
      texto:
        "Abre um laudo NOVO que substitui o anterior por erro. O documento "
        + "antigo não é apagado: ele passa a apontar para o corretivo, e o "
        + "corretivo nasce marcado como tal. Para complementar sem "
        + "substituir, use adendo.",
    },
    "motivo-correcao": {
      rotulo: "Ajuda sobre o motivo técnico da correção",
      texto:
        "Registra POR QUE o laudo está sendo refeito. O motivo fica na "
        + "auditoria do documento corretivo e não aparece dentro do PDF "
        + "clínico.",
    },
    "corrigido": {
      rotulo: "Ajuda sobre a marca de corrigido",
      texto:
        "Este laudo substitui um anterior. O documento substituído continua "
        + "guardado e localizável.",
    },
    // ------------------------------------------------------- M26.25
    // Os textos abaixo substituem parágrafos que ficavam permanentemente
    // abertos na bancada. O conteúdo é o mesmo; o que mudou é que ele só
    // ocupa a tela quando alguém pede.
    "conclusoes-rapidas": {
      rotulo: "Ajuda sobre as conclusões rápidas",
      texto:
        "Cada sigla é uma conclusão completa: ao tocar nela o sistema "
        + "escolhe a conclusão do exame E escreve o texto por extenso no "
        + "laudo, que você pode reescrever à vontade depois. O grau é "
        + "decisão exclusivamente sua — o sistema não calcula nem sugere. "
        + "No computador, passe o mouse ou o teclado por uma sigla para ler "
        + "o texto antes de escolher; no celular, o texto aparece logo "
        + "abaixo assim que você toca.",
    },
    "complementos-texto": {
      rotulo: "Ajuda sobre os complementos do texto",
      texto:
        "Frases que você repete com frequência e que acrescentam algo ao "
        + "laudo sem serem, sozinhas, a conclusão do exame. Elas só "
        + "escrevem no texto: a conclusão continua vindo de uma sigla das "
        + "conclusões rápidas.",
    },
    "pos-bd": {
      rotulo: "Ajuda sobre o complemento pós-broncodilatador",
      texto:
        "Acrescenta ao texto a frase sobre a resposta ao broncodilatador. "
        + "Não substitui a conclusão do exame, e só aparece com as opções "
        + "compatíveis com este exame.",
    },
    "laudo-nativo": {
      rotulo: "Ajuda sobre o laudo médico da SoproLife",
      texto:
        "Documento próprio, gerado pelo Centro de Comando. O PDF técnico da "
        + "MIR permanece intacto e continua sendo baixado separadamente.",
    },
    "previa-conferir": {
      rotulo: "Ajuda sobre conferir a prévia",
      texto:
        "A prévia serve para conferir na tela. O PDF que pode ser assinado "
        + "só existe depois de concluir o laudo.",
    },
  };
  // A explicação de cada estado do filtro, na linguagem de quem lauda. Vem
  // da lógica REAL do servidor (ver a auditoria da M25.24), não do rótulo.
  const STATUS_HELP = {
    // M26.28 — a fila é só do que ainda depende de você. O que já terminou
    // (assinado devolvido, entregue, superado) mora em "Históricos".
    "": "Mostra todos os laudos que ainda dependem de você: pendentes de "
      + "laudo, em elaboração e concluídos aguardando a sua assinatura. Os "
      + "que já terminaram ficam em “Históricos”, logo abaixo.",
    atribuido:
      "O exame chegou com o PDF do equipamento e está atribuído a você; "
      + "nenhum texto clínico foi escrito ainda. Sai daqui quando você gera "
      + "a primeira prévia. Próximo passo: abrir e laudar.",
    em_elaboracao:
      "Você já gerou pelo menos uma prévia e o texto ainda pode ser "
      + "alterado. Sai daqui ao concluir o laudo. Próximo passo: revisar e "
      + "concluir.",
    assinatura_pendente:
      "Fluxo antigo de anotação sobre o PDF do equipamento: o conteúdo foi "
      + "congelado e o sistema espera o arquivo assinado voltar. Sai daqui "
      + "quando o PDF assinado volta e passa nas guardas documentais.",
    assinado:
      "O PDF assinado voltou e o sistema conferiu que é o mesmo documento, "
      + "que não foi reescrito e que a assinatura digital confere com o "
      + "certificado já vinculado a você. O sistema NÃO verifica a cadeia "
      + "ICP-Brasil nem a revogação do certificado. Nada mais é exigido de "
      + "você.",
    liberado:
      "Laudo clinicamente concluído por você, com código de validação. "
      + "Falta a assinatura qualificada, que é aplicada fora do painel. "
      + "Próximo passo: baixar em “Assinatura externa”, assinar e devolver.",
  };

  const state = {
    reportsMode: "disabled",
    queue: [],
    operational: [],
    // M26.13 — laudos já superados por corretiva ou já entregues; saíram
    // da fila ativa (`operational`) e moram só na seção recolhida.
    operationalHistory: [],
    // M26.17 — mesma ideia, mas para "Meus laudos" da própria médica: saem
    // da fila ativa (`queue`) por padrão e moram na seção recolhida dela.
    queueHistory: [],
    physicians: [],
    signatureAsset: null,
    templates: [],
    adminAccounts: [],
    // M25.19 — a lista administrativa de templates e a seleção dela saíram
    // do estado. O catálogo continua íntegro no servidor; o que saiu foi a
    // vitrine dele nesta tela.
    selectedDocumentId: "",
    selectedOperationalId: "",
    selectedAdminUserId: "",
    detail: null,
    locatedExam: null,
    // M25.12 — resultado da última busca por código institucional, FIXO na
    // tela. O toast sumia em segundos e a leitura natural de quem digitava um
    // código inexistente era "o sistema não fez nada".
    // { tipo: "erro"|"aviso"|"ok", titulo, mensagem, detalhe }
    locateFeedback: null,
    // M25.15 — candidatos quando a busca por nome casa com mais de um exame.
    // Vazio significa "sem ambiguidade pendente", nunca "nada encontrado".
    locateMatches: [],
    // Espirometrias recentes para escolher sem digitar código nenhum.
    recentExams: [],
    interpretation: "",
    selectedTemplateId: "",
    statusFilter: "",
    // M25.6 — unidade escolhida antes de ver a fila. `null` significa "ainda
    // não escolheu"; string vazia significa "todas as unidades", que é uma
    // escolha deliberada da médica e não o mesmo que não ter escolhido.
    unitFilter: null,
    // M25.7 — assinatura qualificada. `qualifiedDiagnostics` é o que a API
    // diz sobre a integração (só booleanos); `qualifiedRequest` é a
    // solicitação em andamento, quando existe.
    qualifiedDiagnostics: null,
    qualifiedRequest: null,
    confirmQualified: false,
    qualifiedTimer: null,
    // M25.8 — lote de assinatura externa. `batchSelection` guarda os ids
    // marcados; `batchResults` é o resultado por arquivo do último envio.
    batchSelection: [],
    batchResults: null,
    batchBusy: false,
    // ----------------------------------------------------------- M25.20
    // Central de assinatura externa. A médica lauda um a um; aqui ela
    // resolve em lote o que vem DEPOIS de concluir.
    //
    // `signaturePending` é a lista que o servidor diz estar aguardando
    // assinatura — nunca uma lista montada no navegador. `signatureSelection`
    // são os ids marcados. `signatureResult` é o RECIBO do último envio: o
    // que foi aceito e o que precisa ser refeito. Ele não representa
    // pendência nenhuma — o envio já terminou quando ele aparece.
    signaturePending: [],
    signatureSelection: [],
    signatureResult: null,
    signatureBusy: false,
    // Fila de entrega da administração e o estado filtrado na tela.
    deliveryQueue: null,
    // M26.4 — o link/QR/mensagem de UM laudo, carregados sob demanda.
    // Nunca vêm na listagem da fila: um token por linha ficaria na memória
    // do navegador de todo mundo que abre a tela, e a tela abre sozinha.
    resultAccess: null,
    resultBusy: false,
    // M26.31 — o convite do Instagram de UM laudo, no mesmo contrato do
    // bloco acima: o telefone do paciente não viaja na fila, desce do
    // servidor só quando alguém clica NESTE laudo, e a abertura do WhatsApp
    // acontece no gesto seguinte, com a mensagem à vista.
    instagramInvite: null,
    instagramBusy: false,
    deliveryFilter: "",
    deliveryBusy: false,
    // M26.12 — "Retornar para laudadora": qual linha tem o formulário de
    // motivo aberto, e se uma devolução está em voo.
    returnCorrectionTarget: "",
    returnCorrectionBusy: false,
    // M25.24 — `null` = "ainda não mexeu nesta sessão, use a preferência
    // guardada". true/false = escolha explícita da médica agora.
    howItWorksOpen: null,
    // M25.24 — encerramento operacional de exame (visão da administração).
    // `closedExams` é a lista de históricos; `closureTarget` é o ESP que a
    // operação escolheu encerrar e para o qual o formulário está aberto.
    closedExams: [],
    externalPending: [],
    reportDestination: "",
    closureReasons: [],
    closureTarget: "",
    closureBusy: false,
    profileError: "",
    busy: false,
    notice: "",
    noticeKind: "",
    pdfUrls: { original: "", generated: "" },
    loadEpoch: 0,
    // ------------------------------------------------------------ M25.2
    // Estado do laudo PRÓPRIO da SoproLife. O catálogo vem do servidor por
    // documento (ele sabe se o exame tem fase pós-broncodilatador); o
    // navegador nunca decide grau, conclusão ou compatibilidade.
    catalog: null,
    // M26.26 — `catalog: null` significa DUAS coisas diferentes: "ainda não
    // chegou" e "não vai chegar". A primeira é a tela de carregamento; a
    // segunda precisa dizer o que houve e oferecer nova tentativa. Sem este
    // campo, a falha de rede ficava indistinguível do carregamento e a tela
    // dizia "Carregando catálogo de conclusões…" para sempre.
    catalogError: "",
    conclusionCode: "",
    customConclusion: "",
    bronchodilatorCode: "",
    finalText: "",
    observations: "",
    // Identidade EXATA da prévia conferida, exigida na liberação.
    previewVersionId: "",
    previewTextSha256: "",
    confirmRelease: false,
    addendumText: "",
    documents: null,
    suggestedText: "",
    // M25.27 — ciclos já gastos esperando `window.SoproM15` aparecer.
    clientWaits: 0,
    // M26.26 — a pintura falhou por erro de PROGRAMAÇÃO, não de rede.
    // Enquanto for `true`, `safeRender()` não repinta: repintar com o mesmo
    // estado daria a mesma exceção, em laço. Só `boot()` limpa.
    renderFailed: false,
  };

  function root() {
    return document.getElementById(ROOT_ID);
  }

  function client() {
    return window.SoproM15 || null;
  }

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function options(items, selected) {
    return items.map(([value, label]) =>
      `<option value="${esc(value)}"${String(value) === String(selected || "")
        ? " selected" : ""}>${esc(label)}</option>`
    ).join("");
  }

  // ------------------------------------------ M25.24 — o componente de ajuda
  //
  // Por que NÃO é `title=""`, que seria uma linha em vez de trinta:
  //
  //   - `title` não abre por toque. No iPhone da médica ele simplesmente não
  //     existe, e a ajuda precisa funcionar exatamente lá;
  //   - `title` não abre por teclado e não tem como ser fechado com Esc;
  //   - o tempo até aparecer, o tamanho e a quebra de linha são do sistema
  //     operacional, não nossos — textos de três linhas viram uma tira
  //     ilegível;
  //   - leitores de tela tratam `title` de forma inconsistente, e em vários
  //     casos ele é ignorado quando o elemento já tem nome acessível.
  //
  // O que se usa aqui: um <button> REAL (foco natural na ordem de Tab,
  // Enter/Espaço nativos, alvo de toque de 28px) seguido de um irmão
  // `role="tooltip"`. O botão aponta para a bolha por `aria-describedby` —
  // assim a explicação é anunciada ao pousar no botão, mesmo antes de a
  // bolha estar visível, e não depende de hover em lugar nenhum.
  //
  // A bolha não depende só de cor para se distinguir: tem borda, sombra e
  // uma seta, e o botão fechado/aberto muda de forma além de tom.
  let helpSeq = 0;

  function helpTip(chave) {
    const item = HELP[chave];
    if (!item) return "";
    helpSeq += 1;
    const id = `reportHelp-${chave}-${helpSeq}`;
    return `<span class="report-help-tip" data-help-tip>
      <button type="button" class="report-help-toggle" data-help-toggle
        aria-describedby="${esc(id)}" aria-expanded="false"
        aria-label="${esc(item.rotulo)}"><span aria-hidden="true">?</span></button>
      <span class="report-help-bubble" role="tooltip" id="${esc(id)}"
        hidden>${esc(item.texto)}</span>
    </span>`;
  }

  // A abertura é DOM puro, nunca `render()`. Reconstruir a árvore para abrir
  // uma bolha fecharia o <details>, perderia o foco do teclado e faria a
  // seleção de laudos piscar — e a ajuda existe justamente para quem está no
  // meio de uma tarefa.
  function setHelpOpen(toggle, aberto) {
    const tip = toggle.closest("[data-help-tip]");
    if (!tip) return;
    const bubble = tip.querySelector(".report-help-bubble");
    if (!bubble) return;
    toggle.setAttribute("aria-expanded", aberto ? "true" : "false");
    bubble.hidden = !aberto;
    tip.classList.toggle("is-open", Boolean(aberto));
  }

  function closeAllHelp(exceto) {
    document.querySelectorAll("[data-help-tip].is-open").forEach((tip) => {
      if (exceto && tip === exceto) return;
      const toggle = tip.querySelector("[data-help-toggle]");
      if (toggle) setHelpOpen(toggle, false);
    });
  }

  // Hover e foco abrem; toque ALTERNA. As três entradas convivem porque um
  // mesmo aparelho pode ter as três (iPad com teclado, notebook com tela
  // sensível ao toque) — nenhuma delas é escolhida por detecção de
  // dispositivo, que erra exatamente nesses casos.
  function bindHelpTips(scope) {
    scope.addEventListener("mouseover", (event) => {
      const toggle = event.target.closest && event.target.closest("[data-help-toggle]");
      if (toggle) setHelpOpen(toggle, true);
    });
    scope.addEventListener("mouseout", (event) => {
      const toggle = event.target.closest && event.target.closest("[data-help-toggle]");
      // Sair para dentro da própria bolha não fecha: ela é irmã do botão e o
      // texto precisa poder ser lido (e selecionado) com o ponteiro em cima.
      if (!toggle) return;
      const indo = event.relatedTarget;
      const tip = toggle.closest("[data-help-tip]");
      if (indo && tip && tip.contains(indo)) return;
      if (toggle !== document.activeElement) setHelpOpen(toggle, false);
    });
    scope.addEventListener("focusin", (event) => {
      const toggle = event.target.closest && event.target.closest("[data-help-toggle]");
      if (toggle) setHelpOpen(toggle, true);
    });
    scope.addEventListener("focusout", (event) => {
      const toggle = event.target.closest && event.target.closest("[data-help-toggle]");
      if (toggle) setHelpOpen(toggle, false);
    });
    scope.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" && event.key !== "Esc") return;
      if (!document.querySelector("[data-help-tip].is-open")) return;
      const toggle = event.target.closest
        && event.target.closest("[data-help-toggle]");
      closeAllHelp();
      // Devolve o foco a quem estava com ele: fechar não pode jogar quem usa
      // teclado de volta para o início da página.
      if (toggle) toggle.focus();
    });
  }

  function fmtDate(value, withTime) {
    if (!value) return "—";
    const parsed = new Date(value);
    if (Number.isNaN(parsed.getTime())) return esc(String(value).slice(0, 10));
    return new Intl.DateTimeFormat("pt-BR", withTime
      ? { dateStyle: "short", timeStyle: "short" }
      : { dateStyle: "short", timeZone: "UTC" }).format(parsed);
  }

  // M25.4 — a fila mostrava o código técnico cru ("clinica_parceira ·
  // pastore-ipanema"). O rótulo operacional interno não diz nada à médica e
  // o local completo já aparece ao abrir o documento.
  function originLabel(value) {
    const found = ORIGINS.find((item) => item[0] === value);
    return found ? found[1] : (value || "origem não registrada");
  }

  function statusLabel(value) {
    return {
      atribuido: "Pendente de laudo",
      em_elaboracao: "Em elaboração clínica",
      // M25.8 — revisado pela médica, congelado, AINDA NÃO assinado. Este
      // estado não vai ao paciente.
      assinatura_pendente: "Laudado — aguardando assinatura qualificada",
      // M25.24 — o rótulo dizia "Assinado com ICP-Brasil". O sistema não
      // sabe disso. O que ele confere ao receber o PDF de volta é: o
      // marcador bate (mesmo laudo, mesma versão, mesmo hash de conteúdo),
      // o arquivo é o preparado + apêndice, existe campo PAdES, o CMS é
      // válido e a assinatura confere contra a chave pública do PRÓPRIO
      // certificado que assinou. Ninguém verifica a cadeia até uma AC da
      // ICP-Brasil, nem CRL/OCSP, nem carimbo de tempo. Afirmar
      // "ICP-Brasil" é afirmar exatamente a parte que não foi feita.
      //
      // O rótulo também evita a fórmula que `test-m24a-report-workflow.js`
      // barra em toda a tela ("assinado" + "digitalmente" na mesma frase),
      // para que a liberação institucional nunca seja vendida como
      // assinatura. O que sobra é o que é verdade: está assinado, e a
      // assinatura foi conferida — o alcance dessa conferência está na
      // ajuda do estado.
      assinado: "Assinado — assinatura conferida",
      // M25.18 — "Liberado" sugeria documento pronto para entrega. Ele não
      // está: falta a assinatura qualificada, que a médica aplica fora do
      // sistema. O rótulo diz o estado real e o que falta, na ordem em que
      // importa para quem lê a fila.
      liberado: "Concluído — aguardando assinatura qualificada",
    }[value] || value || "—";
  }

  // ================================================ M26.8 — famílias visuais
  //
  // FONTE ÚNICA da cor de um estado. Antes disto cada tela decidia sozinha,
  // com uma regra CSS por estado espalhada pelo arquivo — e foi assim que
  // `liberado` ("Concluído — AGUARDANDO assinatura qualificada") nasceu
  // VERDE, colado em `assinado`, na mesma fila. A médica lia cartão por
  // cartão porque a cor não separava "falta assinar" de "está assinado".
  //
  // A regra que este mapa torna mecânica:
  //
  //   VERDE É RESERVADO A DOCUMENTOS JÁ ASSINADOS OU ETAPAS POSTERIORES À
  //   ASSINATURA.
  //
  // Duas consequências de projeto:
  //
  // 1. Um estado que ninguém mapear NÃO cai em verde: cai em `neutral`.
  //    Cinza é um estado novo que ninguém explicou ainda; verde seria uma
  //    afirmação sobre assinatura que ninguém fez.
  // 2. Cada DOMÍNIO tem o seu mapa. `rascunho` existe no ciclo do laudo e no
  //    da assinatura qualificada com sentidos diferentes; num mapa único um
  //    dos dois herdaria silenciosamente a cor do outro.
  //
  // A cor nunca é a única informação: todo cartão combina fundo, faixa
  // lateral, ícone e o texto do estado por extenso (item 3 do pedido).

  const FAMILY_WARNING = "warning";              // âmbar — falta laudar
  const FAMILY_INFO = "info";                    // azul — em elaboração
  const FAMILY_SIGNATURE = "signature";          // roxo — falta assinar
  const FAMILY_SUCCESS = "success";              // verde — ASSINADO
  const FAMILY_SUCCESS_MUTED = "success-muted";  // verde suave — entregue
  const FAMILY_DANGER = "danger";                // vermelho — recusa/exceção
  const FAMILY_NEUTRAL = "neutral";              // cinza — desconhecido

  const STATUS_FAMILIES = {
    // ---- `report_documents.status` — app/models.py, STATUS_LAUDO_VALUES.
    laudo: {
      atribuido: FAMILY_WARNING,
      em_elaboracao: FAMILY_INFO,
      // Fluxo antigo: conteúdo congelado esperando o PDF assinado voltar.
      // Congelado não é assinado.
      assinatura_pendente: FAMILY_SIGNATURE,
      // Laudo clinicamente CONCLUÍDO, com código de validação. A assinatura
      // qualificada é aplicada fora do painel e ainda não voltou. Este é o
      // estado que era verde até a M26.8 — o erro que originou a missão.
      liberado: FAMILY_SIGNATURE,
      // O ÚNICO estado clínico em que existe PDF assinado recebido e
      // aprovado pelas guardas documentais do servidor.
      assinado: FAMILY_SUCCESS,
      // Legados M24A: nenhum endpoint atual os cria, mas documentos antigos
      // estão neles e a fila precisa saber pintá-los. Todos são ANTERIORES à
      // assinatura — nenhum é verde. `finalizado` entra em
      // SIGNATURE_STATUS_PENDENTE por construção (ver app/models.py).
      rascunho: FAMILY_INFO,
      em_revisao: FAMILY_INFO,
      finalizado: FAMILY_SIGNATURE,
    },

    // ---- Fila de entrega — app/routers/reports.py, FILA_ROTULOS.
    entrega: {
      aguardando_laudo: FAMILY_WARNING,
      aguardando_assinatura: FAMILY_SIGNATURE,
      // "Exceção técnica — documento sem aceite": chegou um assinado que NÃO
      // passou no aceite automático da M25.29H. É problema, não etapa.
      assinado_recebido_validacao_pendente: FAMILY_DANGER,
      pronto_para_entrega: FAMILY_SUCCESS,
      entregue: FAMILY_SUCCESS_MUTED,
    },

    // Só existem aqui os domínios que de fato PINTAM alguma coisa. Chegou a
    // haver um mapa para `external_signed_documents.status` e outro para o
    // ciclo VIDaaS; nenhum dos dois é renderizado com família — o estado do
    // assinado chega à tela já derivado em `estado` pelo servidor
    // (`_estado_de_entrega`), e o painel da assinatura qualificada é uma
    // linha de texto, não um cartão.
    //
    // Eles saíram por dois motivos. Primeiro, mapa que ninguém consulta é
    // código morto que envelhece calado. Segundo, e mais concreto: escrever
    // `validado_externamente` aqui fazia o nome reaparecer no JS, e a M25.29E
    // guarda exatamente isso — nada na tela administrativa pode afirmar
    // validação de assinatura, porque o sistema não verifica cadeia
    // ICP-Brasil. O guard estava certo.
    //
    // Quando algum desses estados for para a tela, o domínio volta — com a
    // regra do verde valendo para ele desde o primeiro commit.
  };

  function statusFamily(domain, value) {
    const mapa = STATUS_FAMILIES[domain];
    const familia = mapa && Object.prototype.hasOwnProperty.call(mapa, value)
      ? mapa[value] : null;
    return familia || FAMILY_NEUTRAL;
  }

  function familyClass(domain, value) {
    return `report-family-${statusFamily(domain, value)}`;
  }

  // Ícones em SVG, não em glifo de fonte: num iPhone o mesmo caractere
  // vira emoji colorido e a "cor semântica" do cartão passa a competir com
  // a cor do desenho. São decorativos (`aria-hidden`) porque o estado já
  // está escrito por extenso ao lado — o ícone reforça, não informa sozinho.
  const FAMILY_ICON_PATHS = {
    warning: '<path d="M7 2.4 12.6 11.6H1.4Z"/><path d="M7 6v2.4"/>'
      + '<path d="M7 10.2h.01"/>',
    // Lápis: o texto ainda pode mudar.
    info: '<path d="M9.3 2.6 11.4 4.7 5.2 10.9 2.4 11.6 3.1 8.8Z"/>',
    // Caneta sobre a linha de assinatura: falta assinar.
    signature: '<path d="M3.6 9.2 4.2 7.1l4.6-4.6 1.5 1.5-4.6 4.6Z"/>'
      + '<path d="M2.2 12.2h9.6"/>',
    success: '<path d="M2.6 7.3 5.6 10.3 11.4 4.1"/>',
    // Duas marcas: assinado E entregue.
    "success-muted": '<path d="M1.4 7.4 3.9 9.9 8.4 4.8"/>'
      + '<path d="M6.2 9.6 7.4 10.8 12.6 4.8"/>',
    danger: '<circle cx="7" cy="7" r="5.2"/><path d="M5.1 5.1 8.9 8.9"/>'
      + '<path d="M8.9 5.1 5.1 8.9"/>',
    neutral: '<circle cx="7" cy="7" r="5.2"/><path d="M4.6 7h4.8"/>',
  };

  function familyIcon(family) {
    const paths = FAMILY_ICON_PATHS[family] || FAMILY_ICON_PATHS.neutral;
    return `<svg class="report-family-icon" viewBox="0 0 14 14"`
      + ` aria-hidden="true" focusable="false">${paths}</svg>`;
  }

  // O selo de estado. Continua emitindo `report-<estado>` porque o E2E de
  // navegador da M24A espera esse gancho (`.report-assinatura_pendente`).
  function statusChip(domain, value, label, extra) {
    const familia = statusFamily(domain, value);
    return `<span class="report-status-chip report-${esc(value)} ${
      familyClass(domain, value)
    }${extra ? ` ${extra}` : ""}">${familyIcon(familia)}<span
      class="report-status-chip-text">${esc(label)}</span></span>`;
  }

  // O cartão inteiro. `report-status-card` traz fundo pastel e faixa
  // lateral; a família vem do MESMO mapa que pinta o selo, para que faixa,
  // fundo e texto nunca discordem.
  function statusCardClass(domain, value) {
    return `report-status-card ${familyClass(domain, value)}`;
  }

  // M26.27 — o estado ATUAL de um laudo, para os cartões que antes olhavam
  // só `status`. Depois da conclusão `status` fica `liberado` para sempre:
  // receber o PDF assinado não o altera. Por isso "Meus laudos" continuava
  // dizendo "Concluído — aguardando assinatura qualificada" num laudo que a
  // central já não listava e que a administração via "Pronto para entrega".
  //
  // O navegador NÃO decide nada aqui: `estado_entrega`/`estado_entrega_rotulo`
  // vêm do servidor, derivados pela mesma função da fila de entrega
  // (`_estado_de_entrega`). Só se o laudo está concluído E o servidor diz
  // que ele já passou da etapa de assinatura é que o cartão troca de
  // domínio — e aí usa o rótulo e a família da própria fila de entrega.
  function currentStage(item) {
    const status = item && item.status;
    const entrega = item && item.estado_entrega;
    if (status === "liberado" && entrega
        && entrega !== "aguardando_assinatura" && item.estado_entrega_rotulo) {
      return {
        domain: "entrega", value: entrega, label: item.estado_entrega_rotulo,
      };
    }
    return { domain: "laudo", value: status, label: statusLabel(status) };
  }

  function signatureReceived(item) {
    return currentStage(item).domain === "entrega";
  }

  function currentStatusChip(item) {
    const stage = currentStage(item);
    return statusChip(stage.domain, stage.value, stage.label);
  }

  function currentStatusCardClass(item) {
    const stage = currentStage(item);
    return statusCardClass(stage.domain, stage.value);
  }

  // ------------------------------------------------ identidade (M25.15)
  //
  // A partir da M25.15 a referência humana das telas AUTENTICADAS de laudo é
  // o NOME do paciente; os códigos continuam sempre visíveis, mas como
  // metadado de rastreabilidade, não como aquilo que a operação precisa
  // reconhecer. Estes três helpers existem para que todas as listas usem a
  // MESMA hierarquia: nome forte, contexto no meio, códigos discretos.
  //
  // Nada disto é usado em superfície pública: a rota de validação não
  // devolve `patient`, e por isso `patientName` cai num rótulo neutro em vez
  // de inventar um nome.

  function patientName(item) {
    const patient = item && item.patient;
    const nome = patient && patient.full_name;
    return nome ? String(nome) : "Paciente não identificado";
  }

  // Códigos de rastreabilidade em uma linha só. Sem laudo criado, mostra
  // apenas o ESP — nunca um "LAU-—" que pareceria um código existente.
  function codeTrail(item) {
    const codigos = [item.exam_code, item.report_code].filter(Boolean);
    return codigos.length
      ? `<span class="report-code-trail">${
          codigos.map((c) => esc(c)).join(" · ")
        }</span>`
      : "";
  }

  // Linha de contexto que separa homônimos sem expor dado pessoal extra:
  // exame, data e unidade já viajam em todas as filas.
  function contextLine(item, extras) {
    return [
      "Espirometria",
      fmtDate(item.exam_date, false),
      item.location_name || null,
      item.position_label,
    ].concat(extras || [])
      .filter(Boolean)
      .map((parte) => esc(parte))
      .join(" • ");
  }

  function kindLabel(value) {
    return {
      original: "Exame técnico (MIR)",
      rascunho: "Prévia clínica",
      assinatura_pendente: "Preparado para assinatura",
      assinado: "Versão assinada",
      laudo_previa: "Prévia do laudo",
      laudo_liberado: "Laudo concluído",
      laudo_adendo: "Laudo com adendo",
      // M25.20 — o arquivo que voltou assinado por fora. O rótulo diz
      // "recebido", e não "validado": a cadeia ICP-Brasil não foi conferida
      // por este sistema.
      // M25.29H — não há mais etapa seguinte a esperar: o arquivo foi
      // associado ao laudo final e o documento está pronto para entrega.
      laudo_assinado_externo_recebido: "Assinado recebido",
    }[value] || value || "Versão";
  }

  // M25.2 — a versão de laudo NATIVO mais recente (prévia, liberado ou
  // adendo). É o "documento 2"; o PDF da MIR continua sendo o documento 1.
  const NATIVE_KINDS = ["laudo_previa", "laudo_liberado", "laudo_adendo"];

  function latestNativeVersion() {
    const versions = state.detail && Array.isArray(state.detail.versoes)
      ? state.detail.versoes : [];
    return [...versions]
      .filter((version) => NATIVE_KINDS.includes(version.kind))
      .sort((a, b) => a.version_number - b.version_number)
      .pop() || null;
  }

  function currentUser() {
    const c = client();
    return c && typeof c.getUser === "function" ? c.getUser() : null;
  }

  function explicit(role) {
    const user = currentUser();
    return Boolean(user && Array.isArray(user.papeis) && user.papeis.includes(role));
  }

  function can(role) {
    const c = client();
    return Boolean(c && typeof c.can === "function" && c.can(role));
  }

  function authenticated() {
    const c = client();
    return Boolean(c && typeof c.hasToken === "function" && c.hasToken());
  }

  function readableError(error) {
    if (!error) return "Não foi possível concluir a operação.";
    const message = typeof error.message === "string"
      ? error.message : "Não foi possível concluir a operação.";
    return error.code ? `${message} (${error.code})` : message;
  }

  function announce(message, kind) {
    state.notice = message || "";
    state.noticeKind = kind || "";
    const target = document.getElementById("reportStatus");
    if (target) {
      target.textContent = state.notice;
      target.className = `report-status${kind ? ` report-status-${kind}` : ""}`;
      target.hidden = !state.notice;
    }
  }

  // M26.12 — `#reportStatus` mora no topo do painel inteiro; numa tela
  // comprida (fila + formulário do laudo) um erro anunciado ali fica fora
  // da viewport de quem acabou de clicar "Concluir" lá embaixo, e parece
  // que nada aconteceu. Chamado DEPOIS de `render()`, porque o `finally`
  // sempre repinta e um nó antigo perderia a referência.
  function focusStatusMessage() {
    const target = document.getElementById("reportStatus");
    if (!target) return;
    target.scrollIntoView({ block: "center", behavior: "smooth" });
    if (!target.hasAttribute("tabindex")) target.setAttribute("tabindex", "-1");
    target.focus({ preventScroll: true });
  }

  function releasePdfUrls() {
    Object.keys(state.pdfUrls).forEach((key) => {
      // M25.18 — `pdfUrls` passou a guardar object URL (token da CLI) OU um
      // endereço da própria API (sessão por cookie). Revogar só faz sentido
      // para o primeiro; chamar `revokeObjectURL` num caminho comum é
      // silenciosamente inócuo, mas testar deixa claro que são dois casos.
      const valor = state.pdfUrls[key];
      if (valor && valor.startsWith("blob:")) URL.revokeObjectURL(valor);
      state.pdfUrls[key] = "";
    });
  }

  function reportContentPath(documentId, versionId, mode) {
    return `/laudos/${encodeURIComponent(documentId)}/versoes/` +
      `${encodeURIComponent(versionId)}/conteudo?modo=${mode || "inline"}`;
  }

  function reportsFeatureEnabled(config) {
    if (config && config.reports_enabled === true) return true;
    const loopback = ["127.0.0.1", "::1", "localhost"].includes(
      window.location.hostname
    );
    if (!loopback) return false;
    try {
      // Override aceito somente em loopback para E2E/desenvolvimento isolado.
      return window.localStorage.getItem("soproM24AReports") === "on";
    } catch (error) {
      return false;
    }
  }

  function setPhysicianNavigationIsolation() {
    const user = currentUser();
    const roles = user && Array.isArray(user.papeis) ? user.papeis : [];
    const physicianOnly = roles.length === 1 && roles[0] === "medico";
    document.body.classList.toggle("report-physician-only", physicianOnly);
    if (physicianOnly) {
      document.querySelectorAll(".section").forEach((section) => {
        section.classList.toggle("active", section.id === SECTION_ID);
      });
      document.querySelectorAll(".nav-item").forEach((item) => {
        item.classList.toggle(
          "active", item.getAttribute("data-section") === SECTION_ID
        );
      });
    }
  }

  function selectedOperational() {
    return state.operational.find(
      (item) => item.document_id === state.selectedOperationalId
    ) || null;
  }

  function selectedAdminAccount() {
    return state.adminAccounts.find(
      (item) => item.user.id === state.selectedAdminUserId
    ) || null;
  }

  function renderStatus() {
    return `<div id="reportStatus" class="report-status${
      state.noticeKind ? ` report-status-${esc(state.noticeKind)}` : ""
    }" role="status" aria-live="polite"${state.notice ? "" : " hidden"}>${
      esc(state.notice)
    }</div>`;
  }

  // M25.18 — sem faixa. O estado real do laudo aparece no chip de status de
  // cada documento, que é onde ele muda e onde é consultado.
  function renderPilotWarning() {
    return "";
  }

  function renderUnauthenticated() {
    return `
      <div class="report-state" role="status">
        Entre pelo Núcleo administrativo para acessar o fluxo protegido.
      </div>`;
  }

  // M25.6 — a médica lauda exames de lugares diferentes (Pastore Ipanema,
  // atendimento SoproLife, empresa…). Misturar tudo numa lista só obriga a
  // ler o local de cada linha para saber onde está pisando.
  function queueUnits() {
    const porChave = new Map();
    state.queue.forEach((item) => {
      const chave = item.location_key
        || `origem:${item.origin_type || "outro"}`;
      const atual = porChave.get(chave) || {
        chave,
        // O backend resolve o nome pela MESMA função que imprime o local no
        // laudo. Só caímos no rótulo de origem se a rota não mandou nada.
        nome: item.location_name || originLabel(item.origin_type),
        total: 0,
        pendentes: 0,
      };
      atual.total += 1;
      if (item.status !== "liberado") atual.pendentes += 1;
      porChave.set(chave, atual);
    });
    return Array.from(porChave.values())
      .sort((a, b) => a.nome.localeCompare(b.nome, "pt-BR"));
  }

  function visibleQueue() {
    if (!state.unitFilter) return state.queue;
    return state.queue.filter((item) => (
      (item.location_key || `origem:${item.origin_type || "outro"}`)
        === state.unitFilter
    ));
  }

  function renderUnitChooser(unidades) {
    const cartoes = unidades.map((unidade) => `
      <button type="button" class="report-unit-card"
        data-report-unit="${esc(unidade.chave)}">
        <strong>${esc(unidade.nome)}</strong>
        <span>${unidade.pendentes} ${
          unidade.pendentes === 1 ? "exame aguardando" : "exames aguardando"
        }</span>
        <span class="report-unit-total">${unidade.total} no total</span>
      </button>`).join("");
    return `
      <section class="report-panel report-unit-panel"
        aria-labelledby="reportUnitTitle">
        <div class="report-panel-heading">
          <div>
            <p class="eyebrow">Passo 1 de 2</p>
            <h3 id="reportUnitTitle">De qual unidade você vai laudar?</h3>
          </div>
        </div>
        <div class="report-unit-grid">
          ${cartoes}
          <button type="button" class="report-unit-card is-all"
            data-report-unit="__todas">
            <strong>Todas as unidades</strong>
            <span>${state.queue.length} ${
              state.queue.length === 1 ? "laudo" : "laudos"
            }</span>
          </button>
        </div>
      </section>`;
  }

  // M25.8 — barra de lote: só aparece quando há laudos revisados esperando
  // assinatura, porque fora disso ela não teria o que fazer.
  function renderBatchBar(lista) {
    const aguardando = lista.filter(
      (item) => item.status === "assinatura_pendente"
    );
    if (!aguardando.length && !state.batchResults) return "";
    const marcados = state.batchSelection.length;
    const resultados = state.batchResults;
    // M25.21 — este bloco (M25.8) faz o MESMO trabalho da central de
    // assinatura externa da M25.20: contar o que aguarda assinatura, baixar
    // em lote e receber os assinados de volta. Com os dois abertos na mesma
    // tela, "Meus laudos" nascia com um formulário de upload em cima da
    // lista de pacientes — o oposto de uma fila legível — e havia duas
    // contagens concorrentes do mesmo fato.
    //
    // Nada foi removido: os botões, o input e os handlers são exatamente os
    // mesmos, e o caminho continua disponível. O que mudou é a hierarquia —
    // ele desceu para o fim do painel e nasce RECOLHIDO, como o caminho
    // anterior que é. A central da M25.20, com conferência antes de gravar,
    // é a porta principal.
    return `
      <details class="report-batch report-legacy-batch"${
        resultados ? " open" : ""
      }>
        <summary>Lote de assinatura (fluxo M25.8) — ${
          aguardando.length
        } aguardando</summary>
        <div class="report-batch-head">
          <strong>${aguardando.length} laudo(s) aguardando assinatura</strong>
          <span class="report-batch-count">${
            marcados ? `${marcados} selecionado(s)` : "nenhum selecionado"
          }</span>
        </div>
        <div class="report-batch-actions">
          <button type="button" class="m15-btn" data-report-batch-all>
            Selecionar todos
          </button>
          <button type="button" class="m15-btn" data-report-batch-none>
            Limpar seleção
          </button>
          <button type="button" class="m15-btn m15-btn-primary"
            data-report-batch-download${state.batchBusy ? " disabled" : ""}>
            ${marcados
              ? `Baixar ${marcados} selecionado(s) para assinatura`
              : "Baixar todos os laudos revisados"}
          </button>
          <label class="report-batch-upload">
            <span>Enviar laudos assinados</span>
            <input type="file" id="reportBatchUpload" multiple
              accept="application/pdf,.pdf,.zip">
          </label>
        </div>
        <p class="report-help">
          Assine os PDFs com o seu certificado no VIDaaS e devolva aqui.
          Pode enviar vários de uma vez, ou um ZIP com todos.
          Não foi confirmado que o VIDaaS assina vários numa sessão só —
          considere assinar arquivo por arquivo.
        </p>
        ${resultados ? renderBatchResults(resultados) : ""}
      </details>`;
  }

  function renderBatchResults(resultados) {
    const linhas = resultados.arquivos.map((item) => `
      <li class="report-batch-result${item.ok ? " is-ok" : " is-error"}">
        <strong>${esc(item.arquivo)}</strong>
        <span>${esc(batchOutcomeLabel(item.resultado))}</span>
        ${item.mensagem ? `<em>${esc(item.mensagem)}</em>` : ""}
      </li>`).join("");
    return `
      <div class="report-batch-results" role="status" aria-live="polite">
        <p><strong>${resultados.resumo.validados}</strong> validado(s) e
          <strong>${resultados.resumo.com_erro}</strong> com erro, de
          ${resultados.resumo.total} arquivo(s).</p>
        <ul>${linhas}</ul>
      </div>`;
  }

  function batchOutcomeLabel(valor) {
    return {
      // M25.24 — mesma correção do rótulo de status: o que foi validado é a
      // assinatura digital contra o certificado do signatário, não a cadeia
      // ICP-Brasil.
      validado_e_liberado: "Assinatura digital conferida",
      arquivo_duplicado: "Já processado",
      laudo_nao_encontrado: "Laudo não encontrado",
      versao_divergente: "Versão divergente",
      assinatura_ausente: "Sem assinatura digital",
      assinatura_invalida: "Assinatura inválida",
      certificado_de_outra_pessoa: "Certificado de outra pessoa",
      documento_alterado: "Documento alterado",
      falha_tecnica_recuperavel: "Falha técnica — tente de novo",
    }[valor] || valor;
  }

  function renderQueue() {
    const unidades = queueUnits();
    // Com uma única unidade, obrigar a escolher seria um clique sem decisão.
    if (state.unitFilter === null && unidades.length > 1) {
      return renderUnitChooser(unidades);
    }
    const lista = visibleQueue();
    const unidadeAtual = unidades.find((u) => u.chave === state.unitFilter);
    const items = lista.length
      ? lista.map((item) => `
          <button type="button" class="report-queue-item ${
            currentStatusCardClass(item)
          }${
            item.document_id === state.selectedDocumentId ? " is-selected" : ""
          }" data-report-open="${esc(item.document_id)}"
            role="option" aria-selected="${
              item.document_id === state.selectedDocumentId ? "true" : "false"
            }">
            ${item.status === "assinatura_pendente"
              ? `<span class="report-queue-pick${
                  state.batchSelection.includes(item.document_id)
                    ? " is-picked" : ""
                }" data-report-batch-pick="${esc(item.document_id)}"
                  role="checkbox" aria-checked="${
                    state.batchSelection.includes(item.document_id)
                  }" title="Selecionar para assinatura"></span>` : ""}
            ${/* M25.15 — a fila era LAU-000045 / ESP-000016 / origem. A
                  médica reconhece a paciente, não o código: o nome sobe para
                  o topo e os códigos descem para a última linha, sem sumir. */""}
            <strong class="report-item-name">${esc(patientName(item))}</strong>
            <span>${contextLine(item)}</span>
            ${currentStatusChip(item)}
            ${codeTrail(item)}
            ${/* M26.12 — enquanto a corretiva ainda não foi trabalhada
                  (`atribuido`), "corrigido" (particípio, tempo passado) lê
                  como concluído. "Correção solicitada" é o que de fato está
                  acontecendo: alguém pediu, ela ainda não mexeu. Depois que
                  ela começa a elaborar, o rótulo genérico volta — o pedido
                  já foi atendido. */""}
            ${item.is_corrective
              ? item.status === "atribuido"
                ? `<span class="report-queue-flag is-correction-requested">Correção solicitada${
                    item.correction_reason_code
                      ? ` — ${esc(CORRECTION_REASON_LABELS[item.correction_reason_code] || "")}`
                      : ""
                  }</span>`
                : `<span class="report-queue-flag">corrigido</span>`
              : ""}
            ${/* M26.16 — o chip de status acima ("Concluído — aguardando
                  assinatura qualificada") vem de `document.status`, que
                  NUNCA muda quando o documento é superado por uma corretiva
                  mais nova (fica `liberado` por desenho). Sem esta etiqueta,
                  um laudo já corrigido — caso real: LAU-000035 e LAU-000036
                  de Claudia, superados por LAU-000038 — parecia ainda
                  precisar de assinatura, quando na verdade a médica não tem
                  mais nada a fazer nele. */""}
            ${item.has_corrective_successor || item.is_delivered
              ? `<span class="report-queue-flag is-locked">${
                  item.has_corrective_successor && item.is_delivered
                    ? "Corrigido e entregue"
                    : item.has_corrective_successor
                      ? "Superado por corretiva"
                      : "Entregue ao paciente"
                }</span>` : ""}
            ${item.locked && item.status !== "liberado"
              ? `<span class="report-queue-flag is-locked">concluído</span>` : ""}
          </button>`).join("")
      : `<div class="report-empty">Nenhum laudo atribuído neste filtro.</div>`;
    const trocar = unidades.length > 1
      ? `<button type="button" class="report-unit-switch"
          data-report-unit-reset="1">Trocar unidade</button>`
      : "";
    return `
      <section class="report-panel report-queue-panel" aria-labelledby="myReportsTitle">
        <div class="report-panel-heading">
          <div>
            <p class="eyebrow">${
              unidadeAtual ? esc(unidadeAtual.nome) : "Fila clínica restrita"
            }</p>
            <h3 id="myReportsTitle">Meus laudos ${helpTip("meus-laudos")}</h3>
          </div>
          ${trocar}
          ${/* M25.24 — o <option> nativo não aceita ajuda: não há tooltip
                confiável dentro de um select em nenhum navegador, e no iOS o
                seletor vira uma roda do sistema onde nada além do rótulo
                aparece. Por isso o select fica SIMPLES, o "?" ao lado
                explica todos os estados de uma vez, e a frase abaixo do
                campo explica o estado ESCOLHIDO — que é o que importa
                depois da escolha. O "?" fica FORA do <label>: dentro dele,
                cada toque no ícone abriria o seletor de estados junto. */""}
          <div class="report-compact-field-wrap">
            <label class="report-compact-field" for="reportStatusFilter">
              Status
              <select id="reportStatusFilter"
                aria-describedby="reportStatusFilterHelp">
                ${/* M26.28 — o filtro atua SOBRE A FILA ATIVA (o servidor
                      já tirou dela o que terminou). "Assinados" saiu: um
                      laudo assinado não exige ação da médica e nunca está
                      aqui — mora em "Históricos". Com isso, "Concluídos —
                      aguardando assinatura" passou a ser literal: o servidor
                      não devolve mais, sob `liberado`, laudo cujo PDF
                      assinado já voltou. */""}
                ${options([
                  ["", "Todos os ativos"],
                  ["atribuido", "Pendentes de laudo"],
                  ["em_elaboracao", "Em elaboração"],
                  ["assinatura_pendente", "Laudados — aguardando assinatura"],
                  ["liberado", "Concluídos — aguardando assinatura"],
                ], state.statusFilter)}
              </select>
            </label>
            ${helpTip("status-filtro")}
          </div>
        </div>
        <p class="report-status-explainer" id="reportStatusFilterHelp"
          role="status" aria-live="polite">${
            esc(STATUS_HELP[state.statusFilter] || STATUS_HELP[""])
          }</p>
        <div class="report-queue-list" role="listbox"
          aria-label="Laudos atribuídos ao médico autenticado">
          ${items}
        </div>
        ${renderBatchBar(lista)}
        ${renderMyQueueHistory()}
      </section>`;
  }

  function renderTemplateSelector() {
    const cards = state.templates.map((template) => `
      <label class="report-template-card">
        <span class="report-template-choice">
          <input type="radio" name="template_id" value="${esc(template.id)}"${
            state.selectedTemplateId === template.id ? " checked" : ""
          }>
          <abbr title="${esc(template.texto_tooltip || template.titulo)}">${
            esc(template.codigo)
          }</abbr>
          <span>${esc(template.titulo)}</span>
        </span>
        <details>
          <summary>Texto completo do modelo ${esc(template.codigo)}</summary>
          <div class="report-template-full-text">${esc(template.texto_completo)}</div>
        </details>
      </label>`).join("");
    return `
      <fieldset class="report-template-selector">
        <legend>Modelo clínico aprovado</legend>
        <label class="report-template-card report-template-manual">
          <span class="report-template-choice">
            <input type="radio" name="template_id" value=""${
              state.selectedTemplateId ? "" : " checked"
            }>
            <strong>Texto controlado sem modelo</strong>
          </span>
          <span class="report-help">A conclusão é sempre escrita e revisada pelo médico; não há interpretação automática.</span>
        </label>
        ${cards || `<div class="report-empty">Nenhum template clínico aprovado.</div>`}
      </fieldset>`;
  }

  function versionByKind(kind) {
    const versions = state.detail && Array.isArray(state.detail.versoes)
      ? state.detail.versoes : [];
    return [...versions].reverse().find((version) => version.kind === kind) || null;
  }

  function currentVersion() {
    const detail = state.detail;
    if (!detail || !Array.isArray(detail.versoes)) return null;
    return detail.versoes.find(
      (version) => version.id === detail.current_version_id
    ) || null;
  }

  function renderPdfFrame(kind, title, version) {
    const src = state.pdfUrls[kind];
    if (!version) {
      return `<div class="report-pdf-placeholder">Ainda não há PDF ${esc(title.toLowerCase())}.</div>`;
    }
    if (!src) {
      return `<div class="report-pdf-placeholder" role="status">Carregando ${esc(title.toLowerCase())}…</div>`;
    }
    return `<iframe class="report-pdf-frame" src="${esc(src)}"
      id="reportPdf${kind === "original" ? "Original" : "Generated"}"
      title="${esc(title)} — visualização autenticada"
      referrerpolicy="no-referrer"></iframe>`;
  }

  // ------------------------------------------------------------- M25.2

  // Um chip de sigla. A sigla é o que se procura; o qualificador, logo
  // abaixo, é o que impede confundir "DVO leve" com "DVO grave". O texto
  // por extenso viaja em TRÊS lugares, de propósito:
  //
  //   * `aria-label`, para quem usa leitor de tela — e é por isso que os
  //     `<span>` visuais são `aria-hidden`: sem isso o nome acessível do
  //     botão sairia com a sigla repetida antes da frase;
  //   * `.report-sigla-tip`, o balão que aparece no hover E no foco de
  //     teclado (CSS puro, só onde existe mouse de verdade);
  //   * a prévia logo abaixo da grade, que é o caminho do celular, onde
  //     hover não existe.
  //
  // `title` saiu: era a única fonte antes, não responde a foco de teclado,
  // demora ~1s para aparecer e não pode ser estilizado.
  function siglaChip(opcao, atributo, selecionado, extraClasse) {
    const { sigla, grau } = siglaDe(opcao);
    const texto = opcao.texto
      || "Conclusão escrita por você, livremente, no campo que aparece "
         + "abaixo.";
    const descricao = grau ? `${sigla} ${grau}. ${texto}` : `${sigla}. ${texto}`;
    return `
      <button type="button"
        class="report-sigla-chip${extraClasse ? ` ${extraClasse}` : ""}${
          selecionado ? " is-selected" : ""
        }"
        ${atributo}="${esc(opcao.codigo)}"
        aria-pressed="${selecionado ? "true" : "false"}"
        aria-label="${esc(descricao)}">
        <span class="report-sigla" aria-hidden="true">${esc(sigla)}</span>
        ${grau
          ? `<span class="report-sigla-grau" aria-hidden="true">${
               esc(grau)
             }</span>`
          : ""}
        <span class="report-sigla-tip" aria-hidden="true">${esc(texto)}</span>
      </button>`;
  }

  // A prévia do que a escolha atual escreve no laudo. No celular ela é o
  // ÚNICO caminho para ler o texto por trás de uma sigla, então não é um
  // enfeite: é a razão de a grade poder ser compacta.
  function renderConclusionPreview() {
    if (!state.conclusionCode) {
      return `
        <p class="report-sigla-preview is-empty" role="status">
          Nenhuma conclusão escolhida — toque numa sigla acima para ver e
          aplicar o texto.
        </p>`;
    }
    const texto = suggestedConclusionText();
    return `
      <p class="report-sigla-preview" role="status">
        <span class="report-sigla-preview-label">Texto aplicado</span>
        <span class="report-sigla-preview-text">${
          texto
            ? esc(texto)
            : "Escreva a conclusão no campo abaixo."
        }</span>
      </p>`;
  }

  function renderConclusionPicker() {
    const catalog = state.catalog;
    if (!catalog) {
      // M26.26 — "ainda não chegou" e "não vai chegar" deixaram de ser o
      // mesmo estado. Sem esta separação, uma falha de rede no catálogo era
      // servida à médica como um carregamento que nunca termina.
      if (state.catalogError) {
        return `
          <div class="report-state report-catalog-error" role="alert">
            <p>Não foi possível carregar as conclusões deste exame.</p>
            <p class="report-help">${esc(state.catalogError)}</p>
            <button type="button" class="m15-btn m15-btn-sm"
              data-report-catalog-retry>Tentar novamente</button>
          </div>`;
      }
      return `<div class="report-empty" role="status">Carregando catálogo de conclusões…</div>`;
    }

    // Agrupa pelo `grupo` que o servidor manda. Um grupo desconhecido não
    // some da tela: vai para "Outras", no fim.
    const conhecidos = CONCLUSION_GROUP_ORDER;
    const porGrupo = new Map(CONCLUSION_GROUP_ORDER.map((chave) => [chave, []]));
    catalog.conclusoes.forEach((opcao) => {
      const grupo = conhecidos.includes(opcao.grupo) ? opcao.grupo : "outras";
      if (!porGrupo.has(grupo)) porGrupo.set(grupo, []);
      porGrupo.get(grupo).push(opcao);
    });
    const grupos = [...porGrupo.entries()]
      .filter(([, itens]) => itens.length)
      .map(([chave, itens]) => `
        <div class="report-sigla-group" data-grupo="${esc(chave)}">
          <p class="report-sigla-group-label">${
            esc(chave === "outras" ? "Outras" : grupoRotulo(chave))
          }</p>
          <div class="report-chip-grid report-sigla-grid">${
            itens.map((opcao) => siglaChip(
              opcao, "data-report-conclusion",
              state.conclusionCode === opcao.codigo,
              // `report-conclusion-chip` e `report-bd-chip` continuam no
              // elemento: são os ganchos que a evidência em navegador e os
              // testes de CSS já usam para contar e medir os chips. A
              // classe nova é só a forma.
              `report-conclusion-chip${opcao.personalizado ? " is-custom" : ""}`
            )).join("")
          }</div>
        </div>`).join("");

    const bdChips = catalog.complementos_bd.map((opcao) => siglaChip(
      opcao, "data-report-bd",
      state.bronchodilatorCode === opcao.codigo, "report-bd-chip"
    )).join("");

    return `
      <fieldset class="report-conclusion-picker report-quick-conclusions">
        <legend>Conclusões rápidas</legend>
        <div class="report-picker-head">
          ${helpTip("conclusoes-rapidas")}
          ${/* M26.25 — LIMPAR é explícito. Antes, tocar de novo na sigla já
                escolhida apagava `conclusionCode` em silêncio: num celular,
                um toque duplo acidental desfazia a conclusão sem nenhum
                sinal na tela. O botão só existe quando há o que limpar. */""}
          ${state.conclusionCode ? `
            <button type="button" class="report-clear-choice"
              data-report-conclusion-clear>Limpar conclusão</button>` : ""}
        </div>
        <div class="report-sigla-groups">${grupos}</div>
        ${renderConclusionPreview()}
        ${state.conclusionCode === "PERSONALIZADO" ? `
          <label for="reportCustomConclusion" class="report-custom-conclusion">
            Conclusão personalizada
            <textarea id="reportCustomConclusion" name="conclusion_custom_text"
              maxlength="2000" rows="3" spellcheck="true" lang="pt-BR"
              placeholder="Escreva a conclusão completa.">${esc(state.customConclusion)}</textarea>
          </label>` : ""}
      </fieldset>

      ${renderTextComplements()}

      <fieldset class="report-conclusion-picker report-bd-picker">
        <legend>Pós-broncodilatador</legend>
        <div class="report-picker-head">
          ${helpTip("pos-bd")}
          ${catalog.exame_com_pos_bd
            ? `<span class="report-picker-note">exame com fase pós-BD</span>`
            : `<span class="report-picker-note">exame sem fase pós-BD</span>`}
          ${state.bronchodilatorCode ? `
            <button type="button" class="report-clear-choice"
              data-report-bd-clear>Limpar complemento</button>` : ""}
        </div>
        <div class="report-chip-grid report-sigla-grid">${bdChips}</div>
      </fieldset>`;
  }

  // M26.25 — COMPLEMENTOS, não conclusões.
  //
  // As duas frases que sobraram do catálogo da M26.12 não descrevem um
  // distúrbio ventilatório: uma sugere outro exame, a outra descreve um
  // achado. Nenhuma conclui um laudo sozinha, e a tela precisa dizer isso
  // antes do clique — foi exatamente a ilusão contrária que produziu o
  // "laudo pronto na tela, sistema dizendo que falta conclusão".
  //
  // Continuam sendo chips de INSERÇÃO: não há estado "escolhido", cada
  // toque só acrescenta a frase ao texto final (ver `insertFrequentPhrase`).
  // Por isso não usam `aria-pressed` nem `is-selected`.
  function renderTextComplements() {
    const buttons = TEXT_COMPLEMENTS.map((item) => `
      <button type="button" class="report-frequent-phrase-chip"
        data-report-frequent-phrase="${esc(item.texto)}"
        aria-label="Acrescentar ao texto: ${esc(item.texto)}">
        <span class="report-complement-rotulo" aria-hidden="true">+ ${
          esc(item.rotulo)
        }</span>
        <span class="report-sigla-tip" aria-hidden="true">${
          esc(item.texto)
        }</span>
      </button>`).join("");
    return `
      <div class="report-text-complements">
        <p class="report-complements-head">
          <span class="report-complements-title">Complementos do texto</span>
          ${helpTip("complementos-texto")}
          <span class="report-complements-warn">não concluem o laudo</span>
        </p>
        <div class="report-chip-grid report-complement-grid">${buttons}</div>
      </div>`;
  }

  // M26.23 — UMA fonte de verdade sobre "dá para concluir?".
  //
  // O gate era `Boolean(state.conclusionCode)` escrito direto no `disabled`
  // do botão. Ele está certo e o servidor o repete em três camadas:
  // `ReportNativeDraft.conclusion_code` é obrigatório (`schemas.py`), a
  // CheckConstraint `conclusion_snapshot_complete` exige o par
  // código+texto (`models.py`) e a liberação recusa prévia sem
  // `conclusion_code_snapshot` (`reports.py`). O defeito nunca foi o gate:
  // era o gate ser MUDO.
  //
  // O caso que originou esta etapa: a médica montou o "Texto final do
  // laudo" inteiro pelas frases frequentes — que preenchem o campo grande,
  // o que parece ser o trabalho todo — sem tocar nos chips de Conclusão.
  // Campo cheio, botão cinza, nenhuma explicação em lugar nenhum.
  //
  // Devolver a mesma string para o `disabled` e para o texto na tela é o
  // ponto: enquanto forem duas regras, elas voltam a divergir.
  // "" = pode concluir.
  function concludeBlockReason() {
    if (state.busy) return "Aguarde: o laudo ainda está sendo preparado.";
    if (!state.conclusionCode) {
      // M26.25 — o motivo aponta para o nome que a área tem AGORA na tela.
      // Complementos de texto e pós-broncodilatador continuam escrevendo no
      // laudo sem concluí-lo: é o que a frase precisa dizer.
      return "Escolha uma conclusão rápida, acima. Os complementos de texto"
        + " e o pós-broncodilatador preenchem o laudo, mas não concluem o"
        + " exame.";
    }
    return "";
  }

  function renderNativeReportForm(detail) {
    const editable = ["atribuido", "em_elaboracao"].includes(detail.status);
    if (!editable) return "";
    const blockReason = concludeBlockReason();
    const canPreview = !blockReason;
    return `
      <form id="reportNativeForm" class="report-clinical-form report-native-form">
        ${/* M26.25 — o parágrafo que explicava o documento virou bolha de
              ajuda. Ele era verdadeiro e permanente: duas linhas de texto
              no topo da área de trabalho, em toda abertura de laudo. */""}
        <h4>Laudo médico da SoproLife ${helpTip("laudo-nativo")}</h4>
        ${renderConclusionPicker()}
        <label for="reportFinalText" class="report-final-text-field">
          Texto final do laudo
          <textarea id="reportFinalText" name="final_text" maxlength="6000"
            rows="5" aria-describedby="reportFinalTextHelp"
            spellcheck="true" lang="pt-BR"
            placeholder="Escolha uma conclusão para montar o texto — e edite livremente antes de assinar.">${esc(state.finalText)}</textarea>
          <span id="reportFinalTextHelp" class="report-help">Este é o texto que será assinado. Você pode reescrevê-lo por completo.</span>
        </label>
        ${/* M26.25 — vazio, é um campo opcional ocupando três linhas de
              altura no meio do caminho entre o texto do laudo e o botão que
              termina o trabalho. Recolhido quando não há nada escrito;
              aberto sozinho quando há, para que nada fique escondido. */""}
        <details class="report-optional-block"${
          state.observations ? " open" : ""
        }>
          <summary>Observações complementares (opcional)</summary>
          <label for="reportObservations" class="report-optional-label">
            <span class="report-sr-only">Observações complementares</span>
            <textarea id="reportObservations" name="observations" maxlength="2000"
              rows="3">${esc(state.observations)}</textarea>
          </label>
        </details>
        ${/* M25.29D — o fluxo tinha DOIS botões deliberados antes da
              confirmação: "Gerar prévia do laudo" e, só então, "Concluir
              laudo". Quem não conhece a máquina por dentro lê o primeiro
              como o fim do trabalho — e o arquivo que sobra na tela depois
              dele é uma prévia. O botão principal agora vai de uma vez até
              a confirmação; conferir a prévia sem concluir continua
              possível, mas como escolha secundária e nomeada. */""}
        ${/* M26.25 — a DOCA: ação principal e motivo do bloqueio no mesmo
              bloco, porque no celular ela precisa grudar no rodapé como uma
              coisa só. `position: sticky` (não `fixed`) é deliberado: o
              elemento continua ocupando o próprio espaço no fluxo, então
              nada do formulário fica coberto quando a rolagem chega ao fim.
              O estado é o MESMO de antes — `concludeBlockReason()` continua
              sendo a única fonte do `disabled` e do texto. */""}
        ${/* A ação secundária fica FORA da doca de propósito. Empilhada
              junto com a principal, a doca grudada no rodapé de um iPhone
              media 179px livre e 247px bloqueada — 21% e 29% da tela,
              permanentes. Conferir a prévia já era o caminho secundário
              desde a M25.29D; ele não precisa acompanhar o polegar. */""}
        <div class="report-action-area">
          <div class="report-native-actions">
            <button type="button" class="m15-btn report-preview-only"
              data-report-preview-only${
                canPreview ? "" : " disabled aria-describedby=\"reportConcludeBlocker\""
              }>Só conferir a prévia</button>
            ${helpTip("previa-conferir")}
          </div>
          <div class="report-action-dock">
            <button class="m15-btn m15-btn-primary report-conclude-cta" type="submit"${
              canPreview ? "" : " disabled aria-describedby=\"reportConcludeBlocker\""
            }>Concluir e preparar para assinatura</button>
            ${/* O motivo mora colado no botão, não na barra de status lá em
                  cima: é onde ela está olhando quando o clique não acontece.
                  `role="status"` para que o leitor de tela anuncie a mudança —
                  um botão `disabled` não recebe foco, então o texto tem que
                  chegar sozinho. E ele viaja junto com a doca: um botão
                  cinza grudado no rodapé sem explicação ao lado seria a
                  M26.23 de volta. */""}
            ${blockReason ? `<p class="report-conclude-blocker" id="reportConcludeBlocker"
              role="status">${esc(blockReason)}</p>` : ""}
          </div>
        </div>
      </form>`;
  }

  // M25.29D — o laudo CONCLUÍDO, com o único passo que resta.
  //
  // Antes desta etapa a tela não dizia nada depois da conclusão: a médica
  // ficava com o mesmo painel de documentos de sempre e tinha que descobrir
  // sozinha, em outra seção, que o arquivo assinável estava lá. O botão do
  // próximo passo passa a morar onde ela acabou de clicar.
  function renderConcludedAction(detail) {
    // M26.27 — com o PDF assinado já recebido, "baixe o PDF final para
    // assinatura" mandava a médica refazer um passo que ela já fez.
    if (signatureReceived(detail)) {
      return `
      <div class="report-concluded" role="status">
        <p class="report-concluded-title">${uiIcon('check')} PDF assinado recebido</p>
        <p>O arquivo foi associado a este laudo. Seu trabalho neste exame
          terminou.</p>
      </div>`;
    }
    const native = latestNativeVersion();
    const assinavel = native && native.kind !== "laudo_previa";
    return `
      <div class="report-concluded" role="status">
        <p class="report-concluded-title">${uiIcon('check')} Laudo concluído</p>
        <p>Agora baixe o PDF final para assinatura.</p>
        ${assinavel ? `
          <button type="button" class="m15-btn m15-btn-primary report-download-final"
            data-report-download-final="${esc(native.id)}"${
              state.busy ? " disabled" : ""
            }>Baixar PDF para assinar</button>` : ""}
        <p class="report-help">Assine o arquivo baixado com o seu certificado
          digital, fora do sistema, e depois envie o PDF assinado em
          “Assinatura externa”.</p>
      </div>`;
  }

  function renderReleaseAction(detail) {
    if (detail.status === "liberado") return renderConcludedAction(detail);
    if (detail.status !== "em_elaboracao" || !state.previewVersionId) return "";
    if (state.confirmRelease) {
      return `
        <div class="report-release-confirm" role="alertdialog"
          aria-labelledby="reportReleaseConfirmTitle" aria-modal="false">
          ${/* M25.29D — a ÚNICA confirmação do fluxo. O texto anterior tinha
                quatro marcadores explicando adendo, versão corretiva,
                registro de auditoria e onde a assinatura qualificada
                acontece: tudo verdade, nada acionável no instante em que se
                decide entre continuar e voltar. Sobrou a pergunta, o que
                conferir e o que acontece depois. */""}
          <h4 id="reportReleaseConfirmTitle" tabindex="-1">Concluir este laudo?</h4>
          <p>Confira as conclusões antes de continuar.</p>
          <p>Depois de concluir, o laudo será registrado como versão final e
            ficará pronto para baixar e assinar.</p>
          <div class="report-release-buttons">
            <button type="button" class="m15-btn" data-report-release-cancel>
              Voltar e revisar
            </button>
            <button type="button" class="m15-btn m15-btn-primary"
              data-report-release-confirm${state.busy ? " disabled" : ""}>
              Concluir laudo
            </button>
          </div>
        </div>`;
    }
    return `
      <div class="report-release-action">
        ${/* Prévia gerada pelo caminho "só conferir": o que a tela precisa
              dizer aqui é que este documento NÃO é assinável. */""}
        <p class="report-preview-warning">Esta é uma <strong>prévia</strong> —
          não assine este arquivo. Conclua o laudo para gerar o PDF final.</p>
        <button type="button" class="m15-btn m15-btn-primary report-release-cta"
          data-report-release-open${state.busy ? " disabled" : ""}>
          Concluir e preparar para assinatura
        </button>
        ${renderQualifiedAction(detail)}
      </div>`;
  }

  // M25.7 — assinatura QUALIFICADA ICP-Brasil pelo VIDaaS. Fica ao lado da
  // liberação institucional, nunca no lugar dela: são coisas diferentes e a
  // tela precisa deixar isso óbvio para a médica.
  const QUALIFIED_LABELS = {
    rascunho: "Preparando o documento…",
    aguardando_autenticacao: "Abrindo o VIDaaS…",
    aguardando_autorizacao: "Aguardando sua autorização no app VIDaaS",
    assinatura_recebida: "Autorização recebida — obtendo a assinatura…",
    validando: "Validando a assinatura…",
    assinado_liberado: "Assinado com certificado ICP-Brasil",
    recusado: "Assinatura recusada ou cancelada",
    expirado: "A janela de autorização expirou",
    falha_recuperavel: "Não deu certo desta vez",
    falha_definitiva: "Não foi possível assinar com o VIDaaS",
  };

  const QUALIFIED_WAITING = [
    "rascunho", "aguardando_autenticacao", "aguardando_autorizacao",
    "assinatura_recebida", "validando",
  ];

  function renderQualifiedAction(detail) {
    // A disponibilidade vem do próprio detalhe do laudo: o diagnóstico
    // completo é admin-only e a médica não precisa dele para trabalhar.
    const diag = detail.assinatura_qualificada_disponivel === undefined
      ? state.qualifiedDiagnostics
      : { integracao_pronta: detail.assinatura_qualificada_disponivel };
    const pedido = state.qualifiedRequest;

    if (pedido) {
      const esperando = QUALIFIED_WAITING.includes(pedido.status);
      const rotulo = QUALIFIED_LABELS[pedido.status] || pedido.status;
      return `
        <div class="report-qualified" role="status" aria-live="polite">
          <p class="report-qualified-status${esperando ? " is-waiting" : ""}">
            ${esc(rotulo)}
          </p>
          ${esperando
            ? `<p class="report-help">Abra o aplicativo VIDaaS no seu celular e
                autorize a assinatura. Esta tela se atualiza sozinha.</p>`
            : ""}
          ${pedido.erro && !esperando
            ? `<p class="report-qualified-erro">${esc(pedido.erro)}</p>` : ""}
          <div class="report-release-buttons">
            ${pedido.pode_tentar_novamente
              ? `<button type="button" class="m15-btn m15-btn-primary"
                  data-report-qualified-retry>Tentar novamente</button>` : ""}
            ${esperando
              ? `<button type="button" class="m15-btn"
                  data-report-qualified-cancel>Cancelar assinatura</button>` : ""}
          </div>
        </div>`;
    }

    if (!diag) return "";
    if (!diag.integracao_pronta) {
      return `
        <div class="report-qualified is-unavailable">
          <p class="report-qualified-status">Integração aguardando credencial da Valid</p>
          <p class="report-help">A assinatura ICP-Brasil pelo VIDaaS ainda não
            está disponível neste ambiente. O laudo concluído acima segue para
            assinatura qualificada <strong>externa</strong>: baixe o PDF e
            assine com o seu certificado digital.</p>
        </div>`;
    }
    if (state.confirmQualified) {
      return `
        <div class="report-qualified report-release-confirm" role="alertdialog"
          aria-labelledby="reportQualifiedTitle">
          <h4 id="reportQualifiedTitle" tabindex="-1">Assinar com certificado ICP-Brasil</h4>
          <p>Você será levada ao <strong>VIDaaS</strong> para autorizar a
            assinatura com o seu certificado. A autorização acontece no
            aplicativo, no seu celular — ninguém pode fazer isso por você.</p>
          <ul>
            <li>Somente o <strong>resumo criptográfico</strong> do laudo é
              enviado à autoridade certificadora. O PDF e os dados do paciente
              não saem daqui.</li>
            <li>O laudo só é liberado depois que a assinatura for validada.</li>
          </ul>
          <div class="report-release-buttons">
            <button type="button" class="m15-btn m15-btn-primary"
              data-report-qualified-confirm${state.busy ? " disabled" : ""}>
              Continuar para o VIDaaS
            </button>
            <button type="button" class="m15-btn" data-report-qualified-abort>
              Voltar
            </button>
          </div>
        </div>`;
    }
    return `
      <div class="report-qualified">
        <button type="button" class="m15-btn report-qualified-cta"
          data-report-qualified-open${state.busy ? " disabled" : ""}>
          Assinar com VIDaaS (ICP-Brasil)
        </button>
        <p class="report-help">Assinatura digital qualificada, com o seu
          certificado. Exige autorização no aplicativo VIDaaS.</p>
      </div>`;
  }

  function renderAddendumForm(detail) {
    if (detail.status !== "liberado") return "";
    return `
      <form id="reportAddendumForm" class="report-addendum-form">
        <h4>Adendo ao laudo liberado ${helpTip("adendo")}</h4>
        <p class="report-help">O adendo gera uma versão nova preservando integralmente a versão liberada anterior.</p>
        <label for="reportAddendumText">
          Texto do adendo
          <textarea id="reportAddendumText" name="body_text" maxlength="4000"
            rows="3" required>${esc(state.addendumText)}</textarea>
        </label>
        <button class="m15-btn" type="submit"${
          state.busy ? " disabled" : ""
        }>Publicar adendo</button>
      </form>`;
  }

  function renderDocumentsPanel() {
    const docs = state.documents;
    if (!docs) return "";
    const entry = (item, titulo, descricao) => {
      if (!item) {
        return `<li class="report-doc-missing"><strong>${esc(titulo)}</strong><span>Ainda não disponível.</span></li>`;
      }
      // M25.29D — este painel foi o caminho do incidente: enquanto o laudo
      // ainda era prévia, ele oferecia "Laudo médico SoproLife" com um botão
      // "Baixar" indistinguível do da versão final. O que estava em jogo
      // nunca apareceu na linha.
      const previa = item.previa === true;
      return `
        <li${previa ? ` class="report-doc-previa"` : ""}>
          <div>
            <strong>${esc(previa ? `${titulo} (prévia)` : titulo)}</strong>
            <span>${esc(
              previa
                ? "Prévia para conferência — não assine este arquivo."
                : descricao
            )}</span>
            <span class="report-doc-meta">${esc(kindLabel(item.kind))} · v${
              esc(item.version_number)
            } · ${esc(String(item.sha256).slice(0, 12))}…</span>
          </div>
          <button type="button" class="m15-btn m15-btn-sm"
            data-report-download="${esc(item.version_id)}">${
              previa ? "Baixar prévia" : "Baixar"
            }</button>
        </li>`;
    };
    // M26.25 — RECOLHIDO por padrão. Baixar PDF é o passo DEPOIS de
    // concluir; enquanto a médica elabora, este painel era um bloco fixo
    // entre a bancada e o resto da tela, com dois arquivos que ela não vai
    // abrir agora. Segue a um toque, com o mesmo conteúdo e o mesmo dono
    // impresso na primeira linha.
    return `
      <details class="report-documents-panel">
        <summary id="reportDocsTitle">Documentos do exame</summary>
        ${/* M25.15 — de quem são estes PDFs. Baixar e entregar o laudo da
              pessoa errada é o pior desfecho possível deste painel, e até
              aqui a única pista era o código do laudo. */""}
        <p class="report-doc-owner">
          <strong class="report-item-name">${esc(patientName(docs))}</strong>
          ${codeTrail(docs)}
        </p>
        <ul class="report-documents-list">
          ${entry(docs.tecnico_mir, "Exame técnico (MIR)",
            "PDF original do equipamento, sem qualquer alteração.")}
          ${entry(docs.laudo_soprolife, "Laudo médico SoproLife",
            "Documento próprio com a conclusão médica.")}
        </ul>
        ${docs.validation_code ? `
          <p class="report-validation-code">Código de verificação:
            <code>${esc(docs.validation_code)}</code></p>` : ""}
      </details>`;
  }

  function renderSignaturePanel(detail) {
    const pending = detail.status === "assinatura_pendente";
    // M25.4 — colapsado. O status de um provedor que ainda não existe é
    // informação de projeto, não de rotina clínica: ocupava um bloco âmbar
    // inteiro no fim da tela de emissão, competindo com o CTA de liberação.
    // Continua acessível em um clique, e continua dizendo a verdade.
    return `
      <details class="report-signature-panel" ${pending ? "open" : ""}>
        <summary>Assinatura digital qualificada — ${
          pending ? "pendente" : "provedor não configurado"
        }</summary>
        <p>A conclusão clínica deste fluxo não é assinatura ICP-Brasil. A assinatura qualificada é aplicada por você, fora do sistema, no PDF baixado.</p>
        <ul>
          <li>ICP-Brasil A1 — indisponível</li>
          <li>VIDaaS — pendente de seleção e integração</li>
          <li>BirdID — pendente de seleção e integração</li>
        </ul>
      </details>`;
  }

  // M25.3 — contexto do exame e LOCAL DE REALIZAÇÃO estruturado. A médica
  // precisa ver, antes de escolher a conclusão, o mesmo cabeçalho que o PDF
  // vai imprimir. O local vem da unidade parceira vinculada ao documento ou
  // ao exame (nunca fixo no template) e é dado institucional da clínica —
  // jamais endereço do paciente.
  function renderExamAndLocation(detail) {
    const exam = detail.exam || {};
    const local = detail.location || null;
    const naoInformado = `<em class="report-empty-value">não informado</em>`;
    const bd =
      exam.post_bronchodilator === true
        ? "Com fase pós-broncodilatador"
        : exam.post_bronchodilator === false
          ? "Sem fase pós-broncodilatador"
          : naoInformado;
    const dataHora = exam.exam_time
      ? `${fmtDate(exam.exam_date, false)} às ${esc(exam.exam_time)}`
      : fmtDate(exam.exam_date, false);
    // M25.4 — um contexto só. Antes havia a faixa de identidade (paciente,
    // código, nascimento, origem) MAIS este bloco: o mesmo exame aparecia
    // duas vezes e a "origem" repetia o local em código técnico.
    //
    // M25.21 — o mesmo conteúdo, outra forma. Cada cartão era uma pilha de
    // linhas `rótulo | valor` com uma coluna fixa de 96px para o rótulo:
    // dentro de uma coluna estreita sobravam ~60px para o valor, e um nome
    // completo descia letra por letra. Agora cada cartão tem UM protagonista
    // (o nome, o código do exame, a unidade) e o resto vira uma linha de
    // apoio separada por "•". Nenhum dado saiu da tela — o que saiu foi a
    // coluna de rótulos que espremia o valor.
    const nascimento = fmtDate(detail.patient.date_of_birth, false);
    const registro = esc(detail.patient.public_code);
    return `
      <div class="report-exam-context">
        <article class="report-context-card">
          <h4>Paciente</h4>
          <strong class="report-context-main">${
            esc(detail.patient.full_name)
          }</strong>
          <span class="report-context-meta">Nasc. ${nascimento} • ${registro}</span>
        </article>
        <article class="report-context-card">
          <h4>Exame</h4>
          <strong class="report-context-main report-context-code">${
            esc(exam.public_code || "—")
          }</strong>
          <span class="report-context-meta">${dataHora} • ${bd}${exam.position_label ? ` • ${esc(exam.position_label)}` : ""}</span>
          <span class="report-context-meta">Indicação: ${
            exam.clinical_indication
              ? esc(exam.clinical_indication)
              : `<em class="report-empty-value">não informada</em>`
          }</span>
          ${exam.requesting_physician
            ? `<span class="report-context-meta">Médico solicitante: ${
                 esc(exam.requesting_physician)
               }</span>` : ""}
        </article>
        <article class="report-context-card">
          <h4>Local de realização</h4>
          ${local
            ? `<strong class="report-context-main">${
                 esc(local.nome || "—")
               }</strong>
               <span class="report-context-meta">${
                 local.endereco ? esc(local.endereco) : naoInformado
               }</span>
               ${local.contato
                 ? `<span class="report-context-meta">${
                      esc(local.contato)
                    }</span>` : ""}`
            : `<p class="report-help">Local não resolvido para este documento.</p>`}
        </article>
      </div>`;
  }

  function renderPhysicianDetail() {
    const detail = state.detail;
    if (!detail) {
      return `
        <section class="report-panel report-detail-empty">
          <h3>Área clínica</h3>
          <p>Selecione um paciente em “Meus laudos”. O exame e o histórico clínico aparecem somente dentro do documento atribuído a você.</p>
        </section>`;
    }
    const original = versionByKind("original");
    const current = currentVersion();
    const editable = ["atribuido", "em_elaboracao"].includes(detail.status);
    const ready = detail.status === "em_elaboracao";
    // M25.14 — `preparar-assinatura` exige que a versão CORRENTE seja um
    // rascunho composto (kind "rascunho", do fluxo de anotação sobre o PDF da
    // MIR). A prévia do laudo nativo não serve. Sem esta checagem a médica
    // recebia "Gere uma prévia antes de preparar a assinatura" mesmo com a
    // prévia gerada — instrução impossível de cumprir.
    const hasComposedDraft = Boolean(current && current.kind === "rascunho");
    const signed = detail.status === "assinado";
    const released = detail.status === "liberado";
    const native = latestNativeVersion();
    const hasAddendum = Boolean(native && native.kind === "laudo_adendo");
    const maxPages = original ? original.page_count : 1;
    const previewPane = `
            <article class="report-preview-pane">
              <h4>${current && current.kind !== "original"
                ? kindLabel(current.kind) : "Laudo SoproLife"} ${
                helpTip("laudo-soprolife")
              }</h4>
              ${renderPdfFrame(
                "generated",
                "PDF gerado para comparação",
                current && current.kind !== "original" ? current : null
              )}
            </article>`;
    return `
      <section class="report-panel report-clinical-panel" aria-labelledby="reportDetailHeading">
        <div class="report-panel-heading">
          <div>
            ${/* M25.15 — o cabeçalho da bancada dizia "Documento atribuído"
                  sob dois códigos. Quem está laudando precisa ver, sem
                  procurar, DE QUEM é o exame aberto: o nome vira o título e
                  os códigos ficam logo abaixo, íntegros. */""}
            <p class="eyebrow">${
              [
                "Espirometria",
                fmtDate(detail.exam && detail.exam.exam_date, false),
                detail.location && detail.location.nome,
              ].filter(Boolean).map((p) => esc(p)).join(" • ")
            }</p>
            <h3 id="reportDetailHeading" tabindex="-1">${
              esc(detail.patient.full_name)
            }</h3>
            <p class="report-code-trail">${
              esc(detail.exam.public_code)
            } · ${esc(detail.public_code)}</p>
          </div>
          <div class="report-status-badges">
            ${currentStatusChip(detail)}
            ${hasAddendum
              ? `<span class="report-status-chip report-adendo-flag">Com adendo</span>${
                  helpTip("adendo")
                }`
              : ""}
            ${detail.corrects_document_id
              ? `<span class="report-status-chip report-corrigido-flag">${
                  detail.status === "atribuido"
                    ? "Correção solicitada" : "Documento corretivo"
                }</span>${helpTip("corrigido")}${
                  detail.correction_reason_code
                    ? `<span class="report-help">Motivo: ${esc(
                        CORRECTION_REASON_LABELS[detail.correction_reason_code] || ""
                      )}</span>`
                    : ""
                }`
              : ""}
            ${/* M25.4 — "Liberado" e "Conteúdo bloqueado" repetiam o chip de
                  status: liberado JÁ implica bloqueado. Só mostramos o
                  bloqueio quando ele NÃO é consequência óbvia do status. */""
            }${detail.locked && !released
              ? `<span class="report-status-chip report-locked-flag">Conteúdo bloqueado</span>` : ""}
          </div>
        </div>

        ${renderExamAndLocation(detail)}

        ${/* M26.29 — ordem clínica: EXAME TÉCNICO primeiro, depois a
              interpretação. É a ordem do DOM (teclado e leitor de tela) e a
              da tela em todas as larguras: coluna da esquerda lado a lado,
              topo da pilha no celular.

              M25.12 — a bancada clínica.
              O exame técnico da MIR e o trabalho sobre o laudo passaram a
              ficar lado a lado: antes, os dois PDFs ocupavam a largura toda e
              as siglas de conclusão ficavam ABAIXO deles, então escolher a
              conclusão obrigava a rolar para longe do exame — exatamente o
              "ficar mudando de tela" relatado. A coluna da esquerda é
              `sticky`: o traçado da MIR permanece visível enquanto a médica
              escolhe as siglas, edita o texto e gera a prévia. */""}
        <div class="report-clinical-split" aria-label="Exame técnico da MIR e laudo da SoproLife">
          <article class="report-source-pane">
            ${/* M26.25 — o parágrafo "Documento original, nunca alterado
                  nem assinado por cima" dizia, com outras palavras, o que a
                  bolha de ajuda ao lado do título já diz por inteiro. Duas
                  cópias da mesma frase, uma delas permanente. */""}
            <h4>Exame técnico (MIR) ${helpTip("exame-mir")}</h4>
            ${renderPdfFrame("original", "PDF original", original)}
          </article>
          <div class="report-work-pane">
            ${/* M26.29 — durante a elaboração a prévia do laudo gerado vem
                  DEPOIS da ação: ela é o resultado do trabalho, não o
                  começo dele. Antes dele, ela era um visualizador vazio
                  entre o exame técnico e as conclusões. Fora da elaboração
                  não há formulário, e o laudo gerado volta a ser o topo. */""}
            ${editable ? "" : previewPane}
            ${renderNativeReportForm(detail)}
            ${renderReleaseAction(detail)}
            ${editable ? previewPane : ""}
          </div>
        </div>

        ${renderDocumentsPanel()}
        ${renderAddendumForm(detail)}

        ${editable ? `
          <details class="report-legacy-compose">
          <summary>Anotação técnica sobre o PDF da MIR (fluxo M24C)</summary>
          <p class="report-help">Fluxo anterior: compõe um bloco de texto sobre o próprio PDF do equipamento. O laudo médico da SoproLife acima é o documento oficial.</p>
          <form id="reportComposeForm" class="report-clinical-form">
            ${renderTemplateSelector()}
            <label for="reportInterpretation">
              Interpretação clínica
              <textarea id="reportInterpretation" name="interpretation_text"
                maxlength="8000" required aria-describedby="interpretationHelp">${
                  esc(state.interpretation)
                }</textarea>
              <span id="interpretationHelp" class="report-help">Texto autorado pelo médico. O sistema não calcula diagnóstico nem conclusão.</span>
            </label>
            <div class="report-placement-grid">
              <label for="reportPageNumber">
                Página de destino
                <input id="reportPageNumber" name="page_number" type="number"
                  min="1" max="${esc(maxPages)}" value="1" required>
              </label>
              <fieldset>
                <legend>Posição do bloco</legend>
                <label><input type="radio" name="placement" value="topo" checked> Topo</label>
                <label><input type="radio" name="placement" value="rodape"> Rodapé</label>
              </fieldset>
            </div>
            <button class="m15-btn" type="submit"${
              state.busy ? " disabled" : ""
            }>Gerar anotação sobre o PDF da MIR</button>
          </form>
          </details>` : ""}

        ${ready ? `
          <details class="report-legacy-compose">
          <summary>Preparar assinatura qualificada (ICP-Brasil, pendente)</summary>
          <div class="report-ready-action">
            <p>Congela os snapshots e deixa o documento aguardando um provedor de assinatura qualificada. Nenhum provedor está configurado nesta versão.</p>
            <p class="report-help">Este passo pertence ao caminho da <strong>anotação técnica sobre o PDF da MIR</strong> (fluxo M24C), acima. Ele não usa a prévia do laudo SoproLife — para concluir o laudo próprio, use <strong>“Concluir laudo”</strong>.</p>
            ${hasComposedDraft ? `
              <button type="button" class="m15-btn" data-report-prepare-signature${
                state.busy ? " disabled" : ""
              }>Marcar conteúdo pronto para assinatura</button>` : `
              <button type="button" class="m15-btn" data-report-prepare-signature disabled
                aria-describedby="reportPrepareBlocked">Marcar conteúdo pronto para assinatura</button>
              <p id="reportPrepareBlocked" class="report-help">Indisponível: ainda não há anotação técnica composta sobre o PDF da MIR. Gere-a no bloco acima se for mesmo este o caminho desejado.</p>`}
          </div>
          </details>` : ""}

        ${signed || released ? `
          <form id="reportCorrectionForm" class="report-correction-form">
            <div class="report-compact-field-wrap">
              <label for="reportCorrectionReason">Motivo técnico da correção
                <select id="reportCorrectionReason" name="reason_code" required>
                  ${options(CORRECTION_REASONS, "")}
                </select>
              </label>
              ${helpTip("motivo-correcao")}
            </div>
            <button class="m15-btn" type="submit">Abrir documento corretivo</button>
            ${helpTip("documento-corretivo")}
          </form>` : ""}
        ${renderSignaturePanel(detail)}
      </section>`;
  }

  // ------------------------------- M25.20 — central de assinatura externa
  //
  // Seção própria, acima da bancada: é o primeiro lugar onde a médica olha
  // quando volta de uma sessão de assinatura. Toda a interação é por toque —
  // nenhum caminho depende de arrastar arquivo, clique direito ou desktop.

  // M25.21 — a contagem NUNCA é lida direto do que chegou da rede.
  //
  // `signaturePending` só é lista porque `unwrapPayload` a normaliza; esta
  // função não confia nisso. Uma carga parcial, um endpoint fora do ar ou um
  // envelope novo devolvem 0 aqui — nunca `undefined`, `NaN` ou `null` no
  // título de uma tela clínica.
  function pendingSignatureList() {
    return Array.isArray(state.signaturePending) ? state.signaturePending : [];
  }

  function renderSignatureCenter() {
    const lista = pendingSignatureList();
    const total = lista.length;
    const marcados = state.signatureSelection.length;
    const corpo = total
      ? lista.map(renderSignatureItem).join("")
      : `<p class="report-signature-empty">
           Nenhum laudo aguardando assinatura.
         </p>`;
    return `
      <section class="report-panel report-signature"
        aria-labelledby="signatureCenterTitle">
        ${/* M25.21 — a contagem saiu do título e virou selo. Concatenada,
              ela transformava o título numa frase que mudava de tamanho a
              cada carga; como selo, o número é o que o olho encontra
              primeiro e o título fica estável. */""}
        <div class="report-signature-head">
          <div>
            <p class="eyebrow">Assinatura externa ${
              helpTip("assinatura-externa")
            }</p>
            <h3 id="signatureCenterTitle">Aguardando assinatura qualificada</h3>
          </div>
          <span class="report-signature-count${total ? "" : " is-zero"}"
            aria-hidden="true">${total}</span>
          ${helpTip("assinatura-contador")}
        </div>

        ${total ? `
          <div class="report-signature-actions">
            <button type="button" class="m15-btn" data-signature-all>
              ${marcados === total ? "Limpar seleção" : "Selecionar todos"}
            </button>
            ${helpTip("assinatura-selecionar-todos")}
            <button type="button" class="m15-btn m15-btn-primary"
              data-signature-download${
                state.signatureBusy || !marcados ? " disabled" : ""
              }>
              ${marcados
                ? `Baixar ${marcados} para assinatura`
                : "Baixar selecionados"}
            </button>
            ${helpTip("assinatura-baixar")}
          </div>` : ""}

        <div class="report-signature-list" role="group"
          aria-label="Laudos aguardando assinatura qualificada">
          ${corpo}
        </div>

        ${renderSignatureUpload()}
        ${state.signatureResult ? renderSignatureReceipt() : ""}
      </section>`;
  }

  // M26.8 — todo laudo desta central está em `liberado`, e isso é decidido
  // no SERVIDOR: `_aguardando_assinatura_externa` filtra por
  // `ReportDocument.status == STATUS_LAUDO_LIBERADO`. A linha não carrega o
  // estado no payload (`_linha_assinatura_externa`), então a constante é a
  // forma honesta de dizer qual é — e a família sai do mesmo mapa da fila
  // clínica, para que as duas telas falem a mesma língua visual.
  const ESTADO_DA_CENTRAL = "liberado";

  // O rótulo COMPLETO ("Concluído — aguardando assinatura qualificada") é o
  // da fila clínica, onde o estado muda de cartão para cartão e precisa ser
  // dito por inteiro. Aqui todos os cartões estão no MESMO estado — o
  // título da seção já diz qual — e repetir a frase em cada linha custava
  // 60px de altura por cartão num iPhone (107 → 167px, medido). O rótulo
  // curto é o mesmo que a fila administrativa usa para este ponto do
  // percurso: `FILA_ROTULOS[aguardando_assinatura]`.
  const ROTULO_CURTO_DA_CENTRAL = "Aguardando assinatura";

  function renderSignatureItem(item) {
    const marcado = state.signatureSelection.includes(item.document_id);
    // `<label>` embrulhando o input: a área de toque passa a ser a linha
    // inteira, e não um quadradinho de 13px. É o que torna a seleção
    // possível num iPhone sem zoom.
    return `
      <label class="report-signature-item ${
        statusCardClass("laudo", ESTADO_DA_CENTRAL)
      }${marcado ? " is-picked" : ""}">
        <input type="checkbox" data-signature-pick="${esc(item.document_id)}"
          ${marcado ? "checked" : ""}>
        <span class="report-signature-body">
          <strong class="report-signature-name">${
            esc(patientName(item))
          }</strong>
          <span class="report-signature-context">${contextLine(item)}</span>
          ${statusChip(
            "laudo", ESTADO_DA_CENTRAL, ROTULO_CURTO_DA_CENTRAL
          )}
          ${codeTrail(item)}
        </span>
      </label>`;
  }

  function renderSignatureUpload() {
    return `
      <div class="report-signature-return">
        <h4>Enviar lote assinado ${helpTip("assinatura-enviar")}</h4>
        <p class="report-help">
          Selecione os PDFs assinados, ou um único ZIP com todos. Nada é
          gravado antes de você conferir a lista.
        </p>
        <label class="report-signature-upload">
          <span class="report-signature-upload-label">
            Selecionar PDFs assinados
          </span>
          <input type="file" id="reportSignatureUpload" multiple
            accept=".pdf,application/pdf,.zip,application/zip"
            data-signature-upload${state.signatureBusy ? " disabled" : ""}>
        </label>
      </div>`;
  }

  function renderSignatureReceipt() {
    const revisao = state.signatureResult;
    const resumo = revisao.resumo || {};
    const linhas = (revisao.arquivos || []).map((item) => `
      <li class="report-signature-result${
        item.ok ? " is-ok" : " is-problem"
      }">
        <span class="report-signature-mark" aria-hidden="true">${
          item.ok ? uiIcon("check") : uiIcon("alert")
        }</span>
        <span class="report-signature-result-body">
          <strong>${esc(item.paciente || item.arquivo)}</strong>
          ${item.codigo_laudo
            ? `<span>${esc(item.codigo_laudo)}</span>` : ""}
          <em>${esc(item.mensagem || "")}</em>
        </span>
      </li>`).join("");
    const aceitos = revisao.aceitos || 0;
    return `
      <div class="report-signature-review" role="status" aria-live="polite">
        <h4>Arquivos recebidos — ${resumo.total || 0}</h4>
        <ul class="report-signature-results">${linhas}</ul>
        <p class="report-signature-summary">
          <strong>${aceitos}</strong> aceito(s),
          <strong>${resumo.com_problema || 0}</strong> com problema.
        </p>
        ${aceitos ? `
          <p class="report-help">
            Seu trabalho nestes exames terminou. Os documentos foram
            associados ao laudo final e seguem para entrega.
          </p>` : ""}
        <button type="button" class="m15-btn" data-signature-discard>
          Fechar
        </button>
        ${resumo.com_problema ? `
          <p class="report-help">
            Os arquivos com problema não foram associados a nenhum laudo e
            não foram gravados. Corrija e envie novamente.
          </p>` : ""}
      </div>`;
  }

  // M25.21 — a CAUSA RAIZ da bancada estrangulada, e o conserto.
  //
  // `.report-physician-shell` era uma grade de DUAS colunas fixas
  // (`minmax(260px,320px) minmax(0,1fr)`) com exatamente dois filhos: a fila
  // à esquerda, a bancada à direita. A M25.20 acrescentou um TERCEIRO filho,
  // a central de assinatura, sem tocar na grade. O posicionamento automático
  // fez o resto:
  //
  //     linha 1 | central (col. estreita) | fila (col. larga)
  //     linha 2 | BANCADA (col. estreita) | vazio
  //
  // A bancada clínica inteira — resumo do paciente, PDF da MIR, painel do
  // laudo, botões de conclusão — passou a viver numa faixa de 260–320px, com
  // 70–80% da página em branco à direita. Nada no CSS "quebrou": a grade fez
  // o que grade faz quando chega um item a mais.
  //
  // A correção não é largura forçada em filho nenhum. São dois NÍVEIS:
  //
  //   `.report-physician-summary`  — a faixa de resumo, e só ela é grade de
  //       duas colunas (assinatura ~34% | meus laudos ~66%);
  //   `.report-physician-workbench` — irmão da faixa, não filho dela, com a
  //       largura útil inteira para a bancada.
  //
  // Qualquer bloco novo colocado no shell passa a empilhar em largura total,
  // que é o comportamento seguro. Repetir o acidente exigiria colocá-lo
  // deliberadamente dentro da faixa de resumo.
  // ------------------------------------------- M25.24 — "Como funciona"
  //
  // Seis passos, o percurso inteiro numa tela, e nada além disso. É o mapa
  // que faltava para quem abre a área médica sem treinamento.
  //
  // O passo 6 diz "a SoproLife entrega ao paciente", e essa formulação é
  // deliberada: o ato médico e a assinatura são responsabilidade da médica;
  // a entrega é operação da empresa. Um texto que sugerisse que ela manda o
  // resultado ao paciente atribuiria a ela uma tarefa que não é dela.
  //
  // M26.29 — nasce SEMPRE recolhido: só o título e a seta. Até aqui ele
  // abria sozinho quando a fila não tinha laudo além de "pendente de laudo"
  // — que, depois da M26.28, é o estado normal de quem acabou de receber
  // exames novos. Seis passos abertos no topo toda vez que a fila zera.
  //
  // A escolha dela vale só nesta sessão e não vai para o navegador: nada
  // deste fluxo pode ser gravado em armazenamento do navegador — trava de
  // privacidade do M24A, verificada por `scripts/test-m24a-report-workflow.js`.
  const HOW_IT_WORKS_STEPS = [
    ["Abrir o exame", "Em “Meus laudos”, escolha o paciente. O PDF do equipamento abre ao lado do laudo."],
    ["Interpretar e concluir", "Escolha a conclusão, revise o texto e gere a prévia. Concluir fecha o laudo para edição."],
    ["Baixar para assinatura", "Em “Assinatura externa”, baixe os laudos concluídos. Um vira PDF; vários viram um ZIP."],
    ["Assinar por fora", "Assine os arquivos com o seu certificado, fora deste painel."],
    ["Devolver os assinados", "Envie os PDFs assinados de volta aqui. Você confere a lista antes de qualquer coisa ser gravada."],
    ["Entrega", "A SoproLife cuida da etapa administrativa de entrega ao paciente."],
  ];

  // Depois que ela abre ou fecha, vale a escolha dela — senão a próxima
  // renderização (que acontece a cada carga de fila) desfaria o que ela
  // acabou de fazer.
  function howItWorksOpen() {
    return state.howItWorksOpen === true;
  }

  function renderHowItWorks() {
    const passos = HOW_IT_WORKS_STEPS.map(([titulo, texto], indice) => `
      <li class="report-howto-step">
        <span class="report-howto-num" aria-hidden="true">${indice + 1}</span>
        <span class="report-howto-body">
          <strong>${esc(titulo)}</strong>
          <span>${esc(texto)}</span>
        </span>
      </li>`).join("");
    return `
      <details class="report-howto" data-report-howto${
        howItWorksOpen() ? " open" : ""
      }>
        <summary>Como funciona</summary>
        <ol class="report-howto-list">${passos}</ol>
        <p class="report-help">A sua responsabilidade é o ato médico e a
          assinatura. A operação e a entrega são da SoproLife.</p>
      </details>`;
  }

  function renderPhysicianWorkspace() {
    return `
      <div class="report-physician-shell">
        ${/* M25.21 — bloco novo no shell nasce em LARGURA INTEIRA. Devolver
              colunas aqui repetiria o acidente que espremeu a bancada. */""}
        ${renderHowItWorks()}
        <div class="report-physician-summary">
          ${renderSignatureCenter()}
          ${renderQueue()}
        </div>
        <div class="report-physician-workbench">
          ${renderPhysicianDetail()}
        </div>
      </div>`;
  }

  // M25.12 — localizador de exame.
  //
  // O campo tinha `pattern="ESP-[0-9]{1,9}"`. Um código com letras (o caso
  // relatado, `ESP-TF0001`) fazia a validação NATIVA do navegador abortar o
  // submit: `locateExam` nunca era chamada, nenhuma requisição saía, nenhuma
  // mensagem da aplicação aparecia e o formulário de anexar o PDF nunca
  // surgia. Falha silenciosa por construção.
  //
  // A regra de formato continua idêntica (o servidor a repete em
  // `_SAFE_EXAM_CODE_RE`); o que muda é que quem recusa agora é a aplicação,
  // que explica o motivo e permanece na tela. E, acima de tudo: não é mais
  // obrigatório adivinhar código nenhum — a lista de exames recentes fica ao
  // lado do campo.
  function renderExamLocator() {
    const feedback = state.locateFeedback;
    const semLaudo = examsWithoutReport();
    return `
      <form id="reportLocateExamForm" class="report-inline-form" novalidate>
        ${/* M25.15 — o campo aceitava SÓ o código exato do exame, então
              anexar um PDF exigia saber um ESP de cabeça. Agora aceita
              também o nome do paciente e o código do laudo: as três formas
              como uma pessoa de fato se refere a um exame. */""}
        <label for="reportExamCode">Paciente ou código do exame
          <input id="reportExamCode" name="exam_code" autocomplete="off"
            inputmode="text" maxlength="120" placeholder="Nome do paciente ou ESP-000001"
            aria-describedby="reportExamCodeHelp">
          <span id="reportExamCodeHelp" class="report-help">${esc(EXAM_SEARCH_HINT)}</span>
        </label>
        <button class="m15-btn" type="submit"${state.busy ? " disabled" : ""}>Localizar exame</button>
      </form>
      ${renderLocatorMatches()}
      ${feedback ? `
        <div class="report-locate-feedback is-${esc(feedback.tipo)}"
          id="reportLocateFeedback" role="status" tabindex="-1">
          <strong>${esc(feedback.titulo)}</strong>
          <span>${esc(feedback.mensagem)}</span>
          ${feedback.detalhe
            ? `<span class="report-help">${esc(feedback.detalhe)}</span>` : ""}
        </div>` : ""}
      ${renderRecentExams(semLaudo)}`;
  }

  // Exames que ainda não têm laudo no fluxo. A lista já vem filtrada do
  // servidor (`somente_sem_laudo`), mas o cruzamento com o acompanhamento
  // operacional continua: entre carregar a lista e enviar um PDF, um laudo
  // pode ter sido criado nesta mesma sessão.
  function examsWithoutReport() {
    const comLaudo = new Set(
      (state.operational || []).map((item) => item.exam_code)
    );
    return (state.recentExams || []).filter(
      (exam) => exam && exam.exam_code && !comLaudo.has(exam.exam_code)
    );
  }

  // Um cartão de exame no padrão nome-primeiro. Serve tanto para os
  // resultados da busca quanto para a lista de recentes, para que os dois
  // caminhos até o mesmo exame tenham exatamente a mesma aparência.
  function renderExamPick(exam) {
    const jaTemLaudo = Boolean(exam.report_code);
    return `
      <button type="button" class="report-exam-pick${
        state.locatedExam && state.locatedExam.exam_code === exam.exam_code
          ? " is-selected" : ""
      }" data-report-exam-pick="${esc(exam.exam_code)}">
        <strong class="report-item-name">${esc(patientName(exam))}</strong>
        <span>${contextLine(exam, [exam.exam_status_display])}</span>
        ${codeTrail(exam)}
        ${jaTemLaudo
          ? `<span class="report-exam-pick-flag">já possui laudo</span>` : ""}
      </button>`;
  }

  // M25.15 — resultados da busca. Com homônimos, o operador vê nome, data,
  // unidade e ESP de cada um: o suficiente para escolher sem decorar código
  // e sem que a tela exponha contato ou nascimento.
  function renderLocatorMatches() {
    const matches = state.locateMatches;
    if (!matches || !matches.length) return "";
    return `
      <div class="report-exam-catalog is-matches">
        <p class="report-help">${
          matches.length === 1
            ? "1 exame encontrado."
            : `${matches.length} exames encontrados — confira a data, a unidade e a posição antes de escolher.`
        }</p>
        <div class="report-exam-pick-list">${
          matches.map(renderExamPick).join("")
        }</div>
      </div>`;
  }

  function renderRecentExams(exams) {
    if (!exams.length) {
      return `<p class="report-help">Nenhuma espirometria recente sem laudo. Busque pelo nome do paciente ou pelo código acima.</p>`;
    }
    // M25.24 — cada exame ganha, ao lado, a saída para o caso em que ele NÃO
    // é trabalho: o paciente já recebeu o laudo por fora. O botão fica fora
    // do <button> que localiza o exame (botão dentro de botão é HTML
    // inválido e o clique vira loteria entre os dois).
    const alvo = state.closureTarget;
    const linhas = exams.slice(0, 12).map((exam) => `
      <div class="report-exam-pick-wrap">
        ${renderExamPick(exam)}
        <button type="button" class="report-exam-close"
          data-closure-open="${esc(exam.exam_code)}"
          aria-expanded="${alvo === exam.exam_code ? "true" : "false"}">
          Encerrar como histórico
        </button>
      </div>
      ${alvo === exam.exam_code ? renderClosureForm(exam) : ""}`).join("");
    return `
      <details class="report-exam-catalog" open>
        <summary>Espirometrias recentes sem laudo (${exams.length})</summary>
        <p class="report-help">Clique no paciente para localizar sem digitar
          nada. Se o laudo deste exame já foi entregue por fora da
          plataforma, use “Encerrar como histórico”.</p>
        <div class="report-exam-pick-list">${linhas}</div>
      </details>`;
  }

  // ------------------------------- M25.24 — encerramento e históricos
  //
  // Duas telas que existem porque uma exige a outra: se a operação pode
  // tirar um exame da fila, ela precisa poder encontrá-lo depois e devolvê-lo
  // — senão "encerrar" é indistinguível de "apagar" para quem usa, e ninguém
  // clica num botão do qual não sabe voltar.

  function closureReasonOptions() {
    const lista = Array.isArray(state.closureReasons)
      ? state.closureReasons : [];
    // Fail closed: sem catálogo carregado, nenhuma opção — em vez de uma
    // lista inventada no navegador que o servidor recusaria.
    return lista.filter((item) => item.chave !== "laudado_externamente")
      .map((item) => [item.chave, item.rotulo]);
  }

  function renderClosureForm(exam) {
    const motivos = closureReasonOptions();
    if (!motivos.length) {
      return `<p class="report-help">Catálogo de motivos indisponível —
        recarregue a página antes de encerrar.</p>`;
    }
    return `
      <form id="reportClosureForm" class="report-closure-form">
        <h4>Encerrar como histórico</h4>
        <p class="report-help">Nada é apagado. O exame, o PDF do equipamento,
          os laudos e a auditoria continuam íntegros e localizáveis em
          “Históricos encerrados”. Um gestor pode reabrir quando precisar.</p>
        <input type="hidden" name="exam_code" value="${esc(exam.exam_code)}">
        <div class="report-technical-confirmation" role="status">
          <strong class="report-item-name">${esc(patientName(exam))}</strong>
          <span>${contextLine(exam, [exam.exam_status_display])}</span>
          ${codeTrail(exam)}
        </div>
        <label for="reportClosureReason">Motivo do encerramento
          <select id="reportClosureReason" name="motivo" required>
            <option value="">Selecione</option>
            ${options(motivos, "")}
          </select>
        </label>
        <label>Fornecedor, se for laudo externo
          <input name="fornecedor" maxlength="120">
        </label>
        <label for="reportClosureNote">Observação
          <input id="reportClosureNote" name="observacao" maxlength="200"
            required aria-describedby="reportClosureNoteHelp"
            placeholder="Ex.: laudo entregue pela clínica parceira em julho">
          <span id="reportClosureNoteHelp" class="report-help">Uma frase sobre
            ESTE caso. Não escreva dado clínico nem contato do paciente.</span>
        </label>
        <div class="report-closure-actions">
          <button class="m15-btn m15-btn-primary" type="submit"${
            state.closureBusy ? " disabled" : ""
          }>Encerrar exame</button>
          <button type="button" class="m15-btn" data-closure-cancel>Cancelar</button>
        </div>
      </form>`;
  }

  function renderExternalReport(item) {
    const externo = item.laudo_externo;
    const codigo = esc(item.exam_code);
    const form = (action, body) => `<form data-external-report="${action}" data-exam="${codigo}"
      class="report-closure-form">${body}</form>`;
    if (!externo) {
      return item.encerramento?.motivo === "laudado_externamente" ? form("encaminhar", `
        <label>Fornecedor <input name="fornecedor" maxlength="120" required></label>
        <label>Motivo administrativo <input name="motivo" maxlength="200" required></label>
        <button class="m15-btn" type="submit">Registrar encaminhamento</button>`) : "";
    }
    return `
      <span class="report-help">Encaminhamento registrado em
        ${fmtDate(externo.encaminhamento_registrado_em, true)} · ${esc(externo.fornecedor)}</span>
      ${externo.tem_pdf_tecnico ? `<button type="button" class="m15-btn"
        data-external-technical-download="${codigo}">Baixar PDF técnico</button>` : ""}
      ${externo.concluido_em ? `<span class="report-help">Laudado externamente em
        ${fmtDate(externo.concluido_em, true)} · ${esc(externo.medico)}</span>` : form("concluir", `
        <label>Médico <input name="medico" maxlength="120" required></label>
        <label>Data e hora de conclusão <input name="concluido_em" type="datetime-local" required></label>
        <button class="m15-btn" type="submit">Registrar conclusão</button>`)}
      ${externo.anexado_em ? `<span class="report-help">PDF original anexado em
        ${fmtDate(externo.anexado_em, true)}</span>` : "<span class='report-help'>PDF original pendente</span>"}
      ${can("admin") && externo.concluido_em && !externo.anexado_em ? form("pdf", `
        <label>PDF original do médico <input name="file" type="file" accept="application/pdf" required></label>
        <label><input name="autenticidade_conferida" type="checkbox" value="true" required>
          Conferi a identidade, a autoria e a assinatura do original</label>
        <button class="m15-btn" type="submit">Anexar PDF original</button>`) : ""}
      ${can("admin") && externo.anexado_em ? `<button type="button" class="m15-btn"
        data-external-download="${codigo}">Baixar PDF original</button>` : ""}
      ${renderExternalDeliveryStatus(item)}`;
  }

  function renderExternalDeliveryStatus(item) {
    const externo = item.laudo_externo;
    if (externo.entregue_em) {
      return `<span class="report-help">Entrega confirmada em
        ${fmtDate(externo.entregue_em, true)}</span>`;
    }
    return `<span class="report-help">Entrega sem confirmação</span>
      ${can("admin") && externo.anexado_em ? `
        <form data-external-report="entrega" data-exam="${esc(item.exam_code)}" class="report-closure-form">
          <label><input type="checkbox" required>Confirmo que o laudo foi entregue ao paciente</label>
          <button class="m15-btn" type="submit"${state.closureBusy ? " disabled" : ""}>
            Registrar entrega confirmada
          </button>
        </form>` : ""}`;
  }

  async function submitExternalReport(form) {
    if (state.closureBusy) return;
    const action = form.dataset.externalReport;
    const data = new FormData(form);
    let body = data;
    if (action !== "pdf") {
      const payload = Object.fromEntries(data);
      if (payload.concluido_em) payload.concluido_em = new Date(payload.concluido_em).toISOString();
      body = JSON.stringify(action === "entrega" ? {confirmado: true} : payload);
    }
    state.closureBusy = true;
    try {
      await client().api(`/laudos/exames/${encodeURIComponent(form.dataset.exam)}/laudo-externo/${action}`,
        {method: "POST", body});
      announce("Registro do laudo externo atualizado.", "ok");
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      state.closureBusy = false;
      render();
    }
  }

  function renderClosedExams({pending = false} = {}) {
    const pendingCodes = new Set(state.externalPending.map((item) => item.exam_code));
    const lista = pending ? state.externalPending
      : state.closedExams.filter((item) => !pendingCodes.has(item.exam_code));
    const linhas = lista.length
      ? lista.map((item) => {
          const enc = item.encerramento || {};
          // M25.24 — os laudos vêm agregados: um exame com laudo original e
          // corretivo (o caso do ESP-000019) tem dois, e mostrar só um
          // esconderia metade da evidência preservada.
          const laudos = Array.isArray(item.laudos) ? item.laudos : [];
          const trilha = [item.exam_code]
            .concat(laudos.map((l) => l.report_code))
            .filter(Boolean);
          return `
            <li class="report-closed-row">
              <div class="report-closed-body">
                <strong class="report-item-name">${esc(patientName(item))}</strong>
                <span>${contextLine(item, [item.exam_status_display])}</span>
                <span class="report-code-trail">${
                  trilha.map((c) => esc(c)).join(" · ")
                }</span>
                ${laudos.length
                  ? `<span class="report-help">${
                      laudos.length === 1
                        ? "1 laudo preservado"
                        : `${laudos.length} laudos preservados`
                    }, sem alteração.</span>`
                  : ""}
                <span class="report-closed-reason">${
                  esc(enc.motivo_label || enc.motivo || "encerrado")
                }</span>
                ${enc.observacao
                  ? `<span class="report-help">${esc(enc.observacao)}</span>`
                  : ""}
                <span class="report-closed-when">Encerrado em ${
                  fmtDate(enc.encerrado_em, true)
                }</span>
                ${renderExternalReport(item)}
              </div>
              ${/* Reabrir é ROLE_ADMIN no servidor; o botão só aparece para
                    quem de fato consegue executá-lo, para não oferecer uma
                    ação que devolveria 403. */""}
              ${can("admin") ? `
                <button type="button" class="m15-btn"
                  data-reopen-exam="${esc(item.exam_code)}"${
                    state.closureBusy ? " disabled" : ""
                  }>Reabrir para laudo</button>` : ""}
            </li>`;
        }).join("")
      : `<li class="report-empty">${pending ? "Nenhum laudo externo pendente."
        : "Nenhum exame encerrado como histórico."}</li>`;
    if (pending) {
      return `<section class="report-closed-catalog" aria-labelledby="externalPendingTitle">
        <h4 id="externalPendingTitle">Aguardando laudo externo (${lista.length})</h4>
        <ul class="report-closed-list">${linhas}</ul>
      </section>`;
    }
    return `
      <details class="report-closed-catalog">
        <summary>Históricos encerrados (${lista.length})</summary>
        <p class="report-help">Exames que saíram da fila operacional por
          decisão explícita. Continuam completos: nada foi apagado.</p>
        <ul class="report-closed-list">${linhas}</ul>
      </details>`;
  }

  // M26.36C — por que esta linha está no histórico, e não na fila.
  //
  // Antes havia três textos para dois testes, e o `else` engolia tudo o que
  // não fosse "superado por corretiva": um laudo CANCELADO (devolução
  // revertida) caía nele e a tela afirmava "Entregue ao paciente" sobre um
  // documento que nunca foi escrito, muito menos entregue. O motivo agora é
  // lido do carimbo que o servidor manda, na ordem em que os fatos
  // aconteceram, e nenhum ramo é adivinhado.
  function historyReason(item) {
    if (item.devolucao_cancelada_em) return "Devolução cancelada";
    if (item.has_corrective_successor) {
      return item.is_delivered ? "Corrigido e entregue" : "Superado por corretiva";
    }
    if (item.is_delivered) return "Entregue ao paciente";
    return item.estado_entrega_rotulo || statusLabel(item.status);
  }

  // M26.13 — "Concluído — aguardando assinatura qualificada" persistia para
  // sempre: nem corretiva nem entrega mudam `ReportDocument.status` (fica
  // `liberado` por desenho, M26.12). Um laudo já superado ou já entregue
  // saiu da fila ATIVA (o backend já filtra por padrão) e mora aqui —
  // mesmo padrão de `renderClosedExams` acima: recolhido, não escondido.
  function renderSupersededHistory() {
    const lista = Array.isArray(state.operationalHistory)
      ? state.operationalHistory : [];
    const linhas = lista.length
      ? lista.map((item) => `
          <li class="report-closed-row">
            <div class="report-closed-body">
              <strong class="report-item-name">${esc(patientName(item))}</strong>
              <span>${contextLine(item)}</span>
              ${codeTrail(item)}
              <span class="report-closed-reason">${
                esc(historyReason(item))
              }</span>
            </div>
          </li>`).join("")
      : `<div class="report-empty">Nenhum laudo superado ou entregue neste recorte.</div>`;
    return `
      <details class="report-closed-catalog">
        <summary>Históricos operacionais (${lista.length})</summary>
        <p class="report-help">Laudos já corrigidos (a versão vigente é a
          corretiva, que aparece na fila ativa) ou já entregues ao
          paciente. Nada foi apagado — só saíram da fila de trabalho.</p>
        <ul class="report-closed-list">${linhas}</ul>
      </details>`;
  }

  // M26.17 — mesma ideia de `renderSupersededHistory` acima, agora para a
  // fila da PRÓPRIA médica ("Meus laudos"). Caso real: LAU-000035 e
  // LAU-000036 de Claudia continuavam na lista ativa como "Concluído —
  // aguardando assinatura qualificada", como se ainda precisassem de ação,
  // mesmo já substituídos pela LAU-000038. O backend agora exclui os
  // superados/entregues da fila ativa por padrão; aqui só exibe o que ele
  // já decidiu.
  //
  // M26.28 — Históricos passou a receber também os laudos com PDF assinado
  // já recebido ("Pronto para entrega"): o trabalho da médica terminou, o
  // que falta é da administração. O motivo da linha deixou de ser adivinhado
  // ("Entregue ao paciente" era o `else` para tudo que não fosse superado —
  // e mentiria para um laudo só pronto para entrega): superado continua
  // tendo prioridade; fora isso, vale o estado canônico que o servidor manda
  // (`estado_entrega_rotulo`). E a linha abre o laudo: sair da fila de
  // trabalho não pode virar deixar de ser consultável.
  function myHistoryReason(item) {
    // M26.36C — mesmo carimbo, mesma precedência que `historyReason`.
    if (item.devolucao_cancelada_em) return "Devolução cancelada";
    if (item.has_corrective_successor) {
      return item.is_delivered ? "Corrigido e entregue" : "Superado por corretiva";
    }
    if (item.estado_entrega_rotulo) return item.estado_entrega_rotulo;
    return item.is_delivered ? "Entregue ao paciente" : statusLabel(item.status);
  }

  function renderMyQueueHistory() {
    const lista = Array.isArray(state.queueHistory) ? state.queueHistory : [];
    const linhas = lista.length
      ? lista.map((item) => `
          <li class="report-closed-row">
            <div class="report-closed-body">
              <strong class="report-item-name">${esc(patientName(item))}</strong>
              <span>${contextLine(item)}</span>
              ${codeTrail(item)}
              <span class="report-closed-reason">${esc(myHistoryReason(item))}</span>
            </div>
            <button type="button" class="m15-btn"
              data-report-history-open="${esc(item.document_id)}">Abrir laudo</button>
          </li>`).join("")
      : `<div class="report-empty">Nenhum laudo concluído, superado ou entregue neste recorte.</div>`;
    return `
      <details class="report-closed-catalog">
        <summary>Históricos (${lista.length})</summary>
        <p class="report-help">Laudos seus em que não há mais nada a fazer:
          PDF assinado já recebido (a entrega é com a administração), já
          entregues ao paciente, ou substituídos por corretiva (a versão
          vigente aparece acima na fila ativa). Nada foi apagado — só saíram
          da lista de trabalho.</p>
        <ul class="report-closed-list">${linhas}</ul>
      </details>`;
  }

  function renderOperationalList() {
    const selected = selectedOperational();
    const rows = state.operational.length
      ? state.operational.map((item) => `
          <button type="button" class="report-operation-row ${
            currentStatusCardClass(item)
          }${
            item.document_id === state.selectedOperationalId ? " is-selected" : ""
          }" data-report-operational="${esc(item.document_id)}">
            <strong class="report-item-name">${esc(patientName(item))}</strong>
            <span>${contextLine(item)}</span>
            ${currentStatusChip(item)}
            ${codeTrail(item)}
          </button>`).join("")
      : `<div class="report-empty">Nenhum documento no fluxo.</div>`;
    return `
      <section class="report-panel" aria-labelledby="operationalListTitle">
        <h3 id="operationalListTitle">Acompanhamento operacional</h3>
        <p class="report-help">Paciente, local, atribuição e estado técnico. A interpretação clínica não é exposta aqui.</p>
        <div class="report-operation-list">${rows}</div>
        ${renderClosedExams({pending: true})}
        ${renderSupersededHistory()}
        ${renderClosedExams()}
        ${selected && ["atribuido", "em_elaboracao"].includes(selected.status) ? `
          <form id="reportRequestingPhysicianForm" class="report-reassign-form">
            <h4>Médico solicitante — ${esc(patientName(selected))}</h4>
            <p class="report-help">Opcional e só deste exame
              (${esc(selected.exam_code)}). Em branco, não aparece no laudo.</p>
            <input type="hidden" name="exam_code" value="${esc(selected.exam_code)}">
            <label for="reportRequestingName">Nome
              <input id="reportRequestingName" name="medico_solicitante_nome"
                maxlength="120" autocomplete="off"
                value="${esc(selected.medico_solicitante_nome || "")}">
            </label>
            <label for="reportRequestingCrm">CRM
              <input id="reportRequestingCrm" name="medico_solicitante_crm"
                maxlength="20" autocomplete="off"
                value="${esc(selected.medico_solicitante_crm || "")}">
            </label>
            <button class="m15-btn" type="submit"${
              state.busy ? " disabled" : ""
            }>Salvar médico solicitante</button>
          </form>` : ""}
        ${selected && selected.status === "atribuido" ? `
          <form id="reportReassignForm" class="report-reassign-form">
            <h4>Reatribuir antes do primeiro rascunho</h4>
            <input type="hidden" name="document_id" value="${esc(selected.document_id)}">
            <input type="hidden" name="expected_assignment_id" value="${esc(selected.assignment_id)}">
            <label for="reportReassignPhysician">Novo médico responsável
              <select id="reportReassignPhysician" name="physician_profile_id" required>
                <option value="">Selecione</option>
                ${state.physicians
                  .filter((item) => item.id !== selected.physician_profile_id)
                  .map((item) => `<option value="${esc(item.id)}">${
                    esc(physicianLabel(item))
                  }</option>`).join("")}
              </select>
            </label>
            <label for="reportReassignReason">Motivo técnico fechado
              <select id="reportReassignReason" name="reason_code" required>
                ${options(REASSIGN_REASONS, "")}
              </select>
            </label>
            <button class="m15-btn" type="submit">Confirmar reatribuição</button>
          </form>` : ""}
        ${/* M26.14 — o PDF do espirômetro pode sair sem a anotação do
              motivo do exame, e isso só aparece DEPOIS de já existir uma
              corretiva aberta por outro motivo. A corretiva herda o PDF
              técnico do predecessor por padrão; esta ação troca o arquivo
              sem apagar a versão antiga (fica no histórico) — só antes de
              a médica começar a elaborar (`status === "atribuido"`). */""}
        ${selected && selected.is_corrective && selected.status === "atribuido" ? `
          <form id="reportReplaceOriginalPdfForm" class="report-reassign-form">
            <h4>Substituir PDF técnico desta corretiva</h4>
            <p class="report-help">Só é possível antes de a médica começar a
              elaborar. A versão antiga do PDF permanece no histórico — nada
              é apagado.</p>
            <input type="hidden" name="document_id" value="${esc(selected.document_id)}">
            <label for="reportReplaceOriginalPdfFile">Novo PDF técnico (corrigido)
              <input id="reportReplaceOriginalPdfFile" name="file" type="file"
                accept="application/pdf" required>
            </label>
            <button class="m15-btn" type="submit"${
              state.busy ? " disabled" : ""
            }>Substituir PDF técnico</button>
          </form>` : ""}
      </section>`;
  }

  // M25.15 — quem vai laudar.
  //
  // A lista NUNCA é fixa no código: vem de `/laudos/medicos-disponiveis`,
  // que só devolve perfil ativo, conta ativa, papel médico explícito e
  // `verification_status = verified`. Um médico novo devidamente cadastrado
  // e verificado passa a aparecer aqui sozinho; um suspenso ou pendente
  // desaparece sozinho. Hoje isso resulta em uma única médica elegível.
  //
  // As três situações têm tratamento próprio e explícito:
  //
  //   0 elegíveis — o formulário inteiro é bloqueado (fail closed). Enviar
  //     um PDF sem destinatário criaria um laudo que ninguém pode laudar.
  //   1 elegível  — vem pré-selecionado, MAS o seletor continua visível:
  //     quem envia precisa ver para quem está enviando.
  //   2 ou mais   — nenhum vem marcado. A escolha é consciente; escolher o
  //     primeiro em silêncio mandaria o exame para o médico errado sem que
  //     ninguém percebesse.
  function physicianLabel(profile) {
    return profile.credentials_label
      || `${profile.professional_name} • CRM-${profile.crm_state} ${
           profile.crm_formatted || profile.crm_number}`;
  }

  const EXTERNAL_REPORT_DESTINATION = "external";

  function selectedReportDestination() {
    const physicians = state.physicians || [];
    if (state.reportDestination === EXTERNAL_REPORT_DESTINATION ||
        physicians.some((profile) => profile.id === state.reportDestination)) {
      return state.reportDestination;
    }
    return physicians.length === 1 ? physicians[0].id : "";
  }

  function renderPhysicianChooser(destination) {
    const physicians = state.physicians || [];
    return `
      <label for="reportPhysician">Destino do laudo
        <select id="reportPhysician" name="physician_profile_id" required>
          <option value="">Selecione o destino</option>
          ${physicians.map((profile) => `<option value="${esc(profile.id)}"${
            destination === profile.id ? " selected" : ""
          }>${esc(physicianLabel(profile))}</option>`).join("")}
          <option value="${EXTERNAL_REPORT_DESTINATION}"${
            destination === EXTERNAL_REPORT_DESTINATION ? " selected" : ""
          }>Laudo Online</option>
        </select>
        ${physicians.length ? "" : `<span class="report-help">
          Nenhum médico elegível para receber o laudo.</span>`}
      </label>`;
  }

  // M25.17 — LOCAL DO EXAME, somente leitura.
  //
  // Três estados, e nenhum deles pede combinação ao operador:
  //   derivado e completo   — mostra unidade e endereço;
  //   derivado sem registro — diz que o atendimento não tem local e oferece
  //                           completar, sem travar o envio;
  //   cadastro contraditório — bloqueia, porque seguir imprimiria o
  //                           endereço de uma clínica onde o exame não foi
  //                           feito, e explica onde consertar.
  function renderExamLocation(exame) {
    const origem = exame && exame.origem_derivada;
    if (!origem) return "";
    if (!origem.ok) {
      return `
        <div class="report-location-readonly is-bloqueado" role="status">
          <span class="report-field-label">Local do exame</span>
          <strong>Cadastro do atendimento incompleto</strong>
          <span>${esc(origem.mensagem || "")}</span>
          <span class="report-help">${esc(origem.como_corrigir || "")}</span>
        </div>`;
    }
    const incompleto = origem.completo === false;
    return `
      <div class="report-location-readonly${incompleto ? " is-incompleto" : ""}" role="status">
        <span class="report-field-label">Local do exame</span>
        <strong>${esc(origem.display_name || "—")}</strong>
        ${origem.address_line
          ? `<span>${esc(origem.address_line)}</span>` : ""}
        <span class="report-help">${
          incompleto
            ? "O atendimento não registra onde o exame foi feito. O laudo sai sem endereço; complete o atendimento para que ele apareça."
            : "Vem do atendimento e é o endereço impresso no laudo."
        }</span>
      </div>`;
  }

  function renderOperationalWorkspace() {
    const destination = selectedReportDestination();
    const external = destination === EXTERNAL_REPORT_DESTINATION;
    return `
      <div class="report-operational-shell">
        <section class="report-panel" aria-labelledby="uploadTitle">
          <p class="eyebrow">Recebimento e atribuição</p>
          <h3 id="uploadTitle">Novo PDF original</h3>
          ${renderExamLocator()}
          ${state.locatedExam ? `
            ${/* Confirmação do exame localizado: o operador confere a PESSOA
                  antes de anexar o PDF. Anexar o exame de outra pessoa é o
                  erro mais caro deste fluxo, e um código sozinho não deixa
                  ninguém perceber que errou. */""}
            <div class="report-technical-confirmation" role="status">
              <strong class="report-item-name">${esc(patientName(state.locatedExam))}</strong>
              <span>${contextLine(state.locatedExam, [
                state.locatedExam.exam_status_display,
              ])}</span>
              ${codeTrail(state.locatedExam)}
            </div>
            ${state.locatedExam.encerramento ? `
              <p class="report-help">Este exame já foi encaminhado ou encerrado. Consulte o estado em
                “Aguardando laudo externo” ou “Históricos encerrados”.</p>` : `
            <form id="reportUploadForm" class="report-upload-form">
              <input type="hidden" name="exam_code" value="${esc(state.locatedExam.exam_code)}">
              ${renderPhysicianChooser(destination)}
              <fieldset id="reportExternalReferralFields" class="report-external-referral-fields"${
                external ? "" : " hidden disabled"
              }>
                <legend>Encaminhamento externo</legend>
                <label>Fornecedor <input name="fornecedor" maxlength="120" required></label>
                <label>Motivo administrativo <input name="motivo" maxlength="200" required></label>
                <p class="report-help">Após registrar, envie o PDF técnico ao fornecedor pelo canal de atendimento.</p>
              </fieldset>
              ${/* M25.17 — o LOCAL deixou de ser pergunta.
                    Antes havia dois campos livres, "Origem do exame" e
                    "Unidade parceira", e cabia ao operador descobrir quais
                    combinações o servidor aceita. No primeiro uso real isso
                    custou um `unidade_origem_incompativel`: origem "Pastore"
                    com unidade "Pastore Ipanema" é recusada, porque unidade
                    só vale para "clínica parceira".
                    O exame já sabia onde foi feito. Agora ele responde, e a
                    tela apenas mostra — em modo leitura. */""}
              ${renderExamLocation(state.locatedExam)}
              <label for="reportPdfFile">PDF original
                <input id="reportPdfFile" name="file" type="file"
                  accept="application/pdf,.pdf" required>
              </label>
              <button id="reportUploadSubmit" class="m15-btn m15-btn-primary" type="submit"${
                state.busy || !destination ? " disabled" : ""
              }>${external ? "Registrar encaminhamento" : "Enviar e atribuir"}</button>
            </form>`}` : `
            <p class="report-help">Localize o paciente acima — por nome ou por
              código — para anexar o PDF. A atribuição só é criada depois que
              um exame exato for escolhido.</p>`}
        </section>
        ${renderDeliveryQueue()}
        ${renderOperationalList()}
      </div>`;
  }

  // ------------------------------ M25.20 — fila de entrega administrativa
  //
  // Os estados do percurso do documento até o paciente. Todos são
  // DERIVADOS do que está gravado — nenhum é um campo que alguém marca à
  // mão. Desde a M25.29H o documento assinado que volta e passa nas guardas
  // documentais chega em "pronto para entrega" sozinho: ninguém avisa a
  // administração por WhatsApp, e ninguém precisa confirmar nada antes.

  function renderDeliveryQueue() {
    const fila = state.deliveryQueue;
    if (!fila) return "";
    const chips = (fila.estados || [])
      // M25.29H — "assinado recebido" virou balcão de exceção: nenhum
      // documento novo entra nele. Um filtro permanente com zero em cima
      // sugeriria uma etapa que não existe mais, então ele só aparece se
      // algum documento realmente estiver ali.
      .filter((estado) => (
        estado.chave !== "assinado_recebido_validacao_pendente"
        || estado.total > 0
      ))
      .map((estado) => `
      <button type="button" class="report-delivery-chip ${
        familyClass("entrega", estado.chave)
      }${
        state.deliveryFilter === estado.chave ? " is-active" : ""
      }" data-delivery-filter="${esc(estado.chave)}">
        ${esc(estado.rotulo)} <span>${estado.total}</span>
      </button>`).join("");
    const visiveis = state.deliveryFilter
      ? (fila.itens || []).filter((i) => i.estado === state.deliveryFilter)
      : (fila.itens || []);
    const linhas = visiveis.length
      ? visiveis.map(renderDeliveryRow).join("")
      : `<p class="report-help">Nenhum laudo neste estado.</p>`;
    return `
      <section class="report-panel report-delivery"
        aria-labelledby="deliveryQueueTitle">
        <div class="report-panel-heading">
          <div>
            <p class="eyebrow">Entrega</p>
            <h3 id="deliveryQueueTitle">Fila de laudos</h3>
          </div>
        </div>
        <div class="report-delivery-chips">
          <button type="button" class="report-delivery-chip${
            state.deliveryFilter ? "" : " is-active"
          }" data-delivery-filter="">Todos</button>
          ${chips}
        </div>
        <div class="report-delivery-list">${linhas}</div>
      </section>`;
  }

  // Os dois estados em que o documento assinado JÁ pode ser entregue: o
  // aceite automático da M25.29H e a conferência externa histórica, que
  // continua valendo para os documentos que passaram por ela.
  const PRONTOS_PARA_ENTREGA = ["recebido_assinado", "validado_externamente"];

  function renderExternalDeliveryRow(item) {
    const report = item.laudo_externo;
    const code = esc(item.exam_code);
    return `
      <div class="report-delivery-row ${statusCardClass("entrega", item.estado)} report-delivery-${esc(item.estado)}">
        <div class="report-delivery-body">
          <strong class="report-item-name">${esc(patientName(item))}</strong>
          <span>${contextLine(item)}</span>
          ${codeTrail(item)}
          ${statusChip("entrega", item.estado, item.estado_rotulo, "report-delivery-state")}
          <span class="report-delivery-note">Laudado externamente · ${esc(report.fornecedor)}
            ${report.medico ? `· ${esc(report.medico)}` : ""}</span>
          ${renderExternalDeliveryStatus(item)}
        </div>
        <div class="report-delivery-actions">
          ${report.tem_pdf_tecnico ? `<button type="button" class="m15-btn"
            data-external-technical-download="${code}">Baixar exame técnico</button>` : ""}
          ${can("admin") ? `<button type="button" class="m15-btn"
            data-external-download="${code}">Baixar laudo assinado</button>` : ""}
        </div>
      </div>`;
  }

  function renderDeliveryRow(item) {
    if (item.laudo_externo) return renderExternalDeliveryRow(item);
    const assinado = item.assinado;
    return `
      <div class="report-delivery-row ${
        statusCardClass("entrega", item.estado)
      } report-delivery-${esc(item.estado)}">
        <div class="report-delivery-body">
          <strong class="report-item-name">${esc(patientName(item))}</strong>
          <span>${contextLine(item)}</span>
          ${codeTrail(item)}
          ${statusChip(
            "entrega", item.estado, item.estado_rotulo, "report-delivery-state"
          )}
          ${renderResultAccess(item)}
          ${renderInstagramInvite(item)}
          ${assinado ? `
            <span class="report-delivery-note">
              ${/* Discreto e honesto, nesta ordem: primeiro o que o sistema
                    FEZ (associou sozinho), depois o que ele não fez. Um
                    alerta em destaque aqui assustaria sem informar — a
                    ausência de validação criptográfica é permanente, não é
                    um problema deste documento. */""}
              Documento assinado recebido e associado automaticamente
              — sem validação criptográfica da cadeia ICP-Brasil.
            </span>` : ""}
        </div>
        <div class="report-delivery-actions">
          ${/* M25.29E — download por `apiBlob`, nunca por <a download>.
                Uma âncora crua salva QUALQUER resposta como arquivo: um 401
                em JSON, o HTML de offline de um service worker, um asset
                velho de cache. Foi assim que nasceu o "conteúdo 5.jsold"
                relatado na operação. Por aqui, resposta que não for
                application/pdf vira mensagem de erro na tela. */""}
          <button type="button" class="m15-btn"
            data-delivery-download-mir="${esc(item.document_id)}">
            Baixar exame técnico
          </button>
          ${assinado ? `
            <button type="button" class="m15-btn"
              data-delivery-download-assinado="${esc(item.document_id)}">
              Baixar laudo assinado
            </button>` : ""}
          ${/* M25.29H — "Registrar conferência do PDF assinado" saiu daqui.
                Ela não verificava cadeia ICP-Brasil nenhuma: era um
                testemunho humano sobre um arquivo, e a auditoria achou o
                preço disso — um documento marcado como conferido sendo
                idêntico ao PDF final e sem nenhuma estrutura de assinatura
                dentro. As guardas documentais do servidor fazem essa
                checagem em milissegundos, no recebimento, e não erram por
                distração. O que sobrou aqui é o que a administração de
                fato faz: baixar e entregar. */""}
          ${assinado && PRONTOS_PARA_ENTREGA.includes(assinado.status)
            ? `<button type="button" class="m15-btn"
                 data-delivery-deliver="${esc(assinado.signed_document_id)}">
                 Marcar como entregue
               </button>` : ""}
          ${/* M26.12 — "Retornar para laudadora" é ROLE_ADMIN no servidor
                (nunca operacional): devolver conteúdo clínico já liberado
                é uma reversão de peso maior que baixar/entregar arquivo, e
                o botão só aparece para quem de fato consegue executá-la. */""}
          ${can("admin") ? renderReturnCorrectionAction(item) : ""}
          ${renderResultAccessActions(item)}
        </div>
      </div>`;
  }

  // M26.12 — a Dra. Ana relatou que corrigir um laudo já concluído hoje
  // obriga a apagar cadastro/exame/paciente. Isto reabre o mecanismo de
  // corretiva do M25.2 (nunca apaga nem reescreve o predecessor) a partir
  // de uma ação administrativa, sempre reatribuindo à MESMA médica que
  // liberou — ver `_open_corrective_document` no backend.
  const CORRETIVEL = new Set(["liberado", "assinado"]);
  function renderReturnCorrectionAction(item) {
    if (!CORRETIVEL.has(item.status_clinico) || item.has_corrective) return "";
    const open = state.returnCorrectionTarget === item.document_id;
    if (!open) {
      return `
        <button type="button" class="m15-btn"
          data-report-return-correction-open="${esc(item.document_id)}"${
            state.returnCorrectionBusy ? " disabled" : ""
          }>Retornar para laudadora</button>`;
    }
    return `
      <form class="report-return-correction-form"
        data-report-return-correction-form="${esc(item.document_id)}">
        <p class="report-help"><strong>Devolver ${esc(item.report_code)} (${
          esc(patientName(item))
        }) para correção da médica?</strong> O documento atual não é apagado
          nem alterado — permanece completo no histórico. Um novo documento
          corretivo é aberto para a mesma médica que liberou o laudo.</p>
        <label>Motivo
          <select name="reason_code" required>
            <option value="">Selecione</option>
            ${options(CORRECTION_REASONS, "")}
          </select>
        </label>
        <div class="report-release-buttons">
          <button type="button" class="m15-btn"
            data-report-return-correction-cancel>Cancelar</button>
          <button class="m15-btn m15-btn-primary" type="submit"${
            state.returnCorrectionBusy ? " disabled" : ""
          }>Confirmar devolução</button>
        </div>
      </form>`;
  }

  // M25.29G criou aqui uma confirmação em dois passos para substituir o
  // `prompt()` com frase digitada. A M25.29H removeu a etapa inteira: o que
  // ela confirmava era um testemunho humano que a evidência documental já
  // resolve melhor, e mais cedo, no recebimento do arquivo.

  // ------------------------------ M26.4 — resultado online do paciente
  //
  // A linha da fila mostra só o ESTADO: "Resultado online: Disponível",
  // depois "Enviado: …" e "Acessado: …". O link, o QR e a mensagem exigem um
  // clique explícito naquele laudo — e esse clique é auditado no servidor.
  //
  // "Acessado" diz que a página foi aberta com os dois fatores. Nunca diz
  // que o paciente LEU o laudo: o sistema não tem como saber isso, e afirmar
  // o que não se sabe num prontuário é o começo de uma discussão que ninguém
  // ganha.

  function dataHora(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    return d.toLocaleString("pt-BR", {
      day: "2-digit", month: "2-digit", year: "numeric",
      hour: "2-digit", minute: "2-digit",
    });
  }

  function renderResultAccess(item) {
    const r = item.resultado;
    if (!r) return "";
    if (!r.existe) {
      return `<span class="report-result-line report-result-ausente">
        Resultado online: não gerado
      </span>`;
    }
    const partes = [`Resultado online: ${esc(r.status_rotulo)}`];
    if (r.enviado_em) partes.push(`Enviado: ${esc(dataHora(r.enviado_em))}`);
    if (r.primeiro_acesso_em) {
      partes.push(`Acessado: ${esc(dataHora(r.primeiro_acesso_em))}`);
    }
    if (r.expirado && r.status !== "revogado") partes.push("Link expirado");
    return `<span class="report-result-line">${partes.join(" · ")}</span>
      ${renderResultAccessPanel(item)}`;
  }

  function svgSeguro(bruto) {
    // O SVG vem do nosso próprio gerador (app/services/qrcode_svg.py) e é
    // composto só de retângulos. A checagem existe para que a garantia não
    // dependa de lembrar disso: qualquer coisa que não comece em <svg ou que
    // traga script simplesmente não entra no DOM.
    const texto = String(bruto || "");
    if (!texto.startsWith("<svg ")) return "";
    if (/<script|javascript:|on[a-z]+=/i.test(texto)) return "";
    return texto;
  }

  function renderResultAccessPanel(item) {
    const aberto = state.resultAccess
      && state.resultAccess.documentId === item.document_id;
    if (!aberto) return "";
    const dados = state.resultAccess.dados;
    if (!dados) {
      return `<div class="report-result-panel"><p class="report-help">Carregando…</p></div>`;
    }
    const zap = dados.whatsapp || {};
    return `
      <div class="report-result-panel">
        <div class="report-result-qr">${svgSeguro(dados.qr_svg)}</div>
        <p class="report-help report-result-url">${esc(dados.link || "")}</p>
        <p class="report-help">
          ${/* O QR aponta para a PÁGINA, nunca para o PDF: quem fotografa o
                código ainda precisa da data de nascimento. */""}
          O QR abre a página de resultados e continua exigindo a data de
          nascimento do paciente.
        </p>
        <div class="report-result-actions">
          ${zap.disponivel
            ? `<button type="button" class="m15-btn m15-btn-primary"
                 data-result-whatsapp="${esc(item.document_id)}">
                 Enviar pelo WhatsApp
               </button>`
            : `<span class="report-result-sem-telefone">Telefone não cadastrado</span>`}
          <button type="button" class="m15-btn"
            data-result-copy="${esc(item.document_id)}">Copiar link</button>
          <button type="button" class="m15-btn"
            data-result-regenerate="${esc(item.document_id)}">Gerar novo acesso</button>
          <button type="button" class="m15-btn"
            data-result-revoke="${esc(item.document_id)}">Revogar acesso</button>
          <button type="button" class="m15-btn"
            data-result-close="1">Fechar</button>
        </div>
      </div>`;
  }

  function renderResultAccessActions(item) {
    const r = item.resultado;
    if (!r) return "";
    const pronto = item.assinado
      && PRONTOS_PARA_ENTREGA.concat(["entregue"]).includes(item.assinado.status);
    if (!r.existe) {
      // Automação vale daqui para frente. Para o que já estava assinado
      // quando o portal subiu, alguém clica — um laudo por vez, com o nome
      // do paciente na tela. Nada de disparo em massa.
      return pronto
        ? `<button type="button" class="m15-btn"
             data-result-create="${esc(item.document_id)}">
             Gerar acesso ao resultado
           </button>`
        : "";
    }
    const aberto = state.resultAccess
      && state.resultAccess.documentId === item.document_id;
    return `<button type="button" class="m15-btn"
      data-result-open="${esc(item.document_id)}">
      ${aberto ? "Ocultar link e QR" : "Link, QR e WhatsApp"}
    </button>
    ${renderInstagramInviteAction(item)}`;
  }

  // ------------------------------- M26.31 — convite para seguir o Instagram
  //
  // Ao lado de "Link, QR e WhatsApp", e com exatamente o mesmo gesto de dois
  // tempos: o primeiro clique pede ao servidor a mensagem e o `wa.me` DESTE
  // paciente; o segundo abre o WhatsApp. Dois tempos não são cerimônia:
  //
  //   - o número do paciente continua fora da fila (uma linha por laudo com
  //     telefone embutido entregaria a lista de contatos inteira a qualquer
  //     tela aberta), então ele precisa de uma chamada por laudo;
  //   - `window.open` depois de um `await` perde a ativação do clique e o
  //     navegador trata a janela como pop-up — o convite morreria sem aviso;
  //   - e quem envia lê a mensagem antes de abrir a conversa, que é a mesma
  //     regra do envio do resultado: o sistema prepara, a pessoa envia.
  //
  // O convite NÃO leva o link do resultado e não mexe em `sent_at`: "Enviado"
  // continua querendo dizer que o RESULTADO foi enviado.
  function renderInstagramInviteAction(item) {
    const aberto = state.instagramInvite
      && state.instagramInvite.documentId === item.document_id;
    return `<button type="button" class="m15-btn"
      data-instagram-open="${esc(item.document_id)}"${
        state.instagramBusy ? " disabled" : ""
      }>${aberto ? "Ocultar convite" : "Instagram"}</button>`;
  }

  function renderInstagramInvite(item) {
    const alvo = state.instagramInvite;
    if (!alvo || alvo.documentId !== item.document_id) return "";
    if (!alvo.dados) {
      return `<div class="report-result-panel"><p class="report-help">Carregando…</p></div>`;
    }
    const zap = alvo.dados.whatsapp || {};
    return `
      <div class="report-result-panel report-instagram-panel">
        <p class="report-instagram-message">${esc(alvo.dados.mensagem)}</p>
        <div class="report-result-actions">
          ${zap.disponivel
            ? `<button type="button" class="m15-btn m15-btn-primary"
                 data-instagram-send="${esc(item.document_id)}">
                 Abrir WhatsApp
               </button>`
            : `<span class="report-result-sem-telefone">${
                 esc(zap.motivo || "WhatsApp indisponível")
               }</span>`}
          <button type="button" class="m15-btn"
            data-instagram-close="1">Fechar</button>
        </div>
      </div>`;
  }

  async function carregarConviteInstagram(documentId) {
    state.instagramBusy = true;
    state.instagramInvite = { documentId, dados: null };
    render();
    try {
      const dados = await client().api(
        `/laudos/${encodeURIComponent(documentId)}/convite-instagram`
      );
      state.instagramInvite = { documentId, dados };
    } catch (error) {
      state.instagramInvite = null;
      announce(readableError(error), "erro");
    } finally {
      state.instagramBusy = false;
      render();
    }
  }

  async function carregarAcessoResultado(documentId, { criar = false, regenerar = false } = {}) {
    state.resultBusy = true;
    state.resultAccess = { documentId, dados: null };
    render();
    try {
      const rota = `/laudos/${encodeURIComponent(documentId)}/acesso-resultado`;
      const dados = (criar || regenerar)
        ? await client().api(rota, {
            method: "POST",
            body: JSON.stringify({ regenerar }),
          })
        : await client().api(rota);
      state.resultAccess = { documentId, dados };
      if (regenerar) announce("Novo acesso gerado. O link anterior deixou de funcionar.", "ok");
      if (criar) announce("Acesso ao resultado gerado.", "ok");
      if (criar || regenerar) await loadAuthenticatedData();
    } catch (error) {
      state.resultAccess = null;
      announce(readableError(error), "erro");
    } finally {
      state.resultBusy = false;
      render();
    }
  }

  async function marcarEnvio(documentId, canal) {
    try {
      await client().api(
        `/laudos/${encodeURIComponent(documentId)}/acesso-resultado/enviado`,
        { method: "POST", body: JSON.stringify({ canal }) }
      );
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    }
  }

  async function revogarAcessoResultado(documentId) {
    const motivo = window.prompt(
      "Motivo da revogação (fica na trilha de auditoria):",
      "Solicitação do paciente"
    );
    if (!motivo || motivo.trim().length < 3) return;
    try {
      await client().api(
        `/laudos/${encodeURIComponent(documentId)}/acesso-resultado/revogar`,
        { method: "POST", body: JSON.stringify({ motivo: motivo.trim() }) }
      );
      state.resultAccess = null;
      announce("Acesso revogado. O link antigo não abre mais.", "ok");
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    }
  }

  function renderProfileAdmin() {
    const selected = selectedAdminAccount();
    const list = state.adminAccounts.map((item) => `
      <option value="${esc(item.user.id)}"${
        selected && selected.user.id === item.user.id ? " selected" : ""
      }>${esc(item.user.nome)} · ${esc(item.user.email)}</option>`).join("");
    const profile = selected && selected.profile;
    return `
      <section class="report-panel" aria-labelledby="physicianAdminTitle">
        <p class="eyebrow">Administração restrita</p>
        <h3 id="physicianAdminTitle">Contas médicas</h3>
        <p class="report-help">Selecione uma conta existente. Este espaço não cria usuários nem recebe senhas.</p>
        <label for="reportAdminUser">Usuário existente
          <select id="reportAdminUser">
            <option value="">Selecione</option>${list}
          </select>
        </label>
        ${selected ? `
          <form id="reportPhysicianAdminForm" class="report-admin-profile-form">
            <input type="hidden" name="user_id" value="${esc(selected.user.id)}">
            <label class="report-check">
              <input type="checkbox" name="grant_physician_role"${
                selected.has_explicit_physician_role ? " checked" : ""
              }> Conceder papel médico explícito
            </label>
            <label for="reportProfessionalName">Nome profissional completo
              <input id="reportProfessionalName" name="professional_name"
                maxlength="220" required value="${esc(profile && profile.professional_name)}">
            </label>
            <div class="report-admin-grid">
              <label for="reportCrmNumber">CRM
                <input id="reportCrmNumber" name="crm_number" maxlength="40"
                  inputmode="numeric" required value="${esc(profile && profile.crm_number)}">
              </label>
              <label for="reportCrmState">UF do CRM
                <select id="reportCrmState" name="crm_state" required>
                  <option value="">UF</option>
                  ${options(UF_VALUES.map((uf) => [uf, uf]), profile && profile.crm_state)}
                </select>
              </label>
              <label for="reportRqe">RQE (opcional)
                <input id="reportRqe" name="rqe" maxlength="30"
                  value="${esc(profile && profile.rqe)}">
              </label>
            </div>
            <div class="report-admin-grid">
              <label for="reportCrmDisplay">CRM formatado (impresso no laudo)
                <input id="reportCrmDisplay" name="crm_display" maxlength="30"
                  placeholder="52.62307-5" aria-describedby="crmDisplayHelp"
                  value="${esc(profile && profile.crm_display)}">
                <span id="crmDisplayHelp" class="report-help">Só formatação —
                  precisa ter os mesmos dígitos do CRM.</span>
              </label>
              <label for="reportEspecialidade">Especialidade (impressa no laudo)
                <input id="reportEspecialidade" name="especialidade" maxlength="120"
                  placeholder="Médica Pneumologista"
                  value="${esc(profile && profile.especialidade)}">
              </label>
            </div>
            <label for="reportVerification">Verificação
              <select id="reportVerification" name="verification_status" required>
                ${options([
                  ["pending", "Pendente"],
                  ["verified", "Verificado"],
                  ["rejected", "Recusado"],
                ], profile && profile.verification_status || "pending")}
              </select>
            </label>
            <label for="reportVerificationReference">Referência da verificação
              <input id="reportVerificationReference" name="verification_reference"
                maxlength="120" aria-describedby="verificationReferenceHelp"
                placeholder="CREMERJ-BUSCA-PUBLICA-20260808-CRM5262307-5"
                value="${esc(profile && profile.verification_reference)}">
              <span id="verificationReferenceHelp" class="report-help">
                Obrigatória para marcar <strong>Verificado</strong>: o código
                ou identificador da consulta que você fez ao conselho. Sem
                ela o servidor recusa a verificação.
              </span>
            </label>
            <label class="report-check">
              <input type="checkbox" name="active"${
                profile && profile.active ? " checked" : ""
              }> Perfil ativo
            </label>
            ${state.profileError
              ? `<p class="report-profile-error" role="alert">${
                  esc(state.profileError)
                }</p>` : ""}
            <p class="report-verification-state">Estado atual: <strong>${
              esc(profile ? profile.verification_status : "perfil ainda não criado")
            }</strong>${profile && profile.verified_at
              ? ` · ${fmtDate(profile.verified_at, true)}` : ""}</p>
            <button class="m15-btn" type="submit">Salvar perfil médico</button>
          </form>
          ${renderSignatureAssetAdmin(profile)}` : ""}
      </section>`;
  }

  // M25.4 — área administrativa do ativo de assinatura manuscrita.
  //
  // Os endpoints existiam desde a M25.2, mas NÃO havia interface: na prática
  // não havia como cadastrar a assinatura sem chamar a API à mão. Este bloco
  // é o lugar visível onde o ativo autorizado entra.
  //
  // A imagem NUNCA volta pela API (nem bytes, nem caminho): o painel mostra
  // apenas se existe, o hash e as dimensões. Por isso não há preview aqui —
  // a ausência de preview é intencional, não uma lacuna.
  function renderSignatureAssetAdmin(profile) {
    if (!profile || !profile.id) {
      return `<p class="report-help">Salve o perfil médico antes de cadastrar
        a assinatura.</p>`;
    }
    const asset = state.signatureAsset;
    const carregado = asset && asset.physician_profile_id === profile.id;
    const configurada = carregado && asset.configurada;
    return `
      <section class="report-signature-asset" aria-labelledby="signatureAssetTitle">
        <h4 id="signatureAssetTitle">Assinatura manuscrita (imagem)</h4>
        <p class="report-help">
          Elemento visual de identificação. <strong>Não é</strong> assinatura
          digital qualificada ICP-Brasil. É aplicada somente depois de a médica
          clicar em “Concluir laudo” — nunca na prévia.
        </p>
        ${carregado ? `
          <p class="report-signature-asset-state">
            ${/* M26.8 — este selo dizia se a IMAGEM da assinatura
                  manuscrita está cadastrada, mas emprestava as classes de
                  ESTADO DE LAUDO (`report-liberado-flag`, verde, e
                  `report-atribuido`). Um ativo cadastrado não é documento
                  assinado; a cor tinha que sair da família de status. */""}
            <span class="report-status-chip ${
              configurada ? "report-asset-ok" : "report-asset-missing"
            }">${configurada ? "Cadastrada" : "Não cadastrada"}</span>
            ${configurada ? `<span class="report-help">SHA-256
              ${esc(String(asset.ativo.sha256).slice(0, 16))}… ·
              ${esc(asset.ativo.image_width)}×${esc(asset.ativo.image_height)} px</span>` : ""}
          </p>` : `
          <button class="m15-btn" type="button"
            data-report-signature-status="${esc(profile.id)}">Ver situação da assinatura</button>`}
        <form id="reportSignatureAssetForm" class="report-signature-asset-form">
          <input type="hidden" name="physician_profile_id" value="${esc(profile.id)}">
          <label for="reportSignatureFile">Arquivo PNG com fundo transparente
            <input id="reportSignatureFile" name="arquivo" type="file"
              accept="image/png,.png" required>
            <span class="report-help">Até 2 MiB, proporção entre 0,25:1 e 12:1.
              O arquivo é gravado fora do repositório, em raiz privada 0700.</span>
          </label>
          <label class="report-check">
            <input type="checkbox" name="confirmacao_ok" required>
            Confirmo que este é o ativo de assinatura <strong>autorizado</strong>
            pela profissional identificada acima.
          </label>
          <div class="report-signature-asset-actions">
            <button class="m15-btn m15-btn-primary" type="submit"${
              state.busy ? " disabled" : ""
            }>Cadastrar assinatura</button>
            ${configurada ? `
              <button class="m15-btn" type="button"
                data-report-signature-revoke="${esc(profile.id)}">Revogar atual</button>` : ""}
          </div>
        </form>
      </section>`;
  }

  // M25.19 — o catálogo técnico versionado saiu daqui.
  //
  // Havia um bloco administrativo que listava todo o catálogo de templates do
  // servidor como cards — inclusive os seis placeholders provisórios,
  // carimbados como impróprios para produção — e um formulário de nova
  // revisão. Nada disso é operação: a médica lauda pelas
  // conclusões clínicas definitivas da bancada (M25.2), e o catálogo de
  // templates só alimenta o fluxo legado de anotação sobre o PDF da MIR
  // (M24C).
  //
  // O que ficou de fora é APENAS a vitrine. Os templates continuam no banco,
  // os endpoints de leitura administrativa e de nova revisão continuam
  // existindo com o mesmo RBAC, o versionamento imutável continua valendo e o
  // E2E continua provando que os provisórios seguem em rascunho e não
  // aprovados. Editar o catálogo passou a ser tarefa de API, não de tela
  // operacional.

  function renderAdminWorkspace() {
    // M25.10 — a administração vem RECOLHIDA. Ela competia visualmente com o
    // fluxo operacional e fazia a tela parecer um painel de configuração, e
    // não o lugar onde se recebe exame e se lauda. Continua inteira, a um
    // clique de distância.
    return `
      <details class="report-admin-shell">
        <summary>Administração restrita — contas médicas</summary>
        <p class="report-help">Ajustes de cadastro. Não é necessário para
          receber exames nem para laudar.</p>
        ${renderProfileAdmin()}
      </details>`;
  }

  function render() {
    const mount = root();
    if (!mount) return;
    setPhysicianNavigationIsolation();
    if (authenticated() && !state.initialLoaded) {
      mount.innerHTML = state.initialError
        ? '<div class="report-state" role="alert">Não foi possível carregar a fila. <button type="button" data-report-retry>Tentar novamente</button></div>'
        : '<div class="report-state" role="status">Carregando…</div>';
      return;
    }
    if (!authenticated()) {
      mount.innerHTML = renderStatus() + renderUnauthenticated();
      return;
    }
    const blocks = [];
    if (explicit("medico")) blocks.push(renderPhysicianWorkspace());
    else if (can("admin") || can("operacional")) {
      // Sem esta nota, um administrador conclui que "a tela sumiu". Ela não
      // sumiu: o papel médico é EXPLÍCITO por desenho — uma conta
      // administrativa nunca ganha autoria clínica por herança.
      blocks.push(`
        <section class="report-panel report-role-note">
          <h3>Fila médica não aparece nesta conta</h3>
          <p>Você está autenticado com perfil administrativo/operacional.
            A fila de laudos e a assinatura só aparecem para contas com o
            <strong>papel médico explícito</strong> — uma conta administrativa
            nunca recebe autoria clínica por herança.</p>
          <p class="report-help">Para conferir o fluxo clínico, entre com a
            conta da médica responsável.</p>
        </section>`);
    }
    if (can("operacional")) blocks.push(renderOperationalWorkspace());
    if (can("admin")) blocks.push(renderAdminWorkspace());
    if (!blocks.length) {
      blocks.push(`<div class="report-state" role="alert">Esta conta não possui acesso ao fluxo de laudos.</div>`);
    }
    mount.innerHTML = `
      ${renderStatus()}
      ${renderPilotWarning()}
      <div class="report-session-strip">
        <span>Sessão: ${esc(currentUser() && currentUser().nome || "usuário autenticado")}</span>
        ${explicit("medico") ? `<span>Papel clínico explícito</span>` : ""}
        ${explicit("medico") || can("admin") ? `
          <button type="button" class="m15-btn report-stats-open" data-report-statistics>
            <svg width="17" height="17" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M3 2v15h15M7 13V9m4 4V5m4 8V7"/></svg>
            Gráficos dos laudos
          </button>` : ""}
        <button type="button" class="m15-btn" data-report-logout>Sair</button>
      </div>
      ${blocks.join("")}`;
  }

  // M25.21 — o envelope de cada resposta é DECLARADO, não adivinhado.
  //
  // A carga tinha uma heurística única: "se vier `{itens: [...]}`, a lista é
  // `itens`; senão, a resposta inteira É a lista". Ela funcionava enquanto
  // todo endpoint devolvesse ou uma lista crua ou o envelope paginado. A
  // M25.20 trouxe dois endpoints com envelopes próprios e a heurística errou
  // os dois, em silêncio:
  //
  //   /assinatura-externa/pendentes → {total, laudos}
  //     `state.signaturePending` virava o OBJETO. `lista.length` era
  //     `undefined` — o "Aguardando assinatura qualificada — undefined" da
  //     tela — e, como `undefined` é falso, a central mostrava "nenhum laudo
  //     aguardando" mesmo com laudos aguardando.
  //
  //   /assinatura-externa/fila → {estados, itens}
  //     aqui a heurística ACERTAVA o `itens` e jogava fora o `estados`. A
  //     fila administrativa perdia os contadores por estado e, sem
  //     `fila.itens`, listava "nenhum laudo neste estado" sempre.
  //
  // Declarar o envelope custa uma linha por endpoint e faz a próxima
  // resposta de forma nova falhar no lugar certo, e não três telas adiante.
  const PAYLOAD_ENVELOPES = {
    // rótulo do estado → chave da lista dentro da resposta ("" = objeto cru)
    signaturePending: "laudos",
    deliveryQueue: "",
    // M25.24 — declarado, e não adivinhado pelo `{itens}` genérico. Foi
    // exatamente a heurística que cegou duas filas na M25.20.
    closedExams: "itens",
    externalPending: "itens",
    closureReasons: "motivos",
  };

  function unwrapPayload(label, value) {
    if (Object.prototype.hasOwnProperty.call(PAYLOAD_ENVELOPES, label)) {
      const chave = PAYLOAD_ENVELOPES[label];
      if (!chave) return value || null;
      return value && Array.isArray(value[chave]) ? value[chave] : [];
    }
    // `/unidades` e `/espirometrias` são paginados ({itens, total}); os
    // demais devolvem lista.
    return (value && Array.isArray(value.itens)) ? value.itens : value;
  }

  async function loadAuthenticatedData() {
    const epoch = ++state.loadEpoch;
    if (!authenticated()) {
      render();
      return;
    }
    state.busy = true;
    state.initialError = false;
    render();
    try {
      const calls = [];
      const labels = [];
      if (explicit("medico")) {
        const suffix = state.statusFilter
          ? `?status=${encodeURIComponent(state.statusFilter)}` : "";
        calls.push(client().api(`/laudos/meus${suffix}`));
        labels.push("queue");
        // M26.17 — o histórico recolhido (superados/entregues) que saiu da
        // fila ativa acima. Mesmo padrão de `operationalHistory` (M26.13):
        // chamada própria, com o mesmo recorte do servidor
        // (`somente_superados`) — o navegador não recalcula quem é
        // "superado", só exibe o que o backend já decidiu.
        calls.push(client().api("/laudos/meus?somente_superados=true"));
        labels.push("queueHistory");
        calls.push(client().api("/laudos/templates?catalog=clinical"));
        labels.push("templates");
        // M25.20 — o que está aguardando assinatura qualificada. Lista
        // própria, e não um filtro da fila clínica: o recorte é do
        // servidor (laudo concluído, desta médica, ainda sem assinado
        // recebido) e o navegador nunca o recalcula.
        calls.push(client().api("/laudos/assinatura-externa/pendentes"));
        labels.push("signaturePending");
      }
      if (can("operacional")) {
        calls.push(client().api("/laudos"));
        labels.push("operational");
        // M26.13 — o histórico recolhido (superados/entregues) que saiu da
        // fila ativa acima. Chamada própria, com o mesmo recorte do
        // servidor (`somente_superados`) — o navegador não recalcula quem
        // é "superado", só exibe o que o backend já decidiu.
        calls.push(client().api("/laudos?somente_superados=true"));
        labels.push("operationalHistory");
        calls.push(client().api("/laudos/medicos-disponiveis"));
        labels.push("physicians");
        // M25.17 — a chamada a `/unidades` saiu junto com o seletor de
        // unidade parceira. O local do exame vem resolvido dentro de
        // `/laudos/exames` (`origem_derivada`), então baixar o catálogo de
        // unidades a cada carga virou trabalho para uma lista que ninguém
        // mais escolhe.
        // M25.12 — espirometrias recentes para escolher sem digitar código.
        // O motivo desta chamada é a falha relatada: o único caminho para
        // anexar um PDF era acertar de cabeça um código exato.
        //
        // M25.15 — passou de `/espirometrias` para `/laudos/exames`, que já
        // devolve o NOME do paciente e a unidade junto do exame. O endpoint
        // genérico não traz identidade, e cruzar exame com paciente no
        // navegador exigiria baixar a base de pessoas inteira para a tela.
        calls.push(client().api("/laudos/exames?somente_sem_laudo=true"));
        labels.push("recentExams");
        // M25.20 — a fila de entrega, com os cinco estados do percurso do
        // documento. Os estados são derivados no servidor; o navegador só
        // filtra o que já recebeu.
        calls.push(client().api("/laudos/assinatura-externa/fila"));
        labels.push("deliveryQueue");
        // M25.24 — os exames encerrados como histórico. Sair da fila de
        // trabalho não pode virar sumir: sem esta lista, a administração
        // não teria como responder "cadê o exame do paciente X?".
        calls.push(client().api("/laudos/exames/encerrados"));
        labels.push("closedExams");
        calls.push(client().api("/laudos/exames/encerrados?somente_externos_pendentes=true"));
        labels.push("externalPending");
        calls.push(client().api("/laudos/exames/motivos-encerramento"));
        labels.push("closureReasons");
      }
      if (can("admin")) {
        calls.push(client().api("/laudos/admin/medicos"));
        labels.push("adminAccounts");
        // M25.19 — a carga do catálogo administrativo de templates saiu junto
        // com o bloco visual dele. Sem tela que o consuma, baixar o catálogo
        // inteiro a cada carga era trabalho para ninguém ver. O endpoint
        // continua no servidor, restrito a admin.
      }
      const values = await Promise.all(calls);
      if (epoch !== state.loadEpoch) return;
      state.initialLoaded = true;
      labels.forEach((label, index) => {
        state[label] = unwrapPayload(label, values[index]);
      });
      // M26.28 — um laudo aberto a partir de "Históricos" (ou que acabou de
      // sair da fila ativa porque o PDF assinado voltou) continua aberto: ele
      // só deixou de ser TRABALHO, não deixou de ser da médica.
      const naFilaOuHistorico = (item) => item.document_id === state.selectedDocumentId;
      const historico = Array.isArray(state.queueHistory) ? state.queueHistory : [];
      if (state.selectedDocumentId &&
          !state.queue.some(naFilaOuHistorico) && !historico.some(naFilaOuHistorico)) {
        state.selectedDocumentId = "";
        state.detail = null;
        releasePdfUrls();
      }
      if (state.selectedOperationalId &&
          !state.operational.some((item) => item.document_id === state.selectedOperationalId)) {
        state.selectedOperationalId = "";
      }
      state.busy = false;
      render();
      if (explicit("medico") && !state.statusFilter) {
        state.commandQueueCount = state.queue.length;
        window.dispatchEvent(new Event('soprolife:report-queue'));
      }
      if (state.selectedDocumentId) await loadDocument(state.selectedDocumentId, false);
    } catch (error) {
      if (epoch !== state.loadEpoch) return;
      state.initialError = true;
      announce(readableError(error), "erro");
      render();
    } finally {
      if (epoch === state.loadEpoch) {
        state.busy = false;
        render();
      }
    }
  }

  // M25.18 — a SEGUNDA causa do arquivo com nome aleatório.
  //
  // O PDF é exibido num <iframe>, e o visualizador embutido do Chrome tem o
  // próprio botão de download — que é o botão à mão de quem está lendo o
  // laudo. Com `src` apontando para uma object URL (`blob:`), esse download
  // não tem nome nenhum para herdar, e o Chrome inventa um: `UWNAUiEo.pdf`.
  // Nenhum ajuste no botão "Baixar" do painel alcançava esse caminho.
  //
  // Com sessão por cookie o iframe se autentica sozinho e pode apontar
  // direto para a API: aí o visualizador recebe o `Content-Disposition` e o
  // botão dele passa a salvar com o nome certo. Com token da CLI o iframe
  // não tem como autenticar, então o blob continua sendo o único caminho —
  // é modo avançado, e a visualização continua funcionando.
  function pdfViewerSource(version) {
    const c = client();
    if (c && typeof c.hasSession === "function" && c.hasSession()
        && typeof c.apiUrl === "function") {
      return c.apiUrl(
        reportContentPath(state.selectedDocumentId, version.id, "inline")
      );
    }
    return null;
  }

  async function loadPdf(version, slot, epoch) {
    if (!version) return;
    const direto = pdfViewerSource(version);
    if (direto) {
      if (epoch !== state.loadEpoch) return;
      if (state.pdfUrls[slot] && state.pdfUrls[slot].startsWith("blob:")) {
        URL.revokeObjectURL(state.pdfUrls[slot]);
      }
      state.pdfUrls[slot] = direto;
      render();
      return;
    }
    try {
      const blob = await client().apiBlob(
        reportContentPath(state.selectedDocumentId, version.id, "inline")
      );
      if (epoch !== state.loadEpoch) return;
      if (state.pdfUrls[slot] && state.pdfUrls[slot].startsWith("blob:")) {
        URL.revokeObjectURL(state.pdfUrls[slot]);
      }
      state.pdfUrls[slot] = URL.createObjectURL(blob);
      render();
    } catch (error) {
      if (epoch !== state.loadEpoch) return;
      announce(readableError(error), "erro");
      render();
    }
  }

  async function loadDocument(documentId, focusHeading) {
    state.selectedDocumentId = documentId;
    state.detail = null;
    state.catalog = null;
    state.catalogError = "";
    state.documents = null;
    state.confirmRelease = false;
    state.addendumText = "";
    releasePdfUrls();
    const epoch = ++state.loadEpoch;
    render();
    try {
      const detail = await client().api(`/laudos/${encodeURIComponent(documentId)}`);
      if (epoch !== state.loadEpoch) return;
      state.detail = detail;
      const current = Array.isArray(detail.versoes)
        ? detail.versoes.find((item) => item.id === detail.current_version_id) : null;
      state.interpretation = current && current.interpretation_text_snapshot || "";
      state.selectedTemplateId = current && current.template_id || "";
      // M25.2 — reidrata a escolha de catálogo da última versão nativa,
      // para que reabrir o documento não perca o trabalho em andamento.
      const native = latestNativeVersion();
      state.conclusionCode = native && native.conclusion_code_snapshot || "";
      state.customConclusion = state.conclusionCode === "PERSONALIZADO"
        && native ? native.conclusion_text_snapshot || "" : "";
      state.bronchodilatorCode =
        native && native.bronchodilator_code_snapshot || "";
      state.finalText = native && native.interpretation_text_snapshot || "";
      state.observations = native && native.observations_snapshot || "";
      state.previewVersionId =
        native && native.kind === "laudo_previa" ? native.id : "";
      state.previewTextSha256 =
        native && native.kind === "laudo_previa"
          ? native.interpretation_text_sha256 || "" : "";
      render();
      loadCatalog(documentId, epoch);
      loadDeliveryDocuments(documentId, epoch);
      if (focusHeading) {
        const heading = document.getElementById("reportDetailHeading");
        if (heading) heading.focus();
      }
      // M26.15 — `detail.versoes.find(kind === "original")` pegava a
      // PRIMEIRA versão original do array (a mais antiga), nunca a
      // VIGENTE. Isso nunca dava problema porque, antes da M26.14, só
      // existia uma versão original por documento — "primeira" e "vigente"
      // eram sempre a mesma. A M26.14 (substituir PDF técnico de
      // corretiva) passou a permitir uma SEGUNDA versão original, e a
      // tela continuava mostrando a superada. `versionByKind` já resolve
      // isso certo (percorre de trás para frente) — reaproveitado aqui em
      // vez de manter uma segunda implementação divergente.
      const original = versionByKind("original");
      // Cada entrega gera auditoria mínima. Sequenciar evita duas gravações
      // concorrentes na mesma sessão/banco local e mantém os dois Blob URLs
      // estáveis para a comparação.
      await loadPdf(original, "original", epoch);
      await loadPdf(
        current && current.kind !== "original" ? current : null,
        "generated",
        epoch
      );
    } catch (error) {
      if (epoch !== state.loadEpoch) return;
      announce(readableError(error), "erro");
      render();
    }
  }

  // ------------------------------------------------------------- M25.2

  // ============================ M26.26 — buscar não é o mesmo que desenhar
  //
  // As duas funções abaixo tinham `render()` DENTRO do mesmo `try` que
  // tratava a rede. Uma exceção de programação na pintura caía no `catch`
  // de "não consegui buscar", que zerava `state.catalog` e repintava — e a
  // tela ficava eternamente em "Carregando catálogo de conclusões…", sem
  // nada no console e sem `pageerror`, porque o erro tinha sido capturado.
  //
  // Aconteceu de verdade na M26.25: um `siglaDe` duplicado sobrescrevia o
  // novo, `renderConclusionPicker` lançava `TypeError`, e o sintoma era
  // "o catálogo não carrega". O diagnóstico só saiu depois de instrumentar
  // o `catch` à mão.
  //
  // A separação é a correção: o `try` cobre a REQUISIÇÃO, e só ela. Depois
  // que o catálogo está no estado, desenhar é outro assunto — e um assunto
  // que, se falhar, não tem o direito de dizer que o catálogo não chegou.

  // Pinta a falha de RENDERIZAÇÃO sem passar por `render()`.
  //
  // Escrever direto no nó é deliberado: o caminho normal de pintura acabou
  // de lançar exceção, então reutilizá-lo para anunciar a própria falha
  // seria pedir a mesma exceção de novo. O texto é fixo e não interpola
  // nada do estado nem do erro — a stack fica no console, nunca na tela.
  // O botão é o `data-report-retry` que `wireRetry()` já escuta, e ele
  // reinicia por `boot()`, que é a recuperação real de uma tela quebrada.
  function renderRenderFailure(error) {
    const mount = root();
    try {
      // O erro ORIGINAL, com a stack intacta: é o que faltava da outra vez.
      console.error("[laudos] falha ao desenhar a tela:", error);
    } catch (_e) { /* console indisponível não pode esconder a tela */ }
    if (!mount) return;
    mount.innerHTML = `
      <div class="report-state" role="alert">
        <p>Não foi possível exibir as conclusões. Atualize a página ou tente
          novamente.</p>
        <button type="button" class="m15-btn" data-report-retry>Tentar novamente</button>
      </div>`;
  }

  // `render()` com uma fronteira de erro EXPLÍCITA, para os carregamentos
  // assíncronos. Não substitui as outras chamadas de `render()` no arquivo:
  // essas não estão dentro de um `catch` que apaga estado, então já falham
  // de forma observável. Aqui a fronteira existe porque havia uma fronteira
  // errada — a da rede — engolindo o que não era dela.
  function safeRender() {
    // Já falhou uma vez com este estado. Repintar daria a mesma exceção, em
    // laço, por cima da mensagem que a médica precisa ler.
    if (state.renderFailed) return;
    try {
      render();
    } catch (error) {
      state.renderFailed = true;
      renderRenderFailure(error);
      // Relançar é o ponto: a exceção volta a ser observável (rejeição não
      // tratada, `window.onerror`, `pageerror` no teste). A UI já está
      // pintada antes disto, então nada se perde para quem está olhando.
      throw error;
    }
  }

  async function loadCatalog(documentId, epoch) {
    let catalog;
    try {
      catalog = await client().api(
        `/laudos/${encodeURIComponent(documentId)}/catalogo-conclusoes`
      );
    } catch (error) {
      if (epoch !== state.loadEpoch) return;
      state.catalog = null;
      state.catalogError = readableError(error);
      safeRender();
      return;
    }
    if (epoch !== state.loadEpoch) return;
    state.catalog = catalog;
    state.catalogError = "";
    safeRender();
  }

  async function loadDeliveryDocuments(documentId, epoch) {
    let documents;
    try {
      documents = await client().api(
        `/laudos/${encodeURIComponent(documentId)}/documentos`
      );
    } catch (error) {
      if (epoch !== state.loadEpoch) return;
      // Sem painel de documentos a bancada continua inteira — este é o
      // fallback que já existia, e ele continua sendo o certo aqui: baixar
      // PDF é o passo DEPOIS de concluir, não um bloqueio para laudar.
      state.documents = null;
      safeRender();
      return;
    }
    if (epoch !== state.loadEpoch) return;
    state.documents = documents;
    safeRender();
  }

  // Monta a MESMA sugestão determinística que o servidor montaria, apenas
  // para pré-preencher o editor. O texto que vale é sempre o que a médica
  // enviar, e o servidor revalida os códigos de qualquer forma.
  function suggestedConclusionText() {
    const catalog = state.catalog;
    if (!catalog || !state.conclusionCode) return "";
    const conclusion = catalog.conclusoes.find(
      (item) => item.codigo === state.conclusionCode
    );
    if (!conclusion) return "";
    const base = conclusion.personalizado
      ? state.customConclusion.trim() : conclusion.texto;
    const complement = catalog.complementos_bd.find(
      (item) => item.codigo === state.bronchodilatorCode
    );
    const extra = complement && complement.texto ? complement.texto : "";
    if (!base) return extra;
    return extra ? `${base}\n${extra}` : base;
  }

  function applyCatalogText() {
    const suggestion = suggestedConclusionText();
    const current = state.finalText.trim();
    // Só sobrescreve enquanto a médica não tiver escrito a própria redação.
    if (!current || current === (state.suggestedText || "").trim()) {
      state.finalText = suggestion;
    } else if (suggestion && suggestion !== current) {
      announce(
        "Conclusão atualizada. O texto que você editou foi preservado — ajuste-o se necessário.",
        ""
      );
    }
    state.suggestedText = suggestion;
  }

  // M26.12 — insere a frase inteira no texto final, preservando o que já
  // estava escrito. Não duplica se a MESMA frase já existe como linha
  // própria (comparação exata, sem tentar detectar paráfrase — a médica
  // decide se quer repetir algo escrito com outras palavras).
  function insertFrequentPhrase(phrase) {
    const current = state.finalText || "";
    const already = current
      .split("\n")
      .some((line) => line.trim() === phrase.trim());
    if (already) {
      announce("Esta frase já está no texto.", "");
      return;
    }
    const trimmed = current.replace(/\s+$/, "");
    state.finalText = trimmed ? `${trimmed}\n${phrase}` : phrase;
    // M26.25 — o complemento escreve no laudo e não conclui nada. Dizer
    // isso no instante do toque é mais barato do que deixar a médica
    // descobrir lá embaixo que o botão continua cinza.
    if (!state.conclusionCode) {
      announce(
        "Complemento acrescentado ao texto. Escolha também uma conclusão"
        + " rápida — complemento sozinho não conclui o laudo.",
        ""
      );
    }
    // M25.2 — editar o texto final invalida a prévia conferida, mesmo
    // quando a edição vem de um chip em vez de digitação direta.
    state.previewVersionId = "";
    state.previewTextSha256 = "";
  }

  function readNativeForm() {
    const form = document.getElementById("reportNativeForm");
    if (form) {
      if (form.elements.final_text) {
        state.finalText = form.elements.final_text.value;
      }
      if (form.elements.observations) {
        state.observations = form.elements.observations.value;
      }
      if (form.elements.conclusion_custom_text) {
        state.customConclusion = form.elements.conclusion_custom_text.value;
      }
    }
  }

  // M25.29D — `concluir` decide se a geração da prévia é o fim do passo ou
  // apenas a preparação da confirmação. O servidor continua exigindo uma
  // prévia atual antes de concluir: o que mudou é que a médica não precisa
  // mais saber disso para chegar ao documento final.
  async function previewNativeReport(opcoes) {
    if (state.busy) return;
    const concluir = Boolean(opcoes && opcoes.concluir);
    readNativeForm();
    if (!state.conclusionCode) {
      announce("Selecione uma conclusão antes de continuar.", "erro");
      focusStatusMessage();
      return;
    }
    const payload = {
      conclusion_code: state.conclusionCode,
      conclusion_custom_text: state.conclusionCode === "PERSONALIZADO"
        ? state.customConclusion : null,
      bronchodilator_code: state.bronchodilatorCode || null,
      // Texto vazio deixa o servidor montar a redação a partir do catálogo.
      final_text: state.finalText.trim() ? state.finalText : null,
      observations: state.observations.trim() ? state.observations : null,
    };
    state.busy = true;
    state.confirmRelease = false;
    announce(
      concluir
        ? "Preparando o laudo para conclusão…"
        : "Gerando a prévia para conferência…",
      ""
    );
    render();
    try {
      const result = await client().api(
        `/laudos/${encodeURIComponent(state.selectedDocumentId)}/laudo/previa`,
        { method: "POST", body: JSON.stringify(payload) }
      );
      state.finalText = result.final_text || "";
      state.previewVersionId = result.preview_version_id || "";
      state.previewTextSha256 = result.final_text_sha256 || "";
      // `loadAuthenticatedData` termina chamando `loadDocument`, que zera
      // `confirmRelease` — por isso a confirmação só é aberta DEPOIS dele.
      await loadAuthenticatedData();
      if (concluir && state.previewVersionId) {
        state.confirmRelease = true;
        announce("Confira as conclusões e confirme.", "");
      } else {
        announce(
          "Prévia gerada para conferência — este arquivo ainda não pode ser assinado.",
          "ok"
        );
      }
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      // M25.14 — repintar SEMPRE depois de zerar `busy`. Antes o render
      // ficava no `catch`, ou seja, a tela era desenhada AINDA com
      // `busy = true`: os botões nasciam desabilitados e nada repintava
      // depois, então a bancada da médica congelava até um F5.
      state.busy = false;
      render();
      // O foco vai para a pergunta. Num iPhone é o que traz a confirmação
      // para dentro da viewport sem a médica ter que procurar por ela.
      if (state.confirmRelease) {
        const heading = document.getElementById("reportReleaseConfirmTitle");
        if (heading) heading.focus();
      } else if (state.noticeKind === "erro") {
        // M26.12 — mesmo cuidado para o caso de erro: sem isto, a mensagem
        // nascia no topo do painel inteiro, fora da viewport de quem
        // acabou de clicar "Concluir" lá embaixo — e parecia que nada
        // tinha acontecido.
        focusStatusMessage();
      }
    }
  }

  // ----------------------------------- M25.8 — lote de assinatura externa

  async function downloadSigningBatch() {
    if (state.batchBusy) return;
    state.batchBusy = true;
    state.batchResults = null;
    announce("Preparando o pacote de assinatura…", "");
    render();
    try {
      const blob = await client().apiBlob("/laudos/lote/baixar", {
        method: "POST",
        // M26.24 — esta rota devolve ZIP SEMPRE (`reports.py:3505`).
        body: JSON.stringify({
          document_ids: state.batchSelection,
          incluir_mir: false,
        }),
        aceitaBlob: ["application/zip"],
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "laudos-para-assinar.zip";
      document.body.appendChild(link);
      link.click();
      link.remove();
      // Libera a URL depois do clique: revogar antes cancela o download.
      setTimeout(() => URL.revokeObjectURL(url), 30000);
      announce("Pacote baixado. Assine os PDFs e devolva aqui.", "ok");
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      state.batchBusy = false;
      render();
    }
  }

  async function uploadSignedBatch(arquivos) {
    if (!arquivos || !arquivos.length) return;
    state.batchBusy = true;
    announce(`Validando ${arquivos.length} arquivo(s)…`, "");
    render();
    try {
      const corpo = new FormData();
      for (const arquivo of arquivos) corpo.append("arquivos", arquivo);
      state.batchResults = await client().api("/laudos/lote/enviar", {
        method: "POST",
        body: corpo,
      });
      const { validados, com_erro: comErro } = state.batchResults.resumo;
      announce(
        `${validados} laudo(s) assinado(s) e liberado(s); ${comErro} com erro.`,
        comErro ? "erro" : "ok",
      );
      state.batchSelection = [];
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      state.batchBusy = false;
      render();
    }
  }

  // ------------------------ M25.20 — central de assinatura externa em lote

  async function downloadForSignature() {
    // M25.29E — reentrância. O botão é desabilitado por `render()`, mas o
    // `finally` o reabilita a cada erro com a seleção intacta: uma sequência
    // de tentativas frustradas abria um lote de auditoria por clique. O
    // histórico é legítimo e fica; o que não pode é um segundo clique entrar
    // enquanto o primeiro ainda está no ar.
    if (state.signatureBusy) return;
    if (!state.signatureSelection.length) return;
    const total = state.signatureSelection.length;
    state.signatureBusy = true;
    announce(
      total === 1
        ? "Preparando o laudo para assinatura…"
        : `Preparando ${total} laudos para assinatura…`,
      ""
    );
    render();
    try {
      const blob = await client().apiBlob("/laudos/assinatura-externa/baixar", {
        method: "POST",
        body: JSON.stringify({ document_ids: state.signatureSelection }),
        // M26.24 — UM laudo sai como PDF direto; DOIS ou mais saem num ZIP
        // (`reports.py:4043` e `:4062`). Quem pede é quem sabe que as duas
        // formas são legítimas — o padrão do cliente continua só PDF.
        aceitaBlob: ["application/pdf", "application/zip"],
      });
      // O nome vem do servidor pelo `Content-Disposition`: é ele que sabe se
      // saiu um PDF com o nome da paciente ou o ZIP do dia.
      saveBlob(blob);
      state.signatureSelection = [];
      announce(
        total === 1
          ? "Laudo baixado. Assine e devolva aqui."
          : "Pacote baixado. Assine os PDFs e devolva aqui.",
        "ok"
      );
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      state.signatureBusy = false;
      render();
    }
  }

  // Download por âncora, com o nome que o servidor mandou. Sem isso o
  // navegador salva um nome aleatório vindo da object URL — a falha que a
  // M25.18 rastreou até o `Content-Disposition` descartado.
  function saveBlob(blob) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = blob.nomeSugerido || "";
    document.body.appendChild(link);
    link.click();
    link.remove();
    // Revogar antes do clique cancelaria o download em curso.
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  }

  // M25.29H — enviar É concluir. O servidor aplica as guardas documentais
  // no recebimento e aceita ou recusa cada arquivo na hora; não há lote a
  // confirmar depois, nem conferência administrativa esperando do outro
  // lado. O que a tela mostra ao final é um recibo, não uma pendência.
  async function enviarLaudosAssinados(arquivos) {
    if (!arquivos || !arquivos.length) return;
    state.signatureBusy = true;
    state.signatureResult = null;
    announce(`Enviando ${arquivos.length} arquivo(s)…`, "");
    render();
    try {
      const resposta = await client().api(
        "/laudos/assinatura-externa/enviar",
        { method: "POST", body: (() => {
          const corpo = new FormData();
          for (const arquivo of arquivos) corpo.append("arquivos", arquivo);
          return corpo;
        })() }
      );
      state.signatureResult = resposta;
      state.signatureSelection = [];
      const aceitos = resposta.aceitos || 0;
      const comProblema = (resposta.resumo || {}).com_problema || 0;
      announce(
        aceitos
          ? `${aceitos} PDF(s) assinado(s) recebido(s) com sucesso. ` +
            "O documento foi associado ao laudo final. " +
            "Seu trabalho neste exame terminou."
          : "Nenhum arquivo pôde ser aceito. Veja abaixo o que corrigir.",
        comProblema ? "erro" : "ok"
      );
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      state.signatureBusy = false;
      render();
    }
  }

  // M25.29E — os dois downloads da fila administrativa.
  //
  // `qual` é "exame-tecnico" (o MIR do equipamento) ou "assinado" (o laudo
  // que a médica devolveu). São documentos SEPARADOS e continuam separados:
  // um botão cada, um arquivo cada, nomes distintos vindos do servidor.
  async function baixarDocumentoDaEntrega(documentId, qual) {
    if (!documentId || state.deliveryBusy) return;
    state.deliveryBusy = true;
    announce("Baixando…", "");
    render();
    try {
      const blob = await client().apiBlob(
        `/laudos/${documentId}/${qual}/conteudo`
      );
      saveBlob(blob);
      announce("Download concluído.", "ok");
    } catch (error) {
      // O erro FICA na tela. Não vira arquivo na pasta do usuário.
      announce(readableError(error), "erro");
    } finally {
      state.deliveryBusy = false;
      render();
    }
  }

  async function registerDelivery(signedId) {
    state.busy = true;
    render();
    try {
      await client().api(
        `/laudos/assinatura-externa/${encodeURIComponent(signedId)}/entrega`,
        { method: "POST" }
      );
      announce("Entrega registrada.", "ok");
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      state.busy = false;
      render();
    }
  }

  // ------------------------------------- M25.7 — assinatura qualificada

  function stopQualifiedPolling() {
    if (state.qualifiedTimer) {
      clearTimeout(state.qualifiedTimer);
      state.qualifiedTimer = null;
    }
  }

  async function startQualifiedSignature() {
    if (!state.previewVersionId || !state.previewTextSha256) {
      announce("Gere a prévia do laudo antes de assinar.", "erro");
      return;
    }
    state.busy = true;
    state.confirmQualified = false;
    announce("Preparando o laudo para assinatura com VIDaaS…", "");
    render();
    try {
      const resposta = await client().api(
        `/laudos/${encodeURIComponent(state.selectedDocumentId)}`
        + "/assinatura-qualificada/iniciar",
        {
          method: "POST",
          body: JSON.stringify({
            confirmacao: RELEASE_CONFIRMATION,
            expected_version_id: state.previewVersionId,
            expected_text_sha256: state.previewTextSha256,
          }),
        },
      );
      state.qualifiedRequest = resposta;
      // A médica autoriza no VIDaaS, em outra aba. O painel continua vivo
      // aqui e detecta a conclusão pelo acompanhamento abaixo.
      if (resposta.url_autorizacao) {
        window.open(resposta.url_autorizacao, "_blank", "noopener");
      }
      announce("Autorize a assinatura no aplicativo VIDaaS.", "");
      scheduleQualifiedPoll();
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      state.busy = false;
      render();
    }
  }

  function scheduleQualifiedPoll() {
    stopQualifiedPolling();
    // 4s é rápido o suficiente para parecer imediato e devagar o bastante
    // para não martelar a API enquanto a médica procura o celular.
    state.qualifiedTimer = setTimeout(pollQualifiedSignature, 4000);
  }

  async function pollQualifiedSignature() {
    if (!state.selectedDocumentId) return;
    try {
      const pedido = await client().api(
        `/laudos/${encodeURIComponent(state.selectedDocumentId)}`
        + "/assinatura-qualificada",
      );
      state.qualifiedRequest = pedido;
      if (QUALIFIED_WAITING.includes(pedido.status)) {
        scheduleQualifiedPoll();
      } else {
        stopQualifiedPolling();
        if (pedido.status === "assinado_liberado") {
          announce("Laudo assinado com certificado ICP-Brasil.", "ok");
          await loadDocument(state.selectedDocumentId, false);
        }
      }
      render();
    } catch (error) {
      // Falha de acompanhamento não pode derrubar a tela: a solicitação
      // continua viva no servidor e o próximo ciclo tenta de novo.
      stopQualifiedPolling();
      render();
    }
  }

  async function cancelQualifiedSignature() {
    state.busy = true;
    render();
    try {
      state.qualifiedRequest = await client().api(
        `/laudos/${encodeURIComponent(state.selectedDocumentId)}`
        + "/assinatura-qualificada/cancelar",
        { method: "POST" },
      );
      stopQualifiedPolling();
      announce("Assinatura com VIDaaS cancelada.", "");
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      state.busy = false;
      render();
    }
  }

  async function releaseReport() {
    if (state.busy) return;
    if (!state.previewVersionId || !state.previewTextSha256) {
      announce("Gere a prévia do laudo antes de concluir.", "erro");
      focusStatusMessage();
      return;
    }
    state.busy = true;
    announce("Assinando e liberando o laudo…", "");
    render();
    try {
      const result = await client().api(
        `/laudos/${encodeURIComponent(state.selectedDocumentId)}/assinar-e-liberar`,
        {
          method: "POST",
          body: JSON.stringify({
            confirmacao: RELEASE_CONFIRMATION,
            expected_version_id: state.previewVersionId,
            expected_text_sha256: state.previewTextSha256,
          }),
        }
      );
      state.confirmRelease = false;
      state.previewVersionId = "";
      state.previewTextSha256 = "";
      announce(
        `Laudo liberado. Código de verificação ${result.validation_code}.`,
        "ok"
      );
      await loadAuthenticatedData();
    } catch (error) {
      state.confirmRelease = false;
      announce(readableError(error), "erro");
    } finally {
      // M25.14 — repintar SEMPRE depois de zerar `busy`. Antes o render
      // ficava no `catch`, ou seja, a tela era desenhada AINDA com
      // `busy = true`: os botões nasciam desabilitados e nada repintava
      // depois, então a bancada da médica congelava até um F5.
      state.busy = false;
      render();
      // M26.12 — mesmo cuidado de "erro perto da ação" do preview.
      if (state.noticeKind === "erro") focusStatusMessage();
    }
  }

  async function publishAddendum(form) {
    state.addendumText = form.elements.body_text.value;
    state.busy = true;
    announce("Publicando adendo sem alterar a versão anterior…", "");
    render();
    try {
      await client().api(
        `/laudos/${encodeURIComponent(state.selectedDocumentId)}/adendo`,
        {
          method: "POST",
          body: JSON.stringify({
            body_text: state.addendumText,
            confirmacao: ADDENDUM_CONFIRMATION,
          }),
        }
      );
      state.addendumText = "";
      announce("Adendo publicado; a versão liberada anterior foi preservada.", "ok");
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      // M25.14 — repintar SEMPRE depois de zerar `busy`. Antes o render
      // ficava no `catch`, ou seja, a tela era desenhada AINDA com
      // `busy = true`: os botões nasciam desabilitados e nada repintava
      // depois, então a bancada da médica congelava até um F5.
      state.busy = false;
      render();
    }
  }

  async function downloadVersion(versionId) {
    try {
      const blob = await client().apiBlob(
        reportContentPath(state.selectedDocumentId, versionId, "download")
      );
      // URL de objeto temporária, revogada logo após o disparo: nenhum
      // documento fica acessível por endereço persistente.
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      // M25.17 — o nome vem do servidor (Content-Disposition), transportado
      // pelo cliente da API. `download = ""` deixava o navegador inventar um
      // nome a partir da object URL, que é o arquivo aleatório relatado.
      anchor.download = blob.nomeSugerido || "";
      document.body.appendChild(anchor);
      anchor.click();
      document.body.removeChild(anchor);
      window.setTimeout(() => URL.revokeObjectURL(url), 30000);
    } catch (error) {
      announce(readableError(error), "erro");
    }
  }

  // M25.12 — cada desfecho da busca tem um estado NOMEADO e visível: formato
  // recusado, não encontrado, já tem laudo, erro de API, encontrado. Antes,
  // "formato recusado" nem chegava aqui (o navegador barrava o submit) e os
  // demais viravam o mesmo toast passageiro.
  function setLocateFeedback(tipo, titulo, mensagem, detalhe) {
    state.locateFeedback = { tipo, titulo, mensagem, detalhe: detalhe || "" };
  }

  // M25.15 — a busca aceita nome do paciente, ESP ou LAU e o servidor decide
  // qual das três é. Quando o termo casa com mais de um exame (homônimos, ou
  // a mesma pessoa com vários exames), NADA é escolhido automaticamente: os
  // candidatos são listados com data e unidade para o operador decidir.
  async function locateExam(termo) {
    const digitado = String(termo || "").trim();
    state.reportDestination = "";
    if (!digitado) {
      state.locatedExam = null;
      state.locateMatches = [];
      setLocateFeedback(
        "erro", "Informe um paciente ou um código",
        "Digite o nome do paciente, o código do exame ou escolha um da lista abaixo.",
        EXAM_SEARCH_HINT
      );
      render();
      return;
    }
    const comoCodigo = digitado.toUpperCase();
    const ehCodigoExame = EXAM_CODE_RE.test(comoCodigo);
    if (!ehCodigoExame && !REPORT_CODE_RE.test(comoCodigo)
        && digitado.replace(/\s+/g, "").length < 3) {
      state.locatedExam = null;
      state.locateMatches = [];
      setLocateFeedback(
        "erro", "Busca curta demais",
        "Informe ao menos 3 letras do nome do paciente, ou um código completo.",
        EXAM_SEARCH_HINT
      );
      render();
      return;
    }
    state.busy = true;
    announce("Localizando exame…", "");
    render();
    try {
      const busca = ehCodigoExame || REPORT_CODE_RE.test(comoCodigo)
        ? comoCodigo : digitado;
      const response = await client().api(
        `/laudos/exames?q=${encodeURIComponent(busca)}`
      );
      const items = Array.isArray(response) ? response : [];
      if (!items.length) {
        state.locatedExam = null;
        state.locateMatches = [];
        setLocateFeedback(
          "erro", `Nada encontrado para “${digitado}”`,
          ehCodigoExame
            ? "Nenhuma espirometria cadastrada com este código institucional."
            : "Nenhum exame de paciente com este nome. Confira a grafia ou busque pelo código.",
          "O exame precisa existir no CRM de Espirometria antes de receber um laudo. Confira a lista abaixo ou cadastre o exame primeiro."
        );
        announce(`Nada encontrado para ${digitado}.`, "erro");
        return;
      }
      if (items.length > 1) {
        // Ambiguidade real: escolher sozinho aqui é como o PDF ia parar no
        // paciente errado. A decisão volta para quem sabe qual é o certo.
        state.locatedExam = null;
        state.locateMatches = items;
        setLocateFeedback(
          "aviso", `${items.length} exames encontrados`,
          "Mais de um exame corresponde à busca. Escolha abaixo conferindo a data, a unidade e a posição.",
          "Confira também o código ESP antes de anexar o PDF técnico."
        );
        announce(`${items.length} exames encontrados. Escolha um.`, "aviso");
        return;
      }
      const found = items[0];
      state.locatedExam = found;
      state.locateMatches = [];
      const jaTemLaudo = Boolean(found.report_code)
        || (state.operational || []).some(
          (item) => item.exam_code === found.exam_code
        );
      if (jaTemLaudo) {
        setLocateFeedback(
          "aviso", `${patientName(found)} — exame já possui laudo`,
          "Este exame já tem um documento no fluxo. Enviar outro PDF cria um segundo laudo para a mesma espirometria.",
          "Confira “Acompanhamento operacional” antes de continuar."
        );
      } else {
        setLocateFeedback(
          "ok", `${patientName(found)} — exame localizado`,
          `${found.exam_code} · ${fmtDate(found.exam_date, false)} · ${
            found.location_name || "local não informado"}.`,
          "Confira se é a pessoa certa, escolha o médico responsável e anexe o PDF do equipamento."
        );
      }
      announce("Exame localizado. Complete a atribuição técnica.", "ok");
    } catch (error) {
      state.locatedExam = null;
      const http = error && error.status ? ` (HTTP ${error.status})` : "";
      setLocateFeedback(
        "erro", `Não foi possível consultar ${normalized}`,
        `${readableError(error)}${http}`,
        error && error.status === 401
          ? "A sessão expirou. Entre novamente e repita a busca."
          : "A busca falhou antes de chegar a uma resposta. Tente de novo; se persistir, o problema é no servidor, não no código digitado."
      );
      announce(readableError(error), "erro");
    } finally {
      state.busy = false;
      render();
      const physician = document.getElementById("reportPhysician");
      if (physician) {
        physician.focus();
      } else {
        const feedback = document.getElementById("reportLocateFeedback");
        if (feedback) feedback.focus();
      }
    }
  }

  async function uploadOriginal(form) {
    const file = form.elements.file.files[0];
    if (!file) {
      announce("Selecione um PDF original.", "erro");
      return;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      announce("O PDF excede o limite de 25 MiB.", "erro");
      return;
    }
    const destination = form.elements.physician_profile_id.value;
    if (!destination) return;
    const external = destination === EXTERNAL_REPORT_DESTINATION;
    const examCode = form.elements.exam_code.value;
    const supplier = external ? form.elements.fornecedor.value.trim() : "";
    const reason = external ? form.elements.motivo.value.trim() : "";
    if (external && (!supplier || !reason)) {
      announce("Informe o fornecedor e o motivo administrativo.", "erro");
      return;
    }
    const payload = new FormData();
    // M25.17 — só o que ainda é decisão humana. Origem e unidade saem do
    // exame no servidor; mandá-las daqui reintroduziria a chance de o
    // formulário contradizer o atendimento.
    if (external) {
      payload.append("fornecedor", supplier);
      payload.append("motivo", reason);
    } else {
      payload.append("exam_code", examCode);
      payload.append("physician_profile_id", destination);
    }
    payload.append("file", file);
    state.busy = true;
    announce(external ? "Registrando o encaminhamento e o PDF técnico…"
      : "Validando, armazenando e atribuindo o PDF…", "");
    render();
    try {
      const path = external
        ? `/laudos/exames/${encodeURIComponent(examCode)}/laudo-externo/pdf-tecnico`
        : "/laudos";
      const result = await client().api(path, {method: "POST", body: payload});
      const localizado = state.locatedExam;
      state.reportDestination = "";
      state.locatedExam = null;
      state.locateMatches = [];
      if (external) {
        setLocateFeedback("ok", `${result.exam_code} encaminhado para Laudo Online`,
          "O PDF técnico foi armazenado.", "Acompanhe em “Aguardando laudo externo”.");
        announce("Encaminhamento externo registrado.", "ok");
        await loadAuthenticatedData();
        return;
      }
      setLocateFeedback(
        "ok", `${result.public_code} recebido e atribuído`,
        `O PDF técnico de ${
          localizado ? patientName(localizado) : "o exame"
        }${examCode ? ` (${examCode})` : ""} foi armazenado e o laudo entrou na fila da médica atribuída.`,
        "Acompanhe o estado em “Acompanhamento operacional”."
      );
      announce(`${result.public_code} recebido e atribuído com segurança.`, "ok");
      await loadAuthenticatedData();
    } catch (error) {
      const http = error && error.status ? ` (HTTP ${error.status})` : "";
      setLocateFeedback(
        "erro", "O PDF não foi armazenado",
        `${readableError(error)}${http}`,
        "O exame continua localizado. Corrija o apontamento acima e reenvie."
      );
      announce(readableError(error), "erro");
    } finally {
      // M25.14 — repintar SEMPRE depois de zerar `busy`. Antes o render
      // ficava no `catch`, ou seja, a tela era desenhada AINDA com
      // `busy = true`: os botões nasciam desabilitados e nada repintava
      // depois, então a bancada da médica congelava até um F5.
      state.busy = false;
      render();
    }
  }

  // M26.14 — troca só o arquivo técnico; nenhum outro campo do documento
  // muda. Reaproveita o mesmo limite/mensagens de `uploadOriginal`.
  async function replaceOriginalPdf(form) {
    if (state.busy) return;
    const file = form.elements.file.files[0];
    if (!file) {
      announce("Selecione o PDF técnico corrigido.", "erro");
      focusStatusMessage();
      return;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      announce("O PDF excede o limite de 25 MiB.", "erro");
      focusStatusMessage();
      return;
    }
    const documentId = form.elements.document_id.value;
    const payload = new FormData();
    payload.append("file", file);
    state.busy = true;
    announce("Substituindo o PDF técnico…", "");
    render();
    let houveErro = false;
    try {
      await client().api(
        `/laudos/${encodeURIComponent(documentId)}/pdf-tecnico-original`,
        { method: "POST", body: payload }
      );
      announce("PDF técnico substituído. A versão anterior continua no histórico.", "ok");
      await loadAuthenticatedData();
    } catch (error) {
      houveErro = true;
      announce(readableError(error), "erro");
    } finally {
      state.busy = false;
      render();
      if (houveErro) focusStatusMessage();
    }
  }

  async function compose(form) {
    state.interpretation = form.elements.interpretation_text.value;
    const payload = {
      template_id: form.elements.template_id.value || null,
      interpretation_text: state.interpretation,
      page_number: Number(form.elements.page_number.value),
      placement: form.elements.placement.value,
    };
    state.busy = true;
    announce("Gerando e revalidando a prévia clínica…", "");
    render();
    try {
      await client().api(
        `/laudos/${encodeURIComponent(state.selectedDocumentId)}/compor`,
        { method: "POST", body: JSON.stringify(payload) }
      );
      announce("Prévia criada. Compare os dois PDFs antes de continuar.", "ok");
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      // M25.14 — repintar SEMPRE depois de zerar `busy`. Antes o render
      // ficava no `catch`, ou seja, a tela era desenhada AINDA com
      // `busy = true`: os botões nasciam desabilitados e nada repintava
      // depois, então a bancada da médica congelava até um F5.
      state.busy = false;
      render();
    }
  }

  async function prepareSignature() {
    state.busy = true;
    announce("Congelando evidências e preparando assinatura…", "");
    render();
    try {
      await client().api(
        `/laudos/${encodeURIComponent(state.selectedDocumentId)}/preparar-assinatura`,
        { method: "POST" }
      );
      announce("Conteúdo pronto. Assinatura qualificada permanece pendente.", "ok");
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      // M25.14 — repintar SEMPRE depois de zerar `busy`. Antes o render
      // ficava no `catch`, ou seja, a tela era desenhada AINDA com
      // `busy = true`: os botões nasciam desabilitados e nada repintava
      // depois, então a bancada da médica congelava até um F5.
      state.busy = false;
      render();
    }
  }

  async function reassign(form) {
    const documentId = form.elements.document_id.value;
    const payload = {
      physician_profile_id: form.elements.physician_profile_id.value,
      expected_assignment_id: form.elements.expected_assignment_id.value,
      reason_code: form.elements.reason_code.value,
    };
    state.busy = true;
    announce("Aplicando reatribuição auditada…", "");
    try {
      await client().api(`/laudos/${encodeURIComponent(documentId)}/reatribuir`, {
        method: "POST", body: JSON.stringify(payload),
      });
      announce("Reatribuição concluída antes do primeiro rascunho.", "ok");
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      // M25.14 — repintar SEMPRE depois de zerar `busy`. Antes o render
      // ficava no `catch`, ou seja, a tela era desenhada AINDA com
      // `busy = true`: os botões nasciam desabilitados e nada repintava
      // depois, então a bancada da médica congelava até um F5.
      state.busy = false;
      render();
    }
  }

  async function saveRequestingPhysician(form) {
    const codigo = form.elements.exam_code.value;
    const payload = {
      medico_solicitante_nome: form.elements.medico_solicitante_nome.value.trim(),
      medico_solicitante_crm: form.elements.medico_solicitante_crm.value.trim(),
    };
    state.busy = true;
    announce("Salvando médico solicitante…", "");
    try {
      const salvo = await client().api(
        `/laudos/exames/${encodeURIComponent(codigo)}/medico-solicitante`,
        { method: "POST", body: JSON.stringify(payload) }
      );
      announce(
        salvo.requesting_physician
          ? `${codigo} — médico solicitante: ${salvo.requesting_physician}.`
          : `${codigo} sem médico solicitante.`,
        "ok"
      );
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      state.busy = false;
      render();
    }
  }

  // ------------------------------- M25.24 — encerrar e reabrir um exame

  async function closeExamAsHistorical(form) {
    const codigo = form.elements.exam_code.value;
    const payload = {
      motivo: form.elements.motivo.value,
      observacao: form.elements.observacao.value.trim(),
    };
    if (!payload.motivo || !payload.observacao) {
      announce("Escolha o motivo e escreva uma observação.", "erro");
      return;
    }
    state.closureBusy = true;
    render();
    try {
      const base = `/laudos/exames/${encodeURIComponent(codigo)}`;
      const externo = payload.motivo === "encaminhado_laudo_externo";
      const resposta = await client().api(
        externo ? `${base}/laudo-externo/encaminhar` : `${base}/encerramento`,
        { method: "POST", body: JSON.stringify(externo
          ? {fornecedor: form.elements.fornecedor.value.trim(), motivo: payload.observacao}
          : payload) }
      );
      // `alterado: false` é sucesso, não erro: alguém já havia encerrado
      // este exame. Dizer isso é melhor do que fingir que a ação aconteceu
      // agora ou do que mostrar um erro para um estado que já é o desejado.
      announce(
        resposta && resposta.alterado === false
          ? `${codigo} já estava encerrado como histórico.`
          : `${codigo} encerrado como histórico. Nada foi apagado.`,
        "ok"
      );
      state.closureTarget = "";
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      state.closureBusy = false;
      render();
    }
  }

  async function reopenExam(codigo) {
    // Reabrir devolve trabalho clínico à fila de uma médica. Não é um
    // clique distraído, e por isso continua exigindo um motivo escrito.
    const motivo = window.prompt(
      `Reabrir ${codigo} para laudo. Por que este exame volta para a fila?`
    );
    if (motivo === null) return;
    const texto = String(motivo).trim();
    if (texto.length < 3) {
      announce("Escreva uma frase explicando a reabertura.", "erro");
      return;
    }
    state.closureBusy = true;
    render();
    try {
      const resposta = await client().api(
        `/laudos/exames/${encodeURIComponent(codigo)}/reabertura`,
        { method: "POST", body: JSON.stringify({ observacao: texto }) }
      );
      announce(
        resposta && resposta.alterado === false
          ? `${codigo} já estava na fila.`
          : `${codigo} voltou para a fila de laudo.`,
        "ok"
      );
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      state.closureBusy = false;
      render();
    }
  }

  async function savePhysician(form) {
    const payload = {
      grant_physician_role: form.elements.grant_physician_role.checked,
      professional_name: form.elements.professional_name.value,
      crm_number: form.elements.crm_number.value,
      crm_state: form.elements.crm_state.value,
      rqe: form.elements.rqe.value || null,
      // M25.4 — identificação impressa no laudo. Sem estes dois campos o
      // documento saía sem especialidade e com o CRM em dígitos crus.
      crm_display: form.elements.crm_display.value || null,
      especialidade: form.elements.especialidade.value || null,
      verification_status: form.elements.verification_status.value,
      // M25.11 — o campo EXISTIA no contrato da API e nunca era enviado pelo
      // formulário. Sem ele o servidor recusa "Verificado" com 422, e a tela
      // voltava mostrando "Pendente" — parecendo que o salvamento não
      // persistia, quando na verdade ele era rejeitado.
      verification_reference:
        form.elements.verification_reference.value.trim() || null,
      active: form.elements.active.checked,
    };
    state.busy = true;
    announce("Validando perfil e papel explícito…", "");
    try {
      await client().api(
        `/laudos/admin/medicos/${encodeURIComponent(form.elements.user_id.value)}`,
        { method: "PATCH", body: JSON.stringify(payload) }
      );
      state.profileError = "";
      announce("Perfil médico atualizado.", "ok");
      await loadAuthenticatedData();
    } catch (error) {
      // Também fica FIXO na tela: o toast some em segundos e o operador
      // conclui que salvou.
      state.profileError = readableError(error);
      announce(state.profileError, "erro");
    } finally {
      // M25.14 — repintar SEMPRE depois de zerar `busy`. Antes o render
      // ficava no `catch`, ou seja, a tela era desenhada AINDA com
      // `busy = true`: os botões nasciam desabilitados e nada repintava
      // depois, então a bancada da médica congelava até um F5.
      state.busy = false;
      render();
    }
  }

  // ------------------------------------------- M25.4 ativo de assinatura

  const SIGNATURE_CONFIRMATION = "ATIVO DE ASSINATURA AUTORIZADO";
  const MAX_SIGNATURE_BYTES = 2 * 1024 * 1024;

  async function loadSignatureAsset(profileId) {
    try {
      state.signatureAsset = await client().api(
        `/laudos/admin/medicos/${encodeURIComponent(profileId)}/assinatura`
      );
    } catch (error) {
      state.signatureAsset = null;
      announce(readableError(error), "erro");
    }
    render();
  }

  async function uploadSignatureAsset(form) {
    const file = form.elements.arquivo.files[0];
    if (!file) {
      announce("Selecione o PNG da assinatura autorizada.", "erro");
      return;
    }
    if (file.size > MAX_SIGNATURE_BYTES) {
      announce("A imagem excede o limite de 2 MiB.", "erro");
      return;
    }
    if (!form.elements.confirmacao_ok.checked) {
      announce("Confirme que o arquivo é o ativo autorizado.", "erro");
      return;
    }
    const profileId = form.elements.physician_profile_id.value;
    const payload = new FormData();
    payload.append("arquivo", file);
    // A frase exata é exigida pela API — a caixa marcada acima é o
    // consentimento humano que autoriza enviá-la.
    payload.append("confirmacao", SIGNATURE_CONFIRMATION);
    state.busy = true;
    announce("Validando e armazenando a assinatura em raiz privada…", "");
    render();
    try {
      await client().api(
        `/laudos/admin/medicos/${encodeURIComponent(profileId)}/assinatura`,
        { method: "POST", body: payload }
      );
      announce("Assinatura cadastrada. A anterior, se havia, foi revogada.", "ok");
      await loadSignatureAsset(profileId);
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      // M25.14 — repintar SEMPRE depois de zerar `busy`. Antes o render
      // ficava no `catch`, ou seja, a tela era desenhada AINDA com
      // `busy = true`: os botões nasciam desabilitados e nada repintava
      // depois, então a bancada da médica congelava até um F5.
      state.busy = false;
      render();
    }
  }

  async function revokeSignatureAsset(profileId) {
    if (!window.confirm(
      "Revogar a assinatura atual?\n\n" +
      "Os laudos JÁ liberados continuam válidos e preservam a imagem que " +
      "usaram. Novos laudos passam a sair sem imagem, apenas com a " +
      "identificação profissional."
    )) return;
    state.busy = true;
    announce("Revogando ativo de assinatura…", "");
    render();
    try {
      await client().api(
        `/laudos/admin/medicos/${encodeURIComponent(profileId)}/assinatura`,
        { method: "DELETE" }
      );
      announce("Assinatura revogada sem apagar o histórico.", "ok");
      await loadSignatureAsset(profileId);
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      // M25.14 — repintar SEMPRE depois de zerar `busy`. Antes o render
      // ficava no `catch`, ou seja, a tela era desenhada AINDA com
      // `busy = true`: os botões nasciam desabilitados e nada repintava
      // depois, então a bancada da médica congelava até um F5.
      state.busy = false;
      render();
    }
  }

  async function openCorrection(form) {
    state.busy = true;
    announce("Abrindo documento corretivo separado…", "");
    try {
      const result = await client().api(
        `/laudos/${encodeURIComponent(state.selectedDocumentId)}/nova-versao-corretiva`,
        {
          method: "POST",
          body: JSON.stringify({ reason_code: form.elements.reason_code.value }),
        }
      );
      state.selectedDocumentId = result.id;
      announce("Documento corretivo aberto; o predecessor assinado não foi alterado.", "ok");
      await loadAuthenticatedData();
    } catch (error) {
      announce(readableError(error), "erro");
    } finally {
      // M25.14 — repintar SEMPRE depois de zerar `busy`. Antes o render
      // ficava no `catch`, ou seja, a tela era desenhada AINDA com
      // `busy = true`: os botões nasciam desabilitados e nada repintava
      // depois, então a bancada da médica congelava até um F5.
      state.busy = false;
      render();
    }
  }

  // M26.12 — administrativo: reabre a corretiva EM NOME da médica que
  // liberou (nunca do admin) e, se o paciente já tinha acesso ao PDF
  // anterior, o servidor revoga esse acesso na mesma chamada.
  async function returnForCorrection(form) {
    if (state.returnCorrectionBusy) return;
    const documentId = form.getAttribute("data-report-return-correction-form");
    // O `<select required>` já bloqueia o submit nativamente com a opção
    // vazia — mesmo padrão de `reportReassignForm`/`reassign()`, sem
    // checagem duplicada aqui.
    const reasonCode = form.elements.reason_code.value;
    state.returnCorrectionBusy = true;
    announce("Devolvendo o laudo para correção…", "");
    render();
    let precisaDeAtencao = false;
    try {
      const result = await client().api(
        `/laudos/${encodeURIComponent(documentId)}/retornar-para-correcao`,
        { method: "POST", body: JSON.stringify({ reason_code: reasonCode }) }
      );
      state.returnCorrectionTarget = "";
      if (result && result.aviso) {
        precisaDeAtencao = true;
        announce(`Laudo devolvido para correção. ${result.aviso}`, "");
      } else {
        announce("Laudo devolvido para correção da médica.", "ok");
      }
      await loadAuthenticatedData();
    } catch (error) {
      precisaDeAtencao = true;
      announce(readableError(error), "erro");
    } finally {
      state.returnCorrectionBusy = false;
      render();
      if (precisaDeAtencao) focusStatusMessage();
    }
  }

  function handleClick(event) {
    const statistics = event.target.closest("[data-report-statistics]");
    if (statistics) {
      if (window.SoproReportStatistics) window.SoproReportStatistics.open(statistics);
      else window.SoproBootGate.carregar('report-stats').then(() => window.SoproReportStatistics.open(statistics)).catch(() => announce('Não foi possível abrir as estatísticas.', 'erro'));
      return;
    }
    // M25.24 — a ajuda vem ANTES de tudo. O ícone pode estar dentro de uma
    // linha de laudo ou ao lado de um botão de ação; sem interromper aqui,
    // tocar no "?" abriria o documento ou dispararia um download.
    const helpToggle = event.target.closest("[data-help-toggle]");
    if (helpToggle) {
      event.preventDefault();
      event.stopPropagation();
      const tip = helpToggle.closest("[data-help-tip]");
      const aberto = helpToggle.getAttribute("aria-expanded") === "true";
      closeAllHelp(tip);
      setHelpOpen(helpToggle, !aberto);
      return;
    }
    // Tocar em qualquer outro lugar da área médica fecha o que estiver
    // aberto — inclusive na própria bolha, que não é interativa.
    closeAllHelp();
    // M25.24 — "Como funciona". `toggle` de <details> NÃO borbulha, então a
    // delegação tem de ser pelo clique no <summary>. Nada de
    // `preventDefault`: o próprio <details> abre e fecha sozinho, aqui só se
    // registra a escolha. `open` ainda é o valor ANTES do toggle.
    const howto = event.target.closest("[data-report-howto] > summary");
    if (howto) {
      state.howItWorksOpen = !howto.parentElement.open;
      return;
    }
    // A caixa de seleção do lote é um elemento DENTRO do botão que abre o
    // laudo. Sem tratá-la primeiro, marcar um laudo abriria o documento.
    const pick = event.target.closest("[data-report-batch-pick]");
    if (pick) {
      event.preventDefault();
      event.stopPropagation();
      const id = pick.getAttribute("data-report-batch-pick");
      const indice = state.batchSelection.indexOf(id);
      if (indice >= 0) state.batchSelection.splice(indice, 1);
      else state.batchSelection.push(id);
      render();
      return;
    }
    const button = event.target.closest("button");
    if (!button) return;
    // ---------------------------------------------------------- M25.20
    if (button.matches("[data-signature-all]")) {
      const todos = pendingSignatureList().map((item) => item.document_id);
      // O mesmo botão alterna: com tudo marcado, ele limpa. Dois botões
      // separados ocupariam a linha inteira num iPhone.
      state.signatureSelection =
        state.signatureSelection.length === todos.length ? [] : todos;
      render();
      return;
    }
    if (button.matches("[data-signature-download]")) {
      downloadForSignature();
      return;
    }
    if (button.matches("[data-signature-discard]")) {
      state.signatureResult = null;
      render();
      return;
    }
    // ---------------------------------------------------------- M25.24
    if (button.matches("[data-external-technical-download]")) {
      client().apiBlob(`/laudos/exames/${encodeURIComponent(button.dataset.externalTechnicalDownload)}/laudo-externo/pdf-tecnico`)
        .then(saveBlob).catch((error) => announce(readableError(error), "erro"));
      return;
    }
    if (button.matches("[data-external-download]")) {
      client().apiBlob(`/laudos/exames/${encodeURIComponent(button.dataset.externalDownload)}/laudo-externo/pdf`)
        .then(saveBlob).catch((error) => announce(readableError(error), "erro"));
      return;
    }
    if (button.matches("[data-closure-open]")) {
      const codigo = button.getAttribute("data-closure-open");
      // O mesmo botão alterna: reabrir o formulário do exame já escolhido
      // fecha, em vez de não fazer nada visível.
      state.closureTarget = state.closureTarget === codigo ? "" : codigo;
      render();
      return;
    }
    if (button.matches("[data-closure-cancel]")) {
      state.closureTarget = "";
      render();
      return;
    }
    if (button.matches("[data-reopen-exam]")) {
      reopenExam(button.getAttribute("data-reopen-exam"));
      return;
    }
    if (button.matches("[data-delivery-filter]")) {
      state.deliveryFilter = button.getAttribute("data-delivery-filter");
      render();
      return;
    }
    if (button.matches("[data-delivery-download-mir]")) {
      baixarDocumentoDaEntrega(
        button.getAttribute("data-delivery-download-mir"),
        "exame-tecnico"
      );
      return;
    }
    if (button.matches("[data-delivery-download-assinado]")) {
      baixarDocumentoDaEntrega(
        button.getAttribute("data-delivery-download-assinado"),
        "assinado"
      );
      return;
    }
    if (button.matches("[data-delivery-deliver]")) {
      registerDelivery(button.getAttribute("data-delivery-deliver"));
      return;
    }
    // ---------------------------------------------------------- M26.12
    if (button.matches("[data-report-return-correction-open]")) {
      state.returnCorrectionTarget = button.getAttribute(
        "data-report-return-correction-open"
      );
      render();
      return;
    }
    if (button.matches("[data-report-return-correction-cancel]")) {
      state.returnCorrectionTarget = "";
      render();
      return;
    }
    // ---------------------------------------------------------- M26.4
    if (button.matches("[data-result-open]")) {
      const alvo = button.getAttribute("data-result-open");
      if (state.resultAccess && state.resultAccess.documentId === alvo) {
        state.resultAccess = null;
        render();
      } else {
        carregarAcessoResultado(alvo);
      }
      return;
    }
    if (button.matches("[data-result-close]")) {
      state.resultAccess = null;
      render();
      return;
    }
    if (button.matches("[data-result-create]")) {
      carregarAcessoResultado(button.getAttribute("data-result-create"), { criar: true });
      return;
    }
    if (button.matches("[data-result-regenerate]")) {
      carregarAcessoResultado(
        button.getAttribute("data-result-regenerate"), { regenerar: true }
      );
      return;
    }
    if (button.matches("[data-result-revoke]")) {
      revogarAcessoResultado(button.getAttribute("data-result-revoke"));
      return;
    }
    if (button.matches("[data-result-copy]")) {
      const alvo = button.getAttribute("data-result-copy");
      const dados = state.resultAccess && state.resultAccess.dados;
      if (dados && dados.link && navigator.clipboard) {
        navigator.clipboard.writeText(dados.link).then(
          () => { announce("Link copiado.", "ok"); marcarEnvio(alvo, "link_copiado"); },
          () => announce("Não foi possível copiar. Selecione o link na tela.", "erro")
        );
      }
      return;
    }
    if (button.matches("[data-result-whatsapp]")) {
      const alvo = button.getAttribute("data-result-whatsapp");
      const dados = state.resultAccess && state.resultAccess.dados;
      const zap = dados && dados.whatsapp;
      if (zap && zap.disponivel && zap.url) {
        // Abre o WhatsApp com a mensagem PRONTA. Quem aperta ENVIAR é a
        // pessoa: não existe integração oficial da Meta neste projeto, e
        // improvisar automação de WhatsApp Web seria trocar uma entrega
        // auditável por uma que a Meta derruba.
        window.open(zap.url, "_blank", "noopener,noreferrer");
        marcarEnvio(alvo, "whatsapp_manual");
      }
      return;
    }
    // ---------------------------------------------------------- M26.31
    if (button.matches("[data-instagram-open]")) {
      const alvo = button.getAttribute("data-instagram-open");
      if (state.instagramInvite && state.instagramInvite.documentId === alvo) {
        state.instagramInvite = null;
        render();
      } else {
        carregarConviteInstagram(alvo);
      }
      return;
    }
    if (button.matches("[data-instagram-close]")) {
      state.instagramInvite = null;
      render();
      return;
    }
    if (button.matches("[data-instagram-send]")) {
      const dados = state.instagramInvite && state.instagramInvite.dados;
      const zap = dados && dados.whatsapp;
      if (zap && zap.disponivel && zap.url) {
        // A URL já está em memória desde o clique anterior, então esta
        // abertura é SÍNCRONA — é o que mantém a ativação do gesto e evita
        // o bloqueio de pop-up. Quem aperta ENVIAR continua sendo a pessoa.
        window.open(zap.url, "_blank", "noopener,noreferrer");
      }
      return;
    }
    if (button.matches("[data-report-batch-all]")) {
      state.batchSelection = visibleQueue()
        .filter((item) => item.status === "assinatura_pendente")
        .map((item) => item.document_id);
      render();
      return;
    }
    if (button.matches("[data-report-batch-none]")) {
      state.batchSelection = [];
      render();
      return;
    }
    if (button.matches("[data-report-batch-download]")) {
      downloadSigningBatch();
      return;
    }
    if (button.matches("[data-report-qualified-open]")) {
      state.confirmQualified = true;
      render();
      return;
    }
    if (button.matches("[data-report-qualified-abort]")) {
      state.confirmQualified = false;
      render();
      return;
    }
    if (button.matches("[data-report-qualified-confirm]")
        || button.matches("[data-report-qualified-retry]")) {
      startQualifiedSignature();
      return;
    }
    if (button.matches("[data-report-qualified-cancel]")) {
      cancelQualifiedSignature();
      return;
    }
    if (button.matches("[data-report-unit]")) {
      const escolha = button.getAttribute("data-report-unit");
      // "__todas" é escolha explícita por ver tudo; guardá-la como string
      // vazia evita cair de volta na tela de seleção a cada render.
      state.unitFilter = escolha === "__todas" ? "" : escolha;
      render();
      return;
    }
    if (button.matches("[data-report-unit-reset]")) {
      state.unitFilter = null;
      // Sair da unidade sem fechar o laudo aberto deixaria em tela um
      // documento que não pertence à unidade que a médica vai escolher.
      state.selectedDocumentId = "";
      state.detail = null;
      render();
      return;
    }
    if (button.matches("[data-report-open]")) {
      loadDocument(button.getAttribute("data-report-open"), true);
      return;
    }
    // M26.28 — abrir a partir de Históricos. Atributo próprio para que
    // "cartão da fila ativa" continue sendo `[data-report-open]` e nada mais.
    if (button.matches("[data-report-history-open]")) {
      loadDocument(button.getAttribute("data-report-history-open"), true);
      return;
    }
    if (button.matches("[data-report-exam-pick]")) {
      const code = button.getAttribute("data-report-exam-pick");
      const input = document.getElementById("reportExamCode");
      if (input) input.value = code;
      locateExam(code);
      return;
    }
    if (button.matches("[data-report-operational]")) {
      state.selectedOperationalId = button.getAttribute("data-report-operational");
      render();
      const form = document.getElementById("reportReassignForm");
      if (form) form.querySelector("select").focus();
      return;
    }
    if (button.matches("[data-report-signature-status]")) {
      loadSignatureAsset(button.getAttribute("data-report-signature-status"));
      return;
    }
    if (button.matches("[data-report-signature-revoke]")) {
      revokeSignatureAsset(button.getAttribute("data-report-signature-revoke"));
      return;
    }
    if (button.matches("[data-report-prepare-signature]")) {
      prepareSignature();
      return;
    }
    // ---------------------------------------------------------- M25.2
    if (button.matches("[data-report-conclusion]")) {
      readNativeForm();
      const code = button.getAttribute("data-report-conclusion");
      // M26.25 — repetir o toque não apaga (ver NAO_ALTERNA, no topo).
      if (state.conclusionCode === code) return;
      state.conclusionCode = code;
      // Trocar a conclusão invalida a prévia já conferida.
      state.previewVersionId = "";
      state.previewTextSha256 = "";
      state.confirmRelease = false;
      applyCatalogText();
      render();
      return;
    }
    if (button.matches("[data-report-catalog-retry]")) {
      // M26.26 — refaz SÓ a busca do catálogo, no mesmo documento e na
      // mesma época de carregamento. Nada de `location.reload()` nem de
      // `boot()`: o resto da bancada está íntegro e o texto que a médica já
      // escreveu continua no estado.
      if (!state.selectedDocumentId) return;
      state.catalogError = "";
      render();
      loadCatalog(state.selectedDocumentId, state.loadEpoch);
      return;
    }
    if (button.matches("[data-report-conclusion-clear]")) {
      readNativeForm();
      state.conclusionCode = "";
      state.previewVersionId = "";
      state.previewTextSha256 = "";
      state.confirmRelease = false;
      applyCatalogText();
      render();
      return;
    }
    if (button.matches("[data-report-bd]")) {
      readNativeForm();
      const code = button.getAttribute("data-report-bd");
      // M26.25 — mesma regra da conclusão (ver NAO_ALTERNA, no topo).
      if (state.bronchodilatorCode === code) return;
      state.bronchodilatorCode = code;
      state.previewVersionId = "";
      state.previewTextSha256 = "";
      state.confirmRelease = false;
      applyCatalogText();
      render();
      return;
    }
    if (button.matches("[data-report-bd-clear]")) {
      readNativeForm();
      state.bronchodilatorCode = "";
      state.previewVersionId = "";
      state.previewTextSha256 = "";
      state.confirmRelease = false;
      applyCatalogText();
      render();
      return;
    }
    if (button.matches("[data-report-frequent-phrase]")) {
      readNativeForm();
      insertFrequentPhrase(button.getAttribute("data-report-frequent-phrase"));
      render();
      const editor = document.getElementById("reportFinalText");
      if (editor) {
        editor.focus();
        editor.setSelectionRange(editor.value.length, editor.value.length);
      }
      return;
    }
    if (button.matches("[data-report-preview-only]")) {
      previewNativeReport({ concluir: false });
      return;
    }
    if (button.matches("[data-report-release-open]")) {
      // M25.29D — regenera a prévia antes de perguntar, em vez de abrir a
      // confirmação sobre a que estava na tela. Se a médica editou o texto
      // depois de conferir, a prévia antiga já não corresponde ao que ela
      // está confirmando — e o servidor recusaria com "conteúdo divergente",
      // um erro que ela não tem como interpretar nem corrigir.
      previewNativeReport({ concluir: true });
      return;
    }
    if (button.matches("[data-report-download-final]")) {
      downloadVersion(button.getAttribute("data-report-download-final"));
      return;
    }
    if (button.matches("[data-report-release-cancel]")) {
      state.confirmRelease = false;
      render();
      return;
    }
    if (button.matches("[data-report-release-confirm]")) {
      releaseReport();
      return;
    }
    if (button.matches("[data-report-download]")) {
      downloadVersion(button.getAttribute("data-report-download"));
      return;
    }
    if (button.matches("[data-report-logout]")) {
      releasePdfUrls();
      client().logout();
    }
  }

  function handleChange(event) {
    if (event.target.id === "reportPhysician") {
      const form = event.target.form;
      state.reportDestination = event.target.value;
      const external = state.reportDestination === EXTERNAL_REPORT_DESTINATION;
      const fields = form.querySelector("#reportExternalReferralFields");
      fields.hidden = !external;
      fields.disabled = !external;
      const submit = form.querySelector("#reportUploadSubmit");
      submit.disabled = state.busy || !state.reportDestination;
      submit.textContent = external ? "Registrar encaminhamento" : "Enviar e atribuir";
      return;
    }
    // ------------------------------------------------------------ M25.20
    if (event.target.matches("[data-signature-pick]")) {
      const id = event.target.getAttribute("data-signature-pick");
      const indice = state.signatureSelection.indexOf(id);
      if (indice >= 0) state.signatureSelection.splice(indice, 1);
      else state.signatureSelection.push(id);
      render();
      return;
    }
    if (event.target.id === "reportSignatureUpload") {
      const arquivos = Array.from(event.target.files || []);
      // Zerar o input permite reenviar o MESMO arquivo depois de corrigir
      // algo; sem isso o segundo `change` nunca dispara.
      event.target.value = "";
      enviarLaudosAssinados(arquivos);
      return;
    }
    if (event.target.id === "reportBatchUpload") {
      const arquivos = Array.from(event.target.files || []);
      event.target.value = "";
      uploadSignedBatch(arquivos);
      return;
    }
    if (event.target.id === "reportStatusFilter") {
      state.statusFilter = event.target.value;
      loadAuthenticatedData();
      return;
    }
    if (event.target.id === "reportAdminUser") {
      state.selectedAdminUserId = event.target.value;
      render();
      const target = document.getElementById("reportProfessionalName");
      if (target) target.focus();
      return;
    }
    if (event.target.matches('input[name="template_id"]')) {
      state.selectedTemplateId = event.target.value;
      const template = state.templates.find(
        (item) => item.id === state.selectedTemplateId
      );
      if (template) state.interpretation = template.texto_completo;
      else state.interpretation = "";
      render();
      const editor = document.getElementById("reportInterpretation");
      if (editor) {
        editor.focus();
        editor.setSelectionRange(editor.value.length, editor.value.length);
      }
    }
  }

  function handleInput(event) {
    if (event.target.id === "reportInterpretation") {
      state.interpretation = event.target.value;
      return;
    }
    // M25.2 — editar qualquer campo do laudo invalida a prévia conferida:
    // a liberação exige o hash exato do conteúdo que foi visto.
    if (event.target.id === "reportFinalText") {
      state.finalText = event.target.value;
      state.previewVersionId = "";
      state.previewTextSha256 = "";
      return;
    }
    if (event.target.id === "reportObservations") {
      state.observations = event.target.value;
      state.previewVersionId = "";
      state.previewTextSha256 = "";
      return;
    }
    if (event.target.id === "reportCustomConclusion") {
      state.customConclusion = event.target.value;
      state.previewVersionId = "";
      state.previewTextSha256 = "";
      return;
    }
    if (event.target.id === "reportAddendumText") {
      state.addendumText = event.target.value;
    }
  }

  function handleSubmit(event) {
    event.preventDefault();
    if (event.target.id === "reportLocateExamForm") {
      locateExam(event.target.elements.exam_code.value);
    } else if (event.target.id === "reportUploadForm") {
      uploadOriginal(event.target);
    } else if (event.target.id === "reportComposeForm") {
      compose(event.target);
    } else if (event.target.id === "reportNativeForm") {
      // O submit do formulário é a ação principal: gera a prévia e abre a
      // confirmação única, sem um passo intermediário para a médica.
      previewNativeReport({ concluir: true });
    } else if (event.target.id === "reportAddendumForm") {
      publishAddendum(event.target);
    } else if (event.target.id === "reportReassignForm") {
      reassign(event.target);
    } else if (event.target.id === "reportRequestingPhysicianForm") {
      saveRequestingPhysician(event.target);
    } else if (event.target.id === "reportReplaceOriginalPdfForm") {
      replaceOriginalPdf(event.target);
    } else if (event.target.id === "reportPhysicianAdminForm") {
      savePhysician(event.target);
    } else if (event.target.id === "reportCorrectionForm") {
      openCorrection(event.target);
    } else if (event.target.id === "reportSignatureAssetForm") {
      uploadSignatureAsset(event.target);
    } else if (event.target.matches("[data-external-report]")) {
      submitExternalReport(event.target);
    } else if (event.target.id === "reportClosureForm") {
      closeExamAsHistorical(event.target);
    } else if (event.target.matches("[data-report-return-correction-form]")) {
      returnForCorrection(event.target);
    }
  }

  /* M25.27 — estado terminal de falha, com ação.
   *
   * O placeholder "Carregando o fluxo seguro de laudos…" mora no HTML e só
   * sai quando `render()` escreve por cima. Toda saída de `boot()` que não
   * chegava em `render()` deixava a tela carregando para sempre — foi assim
   * que o 403 do manifesto de boot virou uma tela eternamente parada, sem uma
   * única palavra para quem estava na frente dela.
   *
   * Nada de detalhe técnico aqui: quem lê esta tela é a médica, não quem
   * depura. O motivo vai para o console, sem PII e sem valor financeiro.
   */
  function renderBootFailure(motivoTecnico) {
    const mount = root();
    if (!mount) return;
    try {
      console.error("[laudos] inicialização interrompida:", motivoTecnico);
    } catch (error) { /* console indisponível não pode esconder a tela */ }
    mount.innerHTML = `
      <div class="report-state" role="alert">
        <p>Não foi possível carregar os laudos.</p>
        <button type="button" class="m15-btn" data-report-retry>Tentar novamente</button>
      </div>`;
  }

  /* Feature desligada não é falha: é decisão de configuração. Dizer isso é
   * mais honesto do que oferecer "Tentar novamente" para algo que não vai
   * mudar por insistência do usuário. */
  function renderBootDisabled() {
    const mount = root();
    if (!mount) return;
    mount.innerHTML = `
      <div class="report-state" role="status">
        <p>O fluxo de laudos não está habilitado nesta instalação.</p>
      </div>`;
  }

  /* Um único ouvinte para o "Tentar novamente", ligado antes de qualquer
   * decisão de boot — inclusive antes da primeira que pode falhar. */
  let retryWired = false;
  // Ouvintes de ação clínica: ligados uma única vez, mesmo com reentrada.
  let listenersWired = false;
  function wireRetry() {
    if (retryWired) return;
    const mount = root();
    if (!mount) return;
    retryWired = true;
    mount.addEventListener("click", (event) => {
      const botao = event.target.closest && event.target.closest("[data-report-retry]");
      if (!botao) return;
      botao.disabled = true;
      mount.innerHTML = `
        <div class="report-state" role="status">Carregando o fluxo seguro de laudos…</div>`;
      boot();
    });
  }

  function bindClient() {
    const c = client();
    if (!c) {
      // M25.27 — a espera pelo núcleo é LIMITADA. Este laço de 200 ms não
      // tinha fim: se `window.SoproM15` nunca aparecesse (script que não
      // carregou, exceção durante o núcleo), a bancada ficava carregando para
      // sempre, sem erro e sem console. São ~6 s de tolerância para o defer
      // do núcleo — depois disso, a tela assume a falha e oferece a ação.
      state.clientWaits = (state.clientWaits || 0) + 1;
      if (state.clientWaits > CLIENT_MAX_WAITS) {
        state.clientWaits = 0;
        renderBootFailure("núcleo M15 (window.SoproM15) indisponível");
        return;
      }
      window.setTimeout(bindClient, 200);
      return;
    }
    state.clientWaits = 0;
    c.onSessionChange(() => {
      if (!authenticated()) {
        state.loadEpoch += 1;
        state.detail = null;
        releasePdfUrls();
        setPhysicianNavigationIsolation();
        render();
        return;
      }
      loadAuthenticatedData();
    });
    setPhysicianNavigationIsolation();
    // O bootstrap pode ter restaurado a sessão antes de carregar este módulo.
    // A primeira carga não depende de receber um evento já publicado.
    if (authenticated()) state.initialLoading = loadAuthenticatedData();
    else render();
  }

  async function boot() {
    const mount = root();
    if (!mount) return;
    wireRetry();
    // M26.26 — `boot()` é a recuperação de uma tela que quebrou ao pintar,
    // e é o único lugar que destrava `safeRender()`. Sem isto, "Tentar
    // novamente" reiniciaria o carregamento e a tela continuaria sem
    // repintar.
    //
    // O catálogo também cai aqui, e por um motivo concreto: se foi ele que
    // derrubou a pintura, ele continua no estado — é exatamente isso que o
    // `catch` errado fazia questão de apagar, e que agora preservamos para
    // o diagnóstico. Só que deixá-lo de pé durante a RECUPERAÇÃO faz a
    // primeira repintura de `boot()` bater na mesma exceção, e o botão de
    // "Tentar novamente" nunca devolve a tela. Descartar aqui é deliberado
    // e não esconde nada: a exceção original já foi registrada com a stack
    // inteira e relançada no instante da falha, e `loadDocument()` busca o
    // catálogo de novo logo em seguida.
    state.renderFailed = false;
    state.catalog = null;
    state.catalogError = "";

    // M25.27 — ler o manifesto e NÃO conseguir é diferente de ler e descobrir
    // que a feature está desligada. Antes, os dois casos caíam no mesmo
    // `return` mudo: um 403 no manifesto era indistinguível de "piloto
    // desabilitado", e a tela não dizia nem uma coisa nem outra.
    let config = null;
    try {
      const response = window.SoproBootGate && window.SoproBootGate.config
        ? { ok: true, json: () => Promise.resolve(window.SoproBootGate.config) }
        : await fetch(CONFIG_URL, { credentials: "same-origin" });
      if (!response.ok) {
        renderBootFailure(`manifesto de boot HTTP ${response.status}`);
        return;
      }
      config = await response.json();
    } catch (error) {
      renderBootFailure("manifesto de boot ilegível ou rede indisponível");
      return;
    }

    if (
      !config
      || config.enabled !== true
      || !reportsFeatureEnabled(config)
      || config.api_base !== "/painel-soprolife/api/m15"
    ) {
      renderBootDisabled();
      return;
    }
    // O modo continua sendo lido e guardado: é o que distingue "piloto" de
    // "desabilitado" para qualquer capacidade futura, e o padrão seguro
    // continua sendo "disabled". A M25.18 apenas parou de usá-lo para
    // desenhar uma faixa de alarme permanente.
    state.reportsMode = config.reports_mode === "pilot" ? "pilot" : "disabled";
    document.querySelectorAll("[data-report-entry]").forEach((entry) => {
      entry.hidden = false;
    });
    // M25.27 — o "Tentar novamente" pode reentrar em `boot()`. Ligar os
    // ouvintes de novo faria cada clique da médica valer dois: dois downloads,
    // duas liberações. Uma vez é uma vez.
    if (!listenersWired) {
      listenersWired = true;
      mount.addEventListener("click", handleClick);
      mount.addEventListener("change", handleChange);
      mount.addEventListener("input", handleInput);
      mount.addEventListener("submit", handleSubmit);
      // M25.24 — hover, foco e Esc. O clique/toque é tratado dentro de
      // `handleClick`, que já intercepta antes de qualquer ação clínica.
      bindHelpTips(mount);
      // Tocar FORA da área médica também fecha. No iPhone não há "sair com o
      // ponteiro": sem isto, uma bolha aberta ficaria na tela até a próxima
      // renderização.
      document.addEventListener("click", (event) => {
        if (event.target.closest && event.target.closest("[data-help-tip]")) return;
        closeAllHelp();
      });
      const nav = document.querySelector(
        `.nav-item[data-section="${SECTION_ID}"]`
      );
      if (nav) nav.addEventListener("click", loadAuthenticatedData);
      document.addEventListener("click", (event) => {
        const other = event.target.closest
          && event.target.closest(".nav-item[data-section]");
        if (other && other.getAttribute("data-section") !== SECTION_ID) {
          releasePdfUrls();
        }
      });
      window.addEventListener("beforeunload", releasePdfUrls);
    }
    bindClient();
  }

  window.SoproReports = {
    pendingCount: function () { return state.commandQueueCount ?? null; },
    open: async function (id) { await window.SoproReports.ready; return loadDocument(id, true); },
    openExam: async function (code) {
      await window.SoproReports.ready;
      await locateExam(code);
      const input = document.getElementById('reportExamCode'); if (input) input.value = code;
    },
  };
  window.SoproReports.ready = document.readyState === 'loading'
    ? new Promise(resolve => document.addEventListener('DOMContentLoaded', () => Promise.resolve(boot()).then(() => state.initialLoading).then(resolve)))
    : Promise.resolve(boot()).then(() => state.initialLoading);
})();
