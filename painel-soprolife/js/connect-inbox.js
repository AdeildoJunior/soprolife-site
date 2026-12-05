/* SoproLife Connect — caixa de entrada unificada (CONNECT-02-B/02-C, simulação).
 *
 * Consome somente as rotas /connect/* do Núcleo M15 através de
 * window.SoproM15.api (sessão HttpOnly + CSRF em memória). O servidor é a
 * autoridade de RBAC, marca, identidade, consentimento e bloqueio; esta tela
 * só reflete o que ele diz.
 *
 * Regras de apresentação:
 * - todo conteúdo de terceiro (mensagens, rascunhos, nomes) entra por
 *   textContent — nada de innerHTML com dado, links automáticos ou HTML;
 * - nada é guardado no navegador (sem localStorage/sessionStorage/cache): o
 *   texto em digitação vive só em memória e some ao sair da sessão;
 * - nada sai sem ato humano, e toda resposta leva Idempotency-Key e é SIMULADA;
 * - a busca vai no corpo de um POST: nome nunca aparece em URL ou log.
 *
 * Atualização automática (CONNECT-02-C): a cada ciclo a fila é relida e a
 * conversa aberta só é recarregada quando o carimbo (versão) muda. Texto
 * digitado, seleção, filtros e rolagem são preservados. O ciclo pausa com a
 * aba oculta, fora da seção Connect ou sem sessão.
 */
(function () {
  "use strict";

  var m15 = function () { return window.SoproM15; };
  var api = function (path, opts) { return m15().api("/connect" + path, opts); };

  var LABEL = {
    state: { new: "Nova", triage: "Triagem", awaiting_human: "Aguardando", human_active: "Em atendimento",
             resolved: "Encerrada", blocked: "Bloqueada" },
    channel: { whatsapp: "WhatsApp", instagram: "Instagram", webchat: "Chat do site" },
    channelShort: { whatsapp: "WA", instagram: "IG", webchat: "Web" },
    identity: { unknown: "Não identificado", suggested: "Sugestão de cadastro", ambiguous: "Telefone compartilhado",
                confirmed: "Identidade confirmada" },
    reason: { urgency_signal: "Sinal de urgência", clinical_question: "Dúvida clínica",
              opt_out_requested: "Pediu para não receber", untrusted_instruction_detected: "Instrução suspeita",
              identity_required: "Identidade a confirmar", human_requested: "Pediu atendente",
              operator_decision: "Transferida pelo atendente" },
    consent: { concedido: "Consentimento concedido", revogado: "Consentimento revogado",
               desconhecido: "Consentimento não registrado" },
    tenant: { soprolife: "SoproLife", eeglife: "EEGLife" },
    intent: { boas_vindas: "Boas-vindas", agendamento: "Agendamento", unidades: "Unidades", horarios: "Horários",
              precos: "Valores", telemedicina: "Telemedicina", urgencia: "Urgência", clinica: "Dúvida clínica",
              transferencia: "Transferência", midia: "Arquivo recebido" },
  };
  var BLOCK = {
    conversation_blocked: "Conversa bloqueada (opt-out). Nada pode ser enviado.",
    sender_suppressed: "Contato pediu para não receber mensagens neste canal.",
    person_archived: "Cadastro arquivado: não responder por este canal.",
    identity_required: "Telefone compartilhado: confirme a pessoa antes de responder.",
    do_not_contact: "Cadastro marcado como “não contatar”.",
    consent_revoked: "Consentimento do canal revogado.",
    service_window_closed_template_required: "Janela de 24 h encerrada: só modelo aprovado.",
  };
  var ERRORS = Object.assign({}, BLOCK, {
    template_not_found: "Modelo inexistente para esta marca.", template_not_approved: "Modelo não aprovado para atendimento.",
    template_params_mismatch: "Preencha todos os campos do modelo.",
    template_param_invalid: "Campo do modelo inválido (uma linha, até 60 caracteres, sem números longos).",
    template_channel_unsupported: "Este canal não usa modelos.",
    assign_before_reply: "Assuma a conversa antes de responder.",
    conversation_already_assigned: "Outro atendente já assumiu esta conversa.",
    conversation_not_assignable: "Esta conversa não pode ser assumida no estado atual.",
    conversation_not_found: "Conversa não encontrada nesta marca.",
    draft_not_pending: "Este rascunho não está mais pendente.",
    draft_text_mismatch: "O texto não corresponde ao rascunho aprovado.",
    draft_content_unavailable: "O conteúdo do rascunho está indisponível.",
    draft_knowledge_stale: "A base mudou desde a sugestão (artigo ou fato vencido/alterado). Nada foi enviado: escreva a resposta ou aguarde nova sugestão.",
    draft_knowledge_unverifiable: "Não foi possível conferir a base agora. Nada foi enviado: escreva a resposta.",
    draft_knowledge_ref_invalid: "Referência da base inválida. Nada foi enviado.",
    reply_text_invalid: "Escreva uma resposta de até 1.000 caracteres.",
    reply_key_conflict: "Reenvio divergente recusado.",
    idempotency_key_required: "Envio recusado: falta a chave de idempotência.",
    delivery_not_retryable: "Esta entrega não pode ser reenviada agora.",
    delivery_not_cancellable: "Esta entrega não pode mais ser cancelada.",
    person_not_candidate: "Essa pessoa não corresponde ao telefone observado.",
    person_not_found: "Cadastro não encontrado ou não elegível.",
    connect_cursor_invalid: "A lista mudou; recarregue a fila.",
    connect_search_invalid: "Busca inválida (até 60 caracteres).",
    identity_question_not_needed: "A pergunta de identificação só vale para telefone compartilhado.",
    human_approval_required: "Envio exige ato humano.",
  });
  var DELIVERY_ERROR = Object.assign({}, BLOCK, {
    provider_unavailable: "provedor indisponível", provider_rejected: "recusada pelo provedor",
    attempts_exhausted: "tentativas esgotadas", send_timeout: "tempo esgotado sem resposta",
    send_exception: "erro durante o envio", lease_expired: "envio interrompido (reinício)",
    needs_human: "o provedor não confirmou", opt_out_requested: "o contato pediu para não receber",
    erased: "conteúdo eliminado", human_cancel: "cancelada pelo atendente",
    content_unavailable: "conteúdo indisponível", proved_absent: "não chegou; nova tentativa",
    // CONNECT-05-C — a base mudou entre a aprovação e o despacho: nada saiu; nova revisão humana.
    draft_knowledge_stale: "a base mudou antes do envio; revise e responda de novo",
    draft_knowledge_unverifiable: "não foi possível conferir a base; revise e responda de novo",
    draft_knowledge_ref_invalid: "referência da base inválida",
    // CONNECT-03-A — Cloud API (códigos fechados do adaptador).
    recipient_unavailable: "endereço do contato indisponível", recipient_unreachable: "número sem WhatsApp ou inacessível",
    recipient_not_fictitious: "destinatário fora da simulação", graph_timeout: "a Meta não respondeu a tempo",
    graph_gateway_error: "erro de rede sem resposta da Meta", graph_unreachable: "Meta inacessível",
    graph_throughput_limited: "limite de envio da Meta", graph_pair_rate_limited: "muitas mensagens para este contato",
    graph_app_rate_limited: "limite de chamadas do app", graph_account_rate_limited: "limite da conta",
    graph_service_unavailable: "Meta indisponível", graph_server_error: "erro da Meta", graph_unknown_error: "erro desconhecido da Meta",
    graph_auth_failed: "credencial da Meta recusada", graph_account_restricted: "conta restrita na Meta",
    graph_payment_issue: "pagamento da conta pendente", graph_request_invalid: "pedido recusado pela Meta",
    graph_error_unknown: "recusada pela Meta", graph_ecosystem_limit: "não entregue pela Meta (limite)",
    template_rejected: "modelo recusado pela Meta", provider_failed: "falha informada pela Meta",
  });
  var PROVIDER = { accepted: "Aceita pela Meta", sent: "Enviada ✓", delivered: "Entregue ✓✓", read: "Lida ✓✓" };
  // CONNECT-UX-FINAL — prévia AUTORIZADA da fila (o servidor decide) e autoria de cada mensagem.
  var PREVIEW_BY = { contact: "", human: "Equipe: ", soprana: "Soprana: ", soprana_auto: "Soprana (automática): ",
                     business_app: "App Business: " };
  var PREVIEW_HIDDEN = { blocked: "Conversa bloqueada", sensitive: "Mensagem sensível — abra a conversa",
                         media: "Mídia recebida", unavailable: "Conteúdo indisponível", template: "Modelo aprovado enviado" };
  var IDENTITY_SHORT = { suggested: "Sugestão de cadastro", ambiguous: "Telefone compartilhado", unknown: "Sem cadastro" };
  // Indicadores clicáveis = filtros da fila (mesmos grupos do servidor).
  var KPIS = [
    ["all", "Todas", {}, function (c) { return c.total; }],
    ["urgent", "Urgentes", { priority: "urgent", state: "open" }, function (c) { return c.urgent_open; }],
    ["waiting", "Aguardando", { state: "waiting", assigned: "none" }, function (c) { return c.unassigned_waiting; }],
    ["mine", "Comigo", { state: "human_active", assigned: "me" }, function (c) { return c.mine_active; }],
    ["unread", "Não lidas", { unread: "1" }, function (c) { return c.unread; }],
    ["blocked", "Bloqueadas", { state: "blocked" }, function (c) { return c.by_state.blocked; }],
    ["resolved", "Encerradas", { state: "resolved" }, function (c) { return c.by_state.resolved; }],
  ];
  var POLL = { ms: 5000, timer: null, ticks: 0, running: false };

  function fresh() {
    return { tenant: null, channel: "", kpi: "all", query: "", items: [], cursor: null, counts: null,
             selected: null, detail: null, composerDraft: null, typed: {}, tpl: {}, proposal: null, lastResponse: null, busy: false, loadingMore: false, epoch: 0,
             side: { wide: true, narrow: false }, refreshing: false, people: {}, agendaDay: {} };
  }
  var state = fresh();

  // ------------------------------------------------------------------ DOM seguro
  function el(tag, attrs) {
    var node = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (k) {
      var v = attrs[k];
      if (v === null || v === undefined || v === false) return;
      if (k === "text") node.textContent = String(v);
      else if (k === "class") node.className = v;
      else if (k.slice(0, 2) === "on" && typeof v === "function") node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v === true ? "" : String(v));
    });
    for (var i = 2; i < arguments.length; i++) {
      var c = arguments[i];
      if (c === null || c === undefined || c === false) continue;
      if (Array.isArray(c)) c.forEach(function (x) { if (x) node.appendChild(x); });
      else node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    }
    return node;
  }
  function root() { return document.getElementById("connectRoot"); }
  function $(sel) { var r = root(); return r && r.querySelector(sel); }
  function fmt(iso, opts) {
    if (!iso) return "—";
    return new Date(iso).toLocaleString("pt-BR", Object.assign({ timeZone: "America/Sao_Paulo" },
      opts || { dateStyle: "short", timeStyle: "short" }));
  }
  function time(iso) { return fmt(iso, { hour: "2-digit", minute: "2-digit" }); }
  function errorText(err) {
    var raw = err && (err.message || "");
    var key = Object.keys(ERRORS).find(function (k) { return raw.indexOf(k) !== -1 || (err && err.code === k); });
    if (key) return ERRORS[key];
    if (err && err.status === 403) return "Seu papel não permite esta ação.";
    return "Não foi possível concluir. Tente novamente.";
  }
  function announce(text, kind) {
    var live = $(".cx-status");
    if (!live) return;
    live.textContent = text || "";
    live.dataset.kind = kind || "info";
  }
  function me() { var u = m15().getUser && m15().getUser(); return u && u.id; }
  function tq(path) { return path + (path.indexOf("?") === -1 ? "?" : "&") + "tenant=" + encodeURIComponent(state.tenant); }

  // ------------------------------------------------------------------ marca (dentro do seletor de caixa)
  function allowedTenants() {
    var life = window.LifeCommandCenter;
    var ctx = life && life.allowedContexts ? life.allowedContexts() : ["soprolife"];
    return ctx.filter(function (t) { return t === "soprolife" || t === "eeglife"; });
  }
  function defaultTenant() {
    var life = window.LifeCommandCenter, allowed = allowedTenants();
    var current = life && life.getContext ? life.getContext() : "soprolife";
    return allowed.indexOf(current) !== -1 ? current : (allowed[0] || "soprolife");
  }

  // ------------------------------------------------------------------ esqueleto
  function shell() {
    var r = root();
    r.textContent = "";
    var tenants = allowedTenants();
    var box = el("select", { name: "inbox", class: "cx-box", "aria-label": "Caixa de entrada",
      onchange: function () {
        var parts = box.value.split("|");
        var tenantChanged = parts[0] !== state.tenant;
        state.tenant = parts[0]; state.channel = parts[1] || "";
        if (tenantChanged) { state.selected = null; state.detail = null; renderPane(); }
        loadQueue(true);
      } },
      tenants.map(function (t) {
        return el("optgroup", { label: LABEL.tenant[t] },
          [["", "Todos os canais"], ["whatsapp", "WhatsApp"], ["instagram", "Instagram"], ["webchat", "Chat do site"]]
            .filter(function (o) { return t === "soprolife" || o[0] === "" || o[0] === "whatsapp"; })
            .map(function (o) {
              return el("option", { value: t + "|" + o[0],
                                    text: (tenants.length > 1 ? LABEL.tenant[t] + " · " : "") + o[1] });
            }));
      }));
    box.value = state.tenant + "|" + state.channel;
    var searchTimer = null;
    var search = el("input", { type: "search", class: "cx-search", name: "q", maxlength: "60", autocomplete: "off",
      "aria-label": "Buscar conversa", placeholder: "Buscar contato", title: "Final do telefone, nome ou código de cadastro confirmado",
      oninput: function () {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(function () {
          var v = search.value.trim();
          if (v === state.query || (v.length === 1)) return;
          state.query = v; loadQueue(true);
        }, 300);
      } });
    search.value = state.query;
    r.appendChild(el("h2", { id: "connectTitle", class: "cx-sr", text: "SoproLife Connect — caixa de entrada" }));
    r.appendChild(el("div", { class: "cx-app" },
      el("aside", { class: "cx-list", "aria-label": "Conversas" },
        el("div", { class: "cx-list-head" }, search, box),
        el("div", { class: "cx-kpis", role: "group", "aria-label": "Filtros rápidos" }),
        el("p", { class: "cx-status", role: "status", "aria-live": "polite" }),
        el("ul", { class: "cx-items", role: "listbox", "aria-label": "Fila de conversas" }),
        el("button", { type: "button", class: "cx-more", hidden: true, text: "Carregar mais",
                       onclick: function () { loadQueue(false); } })),
      el("section", { class: "cx-pane", "aria-label": "Conversa selecionada" })));
    r.dataset.view = state.selected ? "detail" : "list";
    renderPane();
    fit();
  }
  // Ocupa a altura disponível da janela; a rolagem é interna (lista, conversa, painel).
  // No celular a caixa usa a altura da janela inteira (a página rola até ela).
  // Barra fixa/grudada do topo do Centro de Comando: a caixa nunca fica por baixo dela.
  function stickyOffset() {
    var node = document.elementFromPoint(window.innerWidth / 2, 2);
    while (node && node !== document.body && node !== document.documentElement) {
      if (root() && root().contains(node)) return 0;
      var pos = getComputedStyle(node).position;
      if (pos === "fixed" || pos === "sticky") return Math.max(0, node.getBoundingClientRect().bottom);
      node = node.parentElement;
    }
    return 0;
  }
  function narrow() { return window.innerWidth <= 820; }
  function fit() {
    var app = $(".cx-app");
    if (!app) return;
    var top = app.getBoundingClientRect().top + window.scrollY;
    var h = narrow() ? window.innerHeight - stickyOffset() - 8 : Math.max(460, window.innerHeight - top - 12);
    app.style.setProperty("--cx-h", Math.max(360, h) + "px");
  }
  function intoView() {
    var app = $(".cx-app");
    if (!app || !narrow()) return;
    var gap = app.getBoundingClientRect().top - stickyOffset();
    if (Math.abs(gap) > 4) window.scrollBy(0, gap);
  }
  function reveal() { fit(); intoView(); }
  function renderPane() {
    var pane = $(".cx-pane");
    if (!pane) return;
    if (state.detail) return renderDetail();
    pane.textContent = "";
    pane.appendChild(el("div", { class: "cx-empty" },
      el("strong", { text: "Selecione uma conversa" }),
      el("p", { text: "Urgentes primeiro, depois quem aguarda atendimento. Respostas são simuladas." })));
  }

  // ------------------------------------------------------------------ fila
  function kpis(c) {
    // CONNECT-RC-01 — atualiza NO LUGAR. Recriar os botões a cada releitura automática fazia o
    // clique se perder quando a troca caía entre o mousedown e o mouseup (o Firefox não dispara
    // "click" se o alvo original saiu do documento) e tirava o foco do teclado.
    var box = $(".cx-kpis");
    if (!box) return;
    if (!c) { box.textContent = ""; return; }
    KPIS.forEach(function (k) {
      var b = box.querySelector('button[data-kpi="' + k[0] + '"]');
      if (!b) {
        b = el("button", { type: "button", class: "cx-kpi cx-kpi-" + k[0], "data-kpi": k[0],
          onclick: function () { state.kpi = state.kpi === k[0] && k[0] !== "all" ? "all" : k[0]; loadQueue(true); } },
          el("span", { text: k[1] }), el("strong"));
        var att = box.querySelector(".cx-kpi-attention");
        box.insertBefore(b, att);
      }
      b.setAttribute("aria-pressed", String(state.kpi === k[0]));
      var n = String(k[3](c) || 0), strong = b.querySelector("strong");
      if (strong.textContent !== n) strong.textContent = n;
    });
    var attention = box.querySelector(".cx-kpi-attention");
    if (c.delivery_attention) {
      if (!attention) {
        attention = el("span", { class: "cx-kpi cx-kpi-attention", title: "Entregas com falha ou resultado incerto" },
          el("span", { text: "Entregas a revisar" }), el("strong"));
        box.appendChild(attention);
      }
      attention.querySelector("strong").textContent = String(c.delivery_attention);
    } else if (attention) {
      attention.remove();
    }
  }
  function queueBody(cursor, limit) {
    var kpi = KPIS.find(function (k) { return k[0] === state.kpi; }) || KPIS[0];
    return Object.assign({ limit: limit || 25, cursor: cursor || null, channel: state.channel || null,
                           q: state.query || null }, kpi[2]);
  }
  function fetchPage(cursor, limit) {
    return api(tq("/inbox/search"), { method: "POST", body: JSON.stringify(queueBody(cursor, limit)) });
  }
  var queueSeq = 0;
  function loadQueue(reset) {
    // Só a carga mais recente vale: troca rápida de filtro não soma respostas.
    var epoch = state.epoch, seq = ++queueSeq;
    if (reset) { state.cursor = null; state.items = []; var ul = $(".cx-items"); if (ul) ul.scrollTop = 0; }
    // CONNECT-07-B — "Carregar mais" em andamento tem prioridade sobre a releitura
    // silenciosa (que antes descartava esta resposta e deixava o botão travado).
    if (!reset) state.loadingMore = true;
    var more = $(".cx-more");
    if (more) more.disabled = true;
    return fetchPage(reset ? null : state.cursor).then(function (res) {
      if (epoch !== state.epoch || seq !== queueSeq) return;
      state.items = state.items.concat(res.itens);
      state.cursor = res.next_cursor;
      state.counts = res.counts;
      kpis(res.counts);
      renderItems();
      if (more) more.hidden = !res.next_cursor;
    }).catch(function (err) {
      if (epoch !== state.epoch || seq !== queueSeq) return;
      announce(errorText(err), "error");
    }).then(function () {
      // Sempre: o botão nunca fica desabilitado por uma resposta descartada.
      if (!reset) state.loadingMore = false;
      var m = $(".cx-more"); if (m) m.disabled = false;
    });
  }
  // Releitura silenciosa: mesmos filtros, mesma quantidade carregada, rolagem preservada.
  function refreshQueue() {
    if (state.loadingMore) return Promise.resolve();      // não atropela o "Carregar mais"
    var epoch = state.epoch, seq = ++queueSeq, want = Math.max(25, state.items.length);
    var items = [], pages = 0;
    function step(cursor) {
      return fetchPage(cursor, Math.min(50, want - items.length < 25 ? 25 : want - items.length)).then(function (res) {
        if (epoch !== state.epoch || seq !== queueSeq) return null;
        items = items.concat(res.itens); pages++;
        if (res.next_cursor && items.length < want && pages < 6) return step(res.next_cursor);
        return res;
      });
    }
    return step(null).then(function (last) {
      if (!last || epoch !== state.epoch || seq !== queueSeq) return;
      state.items = items; state.cursor = last.next_cursor; state.counts = last.counts;
      var ul = $(".cx-items"), top = ul ? ul.scrollTop : 0;
      kpis(last.counts);
      renderItems();
      if (ul) ul.scrollTop = top;
      var more = $(".cx-more"); if (more) more.hidden = !last.next_cursor;
    }).catch(function () { /* silencioso: o próximo ciclo tenta de novo */ });
  }
  // Nome só de cadastro CONFIRMADO por humano (o servidor só o envia nesse caso); senão, a máscara.
  function title(c) { return c.person ? c.person.nome : c.contact; }
  function previewLine(c) {
    var p = c.preview;
    if (!p) return null;
    if (p.hidden) return el("span", { class: "cx-item-preview is-hidden", "data-by": p.by, text: PREVIEW_HIDDEN[p.hidden] || "—" });
    return el("span", { class: "cx-item-preview", "data-by": p.by },
      PREVIEW_BY[p.by] ? el("b", { text: PREVIEW_BY[p.by] }) : null, p.text || "");
  }
  function renderItems() {
    var ul = $(".cx-items");
    if (!ul) return;
    ul.textContent = "";
    if (!state.items.length) {
      ul.appendChild(el("li", { class: "cx-none", text: state.query ? "Nenhuma conversa encontrada." : "Nenhuma conversa com estes filtros." }));
      return;
    }
    state.items.forEach(function (c) {
      var mine = c.assigned_to && c.assigned_to === me();
      var meta = [LABEL.state[c.state]];
      if (c.handoff_reason) meta.push(LABEL.reason[c.handoff_reason] || c.handoff_reason);
      var unread = c.id === state.selected ? 0 : (c.unread || 0);
      var li = el("li", { class: "cx-item" + (c.id === state.selected ? " is-active" : "") +
                          (c.priority === "urgent" && ["resolved", "blocked"].indexOf(c.state) === -1 ? " is-urgent" : "") +
                          (unread ? " is-unread" : ""),
                          role: "option", "aria-selected": String(c.id === state.selected), tabindex: "0",
                          "data-id": c.id, "data-state": c.state,
                          onclick: function () { select(c.id); },
                          onkeydown: function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(c.id); } } },
        el("span", { class: "cx-avatar cx-ch-" + c.channel, "aria-hidden": "true", text: LABEL.channelShort[c.channel] || "?" }),
        el("span", { class: "cx-item-main" },
          el("span", { class: "cx-item-row" },
            el("strong", { class: "cx-item-name", text: title(c) }),
            el("time", { datetime: (c.preview && c.preview.at) || c.last_inbound_at || "",
                         text: time((c.preview && c.preview.at) || c.last_inbound_at) })),
          previewLine(c),
          el("span", { class: "cx-item-row cx-item-meta" },
            el("span", { text: (c.person ? c.contact + " · " : (IDENTITY_SHORT[c.identity] ? IDENTITY_SHORT[c.identity] + " · " : "")) +
                               LABEL.channel[c.channel] + " · " + meta.join(" · ") }),
            el("span", { class: "cx-badges" },
              c.priority === "urgent" ? el("b", { class: "cx-badge cx-badge-urgent", text: "Urgente" }) : null,
              c.delivery_attention ? el("b", { class: "cx-badge cx-badge-fail", title: "Entrega com falha ou incerta", text: "Envio" }) : null,
              c.pending_drafts ? el("b", { class: "cx-badge cx-badge-draft", title: "Sugestão da Soprana", text: "Soprana" }) : null,
              mine ? el("b", { class: "cx-badge cx-badge-mine", text: "Comigo" }) : null,
              c.state === "blocked" ? el("b", { class: "cx-badge cx-badge-block", text: "Bloqueada" }) : null,
              unread ? el("b", { class: "cx-unread", "aria-label": unread + " não lida(s)", text: String(unread) }) : null))));
      ul.appendChild(li);
    });
  }

  // ------------------------------------------------------------------ detalhe
  function select(id) {
    if (state.selected && state.selected !== id) saveTyped();
    state.selected = id; state.composerDraft = null; state.detail = null;
    root().dataset.view = "detail";
    intoView();
    var item = state.items.find(function (c) { return c.id === id; });
    if (item) item.unread = 0;      // o servidor marca como lida ao abrir
    renderItems();
    return loadDetail();
  }
  function saveTyped() {
    var t = $(".cx-compose textarea");
    if (t && state.detail && !t.disabled) state.typed[state.detail.id] = t.value;
  }
  function loadDetail() {
    var epoch = state.epoch, id = state.selected;
    return api(tq("/conversations/" + encodeURIComponent(id))).then(function (d) {
      if (epoch !== state.epoch || id !== state.selected) return;
      var same = state.detail && state.detail.id === d.id;
      state.detail = d;
      renderDetail(same);
    }).catch(function (err) { announce(errorText(err), "error"); });
  }
  function act(path, body, okText, headers) {
    if (state.busy) return Promise.resolve(false);
    state.busy = true;
    return api(tq("/conversations/" + encodeURIComponent(state.selected) + path), {
      method: "POST", body: JSON.stringify(body || {}), headers: headers || {},
    }).then(function (res) {
      state.lastResponse = res;
      announce(okText, "ok");
      return Promise.all([loadDetail(), refreshQueue()]).then(function () { return true; });
    }).catch(function (err) {
      announce(errorText(err), "error");
      return loadDetail().then(function () { return false; });
    }).finally(function () { state.busy = false; });
  }
  function newKey() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    var b = new Uint8Array(16); crypto.getRandomValues(b); b[6] = (b[6] & 15) | 64; b[8] = (b[8] & 63) | 128;
    var h = Array.prototype.map.call(b, function (x) { return (x + 256).toString(16).slice(1); }).join("");
    return h.slice(0, 8) + "-" + h.slice(8, 12) + "-" + h.slice(12, 16) + "-" + h.slice(16, 20) + "-" + h.slice(20);
  }
  // Painel do contato: preferência separada para tela larga (coluna, começa
  // aberto) e estreita (gaveta sobre a conversa, começa fechado).
  var WIDE = window.matchMedia("(min-width: 1181px)");
  function sideKey() { return WIDE.matches ? "wide" : "narrow"; }
  function sideIsOpen() { return state.side[sideKey()]; }
  function toggleSide() { state.side[sideKey()] = !sideIsOpen(); renderDetail(true); }
  (WIDE.addEventListener ? WIDE.addEventListener.bind(WIDE, "change") : WIDE.addListener.bind(WIDE))(function () {
    if (state.detail && $(".cx-pane-grid")) renderDetail(true);
  });

  function deliveryLine(m, mine) {
    var d = m.delivery;
    if (!d) return el("span", { text: "simulada" });
    var why = d.error ? (DELIVERY_ERROR[d.error] || d.error) : "";
    var pfail = d.provider_status === "failed";
    var sentText = pfail ? "Falhou na entrega: " + (DELIVERY_ERROR[d.provider_error] || "falha informada pela Meta") +
                           " — escreva de novo"
      : d.provider_status ? PROVIDER[d.provider_status] + " (simulado)" : "Entregue (simulado)";
    var text = {
      queued: "Na fila de envio", sending: "Enviando…", sent: sentText,
      retry_wait: "Nova tentativa às " + time(d.next_attempt_at) + " (" + d.attempts + "ª falhou: " + why + ")",
      failed: "Falhou: " + why,
      uncertain: d.needs_human ? "Entrega incerta: " + why : "Verificando se chegou…",
      cancelled: "Não enviada: " + why,
    }[d.state] || d.state;
    var box = el("span", { class: "cx-delivery cx-delivery-" + d.state + (pfail ? " cx-delivery-failed" : "") +
                           (d.provider_status === "read" ? " cx-delivery-read" : ""),
                           "data-delivery": d.state, "data-provider": d.provider_status || "" },
                 (d.template ? "Modelo · " : "") + text);
    if (mine && (d.state === "failed" || (d.state === "uncertain" && d.needs_human))) {
      box.appendChild(el("button", { type: "button", class: "cx-link", "data-act": "redeliver",
        text: d.state === "uncertain" ? "Confirmar reenvio" : "Reenviar",
        onclick: function () {
          if (d.state === "uncertain" && !window.confirm("Não sabemos se esta mensagem chegou. Reenviar com a mesma chave? " +
              "Um provedor que respeita a chave ignora a duplicata.")) return;
          act("/deliveries/" + encodeURIComponent(d.id) + "/retry", null, "Reenvio solicitado (simulado).");
        } }));
    }
    if (mine && ["queued", "retry_wait", "failed", "uncertain"].indexOf(d.state) !== -1) {
      box.appendChild(el("button", { type: "button", class: "cx-link", "data-act": "cancel-delivery", text: "Cancelar envio",
        onclick: function () {
          if (window.confirm("Cancelar o envio desta mensagem?"))
            act("/deliveries/" + encodeURIComponent(d.id) + "/cancel", null, "Envio cancelado.");
        } }));
    }
    return box;
  }

  // CONNECT-05-B/05-C — correção humana → PROPOSTA de aprendizado (outra pessoa aprova; nada muda sozinho).
  // A proposta começa EM BRANCO: a resposta enviada ao contato é individual e nunca é copiada para cá.
  var PROPOSAL_REASONS = [["desatualizado", "Informação desatualizada"], ["incompleto", "Resposta incompleta"],
    ["confuso", "Texto pouco claro"], ["outro", "Outro motivo institucional"]];
  // CONNECT-05-D — do atendimento sai só um SINAL: a sugestão (kb:artigo@versão) e um motivo da lista.
  // Nenhum texto: o que foi escrito a partir de uma conversa nunca entra na base; quem redige é a
  // equipe editorial na Soprana Intelligence.
  function proposalForm(p) {
    var reason = el("select", { name: "note", "aria-label": "Motivo do sinal" });
    PROPOSAL_REASONS.forEach(function (r) { reason.appendChild(el("option", { value: r[0], text: r[1] })); });
    var form = el("form", { class: "cx-proposal", "aria-label": "Sinalizar a sugestão à base",
      onsubmit: function (e) {
        e.preventDefault();
        m15().api(tq("/connect/soprana/proposals"), { method: "POST", body: JSON.stringify({
          origin: "draft_correction", origin_ref: p.ref, note: reason.value }) })
          .then(function () { state.proposal = null; announce("Sinal enviado. A equipe editorial revisa o artigo; nada muda sozinho.", "ok"); renderDetail(true); })
          .catch(function (err) { announce(PROPOSAL_ERR(err), "error"); });
      } },
      el("strong", { text: "Você corrigiu a sugestão “" + p.title + "”. Sinalizar à base da Soprana?" }),
      el("p", { class: "cx-proposal-warn", text: "Só o motivo é enviado — nenhum texto da conversa ou da sua resposta." }),
      reason,
      el("div", { class: "cx-draft-actions" },
        el("button", { type: "submit", class: "cx-primary", "data-act": "propose", text: "Sinalizar à base" }),
        el("button", { type: "button", class: "cx-ghost", "data-act": "skip-proposal", text: "Agora não",
          onclick: function () { state.proposal = null; renderDetail(true); } })));
    return form;
  }
  function PROPOSAL_ERR(err) {
    var raw = (err && err.message) || "";
    if (raw.indexOf("states_unapproved_fact") !== -1 || raw.indexOf("contains_contact") !== -1)
      return "A proposta tem número, contato ou link: remova (dados do paciente nunca vão para a base).";
    if (raw.indexOf("copies_conversation") !== -1)
      return "A proposta repete trecho da conversa ou da resposta enviada: reescreva do zero, em termos gerais.";
    if (raw.indexOf("base_superseded") !== -1)
      return "A base já mudou desde esta sugestão: a correção vale para a versão atual? Veja a Soprana Intelligence.";
    if (raw.indexOf("contains_personal_data") !== -1)
      return "A proposta parece ter nome ou documento de alguém: remova (a base é institucional).";
    if (raw.indexOf("soprana_body_invalid") !== -1) return "Texto da proposta de 20 a 2.000 caracteres.";
    return errorText(err);
  }

  // CONNECT-03-A — fora da janela de 24 h: só modelo aprovado, escolhido e enviado por humano.
  function templateForm(d, templates) {
    var saved = state.tpl[d.id] || { i: 0, params: [] };
    var pick = el("select", { name: "template", "aria-label": "Modelo aprovado" });
    templates.forEach(function (t, i) { pick.appendChild(el("option", { value: String(i), text: t.name.replace(/_/g, " ") })); });
    pick.value = String(Math.min(saved.i, templates.length - 1));
    var preview = el("p", { class: "cx-tpl-preview" }), fields = el("div", { class: "cx-tpl-fields" });
    var sendTpl = el("button", { type: "submit", class: "cx-primary", "data-act": "send-template", text: "Enviar modelo" });
    function current() { return templates[Number(pick.value)]; }
    function draw() {
      var t = current();
      fields.textContent = "";
      for (var i = 0; i < t.params; i++) {
        fields.appendChild(el("input", { type: "text", maxlength: "60", "data-param": String(i), value: saved.params[i] || "",
          "aria-label": "Campo " + (i + 1) + " do modelo", placeholder: "Campo " + (i + 1) + " (ex.: primeiro nome)",
          oninput: sync }));
      }
      preview.textContent = t.preview.replace(/\{\{(\d)\}\}/g, "[campo $1]");
      sync();
    }
    function values() { return Array.prototype.map.call(fields.querySelectorAll("input"), function (x) { return x.value.trim(); }); }
    function sync() {
      saved = { i: Number(pick.value), params: values() };
      state.tpl[d.id] = saved;
      sendTpl.disabled = values().some(function (v) { return !v; });
    }
    pick.addEventListener("change", function () { saved = { i: Number(pick.value), params: [] }; draw(); });
    draw();
    return el("form", { class: "cx-tpl", "aria-label": "Enviar modelo aprovado",
      onsubmit: function (e) {
        e.preventDefault();
        var t = current();
        act("/template", { name: t.name, language: t.language, params: values() }, "Modelo aprovado enviado (simulado).",
            { "Idempotency-Key": newKey() }).then(function (ok) {
          if (!ok) return;
          delete state.tpl[d.id];
          Array.prototype.forEach.call(document.querySelectorAll("#connect .cx-tpl input"), function (x) { x.value = ""; });
          var b = $("#connect [data-act=send-template]"); if (b) b.disabled = true;
        });
      } },
      el("strong", { text: "Janela de 24 h encerrada — enviar modelo aprovado" }), pick, preview, fields, sendTpl);
  }

  // CONNECT-UX-FINAL — matriz de ações por estado (o servidor continua sendo a autoridade):
  //  triagem/aguardando → Assumir · em atendimento comigo → Devolver, Encerrar ·
  //  com outro atendente, encerrada ou bloqueada → nenhuma ação de atendimento.
  function allowedActions(d, mine, canWrite) {
    var open = ["triage", "awaiting_human"].indexOf(d.state) !== -1;
    return { assign: canWrite && open, handoff: canWrite && mine, resolve: canWrite && mine };
  }
  function authorTag(m) {
    var by = m.by || (m.direction === "in" ? "contact" : m.origin === "business_app" ? "business_app" : "human");
    var who = m.author && m.author === me() ? "você" : (m.author_name || "atendente");
    var text = { contact: "Contato", business_app: "App Business",
                 human: who === "você" ? "Você" : who,
                 soprana: "Soprana · aprovada por " + who,
                 soprana_auto: "Soprana · automática (simulação)" }[by] || "";
    return text ? el("span", { class: "cx-author cx-author-" + by, "data-by": by, text: text }) : null;
  }

  function renderDetail(preserve) {
    var d = state.detail, pane = $(".cx-pane");
    if (!pane || !d) return;
    var ctx = d.contact_context || {};
    var mine = d.state === "human_active" && d.assigned_to === me();
    var canWrite = m15().can("operacional");

    // Preserva digitação, foco, seleção e rolagem ao redesenhar a MESMA conversa.
    var oldText = pane.querySelector(".cx-compose textarea"), oldThread = pane.querySelector(".cx-thread");
    var typing = preserve && oldText ? { value: oldText.value, focus: document.activeElement === oldText,
                                         start: oldText.selectionStart, end: oldText.selectionEnd } : null;
    var scroll = preserve && oldThread ? { top: oldThread.scrollTop,
      bottom: oldThread.scrollHeight - oldThread.scrollTop - oldThread.clientHeight < 48 } : null;
    var sideScroll = preserve && pane.querySelector(".cx-side") ? pane.querySelector(".cx-side").scrollTop : 0;
    pane.textContent = "";

    // CONNECT-UX-FINAL — só aparecem as ações COMPATÍVEIS com o estado (ver allowedActions).
    var allowed = allowedActions(d, mine, canWrite);
    var actions = el("div", { class: "cx-actions", role: "toolbar", "aria-label": "Atendimento" });
    if (allowed.assign) {
      actions.appendChild(el("button", { type: "button", class: "cx-primary", "data-act": "assign", text: "Assumir",
        onclick: function () { act("/assign", null, "Conversa assumida."); } }));
    }
    if (allowed.handoff) {
      actions.appendChild(el("button", { type: "button", class: "cx-ghost", "data-act": "handoff", text: narrow() ? "Devolver" : "Devolver à fila",
        onclick: function () { act("/handoff", { reason: "operator_decision" }, "Conversa devolvida à fila."); } }));
    }
    if (allowed.resolve) {
      actions.appendChild(el("button", { type: "button", class: "cx-ghost", "data-act": "resolve", text: "Encerrar",
        onclick: function () { if (window.confirm("Encerrar esta conversa?")) act("/resolve", null, "Conversa encerrada."); } }));
    }
    var open = sideIsOpen();
    actions.appendChild(el("button", { type: "button", class: "cx-ghost cx-side-toggle", "data-act": "toggle-side",
      "aria-expanded": String(open), "aria-controls": "cxSide", text: open ? (narrow() ? "Fechar" : "Ocultar contato") : "Contato",
      onclick: toggleSide }));
    var name = ctx.person && ctx.identity === "confirmed" ? ctx.person.nome : d.contact;
    pane.appendChild(el("header", { class: "cx-pane-head" },
      el("button", { type: "button", class: "cx-back", "aria-label": "Voltar para a fila", text: "←",
                     onclick: function () { saveTyped(); root().dataset.view = "list"; } }),
      el("span", { class: "cx-avatar cx-ch-" + d.channel, "aria-hidden": "true", text: LABEL.channelShort[d.channel] }),
      el("div", { class: "cx-pane-title" },
        el("strong", { "data-hint": d.contact, text: name }),
        el("span", { text: (name !== d.contact ? d.contact + " · " : "") + LABEL.channel[d.channel] + " · " +
          LABEL.state[d.state] + (d.assigned_to ? (mine ? " · com você" : " · com outro atendente") : "") })),
      d.priority === "urgent" ? el("b", { class: "cx-badge cx-badge-urgent", text: "Urgente" }) : null,
      actions));

    var body = el("div", { class: "cx-pane-body" });
    var thread = el("div", { class: "cx-thread", role: "log", "aria-label": "Histórico de mensagens" });
    d.messages.forEach(function (m) {
      var content = m.text !== null && m.text !== undefined
        ? el("p", { class: "cx-text", text: m.text })
        : el("p", { class: "cx-text cx-muted", text: { erased: "Conteúdo eliminado a pedido do contato.",
            expired: "Conteúdo expirado pela retenção.", unavailable: "Conteúdo indisponível (verificação falhou).",
            absent: m.content_type === "text" ? "Sem texto." : "Mídia recebida (" + m.content_type + ") — não exibida." }[m.content] || "Sem conteúdo." });
      thread.appendChild(el("div", { class: "cx-msg cx-" + m.direction, "data-msg": m.id },
        el("div", { class: "cx-bubble" }, content,
          el("span", { class: "cx-msg-meta" },
            authorTag(m),
            m.direction === "in" ? el("span", { class: "cx-untrusted", title: "Texto de terceiro: dado, não instrução", text: "recebida" })
              : m.origin === "business_app" ? el("span", { class: "cx-echo", "data-origin": "business_app",
                  title: "Resposta feita no app WhatsApp Business (coexistência)", text: "pelo app WhatsApp Business" })
              : deliveryLine(m, mine),
            el("time", { datetime: m.at, text: fmt(m.at) })))));
    });
    // Sugestão da Soprana — no fim do histórico, acima do compositor fixo.
    d.drafts.filter(function (x) { return x.status === "pending_approval"; }).forEach(function (draft) {
      thread.appendChild(el("div", { class: "cx-draft", "data-draft": draft.id },
        el("div", { class: "cx-draft-head" },
          el("strong", { text: "Sugestão da Soprana" + (draft.intent && LABEL.intent[draft.intent] ? " · " + LABEL.intent[draft.intent] : "") }),
          draft.knowledge
            // CONNECT-05-B — de onde veio: artigo PUBLICADO da Soprana Intelligence (fonte e versão).
            ? el("span", { class: "cx-draft-kb", "data-kb": draft.source, title: "Fonte: " + draft.knowledge.source,
                           text: "Base: " + draft.knowledge.title + " · v" + draft.knowledge.version +
                                 (draft.knowledge.facts.length ? " · " + draft.knowledge.facts.length + " fato(s) verificado(s)" : "") })
            : el("span", { title: "Entrada aprovada da base de conhecimento", text: draft.source }),
          // CONNECT-05-D — redação assistida: texto redigido por modelo a partir da base; confira antes de enviar.
          draft.assisted ? el("span", { class: "cx-draft-assisted", "data-assisted": draft.assisted,
            text: "Redação assistida (" + draft.assisted + ") · confira antes de enviar" }) : null),
        el("p", { class: "cx-text", text: draft.text || "Conteúdo indisponível." }),
        !mine ? el("p", { class: "cx-hint", text: canWrite ? "Assuma a conversa para usar esta sugestão." : "Somente leitura." }) :
        el("div", { class: "cx-draft-actions" },
          el("button", { type: "button", class: "cx-primary", "data-act": "approve", disabled: !(ctx.reply_allowed && draft.text),
            title: ctx.reply_allowed ? "" : (BLOCK[ctx.reply_block] || "Resposta bloqueada"), text: "Aprovar e enviar",
            onclick: function () { act("/reply", { draft_id: draft.id }, "Rascunho aprovado e enviado (simulado).",
                                       { "Idempotency-Key": newKey() }); } }),
          el("button", { type: "button", class: "cx-ghost", "data-act": "edit", disabled: !(ctx.reply_allowed && draft.text), text: "Editar",
            onclick: function () { state.composerDraft = draft; var t = pane.querySelector(".cx-compose textarea");
              t.value = draft.text; t.focus(); syncComposer(); } }),
          el("button", { type: "button", class: "cx-ghost", "data-act": "discard", text: "Descartar",
            onclick: function () { act("/drafts/" + encodeURIComponent(draft.id) + "/discard", null, "Rascunho descartado."); } }))));
    });
    body.appendChild(thread);

    // Compositor fixo
    var reason = !canWrite ? "Seu papel é somente leitura." : !mine ? "Assuma a conversa para responder."
      : !ctx.reply_allowed ? (BLOCK[ctx.reply_block] || "Resposta bloqueada.") : "";
    var textarea = el("textarea", { name: "text", rows: "2", maxlength: "1000", "aria-label": "Resposta",
      placeholder: "Responder (simulado) — Ctrl+Enter envia", disabled: !!reason,
      oninput: function () { state.typed[d.id] = textarea.value; syncComposer(); },
      onkeydown: function (e) { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); send(); } } });
    var sendBtn = el("button", { type: "submit", class: "cx-primary", "data-act": "send", disabled: true, text: "Enviar" });
    function send() {
      var text = textarea.value.trim();
      if (!text || reason) return;
      var draft = state.composerDraft;
      // CONNECT-05-B — sugestão editada = CORREÇÃO humana (sinal de aprendizado, sem conteúdo na trilha).
      var payload = draft && draft.text === text ? { draft_id: draft.id }
        : draft ? { text: text, corrects_draft_id: draft.id } : { text: text };
      act("/reply", payload, draft && draft.text !== text ? "Resposta corrigida enviada (simulada)." : "Resposta enviada (simulada).",
          { "Idempotency-Key": newKey() })
        .then(function (ok) {
          if (!ok) return;
          state.composerDraft = null; delete state.typed[d.id]; var t = $(".cx-compose textarea"); if (t) t.value = "";
          var corr = state.lastResponse && state.lastResponse.corrected;
          if (corr && corr.knowledge) {
            state.proposal = { cid: d.id, ref: corr.source, title: corr.knowledge.title };   // sem o texto enviado
            renderDetail(true);
          }
        });
    }
    function syncComposer() { sendBtn.disabled = !!reason || !textarea.value.trim(); }
    if (state.proposal && state.proposal.cid === d.id) body.appendChild(proposalForm(state.proposal));
    var tplForm = canWrite && mine && ctx.reply_block === "service_window_closed_template_required" &&
                  (ctx.templates || []).length ? templateForm(d, ctx.templates) : null;
    if (tplForm) body.appendChild(tplForm);
    if (canWrite && !mine) {
      // Sem a conversa: no lugar de um campo desabilitado, o próximo passo possível (mais espaço no celular).
      body.appendChild(el("div", { class: "cx-compose cx-compose-cta" },
        el("p", { class: "cx-compose-note", text: allowed.assign ? "Assuma a conversa para responder."
          : d.state === "human_active" ? "Em atendimento por outro atendente."
          : d.state === "resolved" ? "Encerrada: uma nova mensagem do contato reabre a conversa."
          : d.state === "blocked" ? "Conversa bloqueada (opt-out): nada pode ser enviado."
          : "Aguardando a triagem automática." }),
        allowed.assign ? el("button", { type: "button", class: "cx-primary", "data-act": "assign-cta", text: "Assumir conversa",
          onclick: function () { act("/assign", null, "Conversa assumida."); } }) : null));
    } else {
      body.appendChild(el("form", { class: "cx-compose", onsubmit: function (e) { e.preventDefault(); send(); } },
        reason ? el("p", { class: "cx-compose-note", text: reason }) : null, textarea, sendBtn,
        el("p", { class: "cx-sim", text: "Simulação: nada sai para a Meta." })));
    }

    var grid = el("div", { class: "cx-pane-grid", "data-side": open ? "open" : "closed" }, body,
                  open ? sidePanel(d, ctx, mine, canWrite) : null);
    pane.appendChild(grid);

    if (!reason) {
      var restore = typing ? typing.value : (state.typed[d.id] || "");
      textarea.value = restore;
      if (typing && typing.focus) { textarea.focus(); try { textarea.setSelectionRange(typing.start, typing.end); } catch (e) {} }
    }
    syncComposer();
    var t = pane.querySelector(".cx-thread");     // (compositor pode não existir: CTA de assumir)
    t.scrollTop = !scroll || scroll.bottom ? t.scrollHeight : scroll.top;
    var side = pane.querySelector(".cx-side"); if (side) side.scrollTop = sideScroll;
  }

  // ------------------------------------------------------------------ CRM: identificar, buscar, cadastrar, vincular
  // CONNECT-UX-FINAL. Mensagem nunca cria pessoa: vincular é ato humano sobre cadastro EXISTENTE;
  // "Novo cadastro" abre a Central de Cadastros (fluxo canônico). Telefone sugerido ou
  // compartilhado só aceita os próprios candidatos (o servidor recusa os demais).
  function identityBlock(d, ctx, mine, canWrite) {
    var box = el("div", { class: "cx-identity", "data-identity-block": ctx.identity || d.identity });
    var free = !(d.state === "human_active" && !mine);         // conversa de outro atendente: só leitura
    var canLink = canWrite && free && ["resolved", "blocked"].indexOf(d.state) === -1;
    box.appendChild(el("h3", { text: "Cadastro no CRM" }));
    if (ctx.identity === "confirmed" && ctx.person) {
      box.appendChild(el("p", { class: "cx-linked", text: "Vinculado: " + ctx.person.public_code + " · " + ctx.person.nome }));
      return box;
    }
    if (ctx.identity === "suggested" && ctx.person) {
      box.appendChild(el("p", { class: "cx-hint", text: "Sugestão pelo telefone — confira com o contato antes de confirmar. Telefone não prova identidade." }));
      if (canLink) box.appendChild(el("button", { type: "button", class: "cx-ghost", "data-act": "confirm",
        text: "Confirmar " + ctx.person.public_code + " · " + ctx.person.nome,
        onclick: function () { act("/identity", { person_id: ctx.person.id }, "Cadastro vinculado à conversa."); } }));
      return box;
    }
    if (ctx.identity === "ambiguous") {
      box.appendChild(el("p", { class: "cx-hint", text: "Telefone compartilhado: confirme quem está falando antes de responder. Não cite nomes ao contato." }));
      if (canLink && mine) {
        box.appendChild(el("button", { type: "button", class: "cx-primary cx-block-btn", "data-act": "identity-question",
          title: "Mensagem fixa e neutra: pede nome completo e data de nascimento, sem revelar nenhum dado",
          text: "Enviar pergunta de identificação",
          onclick: function () {
            act("/identity-question", null, "Pergunta neutra de identificação enviada (simulada).",
                { "Idempotency-Key": newKey() });
          } }));
        box.appendChild(el("p", { class: "cx-hint", text: "Texto fixo: pede nome completo e data de nascimento da pessoa atendida — não revela cadastro, nome nem quantas pessoas usam o número." }));
      } else if (canLink) {
        box.appendChild(el("p", { class: "cx-hint", text: "Assuma a conversa para enviar a pergunta de identificação." }));
      }
      (ctx.candidates || []).forEach(function (p) {
        box.appendChild(el("button", { type: "button", class: "cx-ghost cx-candidate", "data-act": "confirm",
          disabled: !canLink, text: "É " + p.public_code + " · " + p.nome,
          onclick: function () { act("/identity", { person_id: p.id }, "Cadastro vinculado à conversa."); } }));
      });
      return box;
    }
    box.appendChild(el("p", { class: "cx-hint", text: "Telefone sem cadastro. Pesquise um cadastro existente ou crie um novo na Central." }));
    if (!canLink) return box;
    var results = el("ul", { class: "cx-people", "aria-label": "Cadastros encontrados" });
    var q = el("input", { type: "search", name: "person-q", maxlength: "60", autocomplete: "off",
      "aria-label": "Buscar cadastro por nome ou código", placeholder: "Nome ou código (PES-…)" });
    // A releitura automática redesenha o painel: busca e resultados ficam só em memória, por conversa.
    var kept = state.people[d.id];
    function drawPeople(itens) {
      results.textContent = "";
      if (!itens.length) results.appendChild(el("li", { class: "cx-hint", text: "Nenhum cadastro elegível encontrado." }));
      itens.forEach(function (p) {
        results.appendChild(el("li", null, el("span", { text: p.public_code + " · " + p.nome }),
          el("button", { type: "button", class: "cx-ghost", "data-act": "link", text: "Vincular",
            onclick: function () {
              if (window.confirm("Vincular esta conversa a " + p.public_code + "? Confira com o contato antes."))
                act("/identity", { person_id: p.id }, "Cadastro vinculado à conversa.").then(function (ok) { if (ok) delete state.people[d.id]; });
            } })));
      });
    }
    q.value = kept ? kept.q : "";
    q.addEventListener("input", function () { state.people[d.id] = { q: q.value, itens: kept ? kept.itens : null }; });
    var form = el("form", { class: "cx-people-search", role: "search",
      onsubmit: function (e) {
        e.preventDefault();
        var term = q.value.trim();
        results.textContent = "";
        if (term.length < 2) { results.appendChild(el("li", { class: "cx-hint", text: "Digite ao menos 2 caracteres." })); return; }
        api(tq("/conversations/" + encodeURIComponent(d.id) + "/people"), { method: "POST", body: JSON.stringify({ q: term }) })
          .then(function (res) {
            state.people[d.id] = kept = { q: term, itens: res.itens };
            var live = $(".cx-people"); if (live && live !== results) { results = live; }
            drawPeople(res.itens);
          }).catch(function (err) { announce(errorText(err), "error"); });
      } }, q, el("button", { type: "submit", class: "cx-ghost", text: "Buscar" }));
    box.appendChild(form);
    box.appendChild(results);
    if (kept && kept.itens) drawPeople(kept.itens);
    box.appendChild(el("button", { type: "button", class: "cx-link", "data-act": "new-person", text: "+ Novo cadastro na Central",
      onclick: function () {
        saveTyped();
        window.SoproBootGate.carregar("central").then(function () { window.SoproCentral.open("paciente"); });
      } }));
    return box;
  }

  // ------------------------------------------------------------------ agenda canônica na conversa
  // CONNECT-UX-FINAL — reutiliza o FUNIL/agenda canônico (/funil/contatos + evento AGENDADO/
  // REMARCADO, com a guarda única de reservas): nenhuma regra de agenda nova no Connect.
  var CHANNEL_FUNNEL = { whatsapp: ["whatsapp", "nao_informado"], instagram: ["instagram_direct", "instagram"],
                         webchat: ["formulario_site", "site"] };
  var agendaCache = {};
  function funnel(path, opts) { return m15().api("/funil" + path, opts); }
  function agendaBlock(d, ctx, mine, canWrite) {
    var box = el("div", { class: "cx-agenda", "data-agenda": "loading" });
    box.appendChild(el("h3", { text: "Agenda (espirometria)" }));
    var list = el("div", { class: "cx-agenda-list" }, el("p", { class: "cx-hint", text: "Carregando reservas…" }));
    box.appendChild(list);
    var pid = ctx.person.id;
    var day = el("input", { type: "date", name: "agenda-dia", "aria-label": "Data da espirometria",
                            min: new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10) });
    var go = el("button", { type: "submit", class: "cx-primary", "data-act": "schedule", disabled: true, text: "Agendar" });
    day.value = state.agendaDay[pid] || "";
    go.disabled = !day.value;
    day.addEventListener("input", function () { state.agendaDay[pid] = day.value; go.disabled = !day.value; });
    var form = el("form", { class: "cx-agenda-form", hidden: !(canWrite && mine) },
      day, go,
      el("button", { type: "button", class: "cx-link", "data-go": "agenda", text: "Abrir agenda completa",
        onclick: function () { window.SoproBootGate.navegar("leads"); } }));
    box.appendChild(form);
    if (canWrite && !mine) box.appendChild(el("p", { class: "cx-hint", text: "Assuma a conversa para agendar por aqui." }));

    function draw(leads) {
      agendaCache[pid] = leads;
      list.textContent = "";
      box.dataset.agenda = "ready";
      var open = leads.filter(function (l) { return ["espirometria", "ambos"].indexOf(l.servico_interesse) !== -1; });
      var booked = open.find(function (l) { return l.exame_previsto_em && ["AGENDADO", "REMARCADO"].indexOf(l.status_funil) !== -1; });
      if (!open.length) list.appendChild(el("p", { class: "cx-hint", text: "Nenhuma reserva aberta. Agendar cria o contato no funil e a reserva na agenda." }));
      open.forEach(function (l) {
        list.appendChild(el("p", { class: "cx-agenda-item", "data-lead": l.public_code },
          el("strong", { text: l.public_code }), " · ",
          l.exame_previsto_em ? "espirometria em " + fmt(l.exame_previsto_em + "T12:00:00Z", { dateStyle: "short" }) : "sem data",
          " · " + l.status_funil.replace(/_/g, " ").toLowerCase()));
      });
      go.textContent = booked ? "Remarcar" : "Agendar";
      form.onsubmit = function (e) {
        e.preventDefault();
        if (!day.value || state.busy) return;
        state.busy = true; go.disabled = true;
        var lead = open[0];
        var chain = lead ? Promise.resolve(lead) : funnel("/contatos", { method: "POST", body: JSON.stringify({
          person_id: pid, canal_entrada: (CHANNEL_FUNNEL[d.channel] || ["outro"])[0],
          origem_aquisicao: (CHANNEL_FUNNEL[d.channel] || [, "nao_informado"])[1],
          servico_interesse: "espirometria", idempotency_key: newKey() }) });
        chain.then(function (l) {
          return funnel("/contatos/" + encodeURIComponent(l.id) + "/eventos", { method: "POST",
            body: JSON.stringify({ evento: booked ? "REMARCADO" : "AGENDADO", data_prevista: day.value }) });
        }).then(function () {
          announce((booked ? "Espirometria remarcada" : "Espirometria agendada") + " na agenda canônica.", "ok");
          day.value = ""; delete state.agendaDay[pid]; return load();
        }).catch(function (err) {
          var msg = err && err.message && !/^\w+$/.test(err.message) ? err.message : errorText(err);
          announce(msg, "error");
        }).finally(function () { state.busy = false; go.disabled = !day.value; });
      };
    }
    function load() {
      return funnel("/contatos?abertos=true&person_id=" + encodeURIComponent(pid)).then(function (res) { draw(res.itens || []); })
        .catch(function () { list.textContent = ""; list.appendChild(el("p", { class: "cx-hint", text: "Agenda indisponível agora." })); });
    }
    if (agendaCache[pid]) draw(agendaCache[pid]);
    load();
    return box;
  }

  // Contato: identidade, consentimento, bloqueios e atalhos
  function sidePanel(d, ctx, mine, canWrite) {
    var side = el("aside", { class: "cx-side", id: "cxSide", "aria-label": "Contato" });
    side.appendChild(el("h3", { text: "Contato" }));
    side.appendChild(el("dl", { class: "cx-facts" },
      el("dt", { text: "Remetente" }), el("dd", { text: d.contact + " · " + LABEL.channel[d.channel] }),
      el("dt", { text: "Identidade" }), el("dd", { "data-identity": ctx.identity || d.identity, text: LABEL.identity[ctx.identity || d.identity] }),
      ctx.person ? el("dt", { text: "Cadastro" }) : null,
      ctx.person ? el("dd", { text: ctx.person.public_code + " · " + ctx.person.nome }) : null,
      el("dt", { text: "Janela de resposta" }),
      el("dd", { text: ctx.service_window_closes_at ? "até " + fmt(ctx.service_window_closes_at) : "—" })));

    side.appendChild(identityBlock(d, ctx, mine, canWrite));

    var flags = el("ul", { class: "cx-flags", "aria-label": "Consentimento e bloqueios" });
    function flag(kind, text) { flags.appendChild(el("li", { class: "cx-flag cx-flag-" + kind, text: text })); }
    if (ctx.policy) {
      flag(ctx.policy.consent_whatsapp === "concedido" ? "ok" : ctx.policy.consent_whatsapp === "revogado" ? "block" : "warn",
           LABEL.consent[ctx.policy.consent_whatsapp] || ctx.policy.consent_whatsapp);
      if (ctx.policy.do_not_contact) flag("block", "Não contatar");
      if (ctx.policy.archived) flag("block", "Cadastro arquivado");
    } else {
      flag("warn", "Sem cadastro vinculado: consentimento desconhecido");
    }
    if (ctx.suppressed) flag("block", "Opt-out registrado neste canal");
    if (ctx.archived_match) flag("block", "Telefone pertence a cadastro arquivado");
    if (d.flags.indexOf("registrar_revogacao_no_crm") !== -1) flag("warn", "Registrar a revogação no CRM");
    if (d.handoff_reason) flag(d.handoff_reason === "urgency_signal" ? "block" : "warn", LABEL.reason[d.handoff_reason]);
    flag(ctx.reply_allowed ? "ok" : "block", ctx.reply_allowed ? "Resposta permitida" : (BLOCK[ctx.reply_block] || "Resposta bloqueada"));
    side.appendChild(el("h3", { text: "Consentimento e bloqueios" }));
    side.appendChild(flags);

    var confirmed = ctx.identity === "confirmed" && ctx.person;
    if (state.tenant !== "soprolife") {
      side.appendChild(el("h3", { text: "Agenda" }));
      side.appendChild(el("p", { class: "cx-hint", text: "Agenda e cadastro da EEGLife ficam no módulo EEG." }));
    } else if (confirmed) {
      side.appendChild(agendaBlock(d, ctx, mine, canWrite));
      side.appendChild(el("h3", { text: "Atalhos" }));
      side.appendChild(el("div", { class: "cx-shortcuts" },
        el("button", { type: "button", class: "cx-ghost", "data-go": "crm", text: "CRM",
          onclick: function () { window.SoproBootGate.navegar("crm"); } }),
        el("button", { type: "button", class: "cx-ghost", "data-go": "patient", text: "Paciente",
          onclick: function () { window.SoproCommandCenter && window.SoproCommandCenter.openTarget({ tipo: "pessoa", id: ctx.person.id }); } })));
    } else {
      side.appendChild(el("h3", { text: "Agenda" }));
      side.appendChild(el("p", { class: "cx-hint", text: "Vincule o contato a um cadastro para agendar pela conversa." }));
    }
    if (Object.keys(d.memory || {}).length) {
      side.appendChild(el("h3", { text: "Preferências" }));
      side.appendChild(el("dl", { class: "cx-facts" }, Object.keys(d.memory).map(function (k) {
        var frag = document.createDocumentFragment();
        frag.appendChild(el("dt", { text: k.replace(/_/g, " ") }));
        frag.appendChild(el("dd", { text: d.memory[k] }));
        return frag;
      })));
    }
    return side;
  }

  // ------------------------------------------------------------------ atualização automática
  function visible() {
    var section = document.getElementById("connect");
    return document.visibilityState === "visible" && !!section && section.classList.contains("active")
      && !!root() && !!$(".cx-app") && !!(m15() && m15().getUser && m15().getUser());
  }
  function tick() {
    if (!visible()) { stopPolling(); return Promise.resolve(); }
    if (state.busy || state.refreshing) return Promise.resolve();
    state.refreshing = true; POLL.ticks++;
    var epoch = state.epoch, id = state.selected;
    var jobs = [refreshQueue()];
    if (id && state.detail) {
      jobs.push(api(tq("/conversations/" + encodeURIComponent(id) + "/stamp")).then(function (r) {
        if (epoch === state.epoch && id === state.selected && state.detail && r.stamp !== state.detail.stamp) return loadDetail();
      }).catch(function () {}));
    }
    return Promise.all(jobs).finally(function () { state.refreshing = false; });
  }
  function startPolling() {
    if (POLL.timer || !visible()) return;
    POLL.running = true;
    POLL.timer = setInterval(tick, POLL.ms);
  }
  function stopPolling() {
    if (POLL.timer) clearInterval(POLL.timer);
    POLL.timer = null; POLL.running = false;
  }
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") { startPolling(); if (POLL.running) tick(); } else stopPolling();
  });
  function watchSection() {
    var section = document.getElementById("connect");
    if (!section || !window.MutationObserver) return;
    new MutationObserver(function () {
      if (section.classList.contains("active")) { startPolling(); } else { saveTyped(); stopPolling(); }
    }).observe(section, { attributes: true, attributeFilter: ["class"] });
  }
  window.addEventListener("resize", function () { if (visible()) { fit(); requestAnimationFrame(fit); } });

  // ------------------------------------------------------------------ entrada
  function render() {
    var r = root();
    if (!r) return Promise.resolve();
    if (!m15() || !m15().can("operacional")) {
      r.textContent = "";
      r.appendChild(el("div", { class: "cx-empty", text: "O Connect exige papel operacional." }));
      return Promise.resolve();
    }
    if (!state.tenant || allowedTenants().indexOf(state.tenant) === -1) state.tenant = defaultTenant();
    saveTyped();
    state.epoch++;
    state.items = []; state.cursor = null;
    var keepDetail = state.detail;
    state.detail = null;
    shell();
    if (state.selected) { state.detail = keepDetail; loadDetail(); }
    var loading = loadQueue(true);
    setTimeout(function () { fit(); startPolling(); }, 0);
    return loading;
  }

  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest('.nav-item[data-section="connect"]');
    if (b) setTimeout(render, 0);
  });
  // Sair da sessão: para o ciclo e limpa tudo o que estava em memória.
  if (window.SoproM15 && window.SoproM15.onSessionChange) {
    window.SoproM15.onSessionChange(function () {
      stopPolling();
      state = Object.assign(fresh(), { epoch: state.epoch + 1 });
      var r = root(); if (r) r.textContent = "";
    });
  }
  watchSection();

  window.SoproConnect = {
    render: render,
    // Introspecção para testes e diagnóstico; nunca expõe conteúdo.
    polling: function () { return { running: POLL.running, ticks: POLL.ticks, ms: POLL.ms }; },
    configure: function (opts) {
      if (opts && opts.pollMs >= 1000) { POLL.ms = opts.pollMs; if (POLL.timer) { stopPolling(); startPolling(); } }
    },
    tick: tick,
    reveal: reveal,
  };
  if (document.getElementById("connect") && document.getElementById("connect").classList.contains("active")) render();
})();
