/* Central de Cadastros — fluxo canônico ÚNICO de entrada de dados (M16).
 *
 * Toda criação de registro operacional acontece aqui, contra a API nativa
 * M15 (FastAPI + PostgreSQL). Google Sheets NUNCA é destino de cadastro novo.
 *
 * - Autenticação: reutiliza a sessão do Núcleo M15 (window.SoproM15).
 *   O token vive só em memória dentro do módulo do núcleo — a Central
 *   dispara chamadas autenticadas sem jamais ver a credencial.
 * - Seletor de pessoa reutilizável: busca por nome OU telefone normalizado,
 *   criação inline sem sair do fluxo, aviso de duplicado ANTES de criar
 *   (nunca fusão automática) e fluxo de responsável para menor de idade.
 * - Financeiro sem PII: o lançamento carrega apenas vínculos técnicos
 *   (LAN ↔ ESP/CON); o nome do paciente exibido é derivado da relação.
 * - Anti duplo clique: botão desabilitado + chave de idempotência da API.
 * - Proteção de alterações não salvas: aviso ao trocar de aba/fechar.
 */
(function () {
  "use strict";
  function uiIcon(name) { return window.SoproIcons ? window.SoproIcons.svg(name) : ""; }


  const ROOT_ID = "centralRoot";
  const SECTION_ID = "central-cadastros";

  const state = {
    tab: "atendimento",
    prefill: null,   // dados pré-carregados por deep-link contextual
    dirty: false,    // formulário com alteração não salva
    booted: false,
  };

  /* Abas primárias canônicas (M20). Paciente, Espirometria e Consulta
   * DEIXARAM de ser abas: viraram um fluxo único "Novo atendimento", porque
   * o paciente é sempre o primeiro passo do mesmo cadastro — não um cadastro
   * concorrente. O cadastro só de paciente é ação SECUNDÁRIA lá dentro. */
  const TABS = [
    ["atendimento", "Novo atendimento", "operacional"],
    ["contato", "+ Novo contato", "operacional"],
    ["clinica", "Clínica / Parceiro", "operacional"],
    ["contato-b2b", "Contato B2B", "operacional"],
    ["financeiro", "Financeiro", "gestor"],
    ["lead", "Lead", "operacional"],
  ];

  /* Deep-links contextuais antigos continuam funcionando, mas abrem o fluxo
   * único com o tipo certo pré-selecionado — sem formulário duplicado. */
  const TAB_ALIASES = {
    paciente: { tab: "atendimento", prefill: { somente_paciente: true } },
    espirometria: { tab: "atendimento", prefill: { tipo: "espirometria_soprolife" } },
    consulta: { tab: "atendimento", prefill: { tipo: "consulta_soprolife" } },
  };

  const TIPOS_ATENDIMENTO = [
    ["espirometria_soprolife", "Espirometria SoproLife",
     "Coworkings SoproLife ou atendimento domiciliar."],
    ["espirometria_pastore", "Espirometria Pastore",
     "Exame realizado na unidade do parceiro Pastore."],
    ["espirometria_maclin", "Espirometria Maclin",
     "Clínica parceira · Maclin / Norte Shopping. Contexto automático."],
    ["espirometria_alergocare", "Espirometria Alergocare",
     "Clínica parceira · unidade Alergocare. Contexto automático."],
    ["consulta_soprolife", "Consulta SoproLife",
     "Receita bruta da SoproLife; repasse ao médico é lançamento separado."],
    ["espirometria_consulta_soprolife", "Espirometria + Consulta SoproLife",
     "Um paciente, um exame e uma consulta — criados juntos ou nenhum."],
  ];

  /* M67 — o que cada tipo significa para a NFS-e, dito no próprio cartão.
   * Consulta pura não tem linha: a emissão de NFS-e cobre hoje só a
   * espirometria, e prometer ou negar algo sobre a consulta seria inventar. */
  const NFSE_PARCEIRO_DIRECT = ["emite", "NFS-e pelo bruto — confirmação no Fiscal"];
  const NFSE_POR_TIPO = {
    espirometria_soprolife: ["emite", "NFS-e da espirometria pela SoproLife"],
    espirometria_consulta_soprolife: ["emite", "NFS-e da espirometria pela SoproLife"],
    espirometria_pastore: ["nao-emite", "Sem NFS-e por exame — entra no fechamento da Pastore"],
    espirometria_maclin: NFSE_PARCEIRO_DIRECT,
    espirometria_alergocare: NFSE_PARCEIRO_DIRECT,
  };

  const TIPOS_COM_ESPIROMETRIA = [
    "espirometria_soprolife", "espirometria_pastore",
    "espirometria_maclin", "espirometria_alergocare",
    "espirometria_consulta_soprolife",
  ];
  const TIPOS_COM_CONSULTA = ["consulta_soprolife", "espirometria_consulta_soprolife"];
  const TIPO_PASTORE = "espirometria_pastore";
  const PARCERIA_POR_TIPO = {
    espirometria_maclin: "maclin", espirometria_alergocare: "alergocare",
  };

  // Valores ARMAZENADOS do status do exame; a exibição passa pelo formatador
  // único (SoproStatus) — nada aqui reescreve o que vai para o banco.
  const STATUS_EXAME = ["Aguardando", "Realizado", "Laudo Liberado", "Cancelado", "Remarcado"];
  const STATUS_CONSULTA = ["Agendada", "Realizada", "Cancelada", "Remarcada", "Não compareceu"];

  const RESPONSAVEIS = ["Adeildo", "Luiz Faustino"];
  const ORIGENS = [
    "Google", "Instagram", "WhatsApp", "Site SoproLife", "Indicação médica",
    "Indicação de paciente", "Clínica parceira", "LinkedIn", "Tráfego pago",
    "Retorno / recorrente", "Presencial", "Ligação", "Outro",
  ];
  const LEAD_ETAPAS = ["novo", "em_contato", "agendado", "convertido", "perdido",
    "nao_respondeu", "aguardando_retomada"];

  // ------------------------------------------------------------------ helpers

  function m15() { return window.SoproM15 || null; }
  function api(path, opts) { return m15().api(path, opts); }

  function esc(v) {
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function fmtDate(iso) {
    if (!iso) return "—";
    const p = String(iso).split("-");
    return p.length === 3 ? `${p[2]}/${p[1]}/${p[0]}` : iso;
  }

  function fmtMoneyBR(v) {
    const n = parseFloat(v);
    if (!isFinite(n)) return "—";
    return "R$ " + n.toFixed(2).replace(".", ",").replace(/\B(?=(\d{3})+(?!\d))/g, ".");
  }

  // "1.234,56" | "1234.56" | "1234,56" → "1234.56" (string decimal da API)
  function parseMoneyBR(raw) {
    let s = String(raw || "").trim().replace(/^R\$\s*/, "");
    if (!s) return "";
    if (s.includes(",")) s = s.replace(/\./g, "").replace(",", ".");
    const n = Number(s);
    return isFinite(n) && n > 0 ? n.toFixed(2) : "";
  }

  /* ───────────────────────────── Telefone com DDI explícito ───────────────
   *
   * A máscara anterior jogava fora TODO caractere não numérico — o "+" do
   * DDI incluído — e lia os dois primeiros dígitos restantes como DDD
   * brasileiro. "+1 647 238-6290" perdia o "+", sobravam onze dígitos
   * (16472386290) e a tela escrevia "(16) 47238-6290": um telefone do
   * Canadá reinterpretado como celular de Ribeirão Preto. Não havia escapatória
   * para o operador, porque o campo era um só e a máscara rodava a cada tecla.
   *
   * O conserto tem duas partes. O DDI ganha campo próprio, compacto e
   * editável, já preenchido com +55 — Brasil continua sendo o DEFAULT, e o
   * operador brasileiro não digita nada a mais. E a máscara brasileira passa
   * a ser CONDICIONAL ao DDI +55: qualquer outro DDI deixa o número como o
   * operador digitou, sem reagrupar, porque reagrupar exigiria conhecer o
   * plano de numeração do país — foi exatamente essa presunção que gerou o bug.
   *
   * O campo original continua existindo, com o MESMO `name`: ele vira o
   * portador do valor canônico (E.164 — "+16472386290"). Todo consumidor que
   * já lia `[name="..._fone"].value` continua lendo igual, sem saber que
   * agora há dois controles visíveis na frente dele.
   */
  const DDI_PADRAO = "+55";
  const DDI_DATALIST_ID = "cadDdiSugestoes";

  /* Sugestões do datalist: DICA de origem, nunca dedução. +1 é o NANP,
   * compartilhado por EUA, Canadá, Porto Rico e mais territórios — o painel
   * não conclui nacionalidade a partir de um DDI, e por isso o rótulo do +1
   * não nomeia um país só. A lista é conveniência: o campo aceita qualquer
   * DDI digitado, esteja ele aqui ou não. */
  const DDI_SUGESTOES = [
    ["+55", "Brasil"],
    ["+1", "EUA / Canadá / NANP"],
    ["+351", "Portugal"],
    ["+34", "Espanha"],
    ["+54", "Argentina"],
    ["+598", "Uruguai"],
    ["+595", "Paraguai"],
    ["+56", "Chile"],
    ["+39", "Itália"],
    ["+44", "Reino Unido"],
    ["+33", "França"],
    ["+49", "Alemanha"],
    ["+41", "Suíça"],
    ["+81", "Japão"],
  ];

  /* Comprimento do código de país (ITU-T E.164), para separar "+1 647…" de
   * "+164 7…" sem adivinhar. A zona 1 e o +7 têm UM dígito; o conjunto
   * abaixo é a lista FECHADA dos códigos de dois dígitos; todo o resto tem
   * três. São ~45 entradas estáticas no lugar de uma biblioteca de
   * numeração — o projeto não tem nenhuma, e este hotfix não é hora de
   * adotar uma. */
  const DDI_1_DIGITO = new Set(["1", "7"]);
  const DDI_2_DIGITOS = new Set([
    "20", "27", "30", "31", "32", "33", "34", "36", "39", "40", "41", "43",
    "44", "45", "46", "47", "48", "49", "51", "52", "53", "54", "55", "56",
    "57", "58", "60", "61", "62", "63", "64", "65", "66", "81", "82", "84",
    "86", "90", "91", "92", "93", "94", "95", "98",
  ]);

  function ddiTamanho(digitos) {
    if (!digitos) return 0;
    if (DDI_1_DIGITO.has(digitos.slice(0, 1))) return 1;
    if (DDI_2_DIGITOS.has(digitos.slice(0, 2))) return 2;
    return 3;
  }

  function foneDigitos(valor) {
    return String(valor == null ? "" : valor).replace(/\D/g, "");
  }

  // DDI exibido: "+" e no máximo 4 dígitos. "" significa SEM DDI (legado).
  function ddiFormatado(valor) {
    const d = foneDigitos(valor).slice(0, 4);
    return d ? "+" + d : "";
  }

  // A máscara brasileira de sempre — agora restrita ao DDI +55.
  function foneBrFormatado(valor) {
    const d = foneDigitos(valor).slice(0, 11);
    if (d.length <= 2) return d;
    const rest = d.slice(2);
    if (rest.length > 5) {
      return `(${d.slice(0, 2)}) ${rest.slice(0, rest.length - 4)}-${rest.slice(-4)}`;
    }
    return `(${d.slice(0, 2)}) ${rest}`;
  }

  /* Número internacional: preserva o que o operador digitou (dígitos,
   * espaço, hífen e parênteses) e NÃO reagrupa nada. O "+" é descartado
   * aqui de propósito — ele mora no campo de DDI, e no meio do número
   * nunca é DDI válido. */
  function foneIntlFormatado(valor) {
    return String(valor == null ? "" : valor).replace(/[^\d\s()-]/g, "").slice(0, 24);
  }

  // Sem DDI (legado brasileiro) a máscara BR continua valendo.
  function foneFormatado(ddi, valor) {
    return !ddi || ddi === DDI_PADRAO
      ? foneBrFormatado(valor)
      : foneIntlFormatado(valor);
  }

  /* Separa um valor armazenado em { ddi, numero }.
   *
   * Só existe DDI quando ele está EXPLÍCITO no valor — o "+" ou o "00" do
   * discado internacional. "21999999999" NÃO ganha DDI aqui: quem decide
   * exibir +55 ao lado de um legado brasileiro é a tela, e isso não
   * reescreve o banco (ver `tocado`, em `phoneField`). */
  function foneSepara(valor) {
    const bruto = String(valor == null ? "" : valor).trim();
    if (!bruto) return { ddi: "", numero: "" };
    if (!/^(\+|00\d)/.test(bruto)) return { ddi: "", numero: bruto };
    let d = foneDigitos(bruto);
    if (/^00/.test(bruto)) d = d.replace(/^00/, "");
    if (!d) return { ddi: "", numero: "" };
    const n = ddiTamanho(d);
    return { ddi: "+" + d.slice(0, n), numero: d.slice(n) };
  }

  /* Valor canônico, compatível com E.164: "+" + DDI + dígitos do número.
   * Sem DDI devolve só os dígitos — é o formato legado brasileiro, e
   * preservá-lo evita inventar um "+55" que o operador não pediu. */
  function foneCompoe(ddi, numero) {
    const num = foneDigitos(numero);
    if (!num) return "";
    const cod = foneDigitos(ddi).slice(0, 4);
    return cod ? "+" + cod + num : num;
  }

  // Um datalist por documento, criado na primeira vez que um campo precisa.
  function garanteDdiDatalist() {
    if (document.getElementById(DDI_DATALIST_ID)) return;
    const dl = document.createElement("datalist");
    dl.id = DDI_DATALIST_ID;
    DDI_SUGESTOES.forEach(([codigo, pais]) => {
      const opt = document.createElement("option");
      opt.value = codigo;
      opt.label = pais;
      opt.textContent = pais;
      dl.appendChild(opt);
    });
    document.body.appendChild(dl);
  }

  /* Transforma um input de telefone no par [DDI][número].
   *
   * Idempotente: chamar duas vezes no mesmo input não duplica controle. */
  function phoneField(input) {
    if (!input || input.getAttribute("data-fone-ddi") === "1") return input;
    input.setAttribute("data-fone-ddi", "1");
    garanteDdiDatalist();

    const bruto = input.value || "";
    const partes = foneSepara(bruto);
    const ddiInicial = partes.ddi || DDI_PADRAO;
    const numeroInicial = foneFormatado(partes.ddi, partes.numero);

    const campo = input.closest(".m15-field");
    const rotuloEl = campo ? campo.querySelector(".m15-field-label") : null;
    const descricao = ((rotuloEl && rotuloEl.textContent) || "Telefone").trim();
    const placeholder = input.getAttribute("placeholder") || "(21) 99999-9999";

    const grupo = document.createElement("span");
    grupo.className = "cad-fone";

    const ddiEl = document.createElement("input");
    ddiEl.className = "cad-fone-ddi";
    ddiEl.type = "text";
    ddiEl.value = ddiInicial;
    ddiEl.setAttribute("inputmode", "tel");
    ddiEl.setAttribute("autocomplete", "off");
    ddiEl.setAttribute("list", DDI_DATALIST_ID);
    ddiEl.setAttribute("maxlength", "5");
    ddiEl.setAttribute("aria-label", "Código do país (DDI) — " + descricao);
    ddiEl.setAttribute("title", "DDI do país. Brasil é +55; troque quando o telefone for de fora.");

    const numEl = document.createElement("input");
    numEl.className = "cad-fone-num";
    /* `type="tel"` e não `inputmode="numeric"`: o teclado de telefone do
     * celular tem o "+", e o operador precisa poder colar um número
     * internacional completo aqui (a colagem reconfigura o DDI abaixo). */
    numEl.type = "tel";
    numEl.value = numeroInicial;
    numEl.setAttribute("placeholder", placeholder);
    numEl.setAttribute("autocomplete", input.getAttribute("autocomplete") || "off");
    numEl.setAttribute("aria-label", descricao);

    input.parentNode.insertBefore(grupo, input);
    grupo.appendChild(ddiEl);
    grupo.appendChild(numEl);
    grupo.appendChild(input);
    input.type = "hidden";
    input.removeAttribute("placeholder");

    /* `tocado` = o operador mexeu no telefone nesta tela. Enquanto for
     * falso, o valor enviado é o do banco byte a byte: abrir a edição de um
     * paciente antigo não pode reescrever "21999999999" como
     * "+5521999999999" só porque a tela mostrou "+55" ao lado do número. */
    let tocado = false;

    function sincroniza() {
      input.value = tocado ? foneCompoe(ddiEl.value, numEl.value) : bruto;
    }

    ddiEl.addEventListener("input", () => {
      tocado = true;
      const limpo = ddiFormatado(ddiEl.value);
      if (limpo !== ddiEl.value) ddiEl.value = limpo;
      /* Trocar o DDI reformata o número que já estava ali: sair do +55
       * DESFAZ a máscara brasileira em vez de deixar "(64) 7238…" na tela.
       * A reformatação parte dos DÍGITOS, não do texto exibido — senão os
       * parênteses e o hífen da máscara anterior sobreviveriam à troca,
       * porque o formato internacional preserva separadores de propósito. */
      const refeito = foneFormatado(limpo, foneDigitos(numEl.value));
      if (refeito !== numEl.value) numEl.value = refeito;
      sincroniza();
    });

    numEl.addEventListener("input", () => {
      tocado = true;
      const valor = numEl.value;
      /* Colagem inteligente: um telefone completo com DDI explícito caindo
       * no campo do número reconfigura o DDI, em vez de o DDI virar DDD. */
      if (/^\s*(\+|00\d)/.test(valor)) {
        const p = foneSepara(valor.trim());
        if (p.ddi) {
          ddiEl.value = p.ddi;
          numEl.value = foneFormatado(p.ddi, p.numero);
          sincroniza();
          return;
        }
      }
      const limpo = foneFormatado(ddiEl.value, valor);
      if (limpo !== numEl.value) numEl.value = limpo;
      sincroniza();
    });

    /* `form.reset()` devolve o hidden ao valor de origem; os dois controles
     * visíveis não são governados por ele e precisam voltar junto. O reset
     * nativo roda depois do evento, daí o salto de tarefa. */
    if (input.form) {
      input.form.addEventListener("reset", () => {
        setTimeout(() => {
          tocado = false;
          ddiEl.value = ddiInicial;
          numEl.value = numeroInicial;
          input.value = bruto;
        }, 0);
      });
    }

    sincroniza();
    return input;
  }

  /* Máscara de CPF durante a digitação: 000.000.000-00.
   *
   * O valor VISÍVEL ganha pontos e traço; o valor ENVIADO continua sendo só
   * os 11 dígitos. O núcleo guarda `people.cpf` como String(11) com CHECK de
   * comprimento (`services/cpf.py` é a única porta de entrada), então mandar
   * a máscara faria o servidor limpar de novo aquilo que a tela acabou de
   * montar — e deixaria duas representações circulando pelo mesmo campo.
   *
   * O cursor é reposicionado por CONTAGEM DE DÍGITOS, não por deslocamento
   * de caracteres: reescrever `input.value` joga o cursor para o fim, e
   * apagar no meio de um CPF já digitado ficaria impossível. Contar dígitos
   * também faz o backspace sobre um separador se comportar como o operador
   * espera — some o dígito, não o ponto sozinho.
   */
  const CPF_DIGITOS = 11;

  function cpfDigitos(valor) {
    return String(valor == null ? "" : valor).replace(/\D/g, "").slice(0, CPF_DIGITOS);
  }

  // Progressiva e SEM separador à direita: "097" não vira "097.", senão o
  // backspace apagaria um ponto que a máscara recolocaria em seguida.
  function cpfFormatado(digitos) {
    const d = cpfDigitos(digitos);
    if (d.length <= 3) return d;
    if (d.length <= 6) return `${d.slice(0, 3)}.${d.slice(3)}`;
    if (d.length <= 9) return `${d.slice(0, 3)}.${d.slice(3, 6)}.${d.slice(6)}`;
    return `${d.slice(0, 3)}.${d.slice(3, 6)}.${d.slice(6, 9)}-${d.slice(9)}`;
  }

  // Posição de texto logo após o n-ésimo dígito do valor formatado.
  function cpfPosDoDigito(texto, n) {
    if (n <= 0) return 0;
    let vistos = 0;
    for (let i = 0; i < texto.length; i++) {
      if (texto[i] >= "0" && texto[i] <= "9") {
        vistos += 1;
        if (vistos === n) return i + 1;
      }
    }
    return texto.length;
  }

  const CPF_ERRO_INCOMPLETO = "CPF deve ter 11 dígitos.";

  // A mensagem vive ao lado do campo, dentro do mesmo .m15-field, para o
  // leitor de tela anunciá-la junto do input (aria-describedby) em vez de
  // depender de um toast que some.
  function cpfCaixaErro(input) {
    const campo = input.closest(".m15-field") || input.parentNode;
    let box = campo.querySelector("[data-cpf-erro]");
    if (!box) {
      box = document.createElement("span");
      box.className = "m15-field-help cad-campo-erro";
      box.setAttribute("data-cpf-erro", "1");
      box.setAttribute("role", "alert");
      box.id = (input.getAttribute("name") || "cpf") + "-erro";
      box.hidden = true;
      campo.appendChild(box);
    }
    return box;
  }

  function cpfMostrarErro(input, mostrar) {
    const box = cpfCaixaErro(input);
    const campo = input.closest(".m15-field");
    box.hidden = !mostrar;
    box.textContent = mostrar ? CPF_ERRO_INCOMPLETO : "";
    // Soma/retira só o próprio id: o campo pode estar descrito também pelo
    // selo "NFS-e" (M67), e sobrescrever o atributo apagaria essa descrição.
    descricaoAria(input, box.id, !!mostrar);
    // Classe própria, e não `cad-campo-pendente`: aquela é âmbar e significa
    // "o servidor apontou um campo faltante". Aqui o dado está errado agora,
    // na tela, e o operador consegue corrigir sem enviar nada.
    if (campo) campo.classList.toggle("cad-campo-invalido", !!mostrar);
    input.setAttribute("aria-invalid", mostrar ? "true" : "false");
  }

  // Preenchido e incompleto é erro; vazio é ausência legítima (o núcleo
  // aceita paciente sem CPF de propósito).
  function cpfIncompleto(input) {
    const d = cpfDigitos(input.value);
    return d.length > 0 && d.length < CPF_DIGITOS;
  }

  // Valida no blur/submit e devolve se está utilizável. Nunca chamada
  // durante a digitação: acusar "faltam dígitos" no terceiro caractere é
  // ruído garantido, porque TODO CPF passa por incompleto antes de existir.
  function cpfValidarCampo(input) {
    const ruim = cpfIncompleto(input);
    cpfMostrarErro(input, ruim);
    return !ruim;
  }

  function cpfMask(input) {
    input.addEventListener("input", () => {
      const antes = input.value;
      const cursor = input.selectionStart == null ? antes.length : input.selectionStart;
      const digitosAteCursor = cpfDigitos(antes.slice(0, cursor)).length;
      const out = cpfFormatado(antes);
      if (out !== antes) {
        // Reescrever `value` manda o cursor para o fim do campo; a posição
        // é sempre recolocada, inclusive quando a digitação JÁ estava no
        // fim — sem isso, `value` e cursor saem de sincronia e o caractere
        // seguinte entra antes do separador, embaralhando o número.
        input.value = out;
        const pos = cpfPosDoDigito(out, digitosAteCursor);
        try { input.setSelectionRange(pos, pos); } catch (e) { /* input sem seleção */ }
      }
      // Enquanto digita, o erro só SAI de cena — nunca entra.
      cpfMostrarErro(input, false);
    });
    input.addEventListener("blur", () => { cpfValidarCampo(input); });
  }

  function toast(msg, kind) {
    const el = document.createElement("div");
    el.className = "m15-toast" + (kind === "erro" ? " m15-toast-erro" : "");
    el.textContent = msg;
    document.body.appendChild(el);
    setTimeout(() => el.remove(), kind === "erro" ? 7000 : 4000);
  }

  function val(form, name) {
    const f = form.elements[name];
    if (!f) return "";
    if (f.type === "checkbox") return f.checked;
    return (f.value || "").trim();
  }

  function setIf(payload, key, value) {
    if (value !== "" && value != null) payload[key] = value;
  }

  /* M25.26 — ajuda contextual no padrão firmado pela M25.24.
   *
   * Botão real + irmão `role="tooltip"`, e não `title=""`: `title` não abre
   * por toque (o celular do operador em campo simplesmente não o mostra),
   * não abre por teclado e tem aparência decidida pelo sistema. A explicação
   * é anunciada por `aria-describedby` já ao pousar no botão.
   *
   * Usada com parcimônia: só onde a escolha tem consequência que a tela não
   * consegue mostrar sozinha (modalidade, local, valor, pessoa sem
   * atendimento). Texto permanente em todo campo vira ruído e ninguém lê.
   */
  let ajudaSeq = 0;

  function ajudaTip(texto, rotulo) {
    if (!texto) return "";
    ajudaSeq += 1;
    const id = "cadAjuda-" + ajudaSeq;
    return `<span class="cad-help" data-cad-help>
      <button type="button" class="cad-help-toggle" data-cad-help-toggle
        aria-describedby="${esc(id)}" aria-expanded="false"
        aria-label="${esc(rotulo || "Ajuda")}"><span aria-hidden="true">?</span></button>
      <span class="cad-help-bubble" role="tooltip" id="${esc(id)}" hidden>${esc(texto)}</span>
    </span>`;
  }

  // Abre/fecha sem re-render: reconstruir a árvore perderia o foco do teclado
  // e o que o operador já digitou no meio do formulário.
  function wireAjuda(root) {
    if (!root || root.getAttribute("data-cad-help-wired")) return;
    root.setAttribute("data-cad-help-wired", "1");
    root.addEventListener("click", (ev) => {
      const toggle = ev.target.closest("[data-cad-help-toggle]");
      if (!toggle) {
        root.querySelectorAll("[data-cad-help-toggle][aria-expanded='true']")
          .forEach((t) => setAjudaOpen(t, false));
        return;
      }
      ev.preventDefault();
      const aberto = toggle.getAttribute("aria-expanded") === "true";
      root.querySelectorAll("[data-cad-help-toggle][aria-expanded='true']")
        .forEach((t) => { if (t !== toggle) setAjudaOpen(t, false); });
      setAjudaOpen(toggle, !aberto);
    });
    root.addEventListener("keydown", (ev) => {
      if (ev.key !== "Escape") return;
      const abertos = root.querySelectorAll("[data-cad-help-toggle][aria-expanded='true']");
      if (!abertos.length) return;
      abertos.forEach((t) => setAjudaOpen(t, false));
      ev.stopPropagation();
    });
  }

  function setAjudaOpen(toggle, aberto) {
    const wrap = toggle.closest("[data-cad-help]");
    const bolha = wrap && wrap.querySelector(".cad-help-bubble");
    if (!bolha) return;
    toggle.setAttribute("aria-expanded", aberto ? "true" : "false");
    bolha.hidden = !aberto;
  }

  // Soma ou retira UM id de aria-describedby sem apagar os outros.
  function descricaoAria(el, id, ligar) {
    const ids = (el.getAttribute("aria-describedby") || "").split(/\s+/)
      .filter((x) => x && x !== id);
    if (ligar) ids.push(id);
    if (ids.length) el.setAttribute("aria-describedby", ids.join(" "));
    else el.removeAttribute("aria-describedby");
  }

  /* M67 — selo "NFS-e": requisito da NOTA FISCAL, não do formulário.
   *
   * O asterisco vermelho continua significando uma coisa só: "sem isto o
   * formulário não salva". O selo diz outra: "sem isto o atendimento salva,
   * mas a NFS-e da espirometria não sai". Por isso é um componente próprio,
   * com texto (não só cor), no mesmo contrato acessível da ajuda contextual
   * (botão real + role="tooltip"), e só aparece quando o tipo escolhido gera
   * NFS-e da SoproLife — o CSS o esconde fora de [data-nfse-modo="soprolife"].
   */
  const NFSE_SELO_TEXTO = "Obrigatório para emissão da NFS-e da SoproLife.";

  function nfseSelo() {
    ajudaSeq += 1;
    const id = "cadNfse-" + ajudaSeq;
    return {
      id,
      html: `<span class="cad-nfse-selo-wrap" data-cad-help>
        <button type="button" class="cad-nfse-selo" data-cad-help-toggle
          aria-describedby="${esc(id)}" aria-expanded="false"
          aria-label="Obrigatório para NFS-e" title="${esc(NFSE_SELO_TEXTO)}">NFS-e</button>
        <span class="cad-help-bubble" role="tooltip" id="${esc(id)}" hidden>${esc(NFSE_SELO_TEXTO)}</span>
      </span>`,
    };
  }

  // Campos no MESMO sistema visual do núcleo (m15-form / grid de 12 colunas)
  function fld(label, inner, opt) {
    let span = 3, help = "", req = false, ajuda = "", nfse = false;
    if (typeof opt === "number") span = opt;
    else if (opt && typeof opt === "object") {
      span = opt.span || 3; help = opt.help || ""; req = !!opt.req;
      ajuda = opt.ajuda || ""; nfse = !!opt.nfse;
    }
    const cls = "m15-field " + (span >= 12 ? "m15-form-full" : "m15-span-" + span);
    const selo = nfse ? nfseSelo() : null;
    return `<label class="${cls}"${selo ? ` data-nfse-desc="${esc(selo.id)}"` : ""}><span class="m15-field-label" title="${esc(label)}">${esc(label)}${req ? ' <b class="cad-req" title="Campo obrigatório">*</b>' : ""}${selo ? selo.html : ""}${ajudaTip(ajuda, label)}</span>${inner}` +
      (help ? `<span class="m15-field-help">${esc(help)}</span>` : "") + "</label>";
  }

  function inp(name, value, attrs) {
    return `<input name="${esc(name)}" value="${esc(value == null ? "" : value)}" ${attrs || ""}>`;
  }

  function sel(name, list, selected, attrs) {
    const opts = list.map((o) => {
      const v = Array.isArray(o) ? o[0] : o;
      const l = Array.isArray(o) ? o[1] : (o || "—");
      return `<option value="${esc(v)}"${String(v) === String(selected == null ? "" : selected) ? " selected" : ""}>${esc(l)}</option>`;
    }).join("");
    return `<select name="${esc(name)}" ${attrs || ""}>${opts}</select>`;
  }

  function dateInp(name, value, opts) {
    opts = opts || {};
    let attrs = `data-m15-date="${opts.parcial ? "partial" : "full"}"`;
    if (!opts.parcial) attrs += ' type="date"';
    if (opts.required) attrs += " required";
    return inp(name, value, attrs);
  }

  function datalist(id, values) {
    return `<datalist id="${esc(id)}">` +
      values.map((v) => `<option value="${esc(v)}">`).join("") + "</datalist>";
  }

  const HELP_PARCIAL = "Aceita dia (DD/MM/AAAA), mês (MM/AAAA) ou só ano (AAAA).";

  function attachDates(root) {
    if (window.SoproM15DatePicker) window.SoproM15DatePicker.attachAll(root);
  }

  function submitBtn(label) {
    return `<div class="m15-form-full m15-actions cad-actions">` +
      `<button class="m15-btn" type="submit">${esc(label)}</button>` +
      `<span class="cad-submit-status" hidden></span></div>`;
  }

  // Envio com anti duplo clique + resultado visível + refresh das listas
  function wireSubmit(form, buildRequest, onSuccess) {
    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      if (!form.reportValidity()) return;
      const btn = form.querySelector('button[type="submit"]');
      const status = form.querySelector(".cad-submit-status");
      btn.disabled = true;
      if (status) { status.hidden = false; status.textContent = "Salvando…"; status.className = "cad-submit-status"; }
      Promise.resolve()
        .then(buildRequest)
        .then((created) => {
          state.dirty = false;
          btn.disabled = false;
          if (status) status.hidden = true;
          onSuccess(created);
          document.dispatchEvent(new CustomEvent("soprolife:cadastro", { detail: { tab: state.tab } }));
          if (m15() && m15().refresh) m15().refresh();
        })
        .catch((err) => {
          btn.disabled = false;
          if (status) status.hidden = true;
          // Conflitos já tratados com uma ação própria na tela (ex.: banner
          // de "lançamento duplicado" com botão de atualizar) não repetem o
          // erro genérico por cima.
          if (err && err.silencioso) return;
          const msg = (err && err.message) || String(err);
          // M25.26 — o erro deixou de ser só uma frase. O 422 traz
          // `campos_faltantes` em formato de máquina, e o campo correspondente
          // é marcado na tela: dizer "falta a data do exame" sem mostrar ONDE
          // ainda deixa o operador procurando num formulário longo.
          destacarCamposFaltantes(form, err);
          const comoCorrigir = err && err.detalhe && err.detalhe.como_corrigir;
          if (status) {
            status.hidden = false;
            status.textContent = "Erro: " + msg +
              (comoCorrigir ? " — " + comoCorrigir : "");
            status.className = "cad-submit-status cad-erro";
          }
          toast("Erro: " + msg, "erro");
        });
    });
  }

  /* Caminho do payload -> campo do formulário desta tela.
   *
   * O servidor devolve `espirometria.data_exame`; aqui o input se chama
   * `esp_data`. A ponte é explícita e curta de propósito: um caminho sem
   * tradução conhecida simplesmente não destaca nada, em vez de adivinhar um
   * seletor e marcar o campo errado. */
  const CAMPO_PARA_INPUT = {
    "espirometria.data_exame": "esp_data",
    "espirometria.modalidade": "esp_modalidade",
    "espirometria.local_atendimento": "esp_local",
    "espirometria.origem": "esp_origem",
    "espirometria.responsavel": "esp_responsavel",
    "espirometria.status": "esp_status",
    "espirometria.municipio_atendimento_ibge": "esp_municipio",
    "espirometria.equipamento_fonte": "esp_equipamento",
    "espirometria.posicao_realizacao": "esp_posicao",
    "espirometria.identificador_externo_original": "esp_identificador",
    "espirometria.medico_solicitante_nome": "esp_solicitante_nome",
    "espirometria.medico_solicitante_crm": "esp_solicitante_crm",
    "consulta.data_consulta": "con_data",
    "consulta.status": "con_status",
    "consulta.profissional": "con_profissional",
    "consulta.retorno_data": "con_retorno_data",
    "consulta.retorno_intervalo_meses": "con_retorno_meses",
    "financeiro.espirometria.valor": "esp_valor",
    "financeiro.espirometria.data_recebimento": "esp_pgto_data",
    "financeiro.consulta.valor_bruto": "con_valor",
    "financeiro.consulta.data_recebimento": "con_pgto_data",
    "pessoa.nome_completo": "cadAtP_nome",
    "pessoa.data_nascimento": "cadAtP_nasc",
    "pessoa.cpf": "cadAtP_cpf",
  };

  function destacarCamposFaltantes(form, err) {
    form.querySelectorAll(".cad-campo-pendente").forEach((el) => {
      el.classList.remove("cad-campo-pendente");
    });
    const faltantes = (err && err.detalhe && err.detalhe.campos_faltantes) || [];
    let primeiro = null;
    faltantes.forEach((f) => {
      const nome = CAMPO_PARA_INPUT[f.campo];
      if (!nome) return;
      const campo = form.elements[nome];
      if (!campo) return;
      // O calendário troca o input original por um portador escondido; marcar
      // o invisível não mostraria nada. O rótulo é o que o operador enxerga.
      const alvo = campo.closest(".m15-field") || campo;
      alvo.classList.add("cad-campo-pendente");
      if (!primeiro) primeiro = alvo;
    });
    if (primeiro && primeiro.scrollIntoView) {
      primeiro.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }

  function successBanner(container, html) {
    const box = document.createElement("div");
    box.className = "cad-sucesso";
    box.innerHTML = html;
    container.prepend(box);
    box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  // M23.1 — proteção de duplicidade: quando o backend recusa (409) uma
  // segunda receita para o mesmo exame/consulta, oferece atualizar o
  // lançamento existente com os dados (status/recebimento/forma) que o
  // operador já tinha preenchido, em vez de só avisar e deixar por conta
  // dele procurar o código na lista.
  function mostrarConflitoReceita(container, detalhe, dadosParaAtualizar) {
    const box = document.createElement("div");
    box.className = "cad-dup-aviso";
    box.innerHTML =
      `<strong>Lançamento duplicado evitado:</strong> ${esc(detalhe.mensagem)}` +
      `<button type="button" class="m15-btn m15-btn-sec" id="cadFinAtualizarExistente">` +
      `Atualizar ${esc(detalhe.lancamento_existente)} com estes dados</button>`;
    container.prepend(box);
    box.scrollIntoView({ behavior: "smooth", block: "nearest" });
    box.querySelector("#cadFinAtualizarExistente").addEventListener("click", () => {
      const btn = box.querySelector("#cadFinAtualizarExistente");
      btn.disabled = true;
      api(`/lancamentos/${encodeURIComponent(detalhe.lancamento_existente_id)}`, {
        method: "PATCH",
        body: JSON.stringify(dadosParaAtualizar),
      }).then((atualizado) => {
        box.remove();
        successBanner(container,
          `<strong>Lançamento ${esc(atualizado.public_code)} atualizado</strong> — ` +
          `${fmtMoneyBR(atualizado.valor)} (${esc(atualizado.status)}).`);
        loadFinRecents(container);
      }).catch((err) => {
        btn.disabled = false;
        toast("Erro ao atualizar: " + (err.message || err), "erro");
      });
    });
  }

  function markDirtyOn(form) {
    form.addEventListener("input", () => { state.dirty = true; });
  }

  function idade(dataNasc) {
    if (!dataNasc) return null;
    const d = new Date(dataNasc + "T00:00:00");
    if (Number.isNaN(d.getTime())) return null;
    const hoje = new Date();
    let anos = hoje.getFullYear() - d.getFullYear();
    const m = hoje.getMonth() - d.getMonth();
    if (m < 0 || (m === 0 && hoje.getDate() < d.getDate())) anos--;
    return anos;
  }

  function partnerOptions() {
    return api("/parceiros?tamanho=100").then((d) =>
      d.itens.map((p) => [p.id, `${p.public_code} — ${p.nome}`]));
  }

  function unitOptions(partnerId) {
    if (!partnerId) return Promise.resolve([]);
    return api(`/unidades?tamanho=100&partner_id=${encodeURIComponent(partnerId)}`)
      .then((d) => d.itens.map((u) => [u.id, `${u.public_code} — ${u.nome}`]));
  }

  function wireUnitSelect(form, partnerField, unitField) {
    const pSel = form.elements[partnerField];
    const uSel = form.elements[unitField];
    if (!pSel || !uSel) return;
    const load = () => {
      uSel.innerHTML = '<option value="">sem unidade</option>';
      unitOptions(pSel.value).then((units) => {
        uSel.innerHTML = '<option value="">sem unidade</option>' +
          units.map((u) => `<option value="${esc(u[0])}">${esc(u[1])}</option>`).join("");
      }).catch(() => { /* mantém "sem unidade" */ });
    };
    pSel.addEventListener("change", load);
    if (pSel.value) load();
  }

  // -------------------------------------------------- seletor de pessoa (base)

  /* Seletor de pessoa — M25.26 reescreveu a ordem da conversa.
   *
   * ANTES: a tela abria só com um campo de busca. Os dados de um paciente
   * NOVO (nome, WhatsApp, nascimento) só existiam depois de descobrir e
   * clicar em "+ Cadastrar nova pessoa". Como todo atendimento pertence
   * obrigatoriamente a uma pessoa, esse clique não decidia nada — era um
   * enigma antes do trabalho, e foi onde o teste real travou.
   *
   * AGORA: buscar em cima; abaixo, o formulário do paciente novo JÁ VISÍVEL.
   * Escolher alguém existente substitui o formulário pelo cartão da pessoa.
   * Nenhum clique é exigido para chegar aos campos, e nenhuma pessoa
   * duplicada nasce disso — a busca continua sendo o primeiro elemento e o
   * aviso de duplicado continua antes da criação.
   *
   * API (após wire):
   *   picker.selecionada()      → pessoa existente escolhida, ou null
   *   picker.dadosNovaPessoa()  → payload da pessoa nova (lança se inválido)
   *   picker.resolve()          → Promise<pessoa> PERSISTIDA (cria se nova)
   */
  function personPickerHtml(prefix, opts) {
    opts = opts || {};
    return `
    <div class="cad-picker" id="${prefix}Picker">
      <div class="cad-picker-search">
        <input id="${prefix}Q" type="search" placeholder="Buscar por nome, telefone ou PES-…"
          aria-label="Buscar paciente já cadastrado por nome, telefone ou código">
        <button type="button" class="m15-btn m15-btn-sec" id="${prefix}Buscar">Buscar</button>
      </div>
      <div class="cad-picker-results" id="${prefix}Resultados" hidden></div>
      <div class="cad-picker-selected" id="${prefix}Selecionada" hidden></div>
      ${opts.semCriar ? "" : `
      <div class="cad-picker-nova" id="${prefix}NovaBox">
        <p class="cad-picker-nova-titulo">
          Paciente novo — preencha abaixo, ou busque acima se ele já tem cadastro
        </p>
        <div class="m15-form cad-subgrid">
          ${camposPessoaNova(prefix, opts)}
        </div>
        <div class="cad-guardian" id="${prefix}GuardianBox" hidden>
          <p class="cad-picker-nova-titulo">Paciente menor de idade — responsável legal</p>
          <div class="cad-picker-search">
            <input id="${prefix}GQ" type="search" placeholder="Buscar responsável por nome, telefone ou PES-…">
            <button type="button" class="m15-btn m15-btn-sec" id="${prefix}GBuscar">Buscar</button>
          </div>
          <div class="cad-picker-results" id="${prefix}GResultados" hidden></div>
          <div class="cad-picker-selected" id="${prefix}GSelecionada" hidden></div>
          <div class="m15-form cad-subgrid">
            ${fld("Nome do responsável (se novo)", inp(prefix + "_gnome", "", 'minlength="2" autocomplete="off"'), 6)}
            ${fld("WhatsApp do responsável", inp(prefix + "_gfone", "", 'type="tel" autocomplete="off"'), 3)}
            ${fld("Parentesco", sel(prefix + "_grel",
              [["mother", "mãe"], ["father", "pai"], ["legal_guardian", "responsável legal"],
               ["grandparent", "avô/avó"], ["other", "outro"]], "mother"), 3)}
          </div>
        </div>
        <div class="cad-dup-aviso" id="${prefix}DupAviso" hidden></div>
      </div>`}
    </div>`;
  }

  /* Campos do paciente novo. Cada campo é escrito UMA vez; o que muda entre
   * os fluxos é só a ordem.
   *
   * M68 — no "Novo atendimento" (opts.identificacao) a identificação vem
   * primeiro: CPF e Nascimento juntos, porque formam a chave da Consulta CPF
   * v3, e o Nome logo depois, porque pode ser preenchido por ela. O Lead
   * mantém a ordem de antes: lead raramente chega com CPF.
   *
   * Nascimento NÃO recebe o selo NFS-e: ele serve à consulta oficial, não à
   * nota. Os dois conceitos ficam visualmente separados. */
  function camposPessoaNova(prefix, opts) {
    const ident = !!opts.identificacao;
    const campo = {
      consent: `${fld("Consentimento WhatsApp", sel(prefix + "_consent",
        [["", "não informado"], "concedido", "desconhecido", "revogado"], "concedido"), ident ? 3 : 4)}`,
      nome: `${fld("Nome completo", inp(prefix + "_nome", "", 'minlength="2" autocomplete="off"'), { span: 6, req: true, nfse: !!opts.nfse })}`,
      fone: `${fld("WhatsApp", inp(prefix + "_fone", "", 'type="tel" placeholder="(21) 99999-9999" autocomplete="off"'), 3)}`,
      nasc: `${fld("Nascimento", dateInp(prefix + "_nasc", ""),
        ident ? { span: 6, ajuda: "Junto com o CPF, permite confirmar o nome no cadastro oficial da Receita Federal. Não é exigido para a nota fiscal." } : 3)}`,
      email: `${fld("E-mail (opcional)", inp(prefix + "_email", "", 'type="email" autocomplete="off"'), ident ? 3 : 4)}`,
      cpf: `${fld("CPF", inp(prefix + "_cpf", "", 'inputmode="numeric" placeholder="000.000.000-00" autocomplete="off"'),
        { span: ident ? 6 : 4, nfse: !!opts.nfse, ajuda: "A CFM 2.381/2024 pede o CPF no laudo. Sem ele o laudo sai, mas fica marcado como pendente para entrega oficial. Deixe em branco se não houver CPF." })}`,
      sexo: `${fld("Sexo", sel(prefix + "_sexo",
        [["", "não informado"], ["feminino", "feminino"], ["masculino", "masculino"],
         ["outro", "outro"]], ""),
        { span: ident ? 3 : 4, ajuda: "Entra na identificação impressa do laudo." })}`,
    };
    if (!ident) {
      return campo.nome + campo.fone + campo.nasc + campo.email + campo.cpf + campo.sexo + campo.consent;
    }
    return `
          <div class="m15-span-6 cad-ident-chave" role="group" aria-describedby="${prefix}IdentNota">
            <div class="cad-ident-grid">${campo.cpf}${campo.nasc}</div>
            <p class="cad-ident-nota" id="${prefix}IdentNota">Usados para consulta oficial de identificação</p>
          </div>
          ${campo.nome}
          <div class="m15-form-full cad-ident-status" id="${prefix}IdentStatus" role="status" aria-live="polite" hidden></div>
          <div class="m15-form-full cad-cpf-existente" id="${prefix}CpfExistente" hidden></div>
          ${campo.fone}${campo.email}${campo.sexo}${campo.consent}`;
  }

  function renderCandidates(listEl, itens, onPick) {
    if (!itens.length) {
      listEl.innerHTML = '<p class="cad-picker-vazio">Nenhuma pessoa encontrada — confira o termo ou cadastre uma nova.</p>';
      listEl.hidden = false;
      return;
    }
    listEl.innerHTML = itens.map((p) => {
      const contatos = (p.contatos || []).map((c) => esc(c.tipo)).join(", ") || "sem contato";
      const nasc = p.data_nascimento ? " · nasc. " + fmtDate(p.data_nascimento) : "";
      return `<button type="button" class="cad-cand" data-pid="${esc(p.id)}">
        <strong>${esc(p.nome_completo)}</strong>
        <span>${esc(p.public_code)}${nasc} · ${contatos}</span>
      </button>`;
    }).join("");
    listEl.hidden = false;
    listEl.querySelectorAll(".cad-cand").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = itens.find((i) => i.id === btn.dataset.pid);
        if (p) onPick(p);
      });
    });
  }

  function wireMiniSearch(qEl, btnEl, listEl, onPick) {
    const run = () => {
      const q = qEl.value.trim();
      if (!q) { listEl.hidden = true; return; }
      listEl.innerHTML = '<p class="cad-picker-vazio">Buscando…</p>';
      listEl.hidden = false;
      api("/pessoas/busca", { method: "POST", body: JSON.stringify({ q, tamanho: 8 }) })
        .then((d) => renderCandidates(listEl, d.itens, onPick))
        .catch((err) => {
          listEl.innerHTML = `<p class="cad-picker-vazio">Erro na busca: ${esc(err.message || err)}</p>`;
        });
    };
    btnEl.addEventListener("click", run);
    qEl.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); run(); }
    });
  }

  /* M68 — desenha o estado do controlador de identificação assistida
   * (js/identificacao-assistida.js) e cuida do campo Nome.
   *
   * Regra do nome: só escrevemos nele se estiver vazio ou ainda com o valor
   * que NÓS escrevemos. O que o operador digitou nunca é apagado; editar o
   * nome confirmado é permitido e fica sinalizado. Nada é salvo aqui — quem
   * persiste continua sendo "Salvar atendimento". */
  function wireIdentificacao(root, prefix, novaBox, hooks) {
    const campo = (n) => root.querySelector(`[name="${prefix}_${n}"]`);
    const statusEl = root.querySelector("#" + prefix + "IdentStatus");
    const existenteEl = root.querySelector("#" + prefix + "CpfExistente");
    if (!statusEl || !existenteEl) return null;
    let autofill = null;   // último nome escrito pela consulta oficial

    function escreverNome(valor) {
      const el = campo("nome");
      if (!el) return;
      el.value = valor;
      // A prontidão NFS-e (M67) escuta "input" no formulário.
      el.dispatchEvent(new Event("input", { bubbles: true }));
    }

    function status(html, tom) {
      if (!html) {
        statusEl.hidden = true;
        statusEl.innerHTML = "";
        statusEl.removeAttribute("data-tom");
        return;
      }
      statusEl.hidden = false;
      statusEl.setAttribute("data-tom", tom);
      statusEl.innerHTML = html;
    }

    function atualizarAlterado() {
      const alt = statusEl.querySelector("[data-ident-alterado]");
      const nome = campo("nome");
      if (alt && nome) alt.hidden = !ctl.nomeAlterado(nome.value);
    }

    function desenharExistente(p) {
      existenteEl.hidden = false;
      existenteEl.innerHTML =
        `<div class="cad-cpf-existente-texto"><strong>Paciente já cadastrado</strong>` +
        `<span>${esc(p.public_code)} · ${esc(p.nome_completo)}` +
        `${p.data_nascimento ? " · nasc. " + fmtDate(p.data_nascimento) : ""}</span></div>` +
        `<button type="button" class="m15-btn cad-btn-mini" data-usar-existente>Usar este paciente</button>`;
      const btn = existenteEl.querySelector("[data-usar-existente]");
      btn.addEventListener("click", () => {
        btn.disabled = true;
        hooks.usarExistente(p).catch((err) => {
          btn.disabled = false;
          toast("Erro: " + (err.message || err), "erro");
        });
      });
      status("");
    }

    function desenhar(e) {
      // Saindo da confirmação: o nome que escrevemos era do par anterior.
      if (e.fase !== "confirmado" && autofill !== null) {
        const nome = campo("nome");
        if (nome && nome.value === autofill) escreverNome("");
        autofill = null;
      }
      if (e.fase === "existente") { desenharExistente(e.pessoa); return; }
      existenteEl.hidden = true;
      existenteEl.innerHTML = "";
      switch (e.fase) {
        case "vazio": case "digitando": case "pendente": case "cancelado":
          status("");
          return;
        case "verificando": case "consultando":
          status(`<span class="cad-ident-spinner" aria-hidden="true"></span>${esc(e.mensagem)}`, "progresso");
          return;
        case "aguardando_nascimento": case "nao_configurada":
          status(esc(e.mensagem), "info");
          return;
        case "cpf_invalido":
          status(esc(e.mensagem), "erro");
          return;
        case "confirmado": {
          const nome = campo("nome");
          const atual = nome ? nome.value.trim() : "";
          const preencher = !atual || atual === autofill;
          if (preencher) { escreverNome(e.nomeOficial); autofill = e.nomeOficial; }
          const sit = e.situacao && e.situacao.descricao
            ? `<span class="cad-ident-linha">Situação cadastral: ${esc(e.situacao.descricao)}</span>` : "";
          const social = e.nomeSocial
            ? `<span class="cad-ident-linha">Nome social no cadastro oficial: <strong>${esc(e.nomeSocial)}</strong> ` +
              `(informação separada — o nome civil acima não foi substituído)</span>` : "";
          const usar = preencher ? "" :
            `<span class="cad-ident-linha">Nome oficial: <strong>${esc(e.nomeOficial)}</strong> ` +
            `<button type="button" class="m15-btn m15-btn-sec cad-btn-mini" data-usar-oficial>Usar nome oficial</button></span>`;
          status(
            `<span class="cad-ident-ok">${esc(e.mensagem)}</span>${sit}${social}${usar}` +
            `<span class="cad-ident-linha cad-ident-alterado" data-ident-alterado hidden>` +
            `${esc(window.SoproIdentificacaoAssistida.MENSAGENS.nome_alterado)}</span>`,
            "ok");
          const btnUsar = statusEl.querySelector("[data-usar-oficial]");
          if (btnUsar) {
            btnUsar.addEventListener("click", () => {
              escreverNome(e.nomeOficial);
              autofill = e.nomeOficial;
              btnUsar.parentElement.remove();
              atualizarAlterado();
            });
          }
          atualizarAlterado();
          return;
        }
        default:
          // nao_confere, dados_recusados, protegido, indisponivel, erro_local:
          // aviso, nunca bloqueio — o cadastro manual segue livre.
          status(esc(e.mensagem), "aviso");
      }
    }

    const ctl = window.SoproIdentificacaoAssistida.criar({ api, aoEstado: desenhar });

    // Mesma técnica da prontidão NFS-e: o calendário grava a data sem
    // disparar evento, então lemos o par no fim da tarefa de qualquer evento
    // do formulário. O controlador ignora tudo que não mude o par.
    let pendente = false;
    function verificar() {
      if (pendente) return;
      pendente = true;
      setTimeout(() => {
        pendente = false;
        if (novaBox.hidden) return;
        const cpf = campo("cpf"), nasc = campo("nasc");
        if (cpf && nasc) ctl.atualizar(cpf.value, nasc.value);
      }, 0);
    }
    ["input", "change", "click", "focusout"].forEach((ev) => root.addEventListener(ev, verificar));
    const nomeEl = campo("nome");
    if (nomeEl) nomeEl.addEventListener("input", atualizarAlterado);

    return {
      cancelar: () => ctl.cancelar(),
      reset: () => {
        ctl.reset();
        autofill = null;
        existenteEl.hidden = true;
        existenteEl.innerHTML = "";
        status("");
      },
      comprovante: () => {
        const cpf = campo("cpf"), nasc = campo("nasc");
        return cpf && nasc ? ctl.comprovantePara(cpf.value, nasc.value) : null;
      },
      mostrarExistente: (p) => desenharExistente(p),
    };
  }

  function wirePersonPicker(root, prefix, opts) {
    opts = opts || {};
    const picker = {
      selected: null,          // pessoa existente escolhida
      dupConfirmado: false,    // humano confirmou criar apesar do aviso
      guardianSelected: null,
    };
    const q = root.querySelector("#" + prefix + "Q");
    const buscar = root.querySelector("#" + prefix + "Buscar");
    const resultados = root.querySelector("#" + prefix + "Resultados");
    const selecionada = root.querySelector("#" + prefix + "Selecionada");
    const novaBox = root.querySelector("#" + prefix + "NovaBox");
    // M68 — CPF → nascimento → nome oficial; só no fluxo que pediu.
    let ident = null;

    function notifyChange() {
      if (opts.onChange) opts.onChange();
    }

    // Cartão do paciente escolhido: contexto suficiente para confirmar que é
    // a pessoa certa, MAIS o que falta no cadastro dela. A pendência aparece
    // aqui, no instante da escolha — antes era descoberta semanas depois, na
    // emissão do laudo, por outra pessoa.
    function cartaoPessoa(p) {
      const nasc = p.data_nascimento ? fmtDate(p.data_nascimento) : "não informado";
      const fone = (p.contatos || []).find((c) => c.tipo === "whatsapp" || c.tipo === "telefone");
      const pend = p.cadastro_pendencias || [];
      const linhas = [
        `<span class="cad-cartao-linha">Nascimento: ${esc(nasc)}</span>`,
        `<span class="cad-cartao-linha">Contato: ${esc(fone ? fone.valor : "não informado")}</span>`,
        `<span class="cad-cartao-linha">CPF: ${esc(p.cpf_mascarado || "não informado")}</span>`,
      ].join("");
      const pendHtml = pend.length
        ? `<div class="cad-pendencias" id="${prefix}Pendencias">
             <strong>Falta no cadastro deste paciente:</strong>
             <ul>${pend.map((x) =>
               `<li>${esc(x.rotulo)}${x.bloqueia_laudo
                 ? ' <span class="cad-pend-bloqueia">pendência para o laudo</span>' : ""}
                 <span class="cad-pend-porque">${esc(x.por_que)}</span></li>`).join("")}</ul>
           </div>`
        : `<p class="cad-cartao-ok">Cadastro completo.</p>`;
      return `<div class="cad-cartao-pessoa">
        <div class="cad-cartao-topo">
          <span class="cad-chip-pessoa"><strong>${esc(p.nome_completo)}</strong> ${esc(p.public_code)}</span>
          ${m15().getUser() && m15().getUser().pode_editar_cadastro
            ? `<button type="button" class="m15-btn cad-btn-mini cad-editar-cadastro"
                id="${prefix}Editar">Editar cadastro</button>` : ""}
          <button type="button" class="m15-btn m15-btn-sec cad-btn-mini" id="${prefix}Trocar">Trocar paciente</button>
        </div>
        <div class="cad-cartao-dados">${linhas}</div>
        ${pendHtml}
        <div class="cad-corrigir-box" id="${prefix}CorrigirBox" hidden></div>
      </div>`;
    }

    function showSelected(p) {
      // Escolher alguém existente encerra qualquer consulta pendente.
      if (ident) ident.cancelar();
      picker.selected = p;
      if (novaBox) novaBox.hidden = true;
      resultados.hidden = true;
      selecionada.hidden = false;
      selecionada.innerHTML = cartaoPessoa(p);
      selecionada.querySelector("#" + prefix + "Trocar").addEventListener("click", () => {
        picker.selected = null;
        selecionada.hidden = true;
        if (novaBox) novaBox.hidden = false;
        if (ident) ident.reset();
        q.value = "";
        q.focus();
        notifyChange();
      });
      const editar = selecionada.querySelector("#" + prefix + "Editar");
      if (editar) {
        editar.addEventListener("click", () => abrirCorrecao(p));
      }
      state.dirty = true;
      if (opts.onSelect) opts.onSelect(p);
      notifyChange();
    }

    /* Edição administrativa do cadastro. IDs, CPF, status, observações,
     * exames, laudos e PDFs não aparecem no payload nem no formulário. */
    function abrirCorrecao(p) {
      const box = selecionada.querySelector("#" + prefix + "CorrigirBox");
      if (!box) return;
      if (!box.hidden) { box.hidden = true; box.innerHTML = ""; return; }
      const contatos = p.contatos || [];
      const fone = contatos.find((c) => c.ativo !== false && (c.tipo === "whatsapp" || c.tipo === "telefone"));
      const email = contatos.find((c) => c.ativo !== false && c.tipo === "email");
      const campos = [
        fld("Nome completo", inp(prefix + "_editNome", p.nome_completo,
          'required minlength="2" autocomplete="name"'), { span: 6, req: true }),
        fld("Telefone", inp(prefix + "_editFone", fone ? fone.valor : "",
          'type="tel" autocomplete="tel" placeholder="(21) 99999-9999"'), 3),
        fld("E-mail", inp(prefix + "_editEmail", email ? email.valor : "",
          'type="email" autocomplete="email"'), 3),
        fld("Data de nascimento", dateInp(prefix + "_editNasc", p.data_nascimento || ""), 3),
        fld("Sexo", sel(prefix + "_editSexo",
          [["", "não informado"], ["feminino", "feminino"], ["masculino", "masculino"],
           ["outro", "outro"]], p.sexo || ""), 3),
      ].join("");
      box.hidden = false;
      box.innerHTML = `<p class="cad-microcopy">Corrija somente os dados cadastrais.
        Laudos, PDFs assinados, autoria médica, exames e IDs permanecem intactos.</p>
        <div class="m15-form cad-subgrid">${campos}</div>
        <div class="cad-actions">
          <button type="button" class="m15-btn" id="${prefix}SalvarFix">Salvar alterações</button>
          <span class="cad-submit-status" id="${prefix}FixStatus" hidden></span>
        </div>`;
      const fixFone = box.querySelector(`[name="${prefix}_editFone"]`);
      if (fixFone) phoneField(fixFone);
      attachDates(box);
      wireAjuda(box);
      box.querySelector("#" + prefix + "SalvarFix").addEventListener("click", () => {
        salvarCorrecao(p, box);
      });
    }

    function salvarCorrecao(p, box) {
      const btn = box.querySelector("#" + prefix + "SalvarFix");
      const status = box.querySelector("#" + prefix + "FixStatus");
      const leia = (nome) => {
        const el = box.querySelector(`[name="${prefix}_${nome}"]`);
        return el ? (el.value || "").trim() : "";
      };
      const patch = {
        nome_completo: leia("editNome"),
        telefone: leia("editFone") || null,
        email: leia("editEmail") || null,
        data_nascimento: leia("editNasc") || null,
        sexo: leia("editSexo") || null,
      };
      if (!patch.nome_completo) { toast("Informe o nome completo.", "erro"); return; }
      btn.disabled = true;
      status.hidden = false;
      status.className = "cad-submit-status";
      status.textContent = "Salvando…";
      api("/pessoas/" + encodeURIComponent(p.id) + "/cadastro", {
        method: "PATCH", body: JSON.stringify(patch),
      })
        .then((atualizada) => {
          showSelected(atualizada);
          toast("Cadastro atualizado.");
        })
        .catch((err) => {
          btn.disabled = false;
          status.hidden = false;
          status.className = "cad-submit-status cad-erro";
          status.textContent = "Erro: " + (err.message || err);
        });
    }

    wireMiniSearch(q, buscar, resultados, showSelected);

    // Deep-link contextual (M19): o CRM abre a Central já com o paciente no
    // campo de busca. Só o código público viaja — nunca nome nem telefone.
    const preCodigo = (state.prefill || {}).person_codigo;
    if (preCodigo && q && buscar) {
      q.value = preCodigo;
      buscar.click();
    }

    // O HTML decide: só o formulário montado com { identificacao: true } tem
    // o bloco de status, e só ele ganha a consulta.
    if (novaBox && window.SoproIdentificacaoAssistida &&
        root.querySelector("#" + prefix + "IdentStatus")) {
      ident = wireIdentificacao(root, prefix, novaBox, {
        usarExistente: (p) => api("/pessoas/" + encodeURIComponent(p.id)).then(showSelected),
      });
    }

    if (novaBox) {
      const fone = root.querySelector(`[name="${prefix}_fone"]`);
      if (fone) phoneField(fone);
      const cpf = root.querySelector(`[name="${prefix}_cpf"]`);
      if (cpf) cpfMask(cpf);
      const gfone = root.querySelector(`[name="${prefix}_gfone"]`);
      if (gfone) phoneField(gfone);
      // menor de idade → revela o bloco de responsável
      const nasc = root.querySelector(`[name="${prefix}_nasc"]`);
      const gBox = root.querySelector("#" + prefix + "GuardianBox");
      if (nasc && gBox) {
        nasc.addEventListener("change", () => {
          const anos = idade(nasc.value);
          gBox.hidden = !(anos != null && anos < 18);
        });
      }
      const gq = root.querySelector("#" + prefix + "GQ");
      const gbuscar = root.querySelector("#" + prefix + "GBuscar");
      const gres = root.querySelector("#" + prefix + "GResultados");
      const gsel = root.querySelector("#" + prefix + "GSelecionada");
      if (gq && gbuscar) {
        wireMiniSearch(gq, gbuscar, gres, (p) => {
          picker.guardianSelected = p;
          gres.hidden = true;
          gsel.hidden = false;
          gsel.innerHTML = `<span class="cad-chip-pessoa"><strong>${esc(p.nome_completo)}</strong> ${esc(p.public_code)}</span>`;
        });
      }
    }

    // Volta o seletor ao estado inicial após um envio bem-sucedido. O estado
    // inicial agora é "formulário de paciente novo visível", que é o mesmo do
    // primeiro carregamento — sem isto o segundo cadastro na mesma aba
    // começaria num estado diferente do primeiro.
    picker.resetState = function () {
      picker.selected = null;
      picker.dupConfirmado = false;
      picker.guardianSelected = null;
      if (novaBox) novaBox.hidden = false;
      if (selecionada) { selecionada.hidden = true; selecionada.innerHTML = ""; }
      if (resultados) resultados.hidden = true;
      if (q) q.value = "";
      const dupAviso = root.querySelector("#" + prefix + "DupAviso");
      if (dupAviso) dupAviso.hidden = true;
      const gBox = root.querySelector("#" + prefix + "GuardianBox");
      if (gBox) gBox.hidden = true;
      const cpfEl = root.querySelector(`[name="${prefix}_cpf"]`);
      if (cpfEl) cpfMostrarErro(cpfEl, false);
      if (ident) ident.reset();
    };

    /* 409 cpf_ja_cadastrado do servidor (corrida, ou consulta que não chegou
     * a rodar): mostra o MESMO aviso de "Paciente já cadastrado". */
    picker.mostrarCpfExistente = function (pessoa) {
      if (ident && pessoa) ident.mostrarExistente(pessoa);
    };

    picker.selecionada = function () { return picker.selected; };
    picker.selectExisting = showSelected;

    picker.confirmouDuplicado = function () { return picker.dupConfirmado; };

    /* Dados do paciente novo, SEM persistir nada.
     *
     * Existe para o fluxo atômico: quem envia é `POST /atendimentos/
     * novo-paciente`, que cria pessoa e atendimento na mesma transação. O
     * navegador não cria mais a pessoa por conta própria e depois torce para
     * o atendimento dar certo. */
    picker.dadosNovaPessoa = function () {
      if (!novaBox) throw new Error("Formulário de paciente novo indisponível.");
      const leia = (nome) => {
        const el = root.querySelector(`[name="${prefix}_${nome}"]`);
        return el ? (el.value || "").trim() : "";
      };
      const nome = leia("nome");
      if (nome.length < 2) {
        throw new Error("Informe o nome completo do paciente, ou busque um paciente já cadastrado.");
      }
      const fone = leia("fone");
      const email = leia("email");
      const payload = { nome_completo: nome, contatos: [] };
      if (fone) payload.contatos.push({ tipo: "whatsapp", valor: fone, principal: true });
      if (email) payload.contatos.push({ tipo: "email", valor: email, principal: !fone });
      setIf(payload, "data_nascimento", leia("nasc"));
      /* CPF: a tela mostra 097.445.907-73, a API recebe 09744590773.
       * `people.cpf` é String(11) com CHECK de comprimento; a máscara é
       * apresentação e morre aqui. Incompleto trava o envio com a MESMA
       * frase do blur, em vez de deixar o 422 do servidor explicar depois. */
      const cpfEl = root.querySelector(`[name="${prefix}_cpf"]`);
      if (cpfEl && !cpfValidarCampo(cpfEl)) {
        cpfEl.focus();
        throw new Error(CPF_ERRO_INCOMPLETO);
      }
      setIf(payload, "cpf", cpfDigitos(leia("cpf")));
      setIf(payload, "sexo", leia("sexo"));
      setIf(payload, "consentimento_whatsapp", leia("consent"));
      // Comprovante opaco da confirmação oficial (vale só para o par na tela):
      // o servidor registra "confirmado" ou "nome alterado", sem PII.
      if (ident) setIf(payload, "identificacao_oficial", ident.comprovante() || "");
      return payload;
    };

    // Mostra os candidatos a duplicado devolvidos pelo servidor e registra a
    // decisão humana. Fusão automática continua não existindo.
    picker.mostrarDuplicados = function (candidatos) {
      const dupAviso = root.querySelector("#" + prefix + "DupAviso");
      if (!dupAviso) return;
      dupAviso.hidden = false;
      dupAviso.innerHTML =
        `<strong>Possível duplicado (${candidatos.length}):</strong> já existe cadastro ` +
        `com o mesmo nome e data de nascimento. Escolha um existente abaixo ou confirme a criação.` +
        candidatos.map((c) =>
          `<button type="button" class="cad-cand" data-dup="${esc(c.id)}">
             <strong>${esc(c.nome_completo)}</strong>
             <span>${esc(c.public_code)}${c.data_nascimento ? " · nasc. " + fmtDate(c.data_nascimento) : ""}</span>
           </button>`).join("") +
        `<button type="button" class="m15-btn m15-btn-sec" data-dup-confirmar>Criar mesmo assim</button>`;
      dupAviso.querySelectorAll("[data-dup]").forEach((btn) => {
        btn.addEventListener("click", () => {
          api("/pessoas/" + btn.dataset.dup).then((p) => {
            dupAviso.hidden = true;
            showSelected(p);
          }).catch((e) => toast("Erro: " + e.message, "erro"));
        });
      });
      dupAviso.querySelector("[data-dup-confirmar]").addEventListener("click", () => {
        picker.dupConfirmado = true;
        dupAviso.hidden = true;
        toast("Confirmação registrada — envie o formulário novamente para criar.");
      });
    };

    // Resolve a seleção em UMA pessoa PERSISTIDA (cria quando é nova).
    // Continua sendo o caminho do Lead, que não tem operação combinada.
    picker.resolve = function () {
      if (picker.selected) return Promise.resolve(picker.selected);
      let payload;
      try {
        payload = picker.dadosNovaPessoa();
      } catch (err) {
        return Promise.reject(err);
      }
      const nome = payload.nome_completo;
      const fone = root.querySelector(`[name="${prefix}_fone"]`).value.trim();
      const nasc = root.querySelector(`[name="${prefix}_nasc"]`).value.trim();

      const dupAviso = root.querySelector("#" + prefix + "DupAviso");
      const preCheck = picker.dupConfirmado
        ? Promise.resolve({ total: 0, bloqueia: false, candidatos: [] })
        : api("/pessoas/verificar-duplicados", {
            method: "POST",
            body: JSON.stringify({
              nome_completo: nome,
              telefones: fone ? [fone] : [],
              // Nascimento distingue "duplicado forte" de telefone compartilhado.
              data_nascimento: nasc || undefined,
            }),
          });

      return preCheck.then((dup) => {
        // Telefone igual sozinho (responsável compartilhado entre filhos) NÃO
        // bloqueia: só candidato forte (mesmo nome + nascimento) exige decisão.
        if (dup.bloqueia) {
          dupAviso.hidden = false;
          const fortes = dup.candidatos.filter((c) => c.forte);
          dupAviso.innerHTML =
            `<strong>Possível duplicado (${fortes.length}):</strong> já existe cadastro com o mesmo ` +
            `nome e data de nascimento. Escolha um existente abaixo ou confirme a criação.` +
            fortes.map((c) =>
              `<button type="button" class="cad-cand" data-dup="${esc(c.id)}">
                 <strong>${esc(c.nome_completo)}</strong>
                 <span>${esc(c.public_code)}${c.data_nascimento ? " · nasc. " + fmtDate(c.data_nascimento) : ""}</span>
               </button>`).join("") +
            `<button type="button" class="m15-btn m15-btn-sec" data-dup-confirmar>Criar mesmo assim</button>`;
          dupAviso.querySelectorAll("[data-dup]").forEach((btn) => {
            btn.addEventListener("click", () => {
              api("/pessoas/" + btn.dataset.dup).then((p) => {
                dupAviso.hidden = true;
                showSelected(p);
              }).catch((e) => toast("Erro: " + e.message, "erro"));
            });
          });
          dupAviso.querySelector("[data-dup-confirmar]").addEventListener("click", () => {
            picker.dupConfirmado = true;
            dupAviso.hidden = true;
            toast("Confirmação registrada — envie o formulário novamente para criar.");
          });
          throw new Error("Possível duplicado — escolha uma pessoa existente ou confirme a criação.");
        }
        // Aviso informativo (telefone compartilhado): mostra, mas segue criando.
        if (dup.total > 0) {
          const avisos = dup.candidatos
            .map((c) => c.aviso).filter((a, i, arr) => a && arr.indexOf(a) === i);
          dupAviso.hidden = false;
          dupAviso.innerHTML =
            `<strong>Aviso:</strong> ` +
            esc(avisos[0] || "Este telefone já está vinculado a outro paciente. Se for o telefone do responsável, você pode continuar.");
        }
        return api("/pessoas", { method: "POST", body: JSON.stringify(payload) })
          .then((pessoa) => criarResponsavelSePreciso(root, prefix, picker, pessoa, nasc)
            .then(() => pessoa));
      });
    };

    return picker;
  }

  // Menor de idade: cria/associa o responsável e o vínculo legal na sequência.
  function criarResponsavelSePreciso(root, prefix, picker, pessoa, nasc) {
    const anos = idade(nasc);
    if (anos == null || anos >= 18) return Promise.resolve();
    const rel = root.querySelector(`[name="${prefix}_grel"]`).value || "mother";
    const vincular = (guardianId) =>
      api(`/pessoas/${pessoa.id}/responsaveis`, {
        method: "POST",
        body: JSON.stringify({
          guardian_person_id: guardianId,
          relationship_type: rel,
          is_legal_guardian: true,
          active: true,
        }),
      });
    if (picker.guardianSelected) return vincular(picker.guardianSelected.id);
    const gnome = root.querySelector(`[name="${prefix}_gnome"]`).value.trim();
    const gfone = root.querySelector(`[name="${prefix}_gfone"]`).value.trim();
    if (!gnome) {
      toast("Paciente menor sem responsável informado — cadastro criado; associe o responsável depois na aba Pessoas.", "erro");
      return Promise.resolve();
    }
    const payload = { nome_completo: gnome, contatos: [] };
    if (gfone) payload.contatos.push({ tipo: "whatsapp", valor: gfone, principal: true });
    return api("/pessoas", { method: "POST", body: JSON.stringify(payload) })
      .then((g) => vincular(g.id));
  }

  // -------------------------------------------------------------- estrutura

  function sectionEl() { return document.getElementById(SECTION_ID); }
  function rootEl() { return document.getElementById(ROOT_ID); }

  function ensureStyles() {
    [["m15css", "css/m15.css"], ["cadcss", "css/central.css"]].forEach(([id, href]) => {
      if (!document.getElementById(id) &&
          !document.querySelector(`link[href^="${href}"]`)) {
        const link = document.createElement("link");
        link.id = id;
        link.rel = "stylesheet";
        link.href = href + "?v=2026102801";
        document.head.appendChild(link);
      }
    });
  }

  function visibleTabs() {
    const cli = m15();
    return TABS.filter((t) => cli && cli.can(t[2]));
  }

  function render() {
    const root = rootEl();
    if (!root) return;
    ensureStyles();
    const cli = m15();

    if (!cli) {
      root.innerHTML = '<div class="m15-aviso">Núcleo M15 indisponível nesta página — a Central de Cadastros depende da API nativa.</div>';
      return;
    }
    const access = cli.access();
    if (!access.secure) {
      root.innerHTML = '<div class="m15-block" role="alert"><strong>Acesso HTTP inseguro — Central bloqueada.</strong> Abra o endereço HTTPS privado do painel para operar.</div>';
      return;
    }
    if (!cli.hasToken()) {
      renderLogin(root);
      return;
    }

    const tabs = visibleTabs();
    if (!tabs.some((t) => t[0] === state.tab)) state.tab = tabs[0] ? tabs[0][0] : "atendimento";
    const user = cli.getUser();
    root.innerHTML = `
      <div class="cad-header">
        <div class="cad-header-info">
          <span class="cad-header-fonte">Fonte oficial: API M15 · PostgreSQL</span>
          ${user ? `<span class="cad-header-user">${esc(user.nome)} · ${esc((user.papeis || []).join(", "))}</span>` : ""}
        </div>
        <div class="m15-tabs cad-tabs" role="tablist">
          ${tabs.map((t) => `<button role="tab" aria-selected="${t[0] === state.tab}" class="m15-tab${t[0] === state.tab ? " active" : ""}" data-cad-tab="${t[0]}">${esc(t[1])}</button>`).join("")}
        </div>
      </div>
      <div id="cadBody"><div class="m15-empty">Carregando…</div></div>`;

    root.querySelectorAll("[data-cad-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.dataset.cadTab === state.tab) return;
        if (state.dirty && !window.confirm("Há alterações não salvas neste formulário. Trocar de aba mesmo assim?")) return;
        state.dirty = false;
        state.prefill = null;
        state.tab = btn.dataset.cadTab;
        render();
      });
    });

    const loader = LOADERS[state.tab] || LOADERS.atendimento;
    loader(document.getElementById("cadBody"))
      .then(() => attachDates(root))
      .catch((err) => {
        document.getElementById("cadBody").innerHTML =
          `<div class="m15-erro">Erro: ${esc(err.message || err)}${err && err.status === 401 ? " Entre novamente." : ""}</div>`;
      });
  }

  function renderLogin(root) {
    root.innerHTML = `
      <div class="m15-panel cad-login">
        <h3>Entrar para cadastrar</h3>
        <p class="m15-muted">A Central usa a mesma sessão segura do Núcleo M15 — token apenas em memória.</p>
        <div class="m15-login-grid">
          <label class="m15-field"><span class="m15-field-label">E-mail</span>
            <input type="email" id="cadEmail" placeholder="voce@soprolife.com.br" autocomplete="off"></label>
          <label class="m15-field"><span class="m15-field-label">Senha</span>
            <input type="password" id="cadSenha" placeholder="••••••••••" autocomplete="off"></label>
          <button class="m15-btn" id="cadEntrar">Entrar</button>
        </div>
        <details class="m15-login-alt">
          <summary>Entrar com token da CLI (avançado)</summary>
          <div class="m15-login-grid">
            <label class="m15-field"><span class="m15-field-label">Token da API</span>
              <input type="password" id="cadToken" autocomplete="off"></label>
            <button class="m15-btn m15-btn-sec" id="cadTokenSave">Usar token</button>
          </div>
        </details>
      </div>`;
    const doLogin = () => {
      const email = root.querySelector("#cadEmail").value.trim();
      const senha = root.querySelector("#cadSenha").value;
      if (!email || !senha) { toast("Informe e-mail e senha.", "erro"); return; }
      const btn = root.querySelector("#cadEntrar");
      btn.disabled = true;
      m15().login(email, senha).catch((err) => {
        btn.disabled = false;
        toast("Erro no login: " + (err.message || err), "erro");
      });
    };
    root.querySelector("#cadEntrar").addEventListener("click", doLogin);
    root.querySelector("#cadSenha").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") doLogin();
    });
    root.querySelector("#cadTokenSave").addEventListener("click", () => {
      const t = root.querySelector("#cadToken");
      const token = t.value.trim();
      t.value = "";
      if (!token) { toast("Cole um token primeiro.", "erro"); return; }
      m15().useToken(token);
    });
  }

  // --------------------------------------------------------------- recentes

  function recentsPanel(title, subtitle) {
    return `<div class="m15-panel cad-recentes"><div class="cad-recentes-head">
      <h3>${esc(title)}</h3><span class="m15-muted">${esc(subtitle)}</span></div>
      <div class="cad-recentes-body"><div class="m15-empty">Carregando…</div></div></div>`;
  }

  function fillRecents(container, headers, rows, emptyMsg) {
    const bodyEl = container.querySelector(".cad-recentes-body");
    if (!rows.length) {
      bodyEl.innerHTML = `<div class="m15-empty">${esc(emptyMsg)}</div>`;
      return;
    }
    bodyEl.innerHTML = `<div class="m15-table-wrap"><table class="m15-table"><thead><tr>` +
      headers.map((h) => `<th>${esc(h)}</th>`).join("") + "</tr></thead><tbody>" +
      rows.map((r) => "<tr>" + r.map((c) => `<td>${c}</td>`).join("") + "</tr>").join("") +
      "</tbody></table></div>";
  }

  function pill(v) {
    const key = String(v || "").replace(/\s+/g, "_");
    return `<span class="m15-pill ${esc(key)}">${esc(v || "—")}</span>`;
  }

  // Status de espirometria SEMPRE pelo formatador único (M20).
  function statusExame(v) {
    return window.SoproStatus ? window.SoproStatus.espirometria(v) : v;
  }

  function pillExame(v) {
    return pill(statusExame(v));
  }

  // ------------------------------------------------------------------- abas

  const LOADERS = {};

  // Contato prospectivo compacto; seletor e criação atômica já usados na Central.
  LOADERS.contato = async function (bodyEl) {
    const cfg = await api("/funil/config");
    const choices = obj => Object.entries(obj);
    bodyEl.innerHTML = `<div class="m15-panel"><h3>Novo contato</h3>
      <p>Origem é como conheceu a SoproLife. Canal é por onde entrou em contato.</p>
      <form class="m15-form" id="cadContato">
        <div class="m15-form-full">${personPickerHtml("cadContactP")}</div>
        ${fld("Origem", sel("origem_aquisicao", choices(cfg.origens), "nao_informado"), 6)}
        ${fld("Canal", sel("canal_entrada", choices(cfg.canais), "nao_informado"), 6)}
        ${fld("Unidade desejada", sel("unidade_pretendida", choices(cfg.unidades), "nao_definido"), 6)}
        ${fld("Serviço", sel("servico_interesse", choices(cfg.servicos), "espirometria"), 6)}
        <details class="m15-form-full"><summary>Parceria / corrigir horário inicial</summary>
          ${fld("Unidade parceira (opcional)", sel("partner_unit_id", [["", "Não se aplica"], ...cfg.unidades_parceiras.map(u=>[u.id,u.nome])], ""), 12)}
          ${m15().can("gestor") ? fld("Primeiro contato (Brasília; vazio = agora)", '<input type="datetime-local" name="primeiro_contato_em">', 12) : ""}
        </details>${submitBtn("Registrar contato")}
      </form></div>`;
    const form=bodyEl.querySelector("form"); markDirtyOn(form);
    const picker=wirePersonPicker(form,"cadContactP");
    if (state.prefill?.person_id) api("/pessoas/"+encodeURIComponent(state.prefill.person_id)).then(p=>picker.selectExisting(p));
    const key=m15().idemKey();
    wireSubmit(form,async()=>{
      const payload={idempotency_key:key};
      ["origem_aquisicao","canal_entrada","unidade_pretendida","servico_interesse"].forEach(k=>payload[k]=val(form,k));
      const unit=cfg.unidades_parceiras.find(u=>u.id===val(form,"partner_unit_id"));
      if(unit){ payload.partner_id=unit.partner_id; payload.partner_unit_id=unit.id; }
      const first=val(form,"primeiro_contato_em"); if(first) payload.primeiro_contato_em=new Date(first+"-03:00").toISOString();
      const existing=picker.selecionada();
      if(existing) payload.person_id=existing.id;
      else {payload.pessoa=picker.dadosNovaPessoa(); payload.confirmar_duplicado=picker.confirmouDuplicado();}
      try {return await api("/funil/contatos",{method:"POST",body:JSON.stringify(payload)});}
      catch(err){if(err?.detalhe?.candidatos) picker.mostrarDuplicados(err.detalhe.candidatos); if(err?.code==="cpf_ja_cadastrado")picker.mostrarCpfExistente(err.detalhe.pessoa); throw err;}
    },lead=>{state.dirty=false; bodyEl.innerHTML=`<div class="m15-panel"><h3>Contato ${esc(lead.public_code)} registrado</h3><p>Primeiro contato registrado. Acompanhe resposta, agendamento e exame no Funil Comercial.</p><button type="button" id="goFunnel">Abrir funil</button><button type="button" id="anotherContact">+ Novo contato</button></div>`;
      bodyEl.querySelector("#goFunnel").onclick=()=>document.querySelector('.nav-item[data-section="leads"]').click();
      bodyEl.querySelector("#anotherContact").onclick=()=>open("contato");});
  };

  // ------------------------------------------------------------------- LEAD

  LOADERS.lead = function (bodyEl) {
    bodyEl.innerHTML = `
      <div class="m15-panel">
        <h3>Novo lead</h3>
        <p class="cad-microcopy">Interessado ANTES do primeiro atendimento. O lead não vira paciente automaticamente — a conversão é uma decisão explícita depois.</p>
        <form class="m15-form" id="cadFormLead" novalidate>
          <div class="m15-form-full">${personPickerHtml("cadLeadP")}</div>
          ${fld("Serviço de interesse", sel("servico_interesse",
            [["", "—"], ["espirometria", "Espirometria"], ["consulta", "Consulta"],
             ["ambos", "Ambos"], ["outro", "Outro"]], "espirometria"), 3)}
          ${fld("Origem do lead", inp("origem", "", 'list="cadOrigens" placeholder="ex.: Google"'), 3)}
          ${fld("Canal de entrada", sel("canal_entrada",
            [["", "—"], "whatsapp", "telefone", "site", "presencial", "outro"], "whatsapp"), 3)}
          ${fld("Etapa atual", sel("etapa", LEAD_ETAPAS, "novo"), 3)}
          ${fld("Responsável", inp("responsavel", "Adeildo", 'list="cadResp"'), 3)}
          ${fld("1º contato", dateInp("data_primeiro_contato", "", { parcial: true }), { span: 3, help: HELP_PARCIAL })}
          ${fld("Próxima ação", inp("proxima_acao", "", 'placeholder="ex.: enviar preparo do exame"'), 3)}
          ${fld("Data da próxima ação", dateInp("data_retomada_manual", ""), 3)}
          ${fld("Observações", inp("observacao", ""), 12)}
          ${submitBtn("Salvar lead")}
        </form>
        ${datalist("cadOrigens", ORIGENS)}${datalist("cadResp", RESPONSAVEIS)}
      </div>
      ${recentsPanel("Leads recentes", "Funil CRM — aparecem aqui na hora")}`;

    const form = bodyEl.querySelector("#cadFormLead");
    markDirtyOn(form);
    const picker = wirePersonPicker(form, "cadLeadP");
    wireSubmit(form, () =>
      picker.resolve().then((p) => {
        const payload = { person_id: p.id, etapa: val(form, "etapa") };
        setIf(payload, "servico_interesse", val(form, "servico_interesse"));
        setIf(payload, "origem", val(form, "origem"));
        setIf(payload, "canal_entrada", val(form, "canal_entrada"));
        setIf(payload, "responsavel", val(form, "responsavel"));
        setIf(payload, "data_primeiro_contato", val(form, "data_primeiro_contato"));
        setIf(payload, "data_retomada_manual", val(form, "data_retomada_manual"));
        const acao = val(form, "proxima_acao");
        const obs = val(form, "observacao");
        const nota = [acao ? "Próxima ação: " + acao : "", obs].filter(Boolean).join(" · ");
        setIf(payload, "observacao", nota);
        return api("/leads", { method: "POST", body: JSON.stringify(payload) })
          .then((lead) => ({ lead, pessoa: p }));
      }),
    ({ lead, pessoa }) => {
      successBanner(bodyEl, `<strong>Lead ${esc(lead.public_code)} criado</strong> para ${esc(pessoa.nome_completo)} (${esc(pessoa.public_code)}). Já está no funil do CRM abaixo e na aba Leads do núcleo.`);
      form.reset();
      picker.resetState();
      loadLeadRecents(bodyEl);
    });
    return loadLeadRecents(bodyEl);
  };

  function loadLeadRecents(bodyEl) {
    const panel = bodyEl.querySelector(".cad-recentes");
    return api("/leads?tamanho=8").then((d) =>
      fillRecents(panel, ["Código", "Etapa", "Origem", "1º contato", "Retomada"],
        d.itens.map((l) => [
          `<strong>${esc(l.public_code)}</strong>`, pill(l.etapa), esc(l.origem || "—"),
          fmtDate(l.data_primeiro_contato), fmtDate(l.data_retomada_manual),
        ]),
        "Nenhum lead ainda."));
  }

  // ------------------------------------------------------- NOVO ATENDIMENTO

  /* Fluxo canônico ÚNICO (M20). Passo 1: paciente (existente ou novo).
   * Passo 2: tipo do atendimento. Passo 3: os dados que o tipo exige.
   *
   * O paciente permanece entidade estável: a origem (SoproLife/Pastore)
   * pertence ao ATENDIMENTO, nunca à identidade da pessoa. O mesmo paciente
   * pode ter origens diferentes ao longo do tempo sem virar dois cadastros.
   *
   * "Cadastrar somente paciente" é ação SECUNDÁRIA daqui — não é aba. */

  /* Catálogo do fluxo (M25.26): modalidades, rótulo/sugestões de local e o
   * valor de tabela. Vem do servidor para não existir uma segunda lista aqui
   * que um dia discorde da que o backend valida — e para o preço não virar
   * número mágico espalhado por arquivos de tela.
   *
   * Falha de rede não derruba o formulário: sem catálogo o operador ainda
   * cadastra, apenas sem sugestão de modalidade/valor. O que NÃO acontece é
   * o navegador inventar uma lista de reserva. */
  function resolveConfigAtendimento() {
    return api("/atendimentos/configuracao").catch(() => ({}));
  }

  // M32 — fonte única do backend (services/nfse_national/service_location.py
  // via /espirometrias/municipios-atendimento). Nunca uma segunda lista de
  // municípios aqui: se a fundação fiscal aceitar outro, ele aparece sozinho.
  function resolveMunicipiosAtendimento() {
    return api("/espirometrias/municipios-atendimento").catch(() => []);
  }

  function resolvePastore() {
    // O backend aplica a resolução canônica fail-closed e devolve somente
    // unidades ativas da Pastore; o navegador não tenta adivinhar por nome.
    return api("/pastore/configuracao-atendimento")
      .then((d) => ({
        partner: d.partner,
        unidades: d.unidades || [],
        modalidade: d.modalidade,
        origem: d.origem,
      }))
      .catch((err) => ({ erro: err.message || String(err) }));
  }

  function pastoreReadonly(label, value, span) {
    return `<div class="m15-field m15-span-${span || 4} cad-readonly-field">
      <span class="m15-field-label">${esc(label)}</span>
      <output>${esc(value || "—")}</output>
    </div>`;
  }

  function blocoEspirometriaConteudoHtml(pastore, ehPastore, cfg, municipios) {
    // M67 — selo NFS-e só na variante SoproLife: Pastore não gera NFS-e por
    // exame, então os mesmos campos lá não carregam requisito fiscal.
    const nfse = !ehPastore;
    const iniciais = cfg && cfg.espirometria_soprolife
      ? cfg.espirometria_soprolife.valores_iniciais || {} : {};
    const municipioInicial = (municipios || []).find(
      (m) => m.codigo === iniciais.municipio_atendimento_ibge);
    const commonStart = `
      <h4 class="cad-bloco-titulo">Espirometria</h4>
      ${ehPastore ? '<div class="cad-pastore-aviso" id="cadAtPastoreAviso"></div>' : ""}
      <div class="m15-form cad-subgrid">
        ${fld("Data do exame", dateInp("esp_data", "", { parcial: true }),
          { span: 3, help: HELP_PARCIAL, req: true, nfse })}
        ${fld("Status", sel("esp_status",
          (window.SoproStatus
            ? window.SoproStatus.opcoesEspirometria(STATUS_EXAME)
            : STATUS_EXAME), "Realizado"), { span: 3, nfse })}
        ${fld("Broncodilatador", sel("esp_bd",
          [["", "não informado"], ["false", "sem broncodilatador"],
           ["true", "com broncodilatador"]], typeof iniciais.broncodilatador === "boolean" ? String(iniciais.broncodilatador) : ""), { span: 3, nfse })}
        ${fld("Equipamento / fonte", sel("esp_equipamento",
          [["", "não informado"],
           ["MIR_SPIROBANK_SMART_II", "MIR Spirobank Smart II"],
           ["KOKO", "KoKo"],
           ["OUTRO", "Outro"]], ""),
          { span: 3, help: "Aparelho em que a manobra foi registrada. Só o MIR Spirobank Smart II " +
            "faz o laudo imprimir a observação técnica sobre o FET. Em branco = não informado." })}
        ${fld("Posição de realização", sel("esp_posicao",
          [["", "não informada"], ["sentada", "Sentada"],
           ["decubito_dorsal", "Deitada — decúbito dorsal"], ["em_pe", "Em pé"],
           ["outra", "Outra"]], ""),
          { span: 3, help: "Distingue exames do mesmo dia (ex.: sentada e deitada). Sai no laudo quando informada." })}
        ${fld("Cobrança", sel("esp_cobranca",
          [["faturavel", "exame faturável"], ["reteste", "reteste sem cobrança"]], "faturavel"),
          { span: 3, help: "Pré e pós-BD do mesmo exame são UM exame (use Broncodilatador). " +
            "Reteste de controle não gera receita nem repasse." })}
        ${fld("Identificador no equipamento", inp("esp_identificador", "", 'maxlength="40" autocomplete="off"'),
          { span: 3, help: "Como o paciente foi registrado no MIR (ex.: CPF com traço extra). " +
            "Preservado; não altera o CPF do cadastro." })}
        <div class="m15-field m15-span-3"><label class="cad-check"><input type="checkbox" name="esp_confirmar_vinculo" value="1"> Confirmo que o identificador do equipamento é deste paciente</label></div>
        <div class="m15-field m15-span-3"><label class="cad-check"><input type="checkbox" name="esp_manter_paciente" value="1"> Depois de salvar, lançar outro exame deste paciente na mesma data</label></div>
        ${fld("Município onde o exame foi realizado", sel("esp_municipio",
          [["", "não informado"]].concat((municipios || []).map((m) => [m.codigo, m.rotulo])), municipioInicial ? municipioInicial.codigo : ""),
          { span: 4, nfse, help: "Confira a cidade onde o exame foi realizado. A sugestão inicial é editável; " +
            "troque o município quando o atendimento ocorrer em outra cidade." })}`;
    const commonEnd = `
        ${fld("Técnico / responsável", inp("esp_responsavel", "Adeildo", 'list="cadResp"'), 4)}
        ${fld("Próximo acompanhamento", dateInp("esp_followup", ""),
          { span: 4, help: "Sugestão: seis meses depois, na primeira segunda-feira. Você pode alterar." })}
        ${fld("Médico solicitante (opcional)", inp("esp_solicitante_nome", "", 'maxlength="120"'),
          { span: 4, help: "Aparece no laudo somente quando preenchido." })}
        ${fld("CRM do solicitante", inp("esp_solicitante_crm", "", 'maxlength="20"'), 4)}
        ${fld("Observações do exame", inp("esp_observacao", ""), 12)}
      </div>`;

    if (!ehPastore) {
      /* M25.26 — modalidade e local pararam de ser duas listas concorrentes.
       *
       * O catálogo vem do servidor (`GET /atendimentos/configuracao`): as
       * modalidades oferecidas, o rótulo do local para cada uma e o valor de
       * tabela. Nada disso é constante escrita aqui — inclusive o R$ 220,00,
       * que antes só existia como placeholder e agora nasce preenchido e
       * editável, vindo de `M15_ESPIROMETRIA_SOPROLIFE_VALOR_PADRAO`.
       *
       * Clínica parceira preenche a unidade pela parceria configurada. */
      const cfgEsp = (cfg && cfg.espirometria_soprolife) || {};
      const modalidades = cfgEsp.modalidades || [];
      const indisponiveis = cfgEsp.modalidades_indisponiveis || [];
      const valorPadrao = cfgEsp.valor_padrao
        ? String(cfgEsp.valor_padrao).replace(".", ",") : "";
      const ajudaModalidade =
        "A natureza do atendimento — onde o exame foi feito, em termos de tipo. " +
        "Decide o local que o laudo imprime." +
        (indisponiveis.length
          ? " " + indisponiveis.map((m) => m.motivo).join(" ")
          : "");
      return commonStart + `
        ${fld("Modalidade", sel("esp_modalidade",
          [["", "selecione…"]].concat(modalidades.map((m) => [m.valor, m.rotulo])),
          modalidades.some((m) => m.valor === iniciais.modalidade) ? iniciais.modalidade : ""),
          { span: 4, nfse, ajuda: ajudaModalidade })}
        ${fld("Escolha rápida do local", sel("esp_local_opcao", [["", "selecione um local…"]], ""),
          { span: 4, help: "Locais já usados pela SoproLife. Escolha Outro para escrever livremente." })}
        ${fld("Local do atendimento", inp("esp_local", "", 'list="cadLocais" placeholder="escolha um local ou escreva manualmente"'),
          { span: 4, help: "Nome do lugar, editável. Este texto não determina o município fiscal." })}
        ${fld("Origem", inp("esp_origem", iniciais.origem || "", 'list="cadOrigens"'),
          { span: 4, ajuda: "Origem operacional deste atendimento. Nas clínicas, preenchida pela parceria; a aquisição comercial pertence ao Funil." })}
        ${fld("Parceria comercial", sel("esp_parceria_comercial", [["", "Sem partilha"]].concat(
          [...new Map((cfgEsp.parcerias_comerciais || []).map(p => [p.codigo, p.rotulo])).entries()]), ""),
          { span: 4, help: "Selecione a clínica para preencher parceiro, unidade, modalidade e divisão pela configuração vigente." })}
        ${fld("Valor cheio da espirometria (R$)", inp("esp_valor", valorPadrao,
          'inputmode="decimal" placeholder="220,00"'),
          { span: 4, nfse, ajuda: "Nasce com o valor de tabela e pode ser alterado. Apagando o campo, nenhum lançamento financeiro é criado — nada é inferido. É este valor, bruto, que vai na NFS-e." })}
        ${fld("Status do pagamento", sel("esp_pgto_status",
          ["Recebido", "Pendente", "Parcial", "Cortesia"], "Recebido"), { span: 4, nfse })}
        ${fld("Data de recebimento", dateInp("esp_pgto_data", ""), 4)}
        ${fld("Forma de pagamento", sel("esp_pgto_forma",
          [["", "—"], "Pix", "Dinheiro", "Cartão", "Outro"], "Pix"), 4)}
        ${fld("Quem recebeu do paciente", sel("esp_recebido_por",
          [["", "Selecione…"], ["soprolife", "SoproLife recebeu o bruto"], ["parceiro", "Clínica recebeu o bruto"],
           ["dividido", "Já dividido: cada parte recebeu sua parcela"]], ""),
          { span: 4, help: "Obrigatório nas parcerias. Determina se há valor a pagar ou a receber no acerto." })}
        <div class="m15-form-full cad-microcopy" id="cadMaclinPartilha" role="status" aria-live="polite" hidden></div>
        <div class="m15-form-full cad-microcopy" id="cadParceiroContexto" role="status" hidden></div>
        ${datalist("cadLocais", [])}
      ` + commonEnd;
    }

    let unitField = pastoreReadonly("Unidade operacional", "Nenhuma unidade ativa", 6);
    const unidades = (pastore && pastore.unidades) || [];
    if (unidades.length === 1) {
      unitField = pastoreReadonly("Unidade operacional", unidades[0].nome, 6);
    } else if (unidades.length > 1) {
      unitField = fld(
        "Unidade operacional",
        sel("esp_unidade", [["", "selecione a unidade…"]].concat(
          unidades.map((u) => [u.id, u.nome])
        ), ""),
        { span: 6, req: true, help: "Somente unidades Pastore ativas." }
      );
    }
    return commonStart + `
        ${pastoreReadonly("Parceiro", pastore && pastore.partner && pastore.partner.nome, 6)}
        ${unitField}
        ${pastoreReadonly("Modalidade", "Clínica parceira", 4)}
        ${pastoreReadonly("Origem", (pastore && pastore.origem) || "Pastore", 4)}
      ` + commonEnd;
  }

  function blocoEspirometriaHtml(pastore, ehPastore, cfg, municipios) {
    return `
      <div class="cad-bloco" id="cadAtBlocoEsp" hidden>
        ${blocoEspirometriaConteudoHtml(pastore, ehPastore, cfg, municipios)}
      </div>`;
  }

  function blocoConsultaHtml() {
    return `
      <div class="cad-bloco" id="cadAtBlocoCon" hidden>
        <h4 class="cad-bloco-titulo">Consulta SoproLife</h4>
        <p class="cad-microcopy">A receita bruta da consulta é da SoproLife. O repasse ao
          médico é uma obrigação financeira SEPARADA: mesmo a 100%, a receita bruta
          continua registrada e auditável dentro da SoproLife.</p>
        <div class="m15-form cad-subgrid">
          ${fld("Data da consulta", dateInp("con_data", "", { parcial: true }),
            { span: 3, help: HELP_PARCIAL, req: true })}
          ${fld("Status", sel("con_status", STATUS_CONSULTA, "Realizada"), 3)}
          ${fld("Modalidade", sel("con_modalidade",
            [["", "—"], ["teleconsulta", "teleconsulta"], ["residencial", "residencial"],
             ["cowork", "cowork"], ["clinica_parceira", "clínica parceira"]], "teleconsulta"), 3)}
          ${fld("Médico / profissional", inp("con_profissional", ""), 3)}
          ${fld("Retorno", sel("con_retorno",
            [["sem_retorno", "sem retorno programado"], ["data", "em uma data específica"],
             ["intervalo_meses", "em um intervalo de meses"]], "sem_retorno"),
            { span: 4, help: "Nenhum retorno é assumido — inclusive o de 6 meses." })}
          ${fld("Data do retorno", dateInp("con_retorno_data", ""), 4)}
          ${fld("Intervalo (meses)", inp("con_retorno_meses", "",
            'type="number" min="1" max="60" placeholder="6"'), 4)}
          ${fld("Receita bruta da consulta (R$)", inp("con_valor", "",
            'inputmode="decimal" placeholder="300,00"'),
            { span: 4, help: "Opcional. Em branco, nenhum lançamento é criado." })}
          ${fld("Status do pagamento", sel("con_pgto_status",
            ["Recebido", "Pendente", "Parcial", "Cortesia"], "Recebido"), 4)}
          ${fld("Data de recebimento", dateInp("con_pgto_data", ""), 4)}
          ${fld("Repasse ao médico", sel("con_repasse_modo",
            [["", "não informado"], ["percentual", "percentual da consulta"],
             ["valor", "valor fixo"]], ""),
            { span: 4, help: "Lançamento separado — nunca abatido da receita bruta." })}
          ${fld("Percentual do repasse (%)", inp("con_repasse_pct", "",
            'type="number" min="0" max="100" step="0.01" placeholder="100"'), 4)}
          ${fld("Valor do repasse (R$)", inp("con_repasse_valor", "",
            'inputmode="decimal" placeholder="300,00"'), 4)}
          ${fld("Observações da consulta", inp("con_observacao", ""), 12)}
        </div>
      </div>`;
  }

  /* M67 — Prontidão para NFS-e.
   *
   * Orientação local do cadastro: NÃO emite, NÃO prepara, NÃO chama rota
   * fiscal e NÃO impede o salvamento. As regras vêm de js/nfse-prontidao.js,
   * que espelha o backend; quem decide continua sendo nfse.evaluate(),
   * production_fact_blockers() e o worker, no Fiscal. A estrutura é montada
   * uma vez e só o texto muda: recriar a região aria-live a cada tecla faria
   * o leitor de tela anunciar a mesma frase de novo, ou nada. */
  function prontidaoNfseHtml() {
    return `
      <section class="m15-form-full cad-nfse-prontidao" id="cadAtNfse"
        aria-labelledby="cadAtNfseTitulo" hidden>
        <div class="cad-nfse-topo">
          <h4 class="cad-nfse-titulo" id="cadAtNfseTitulo">Prontidão para NFS-e</h4>
          <span class="cad-nfse-estado" id="cadAtNfseEstado" aria-live="polite"></span>
        </div>
        <ul class="cad-nfse-lista" id="cadAtNfseLista"></ul>
        <p class="cad-nfse-nota" id="cadAtNfseNota"></p>
      </section>`;
  }

  const NFSE_NOTA_SOPROLIFE =
    "Orientação do cadastro: nada é emitido aqui, e o atendimento pode ser salvo " +
    "mesmo incompleto. A conferência final acontece no Fiscal.";
  const NFSE_NOTA_PASTORE =
    "O exame entra no fechamento mensal da parceria. Nenhum dado fiscal do " +
    "paciente é exigido neste cadastro.";

  function nfseRegras() { return window.SoproNfseProntidao || null; }

  // Paciente já cadastrado: a identidade fiscal é julgada pelo SERVIDOR
  // (nfse_identidade_pendencias ← production_fact_blockers). O fallback só
  // existe para um servidor anterior à M67 e afirma apenas o que dá para
  // afirmar sem ver o CPF.
  function pendenciasIdentidadeExistente(p) {
    if (Array.isArray(p.nfse_identidade_pendencias)) return p.nfse_identidade_pendencias;
    const out = [];
    const regras = nfseRegras();
    const nome = regras && regras.problemaNome(p.nome_completo);
    if (nome) out.push(nome);
    if (!p.tem_cpf) out.push("recipient_cpf_missing");
    return out;
  }

  function rascunhoNfse(form, tipo, pessoaExistente, parceria) {
    const pessoa = pessoaExistente
      ? { existente: true, pendenciasServidor: pendenciasIdentidadeExistente(pessoaExistente) }
      : { existente: false, nome: val(form, "cadAtP_nome"), cpf: cpfDigitos(val(form, "cadAtP_cpf")) };
    return {
      tipo,
      pessoa,
      exame: {
        data: val(form, "esp_data"),
        status: val(form, "esp_status"),
        broncodilatador: val(form, "esp_bd"),
        municipio: val(form, "esp_municipio"),
        modalidade: val(form, "esp_modalidade"),
        fluxoParceria: parceria ? parceria.fiscal_flow : null,
      },
      financeiro: {
        valor: parseMoneyBR(val(form, "esp_valor")),
        status: val(form, "esp_pgto_status"),
      },
    };
  }

  function renderProntidaoNfse(box, r) {
    const estado = box.querySelector("#cadAtNfseEstado");
    const lista = box.querySelector("#cadAtNfseLista");
    const nota = box.querySelector("#cadAtNfseNota");
    if (r.modo === "nao_aplicavel") {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    const classeEstado = r.modo === "pastore" ? "is-pastore" : r.completo ? "is-ok" : "is-pendente";
    box.className = "m15-form-full cad-nfse-prontidao " + classeEstado;
    if (estado.textContent !== r.titulo) estado.textContent = r.titulo;
    if (r.modo === "pastore") {
      lista.hidden = true;
      lista.innerHTML = "";
      nota.textContent = NFSE_NOTA_PASTORE;
      return;
    }
    lista.hidden = false;
    // Marca + texto, nunca só cor: ✓/! são decorativos, o "completo" /
    // "pendente" é o que o leitor de tela e o daltônico recebem.
    lista.innerHTML = r.itens.map((i) => `
      <li class="cad-nfse-item ${i.ok ? "is-ok" : "is-pendente"}" data-nfse-item="${esc(i.chave)}">
        <span class="cad-nfse-marca" aria-hidden="true">${i.ok ? uiIcon("check") : uiIcon("alert")}</span>
        <span class="cad-nfse-rotulo">${esc(i.rotulo)}<span class="cad-sr-only">: ${i.ok ? "completo" : "pendente"}</span></span>
        ${i.faltas.length ? `<ul class="cad-nfse-faltas">${i.faltas.map((f) => `<li>${esc(f)}</li>`).join("")}</ul>` : ""}
      </li>`).join("");
    nota.textContent = NFSE_NOTA_SOPROLIFE;
  }

  LOADERS.atendimento = function (bodyEl) {
    const pre = state.prefill || {};
    return Promise.all([resolvePastore(), resolveConfigAtendimento(), resolveMunicipiosAtendimento()])
      .then(([pastore, cfg, municipios]) => {
      const tipoInicial = TIPOS_ATENDIMENTO.some((t) => t[0] === pre.tipo)
        ? pre.tipo : "espirometria_soprolife";
      const somentePacienteInicial = !!pre.somente_paciente;

      bodyEl.innerHTML = `
        <div class="m15-panel">
          <h3>Novo atendimento</h3>
          <p class="cad-microcopy">Um fluxo só: escolha o paciente, escolha o tipo e preencha
            o que o tipo pede. O paciente é a identidade estável — a origem pertence ao
            atendimento, então o mesmo paciente pode ter atendimentos SoproLife e Pastore
            sem virar dois cadastros.</p>
          <form class="m15-form" id="cadFormAtend" novalidate>

            <div class="m15-form-full cad-passo">
              <h4 class="cad-passo-titulo"><span class="cad-passo-num">1</span> Paciente</h4>
              ${personPickerHtml("cadAtP", { nfse: true, identificacao: true })}
            </div>

            <div class="m15-form-full cad-passo" id="cadAtPasso2">
              <h4 class="cad-passo-titulo"><span class="cad-passo-num">2</span> Tipo de atendimento</h4>
              <div class="cad-tipos" role="radiogroup" aria-label="Tipo de atendimento">
                ${TIPOS_ATENDIMENTO.map((t) => `
                  <label class="cad-tipo">
                    <input type="radio" name="tipo" value="${esc(t[0])}"${t[0] === tipoInicial ? " checked" : ""}>
                    <span class="cad-tipo-nome">${esc(t[1])}</span>
                    <span class="cad-tipo-desc">${esc(t[2])}</span>
                    ${NFSE_POR_TIPO[t[0]] ? `<span class="cad-tipo-nfse cad-tipo-nfse-${esc(NFSE_POR_TIPO[t[0]][0])}">${esc(NFSE_POR_TIPO[t[0]][1])}</span>` : ""}
                  </label>`).join("")}
              </div>
            </div>

            <div class="m15-form-full cad-passo" id="cadAtPasso3">
              <h4 class="cad-passo-titulo"><span class="cad-passo-num">3</span> Dados do atendimento</h4>
              ${blocoEspirometriaHtml(pastore, tipoInicial === TIPO_PASTORE, cfg, municipios)}
              ${blocoConsultaHtml()}
            </div>

            ${prontidaoNfseHtml()}

            ${submitBtn("Salvar atendimento")}
          </form>

          <!-- M25.26 — Fase B. Cadastrar só a pessoa saiu do caminho
               principal. Era um checkbox grande NO MEIO do passo 1 que, ao
               ser marcado, apagava os passos 2 e 3 — parecia etapa normal do
               Novo atendimento e escondia metade do formulário. É uma
               operação DIFERENTE (pré-cadastro, contato, CRM), então virou
               ação secundária, separada e rotulada pelo que faz. -->
          <div class="cad-acao-secundaria">
            <button type="button" class="m15-btn m15-btn-sec" id="cadAtSoPessoa">
              Cadastrar pessoa sem atendimento
            </button>
            <span class="cad-acao-secundaria-nota">
              Cria somente o cadastro da pessoa e seus contatos. Nenhum exame ou
              consulta será criado agora.
            </span>
          </div>
        </div>
        ${recentsPanel("Atendimentos recentes", "Espirometrias e consultas — na hora")}`;

      const form = bodyEl.querySelector("#cadFormAtend");
      markDirtyOn(form);
      const picker = wirePersonPicker(form, "cadAtP", {
        onChange: () => aplicarModo(),
      });
      const passo2 = bodyEl.querySelector("#cadAtPasso2");
      const passo3 = bodyEl.querySelector("#cadAtPasso3");
      const blocoEsp = bodyEl.querySelector("#cadAtBlocoEsp");
      const blocoCon = bodyEl.querySelector("#cadAtBlocoCon");
      const btnSalvar = form.querySelector('button[type="submit"]');
      const varianteEsp = tipo => tipo === TIPO_PASTORE || PARCERIA_POR_TIPO[tipo]
        ? tipo : "espirometria_soprolife";
      let renderedTipo = varianteEsp(tipoInicial);
      const rascunhosEsp = new Map();

      function sugerirData(nome, iso) {
        const campo = form.elements[nome];
        if (!campo || campo.dataset.cadManual === "1") return;
        campo.value = iso;
        const display = campo.closest(".m15-date")?.querySelector(".m15-date-input");
        if (display) display.value = window.SoproM15DatePicker.isoToBr(iso);
      }

      function atualizarDatasSugeridas() {
        const parsed = window.SoproM15DatePicker?.parseFlex(val(form, "esp_data"));
        const iso = parsed && parsed.ok && parsed.precisao === "dia" ? parsed.iso : "";
        sugerirData("esp_pgto_data", val(form, "esp_pgto_status") === "Recebido" ? iso : "");
        let acompanhamento = "";
        if (iso) {
          const [ano, mes, dia] = iso.split("-").map(Number);
          // Meses calendários com clamp no fim do mês, depois segunda-feira.
          const ultimoDia = new Date(Date.UTC(ano, mes + 6, 0)).getUTCDate();
          const data = new Date(Date.UTC(ano, mes - 1 + 6, Math.min(dia, ultimoDia)));
          data.setUTCDate(data.getUTCDate() + (8 - data.getUTCDay()) % 7);
          acompanhamento = data.toISOString().slice(0, 10);
        }
        sugerirData("esp_followup", acompanhamento);
      }

      form.addEventListener("m15:date-change", (ev) => {
        if (["esp_pgto_data", "esp_followup"].includes(ev.target.name)) {
          ev.target.dataset.cadManual = "1";
        }
        if (ev.target.name === "esp_data") {
          atualizarDatasSugeridas();
          aplicarParceria();
          atualizarMaclin();
        }
        state.dirty = true;
      });
      form.addEventListener("change", (ev) => {
        if (ev.target.name === "esp_pgto_status") atualizarDatasSugeridas();
        if (ev.target.name === "esp_pgto_forma") ev.target.dataset.cadManual = "1";
        if (["esp_parceria_comercial", "esp_local_opcao", "esp_data", "esp_recebido_por"].includes(ev.target.name)) {
          aplicarParceria();
          atualizarMaclin();
          atualizarProntidaoNfse();
        }
      });
      form.addEventListener("input", (ev) => {
        if (["esp_valor", "esp_pgto_forma"].includes(ev.target.name)) atualizarMaclin();
      });

      function partnershipConfig() {
        return ((cfg && cfg.espirometria_soprolife) || {}).parcerias_comerciais || [];
      }
      function selectedPartnership() {
        const day = val(form, "esp_data");
        const p = partnershipConfig().find(p => p.codigo === val(form, "esp_parceria_comercial") &&
          (!day || p.vigencia_inicio <= day));
        return p && (!day || !p.vigencia_fim || p.vigencia_fim >= day) ? p : undefined;
      }
      function aplicarParceria() {
        const codigo = PARCERIA_POR_TIPO[tipoAtual()];
        const campo = form.elements.esp_parceria_comercial;
        if (campo) campo.value = codigo || "";
        const p = selectedPartnership();
        const local = form.elements.esp_local;
        if (!local) return;
        local.readOnly = !!codigo;
        local.closest(".m15-field").querySelector(".m15-field-help").textContent = codigo
          ? "Unidade canônica preenchida pela parceria vigente."
          : "Nome do lugar, editável. Este texto não determina o município fiscal.";
        const origem = form.elements.esp_origem;
        origem.readOnly = !!codigo;
        const contexto = form.querySelector("#cadParceiroContexto");
        contexto.hidden = !codigo;
        contexto.textContent = p ? `Parceiro: ${p.rotulo} · Unidade: ${p.unidade} · Clínica parceira.` :
          "Parceria sem configuração vigente para a data informada. Não é possível salvar este atendimento.";
        // O card já escolheu o contexto; não pedir parceiro/modalidade/local novamente.
        ["esp_parceria_comercial", "esp_recebido_por", "esp_local_opcao", "esp_modalidade"].forEach(nome => {
          const el = form.elements[nome];
          if (el) el.closest(".m15-field").hidden = nome === "esp_parceria_comercial" ||
            (nome === "esp_recebido_por" ? !codigo : !!codigo);
        });
        if (!p) {
          if (codigo) { local.value = ""; origem.value = ""; }
          return;
        }
        form.elements.esp_modalidade.value = p.modalidade;
        aplicarModalidade();
        local.value = p.unidade;
        local.dataset.tocado = "1";
        origem.value = p.origem_operacional;
        if (form.elements.esp_local_opcao) form.elements.esp_local_opcao.value = "";
      }
      function atualizarMaclin() {
        const info = form.querySelector("#cadMaclinPartilha");
        if (!info) return;
        const p = selectedPartnership();
        info.hidden = !PARCERIA_POR_TIPO[tipoAtual()];
        if (!p) { info.textContent = "Parceria sem configuração vigente para a data informada."; return; }
        const gross = parseMoneyBR(val(form, "esp_valor"));
        if (!gross) { info.textContent = "Informe o valor bruto cobrado do paciente."; return; }
        const centavos = Math.round(Number(gross) * 100);
        const parceiro = Math.round(centavos * Number(p.percentual_parceiro) / 100);
        const fmt = n => (n / 100).toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
        const receiver = val(form, "esp_recebido_por");
        const acerto = receiver === "dividido" ? "Pagamento já dividido: nenhum repasse pendente." :
          receiver === "parceiro" ? `SoproLife a receber da clínica: ${fmt(centavos - parceiro)}.` :
          receiver === "soprolife" ? `A pagar à clínica: ${fmt(parceiro)}.` : "Informe quem recebeu do paciente.";
        info.textContent = `${p.unidade} · Clínica parceira. Valor cobrado do paciente: ${fmt(centavos)} · ` +
          `Parcela parceiro (${Number(p.percentual_parceiro)}%): ${fmt(parceiro)} · ` +
          `Parcela SoproLife (${Number(p.percentual_soprolife)}%): ${fmt(centavos - parceiro)}. ${acerto} ` +
          "Acertos posteriores não geram receita adicional. Emissão fiscal segue a regra vigente e confirmação própria.";
      }

      function reiniciarNovoAtendimento() {
        form.reset();
        rascunhosEsp.clear();
        form.querySelectorAll("input, select").forEach((campo) => {
          delete campo.dataset.cadManual;
          delete campo.dataset.tocado;
          const display = campo.closest(".m15-date")?.querySelector(".m15-date-input");
          if (campo.type === "hidden" && display) {
            display.value = window.SoproM15DatePicker.isoToBr(campo.value);
          }
        });
        aplicarModalidade();
      }

      function tipoAtual() {
        const marcado = form.querySelector('input[name="tipo"]:checked');
        return marcado ? marcado.value : "";
      }

      /* Local depende da modalidade — Fase D.
       *
       * Enquanto não há modalidade, o campo de local fica desabilitado e diz
       * por quê. Escolhida a modalidade, ele ganha o rótulo, o placeholder e
       * as sugestões DAQUELA modalidade, vindos do servidor. É o que impede a
       * contradição "residencial + Clínica" de ser digitável, em vez de
       * recusá-la só depois do envio. */
      function aplicarModalidade() {
        const modSel = form.elements.esp_modalidade;
        const localEl = form.elements.esp_local;
        if (!modSel || !localEl) return;
        const cfgEsp = (cfg && cfg.espirometria_soprolife) || {};
        const modalidades = (cfgEsp.modalidades || []).filter(m =>
          PARCERIA_POR_TIPO[tipoAtual()] || m.valor !== "clinica_parceira");
        modSel.querySelectorAll('option[value="clinica_parceira"]').forEach(o => { o.hidden = !PARCERIA_POR_TIPO[tipoAtual()]; });
        const escolhida = modalidades
          .find((m) => m.valor === modSel.value);
        const dl = bodyEl.querySelector("#cadLocais");
        const rapido = form.elements.esp_local_opcao;
        if (!escolhida) {
          localEl.disabled = true;
          localEl.placeholder = "escolha a modalidade primeiro";
          if (!localEl.dataset.tocado) localEl.value = "";
          if (dl) dl.innerHTML = "";
          if (rapido) { rapido.innerHTML = '<option value="">escolha a modalidade primeiro</option>'; rapido.disabled = true; }
          return;
        }
        localEl.disabled = false;
        localEl.placeholder = escolhida.local_rotulo || "Local do atendimento";
        if (rapido) {
          rapido.disabled = false;
          rapido.innerHTML = '<option value="">selecione um local…</option>' +
            (escolhida.local_sugestoes || []).map((v) => `<option value="${esc(v)}">${esc(v)}</option>`).join("") +
            '<option value="__manual__">Outro / escrever manualmente</option>';
          rapido.value = (escolhida.local_sugestoes || []).includes(localEl.value) ? localEl.value : "";
        }
        // Só preenche sozinho o que o operador ainda não tocou — nunca
        // sobrescreve um lugar que ele digitou.
        if (!localEl.dataset.tocado) {
          localEl.value = escolhida.local_padrao || "";
        }
        if (dl) {
          dl.innerHTML = (escolhida.local_sugestoes || [])
            .map((v) => `<option value="${esc(v)}">`).join("");
        }
      }

      function aplicarModo() {
        const tipo = tipoAtual();
        const temEsp = TIPOS_COM_ESPIROMETRIA.indexOf(tipo) !== -1;
        const temCon = TIPOS_COM_CONSULTA.indexOf(tipo) !== -1;
        blocoEsp.hidden = !temEsp;
        blocoCon.hidden = !temCon;
        const ehPastore = tipo === TIPO_PASTORE;
        const variante = varianteEsp(tipo);
        if (temEsp && renderedTipo !== variante) {
          const camposAnteriores = [...blocoEsp.querySelectorAll("input[name], select[name]")]
            .map((campo) => ({ nome: campo.name, valor: campo.value,
              manual: campo.dataset.cadManual, tocado: campo.dataset.tocado }));
          rascunhosEsp.set(renderedTipo, camposAnteriores);
          // Primeira troca: transportar os dados do MESMO exame, inclusive BD.
          // Ao voltar, restaurar o rascunho daquela modalidade sem sobrescrevê-lo.
          const comuns = new Set(["esp_data", "esp_status", "esp_bd", "esp_equipamento",
            "esp_posicao", "esp_cobranca", "esp_identificador",
            "esp_solicitante_nome", "esp_solicitante_crm",
            "esp_municipio", "esp_responsavel", "esp_followup", "esp_observacao",
            "esp_valor", "esp_pgto_status", "esp_pgto_data", "esp_pgto_forma"]);
          const rascunho = rascunhosEsp.get(variante) ||
            camposAnteriores.filter((campo) => comuns.has(campo.nome) &&
              (!PARCERIA_POR_TIPO[tipo] || campo.nome !== "esp_municipio"));
          blocoEsp.innerHTML = blocoEspirometriaConteudoHtml(pastore, ehPastore, cfg, municipios);
          renderedTipo = variante;
          rascunho.forEach((anterior) => {
            const campo = form.elements[anterior.nome];
            if (!campo) return;
            campo.value = anterior.valor;
            if (anterior.manual) campo.dataset.cadManual = anterior.manual;
            if (anterior.tocado) campo.dataset.tocado = anterior.tocado;
          });
          // attachDates só roda uma vez no carregamento inicial da aba; sem
          // chamar de novo aqui, o "Data do exame" recém-injetado ao trocar
          // para/de Pastore ficava sem o calendário (attachAll é idempotente
          // via data-m15-date-attached, então repetir a chamada é seguro).
          attachDates(blocoEsp);
          wireAjuda(blocoEsp);
          wireModalidade();
        }
        aplicarParceria();
        atualizarProntidaoNfse();
        atualizarMaclin();
        if (ehPastore) {
          const pastoreAviso = bodyEl.querySelector("#cadAtPastoreAviso");
          if (pastore.erro) {
            pastoreAviso.className = "cad-pastore-aviso cad-erro";
            pastoreAviso.textContent = "Pastore indisponível: " + pastore.erro;
          } else if (!pastore.unidades.length) {
            pastoreAviso.className = "cad-pastore-aviso cad-erro";
            pastoreAviso.textContent = "Pastore indisponível: nenhuma unidade operacional ativa.";
          } else {
            pastoreAviso.className = "cad-pastore-aviso";
            pastoreAviso.textContent =
              "O paciente não paga a SoproLife. Este exame entra no fechamento mensal " +
              "da Pastore sem criar recebimento ou valor individual.";
          }
        }
      }

      /* M67 — recalcula a prontidão a partir do que está na tela. Só lê o
       * formulário e o paciente escolhido; nenhuma chamada de rede. */
      const boxNfse = bodyEl.querySelector("#cadAtNfse");
      const municipiosSuportados = (municipios || []).map((m) => m.codigo);

      function atualizarProntidaoNfse() {
        const regras = nfseRegras();
        const r = regras
          ? regras.avaliar(rascunhoNfse(form, tipoAtual(), picker.selecionada(), selectedPartnership()),
            { municipios: municipiosSuportados, hoje: regras.hojeSaoPaulo() })
          : { modo: "nao_aplicavel" };
        form.setAttribute("data-nfse-modo", r.modo);
        // O selo só descreve o campo quando está visível; fora do modo
        // SoproLife ele some e a descrição acessível sai junto.
        form.querySelectorAll("label[data-nfse-desc]").forEach((l) => {
          const alvo = l.querySelector("input:not([type=hidden]), select");
          if (alvo) descricaoAria(alvo, l.getAttribute("data-nfse-desc"), r.modo === "soprolife");
        });
        if (boxNfse) renderProntidaoNfse(boxNfse, r);
      }

      // O calendário grava a data num portador escondido sem disparar
      // evento; adiar para o fim da tarefa garante ler o valor já gravado.
      let nfsePendente = false;
      function agendarProntidaoNfse() {
        if (nfsePendente) return;
        nfsePendente = true;
        setTimeout(() => { nfsePendente = false; atualizarProntidaoNfse(); }, 0);
      }
      ["input", "change", "click", "focusout"].forEach((ev) => {
        form.addEventListener(ev, agendarProntidaoNfse);
      });

      function wireModalidade() {
        const modSel = form.elements.esp_modalidade;
        const localEl = form.elements.esp_local;
        const rapido = form.elements.esp_local_opcao;
        if (modSel) modSel.addEventListener("change", () => {
          const p = selectedPartnership();
          if (p && modSel.value !== p.modalidade) {
            form.elements.esp_parceria_comercial.value = "";
            localEl.readOnly = false;
            atualizarMaclin();
          }
          // Uma nova modalidade não pode herdar um coworking como domicílio.
          delete localEl.dataset.tocado;
          localEl.value = "";
          aplicarModalidade();
        });
        if (localEl) {
          localEl.addEventListener("input", () => {
            localEl.dataset.tocado = localEl.value.trim() ? "1" : "";
            if (rapido) rapido.value = [...rapido.options].some((o) => o.value === localEl.value)
              ? localEl.value : "__manual__";
          });
        }
        if (rapido) rapido.addEventListener("change", () => {
          if (!rapido.value) return;
          localEl.dataset.tocado = "1";
          if (rapido.value === "__manual__") {
            localEl.focus();
          } else {
            localEl.value = rapido.value;
          }
        });
        aplicarModalidade();
      }

      form.querySelectorAll('input[name="tipo"]').forEach((r) => {
        r.addEventListener("change", aplicarModo);
      });

      wireAjuda(bodyEl);
      wireModalidade();

      // Deep-link contextual (M4/M19): outras telas (CRM, aba Pessoas) abrem
      // a Central pedindo "cadastrar só a pessoa". Agora isso é a ação
      // secundária explícita, e não um checkbox escondido dentro do passo 1.
      if (somentePacienteInicial) {
        const nome = bodyEl.querySelector('[name="cadAtP_nome"]');
        if (nome) nome.focus();
        toast("Preencha os dados e use “Cadastrar pessoa sem atendimento”.");
      }
      aplicarModo();

      // Fase B — ação secundária: cria a pessoa e NADA mais. Sem atendimento,
      // sem espirometria, sem consulta, sem lançamento financeiro.
      const btnSoPessoa = bodyEl.querySelector("#cadAtSoPessoa");
      btnSoPessoa.addEventListener("click", () => {
        if (picker.selecionada()) {
          toast("Este paciente já está cadastrado — use “Trocar paciente” para cadastrar outro.", "erro");
          return;
        }
        btnSoPessoa.disabled = true;
        picker.resolve().then((pessoa) => {
          state.dirty = false;
          successBanner(bodyEl,
            `<strong>Pessoa ${esc(pessoa.public_code)} criada</strong> — ` +
            `${esc(pessoa.nome_completo)}. Nenhum exame ou consulta foi criado.`);
          reiniciarNovoAtendimento();
          picker.resetState();
          aplicarModo();
          if (m15() && m15().refresh) m15().refresh();
        }).catch((err) => {
          if (err && err.code === "cpf_ja_cadastrado" && err.detalhe) {
            picker.mostrarCpfExistente(err.detalhe.pessoa);
          }
          toast("Erro: " + (err.message || err), "erro");
        }).then(() => { btnSoPessoa.disabled = false; });
      });

      let ultimoEnvio = null;
      function corpoAtendimento(payload) {
        const assinatura = JSON.stringify(payload);
        if (ultimoEnvio?.assinatura !== assinatura) {
          ultimoEnvio = { assinatura, chave: m15().idemKey() };
        }
        return JSON.stringify({ ...payload, idempotency_key: ultimoEnvio.chave });
      }

      wireSubmit(form, async () => {
        const tipo = tipoAtual();
        if (!tipo) throw new Error("Escolha o tipo do atendimento.");
        if (tipo === TIPO_PASTORE && (pastore.erro || !pastore.unidades.length)) {
          throw new Error("Pastore indisponível: " +
            (pastore.erro || "nenhuma unidade operacional ativa."));
        }
        const blocos = { tipo };
        if (TIPOS_COM_ESPIROMETRIA.indexOf(tipo) !== -1) {
          blocos.espirometria = montarEspirometria(form, tipo, pastore, cfg);
        }
        if (TIPOS_COM_CONSULTA.indexOf(tipo) !== -1) {
          blocos.consulta = montarConsulta(form);
        }
        const financeiro = montarFinanceiro(form, tipo);
        if (financeiro) blocos.financeiro = financeiro;

        const existente = picker.selecionada();
        // O servidor conserva o vínculo ou resolve um único contato por person_id.
        // Origem ausente/ambígua não exige decisão para salvar o atendimento.
        if (existente) {
          return api("/atendimentos", {
            method: "POST",
            body: corpoAtendimento({ person_id: existente.id, ...blocos }),
          }).then((criado) => ({ criado, pessoa: existente }));
        }

        /* Paciente novo: UMA operação. Antes eram duas chamadas (POST
         * /pessoas e depois POST /atendimentos) e uma falha na segunda
         * deixava o paciente criado sozinho — o operador então recomeçava e
         * criava a mesma pessoa de novo. */
        const pessoa = picker.dadosNovaPessoa();
        const corpo = Object.assign({ pessoa }, blocos);
        if (picker.confirmouDuplicado()) corpo.confirmar_duplicado = true;
        return api("/atendimentos/novo-paciente", {
          method: "POST", body: corpoAtendimento(corpo),
        }).then((criado) => ({
          criado, pessoa: { public_code: criado.person_public_code, nome_completo: pessoa.nome_completo },
        })).catch((err) => {
          const cands = err && err.detalhe && err.detalhe.candidatos;
          if (err && err.code === "possivel_duplicado" && cands) {
            picker.mostrarDuplicados(cands);
          }
          if (err && err.code === "cpf_ja_cadastrado" && err.detalhe) {
            picker.mostrarCpfExistente(err.detalhe.pessoa);
          }
          throw err;
        });
      }, (res) => {
        ultimoEnvio = null;
        const c = res.criado;
        const partes = [];
        if (c.espirometria) partes.push("Espirometria " + c.espirometria.public_code);
        if (c.consulta) partes.push("Consulta " + c.consulta.public_code);
        const lanc = (c.lancamentos || [])
          .map((l) => `${l.public_code} (${l.componente}, ${l.tipo})`).join(", ");
        // Pendência de cadastro aparece no SUCESSO, não como erro: o exame
        // aconteceu e está registrado. O que falta é o cadastro do paciente,
        // e quem acabou de atendê-lo é quem tem a informação à mão.
        const pend = c.cadastro_pendencias || [];
        const avisoPend = pend.length
          ? `<span class="cad-sucesso-pendencia">Falta no cadastro do paciente: ` +
            `${esc(pend.map((x) => x.rotulo).join(", "))}. ` +
            `Busque o paciente acima e use “Editar cadastro”.</span>`
          : "";
        // LIFE-SPIROMETRY-MULTI-EXAM-01 — segundo exame do mesmo paciente/dia
        // sem recadastrar: guarda pessoa e data antes do reset.
        const manter = form.elements.esp_manter_paciente?.checked && c.espirometria
          ? { personId: c.person_id, data: val(form, "esp_data") } : null;
        successBanner(bodyEl,
          `<strong>${esc(partes.join(" + "))} criada(s)</strong> para ` +
          `${esc(res.pessoa.nome_completo)} (${esc(res.pessoa.public_code)}).` +
          (lanc ? ` Lançamentos: ${esc(lanc)}.` : " Nenhum lançamento financeiro criado.") +
          (c.espirometria && !c.espirometria.lead_id
            ? " Sem contato prospectivo vinculado." : "") + avisoPend);
        reiniciarNovoAtendimento();
        picker.resetState();
        aplicarModo();
        if (manter) {
          api("/pessoas/" + encodeURIComponent(manter.personId)).then((p) => {
            picker.selectExisting(p);
            const dataEl = form.elements.esp_data;
            if (dataEl) {
              dataEl.value = manter.data;
              const display = dataEl.closest(".m15-date")?.querySelector(".m15-date-input");
              if (display) display.value = window.SoproM15DatePicker.isoToBr(manter.data);
            }
          }).catch(() => {});
        }
        loadAtendRecents(bodyEl);
      });
      return loadAtendRecents(bodyEl);
    });
  };

  function montarEspirometria(form, tipo, pastore, cfg) {
    const bloco = { status: val(form, "esp_status") };
    if (!val(form, "esp_data")) throw new Error("Informe a data do exame.");
    bloco.data_exame = val(form, "esp_data");
    if (val(form, "esp_bd") !== "") bloco.broncodilatador = val(form, "esp_bd") === "true";
    // Em branco = não informado (NULL): nunca assumido. Só MIR Spirobank
    // Smart II faz o laudo imprimir a observação técnica de FET.
    setIf(bloco, "equipamento_fonte", val(form, "esp_equipamento"));
    setIf(bloco, "posicao_realizacao", val(form, "esp_posicao"));
    setIf(bloco, "identificador_externo_original", form.elements.esp_identificador?.value);
    if (form.elements.esp_confirmar_vinculo?.checked) bloco.confirmar_vinculo_identificador = true;
    if (val(form, "esp_cobranca") === "reteste") bloco.reteste_sem_cobranca = true;
    setIf(bloco, "medico_solicitante_nome", val(form, "esp_solicitante_nome"));
    setIf(bloco, "medico_solicitante_crm", val(form, "esp_solicitante_crm"));
    setIf(bloco, "responsavel", val(form, "esp_responsavel"));
    setIf(bloco, "observacao", val(form, "esp_observacao"));
    if (form.elements.esp_followup?.dataset.cadManual === "1") {
      setIf(bloco, "proximo_followup", val(form, "esp_followup"));
    }
    // M32 — em branco significa "não informado": nunca assumido como Rio.
    setIf(bloco, "municipio_atendimento_ibge", val(form, "esp_municipio"));
    if (tipo === TIPO_PASTORE) {
      const unidade = pastore.unidades.length === 1
        ? pastore.unidades[0].id : val(form, "esp_unidade");
      if (!unidade) throw new Error("Espirometria Pastore exige a unidade operacional.");
      bloco.partner_id = pastore.partner.id;
      bloco.partner_unit_id = unidade;
    } else {
      const modalidade = val(form, "esp_modalidade");
      const local = val(form, "esp_local");
      /* Fase D — a combinação é conferida ANTES do envio.
       *
       * O servidor aplica as mesmas regras (report_origin), então isto não é
       * a única defesa: é a que evita o operador descobrir o problema depois
       * de preencher a tela inteira. A ausência total continua permitida —
       * 13 exames em produção vieram de importação sem modalidade, e exigi-la
       * agora quebraria a compatibilidade com o histórico. */
      const cfgEsp = (cfg && cfg.espirometria_soprolife) || {};
      const escolhida = (cfgEsp.modalidades || []).find((m) => m.valor === modalidade);
      const codigo = PARCERIA_POR_TIPO[tipo];
      if (codigo && val(form, "esp_parceria_comercial") !== codigo) {
        throw new Error("Parceria sem configuração vigente para este atendimento.");
      }
      if (!codigo && modalidade === "clinica_parceira") {
        throw new Error("Escolha o card da clínica parceira.");
      }
      if (modalidade && !escolhida) {
        throw new Error("Modalidade não reconhecida — escolha uma das opções da lista.");
      }
      if (escolhida && escolhida.local_obrigatorio && !local) {
        throw new Error(
          `Informe o local do atendimento (${escolhida.local_rotulo}) para a modalidade "${escolhida.rotulo}".`
        );
      }
      if (!modalidade && local) {
        throw new Error(
          "Escolha a modalidade do atendimento — sem ela, o local sozinho não " +
          "diz onde o exame aconteceu e o laudo não consegue derivar o endereço."
        );
      }
      if (modalidade === "clinica_parceira" && !val(form, "esp_parceria_comercial")) {
        throw new Error("Selecione a parceria comercial para preencher a unidade da clínica.");
      }
      setIf(bloco, "modalidade", modalidade);
      setIf(bloco, "local_atendimento", local);
      setIf(bloco, "origem", val(form, "esp_origem"));
      setIf(bloco, "parceria_comercial", val(form, "esp_parceria_comercial"));
      if (bloco.parceria_comercial) {
        if (!val(form, "esp_recebido_por")) throw new Error("Informe quem recebeu o pagamento do paciente.");
        bloco.recebido_por = val(form, "esp_recebido_por");
      }
    }
    return bloco;
  }

  function montarConsulta(form) {
    const bloco = { status: val(form, "con_status") };
    if (!val(form, "con_data")) throw new Error("Informe a data da consulta.");
    bloco.data_consulta = val(form, "con_data");
    setIf(bloco, "modalidade", val(form, "con_modalidade"));
    setIf(bloco, "profissional", val(form, "con_profissional"));
    setIf(bloco, "observacao", val(form, "con_observacao"));
    const retorno = val(form, "con_retorno") || "sem_retorno";
    bloco.retorno = retorno;
    if (retorno === "data") {
      const d = val(form, "con_retorno_data");
      if (!d) throw new Error("Informe a data do retorno da consulta.");
      bloco.retorno_data = d;
    } else if (retorno === "intervalo_meses") {
      const meses = parseInt(val(form, "con_retorno_meses"), 10);
      if (!meses || meses < 1) throw new Error("Informe o intervalo de retorno em meses.");
      bloco.retorno_intervalo_meses = meses;
    }
    return bloco;
  }

  function montarFinanceiro(form, tipo) {
    // Pastore não cria nem envia controles de pagamento do paciente.
    if (tipo === TIPO_PASTORE) return null;
    const financeiro = {};
    if (TIPOS_COM_ESPIROMETRIA.indexOf(tipo) !== -1) {
      const valor = parseMoneyBR(val(form, "esp_valor"));
      if (valor) {
        const comp = { valor, status: val(form, "esp_pgto_status") };
        setIf(comp, "data_recebimento", val(form, "esp_pgto_data"));
        setIf(comp, "forma_pagamento", val(form, "esp_pgto_forma"));
        setIf(comp, "data_competencia", val(form, "esp_data"));
        if (comp.status === "Recebido" && !comp.data_recebimento) {
          throw new Error('Espirometria com pagamento "Recebido" exige a data de recebimento.');
        }
        financeiro.espirometria = comp;
      }
    }
    if (TIPOS_COM_CONSULTA.indexOf(tipo) !== -1) {
      const bruto = parseMoneyBR(val(form, "con_valor"));
      const modo = val(form, "con_repasse_modo");
      if (!bruto && modo) {
        throw new Error("Repasse ao médico exige a receita bruta da consulta.");
      }
      if (bruto) {
        const comp = { valor_bruto: bruto, status: val(form, "con_pgto_status") };
        setIf(comp, "data_recebimento", val(form, "con_pgto_data"));
        setIf(comp, "data_competencia", val(form, "con_data"));
        if (comp.status === "Recebido" && !comp.data_recebimento) {
          throw new Error('Consulta com pagamento "Recebido" exige a data de recebimento.');
        }
        if (modo === "percentual") {
          const pct = val(form, "con_repasse_pct");
          if (!pct) throw new Error("Informe o percentual do repasse ao médico.");
          comp.repasse_medico_percentual = pct;
        } else if (modo === "valor") {
          const v = parseMoneyBR(val(form, "con_repasse_valor"));
          if (!v) throw new Error("Informe o valor do repasse ao médico.");
          comp.repasse_medico_valor = v;
        }
        financeiro.consulta = comp;
      }
    }
    return Object.keys(financeiro).length ? financeiro : null;
  }

  function loadAtendRecents(bodyEl) {
    const panel = bodyEl.querySelector(".cad-recentes");
    return Promise.all([
      api("/espirometrias?tamanho=5"),
      api("/consultas?tamanho=5"),
    ]).then(([exames, consultas]) => {
      const linhas = (exames.itens || []).map((e) => [
        `<strong>${esc(e.public_code)}</strong>`, "Espirometria", fmtDate(e.data_exame),
        pillExame(e.status_exibicao || e.status),
        esc(e.modalidade || "—"),
      ]).concat((consultas.itens || []).map((c) => [
        `<strong>${esc(c.public_code)}</strong>`, "Consulta", fmtDate(c.data_consulta),
        pill(c.status), esc(c.profissional || "—"),
      ]));
      fillRecents(panel, ["Código", "Tipo", "Data", "Status", "Detalhe"], linhas,
        "Nenhum atendimento ainda.");
    });
  }

  // ------------------------------------------------------ CLÍNICA / PARCEIRO

  LOADERS.clinica = function (bodyEl) {
    return partnerOptions().catch(() => []).then((partners) => {
      bodyEl.innerHTML = `
        <div class="m15-panel">
          <h3>Nova clínica / parceiro</h3>
          <p class="cad-microcopy">Uma clínica = um parceiro. Horários diferentes NÃO criam unidades duplicadas — a mesma unidade física carrega todas as agendas.</p>
          <form class="m15-form" id="cadFormParc" novalidate>
            ${fld("Nome (razão social ou público)", inp("nome", "", 'required minlength="2"'), { span: 6, req: true })}
            ${fld("Tipo", sel("tipo", [["clinica", "clínica"], ["consultorio", "consultório"], ["outro", "outro"]], "clinica"), 2)}
            ${fld("Status da parceria", sel("status",
              ["prospecto", "em_negociacao", "ativa", "pausada", "encerrada"], "prospecto"), 2)}
            ${fld("Cidade", inp("cidade", ""), 2)}
            ${fld("Observações (serviços, horários, acordo)", inp("observacao", ""), 12)}
            ${submitBtn("Salvar parceiro")}
          </form>
          <p class="m15-muted">Percentuais e repasses são configurados pelo papel gestor na aba Clínicas e Parceiros do Núcleo M15.</p>
        </div>
        <div class="m15-panel">
          <h3>Nova unidade física</h3>
          <form class="m15-form" id="cadFormUni" novalidate>
            ${fld("Parceiro", sel("partner_id", [["", "selecione…"]].concat(partners), "", "required"), { span: 4, req: true })}
            ${fld("Nome da unidade", inp("nome", "", "required"), { span: 4, req: true })}
            ${fld("Bairro", inp("bairro", ""), 2)}
            ${fld("Cidade", inp("cidade", ""), 2)}
            ${submitBtn("Salvar unidade")}
          </form>
        </div>
        ${recentsPanel("Parceiros recentes", "Prospecção e parcerias ativas")}`;

      const formP = bodyEl.querySelector("#cadFormParc");
      markDirtyOn(formP);
      wireSubmit(formP, () => {
        const payload = {
          nome: val(formP, "nome"), tipo: val(formP, "tipo"), status: val(formP, "status"),
        };
        setIf(payload, "cidade", val(formP, "cidade"));
        setIf(payload, "observacao", val(formP, "observacao"));
        return api("/parceiros", { method: "POST", body: JSON.stringify(payload) });
      }, (parc) => {
        successBanner(bodyEl, `<strong>Parceiro ${esc(parc.public_code)} criado</strong> — ${esc(parc.nome)}. Cadastre a unidade física abaixo, se aplicável.`);
        formP.reset();
        // Atualiza só o <select> de parceiro da Unidade (não o corpo inteiro
        // da aba — um reload completo apagaria o banner de sucesso acima
        // antes do operador conseguir vê-lo).
        const uniSel = bodyEl.querySelector('#cadFormUni [name="partner_id"]');
        if (uniSel) {
          partnerOptions().then((partners) => {
            const atual = uniSel.value;
            uniSel.innerHTML = '<option value="">selecione…</option>' +
              partners.map((p) => `<option value="${esc(p[0])}">${esc(p[1])}</option>`).join("");
            uniSel.value = atual;
          }).catch(() => { /* select mantém as opções anteriores */ });
        }
        loadParcRecents(bodyEl);
      });

      const formU = bodyEl.querySelector("#cadFormUni");
      markDirtyOn(formU);
      wireSubmit(formU, () => {
        if (!val(formU, "partner_id")) throw new Error("Selecione o parceiro da unidade.");
        const payload = { partner_id: val(formU, "partner_id"), nome: val(formU, "nome") };
        setIf(payload, "bairro", val(formU, "bairro"));
        setIf(payload, "cidade", val(formU, "cidade"));
        return api("/unidades", { method: "POST", body: JSON.stringify(payload) });
      }, (uni) => {
        successBanner(bodyEl, `<strong>Unidade ${esc(uni.public_code)} criada</strong> — ${esc(uni.nome)}.`);
        formU.reset();
        loadParcRecents(bodyEl);
      });
      return loadParcRecents(bodyEl);
    });
  };

  function loadParcRecents(bodyEl) {
    const panel = bodyEl.querySelector(".cad-recentes");
    return api("/parceiros?tamanho=8").then((d) =>
      fillRecents(panel, ["Código", "Nome", "Tipo", "Status", "Cidade"],
        d.itens.map((p) => [
          `<strong>${esc(p.public_code)}</strong>`, esc(p.nome), esc(p.tipo),
          pill(p.status), esc(p.cidade || "—"),
        ]),
        "Nenhum parceiro ainda."));
  }

  // ------------------------------------------------------------ CONTATO B2B

  LOADERS["contato-b2b"] = function (bodyEl) {
    return partnerOptions().catch(() => []).then((partners) => {
      bodyEl.innerHTML = `
        <div class="m15-panel">
          <h3>Novo contato B2B</h3>
          <p class="cad-microcopy">Pessoa de relacionamento dentro de uma clínica/parceiro — não é paciente.</p>
          <form class="m15-form" id="cadFormB2B" novalidate>
            ${fld("Clínica / parceiro", sel("partner_id", [["", "selecione…"]].concat(partners), "", "required"), { span: 4, req: true })}
            ${fld("Nome do contato", inp("nome", "", 'required minlength="2"'), { span: 4, req: true })}
            ${fld("Cargo / função", inp("cargo", ""), 4)}
            ${fld("Telefone / WhatsApp", inp("telefone", "", 'type="tel" placeholder="(21) 99999-9999"'), 4)}
            ${fld("E-mail", inp("email", "", 'type="email"'), 4)}
            ${fld("Contato principal", sel("principal", [["false", "não"], ["true", "sim"]], "false"), 4)}
            ${fld("Status do relacionamento", sel("rel_status",
              [["", "—"], "primeiro contato", "em conversa", "aguardando retorno", "ativo", "esfriou"], ""), 4)}
            ${fld("Próxima ação", inp("proxima_acao", "", 'placeholder="ex.: enviar proposta"'), 4)}
            ${fld("Data do próximo contato", dateInp("proximo_contato", ""), 4)}
            ${fld("Observações", inp("observacao", ""), 12)}
            ${submitBtn("Salvar contato B2B")}
          </form>
        </div>
        ${recentsPanel("Contatos B2B recentes", "Relacionamento comercial por parceiro")}`;

      const form = bodyEl.querySelector("#cadFormB2B");
      markDirtyOn(form);
      phoneField(form.elements.telefone);
      wireSubmit(form, () => {
        if (!val(form, "partner_id")) throw new Error("Selecione a clínica/parceiro do contato.");
        const payload = {
          partner_id: val(form, "partner_id"),
          nome: val(form, "nome"),
          principal: val(form, "principal") === "true",
        };
        setIf(payload, "cargo", val(form, "cargo"));
        setIf(payload, "telefone", val(form, "telefone"));
        setIf(payload, "email", val(form, "email"));
        const obs = [
          val(form, "rel_status") ? "Relacionamento: " + val(form, "rel_status") : "",
          val(form, "proxima_acao") ? "Próxima ação: " + val(form, "proxima_acao") : "",
          val(form, "proximo_contato") ? "Próximo contato: " + fmtDate(val(form, "proximo_contato")) : "",
          val(form, "observacao"),
        ].filter(Boolean).join(" · ");
        setIf(payload, "observacao", obs);
        return api("/contatos-parceiros", { method: "POST", body: JSON.stringify(payload) });
      }, (contato) => {
        successBanner(bodyEl, `<strong>Contato ${esc(contato.public_code)} criado</strong> — ${esc(contato.nome)}.`);
        form.reset();
        loadB2BRecents(bodyEl);
      });
      return loadB2BRecents(bodyEl);
    });
  };

  function loadB2BRecents(bodyEl) {
    const panel = bodyEl.querySelector(".cad-recentes");
    return api("/contatos-parceiros?tamanho=8").then((d) =>
      fillRecents(panel, ["Código", "Nome", "Cargo", "Principal", "Ativo"],
        d.itens.map((c) => [
          `<strong>${esc(c.public_code)}</strong>`, esc(c.nome), esc(c.cargo || "—"),
          c.principal ? "sim" : "—", pill(c.ativo ? "ativo" : "inativo"),
        ]),
        "Nenhum contato B2B ainda."));
  }

  // -------------------------------------------------------------- FINANCEIRO

  LOADERS.financeiro = function (bodyEl) {
    const pre = state.prefill || {};
    bodyEl.innerHTML = `
      <div class="m15-panel">
        <h3>Novo lançamento financeiro</h3>
        <div class="cad-financeiro-aviso">Atendimentos SoproLife geram lançamentos financeiros
          automaticamente. Use este formulário para despesas, repasses, ajustes e receitas
          avulsas. Exames Pastore entram no fechamento mensal.</div>
        <p class="cad-microcopy">O financeiro NÃO guarda nome, telefone ou CPF. O paciente entra por vínculo técnico (exame/consulta) e o nome exibido é derivado da relação.</p>
        <form class="m15-form" id="cadFormFin" novalidate>
          ${fld("Tipo", sel("tipo", [["receita", "receita"], ["despesa", "despesa"], ["repasse", "repasse"]], "receita"), 2)}
          ${fld("Valor (R$)", inp("valor", "", 'inputmode="decimal" placeholder="250,00" required'), { span: 2, req: true })}
          ${fld("Categoria", inp("categoria", pre.categoria || "Espirometria", 'list="cadCat"'), 3)}
          ${fld("Competência", dateInp("data_competencia", "", { parcial: true }), { span: 3, help: HELP_PARCIAL })}
          ${fld("Origem do preço", sel("origem_preco",
            [["", "—"], "Tabela", "Promoção", "Parceria", "Negociação", "Cortesia"], "Tabela"), 2)}
          ${fld("Status do pagamento", sel("status", ["Recebido", "Pendente", "Parcial", "Cortesia", "Cancelado"], "Recebido"), 3)}
          ${fld("Data de recebimento", dateInp("data_recebimento", ""), 3)}
          ${fld("Forma de pagamento", sel("forma_pagamento", [["", "—"], "Pix", "Dinheiro", "Cartão", "Outro"], "Pix"), 3)}
          ${fld("Descrição (sem dados pessoais)", inp("descricao", ""), { span: 3, help: "A API recusa nome, telefone, CPF ou termo clínico aqui." })}
          <div class="m15-form-full cad-vinculo" id="cadFinVinculo">
            <p class="cad-picker-nova-titulo">Vínculo técnico — exame ou consulta de origem</p>
            <div class="cad-vinculo-atual" id="cadFinVincAtual" ${pre.vinculo_code ? "" : "hidden"}>
              ${pre.vinculo_code ? `<span class="cad-chip-pessoa">Vinculado a <strong>${esc(pre.vinculo_code)}</strong>${pre.vinculo_pessoa ? " · " + esc(pre.vinculo_pessoa) : ""}</span>
              <button type="button" class="m15-btn m15-btn-sec cad-btn-mini" id="cadFinVincLimpar">Remover vínculo</button>` : ""}
            </div>
            <div id="cadFinVincBusca" ${pre.vinculo_code ? "hidden" : ""}>
              <div class="cad-picker-search">
                <input id="cadFinQ" type="search" placeholder="Buscar paciente por nome, telefone ou PES-…">
                <button type="button" class="m15-btn m15-btn-sec" id="cadFinBuscar">Buscar</button>
              </div>
              <div class="cad-picker-results" id="cadFinResultados" hidden></div>
              <div class="cad-picker-results" id="cadFinAtendimentos" hidden></div>
            </div>
          </div>
          ${submitBtn("Salvar lançamento")}
        </form>
        ${datalist("cadCat", ["Espirometria", "Consulta", "Teleconsulta", "Atendimento domiciliar", "Outro"])}
      </div>
      ${recentsPanel("Lançamentos recentes", "Paciente exibido via vínculo técnico — sem PII gravada")}`;

    const form = bodyEl.querySelector("#cadFormFin");
    markDirtyOn(form);
    const vinculo = {
      spirometry_exam_id: pre.spirometry_exam_id || "",
      consultation_id: pre.consultation_id || "",
    };
    const limparBtn = bodyEl.querySelector("#cadFinVincLimpar");
    if (limparBtn) {
      limparBtn.addEventListener("click", () => {
        vinculo.spirometry_exam_id = "";
        vinculo.consultation_id = "";
        bodyEl.querySelector("#cadFinVincAtual").hidden = true;
        bodyEl.querySelector("#cadFinVincBusca").hidden = false;
      });
    }
    // busca de vínculo: paciente → atendimentos dele → escolha do registro
    wireMiniSearch(
      bodyEl.querySelector("#cadFinQ"), bodyEl.querySelector("#cadFinBuscar"),
      bodyEl.querySelector("#cadFinResultados"), (p) => {
        const atEl = bodyEl.querySelector("#cadFinAtendimentos");
        atEl.hidden = false;
        atEl.innerHTML = '<p class="cad-picker-vazio">Carregando atendimentos…</p>';
        Promise.all([
          api(`/espirometrias?person_id=${encodeURIComponent(p.id)}&tamanho=10`),
          api(`/consultas?person_id=${encodeURIComponent(p.id)}&tamanho=10`),
        ]).then(([exames, consultas]) => {
          const linhas = exames.itens.map((e) =>
            `<button type="button" class="cad-cand" data-esp="${esc(e.id)}" data-code="${esc(e.public_code)}">
               <strong>${esc(e.public_code)}</strong><span>espirometria · ${fmtDate(e.data_exame)} · ${esc(e.status)}</span></button>`)
            .concat(consultas.itens.map((c) =>
            `<button type="button" class="cad-cand" data-con="${esc(c.id)}" data-code="${esc(c.public_code)}">
               <strong>${esc(c.public_code)}</strong><span>consulta · ${fmtDate(c.data_consulta)} · ${esc(c.status)}</span></button>`));
          atEl.innerHTML = linhas.length
            ? `<p class="cad-picker-nova-titulo">Atendimentos de ${esc(p.nome_completo)}:</p>` + linhas.join("")
            : `<p class="cad-picker-vazio">${esc(p.nome_completo)} ainda não tem exame ou consulta — cadastre o atendimento primeiro.</p>`;
          atEl.querySelectorAll(".cad-cand").forEach((btn) => {
            btn.addEventListener("click", () => {
              vinculo.spirometry_exam_id = btn.dataset.esp || "";
              vinculo.consultation_id = btn.dataset.con || "";
              const atual = bodyEl.querySelector("#cadFinVincAtual");
              atual.hidden = false;
              atual.innerHTML = `<span class="cad-chip-pessoa">Vinculado a <strong>${esc(btn.dataset.code)}</strong> · ${esc(p.nome_completo)}</span>
                <button type="button" class="m15-btn m15-btn-sec cad-btn-mini" id="cadFinVincLimpar2">Remover vínculo</button>`;
              bodyEl.querySelector("#cadFinVincBusca").hidden = true;
              atual.querySelector("#cadFinVincLimpar2").addEventListener("click", () => {
                vinculo.spirometry_exam_id = "";
                vinculo.consultation_id = "";
                atual.hidden = true;
                bodyEl.querySelector("#cadFinVincBusca").hidden = false;
              });
              state.dirty = true;
            });
          });
        }).catch((err) => {
          atEl.innerHTML = `<p class="cad-picker-vazio">Erro: ${esc(err.message || err)}</p>`;
        });
      });

    wireSubmit(form, () => {
      const valor = parseMoneyBR(val(form, "valor"));
      if (!valor) throw new Error("Informe um valor válido, ex.: 250,00.");
      const payload = {
        tipo: val(form, "tipo"),
        valor,
        status: val(form, "status"),
        idempotency_key: m15().idemKey(),
      };
      setIf(payload, "categoria", val(form, "categoria"));
      setIf(payload, "descricao", val(form, "descricao"));
      setIf(payload, "data_competencia", val(form, "data_competencia"));
      setIf(payload, "data_recebimento", val(form, "data_recebimento"));
      setIf(payload, "forma_pagamento", val(form, "forma_pagamento"));
      setIf(payload, "origem_preco", val(form, "origem_preco"));
      setIf(payload, "spirometry_exam_id", vinculo.spirometry_exam_id);
      setIf(payload, "consultation_id", vinculo.consultation_id);
      if (payload.status === "Recebido" && !payload.data_recebimento) {
        throw new Error('Status "Recebido" exige a data de recebimento.');
      }
      return api("/lancamentos", { method: "POST", body: JSON.stringify(payload) })
        .catch((err) => {
          // M23.1: o backend recusa (409) uma receita duplicada do mesmo
          // exame/consulta. A mensagem chega como JSON dentro de err.message
          // (ver m15-nucleo.js api()); em vez de mostrar o JSON cru, oferece
          // atualizar o lançamento existente com os dados já preenchidos.
          let detalhe = null;
          try { detalhe = JSON.parse(err.message); } catch (_e) { /* mensagem simples */ }
          if (detalhe && detalhe.codigo === "receita_ja_existe") {
            mostrarConflitoReceita(bodyEl, detalhe, {
              status: payload.status,
              data_recebimento: payload.data_recebimento,
              forma_pagamento: payload.forma_pagamento,
            });
            const silencioso = new Error(detalhe.mensagem);
            silencioso.silencioso = true;
            throw silencioso;
          }
          throw err;
        });
    }, (lanc) => {
      successBanner(bodyEl, `<strong>Lançamento ${esc(lanc.public_code)} criado</strong> — ${fmtMoneyBR(lanc.valor)} (${esc(lanc.status)}).`);
      form.reset();
      vinculo.spirometry_exam_id = "";
      vinculo.consultation_id = "";
      state.prefill = null;
      loadFinRecents(bodyEl);
    });
    return loadFinRecents(bodyEl);
  };

  function loadFinRecents(bodyEl) {
    const panel = bodyEl.querySelector(".cad-recentes");
    return api("/lancamentos?tamanho=8&incluir_contexto=true").then((d) =>
      fillRecents(panel, ["Código", "Valor", "Status", "Competência", "Vínculo · Paciente"],
        d.itens.map((e) => {
          const ctx = e.contexto || {};
          const ref = ctx.exame || ctx.consulta || ctx.encaminhamento;
          const vinc = ref
            ? `<strong>${esc(ref.public_code)}</strong>${ref.pessoa ? " · " + esc(ref.pessoa.nome_completo) : ""}`
            : "—";
          return [
            `<strong>${esc(e.public_code)}</strong>`, fmtMoneyBR(e.valor), pill(e.status),
            fmtDate(e.data_competencia), vinc,
          ];
        }),
        "Nenhum lançamento ainda."));
  }

  // ------------------------------------------------------------- navegação

  function activateSection() {
    document.querySelectorAll(".nav-item").forEach((i) => i.classList.remove("active"));
    document.querySelectorAll(".section").forEach((s) => s.classList.remove("active"));
    const navBtn = document.querySelector(`.nav-item[data-section="${SECTION_ID}"]`);
    if (navBtn) navBtn.classList.add("active");
    const sec = sectionEl();
    if (sec) sec.classList.add("active");
  }

  function open(tab, prefill) {
    if (state.dirty && !window.confirm("Há alterações não salvas. Sair mesmo assim?")) return;
    state.dirty = false;
    prefill = prefill || null;
    // Botão contextual antigo ("Novo paciente", "Nova espirometria", "Nova
    // consulta") abre o fluxo ÚNICO já no modo/tipo certo — sem manter um
    // segundo formulário vivo só por compatibilidade.
    const alias = TAB_ALIASES[tab];
    if (alias) {
      tab = alias.tab;
      prefill = Object.assign({}, alias.prefill, prefill || {});
    }
    if (prefill && prefill.partner_name && /pastore/i.test(prefill.partner_name)) {
      prefill = Object.assign({}, prefill, { tipo: "espirometria_pastore" });
      tab = "atendimento";
    }
    state.tab = TABS.some((t) => t[0] === tab) ? tab : "atendimento";
    state.prefill = prefill;
    activateSection();
    render();
    const sec = sectionEl();
    if (sec) sec.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function boot() {
    if (state.booted) return;
    state.booted = true;
    ensureStyles();

    // renderiza quando a seção é aberta pela sidebar/nav-hub
    const navBtn = document.querySelector(`.nav-item[data-section="${SECTION_ID}"]`);
    if (navBtn) navBtn.addEventListener("click", () => open("atendimento"));

    // sessão do núcleo mudou (login/logout) → re-renderiza a Central
    const cli = m15();
    if (cli && cli.onSessionChange) cli.onSessionChange(() => render());

    // botão contextual "Novo lançamento" da página Financeiro
    const finBtn = document.getElementById("financeNovoLancamentoBtn");
    if (finBtn) finBtn.addEventListener("click", () => open("financeiro"));

    // proteção contra fechamento com alterações não salvas
    window.addEventListener("beforeunload", (ev) => {
      if (state.dirty) {
        ev.preventDefault();
        ev.returnValue = "";
      }
    });

    if (sectionEl()?.classList.contains("active")) render();
  }

  window.SoproCentral = { open, render };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
