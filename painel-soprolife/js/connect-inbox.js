/* SoproLife Connect — caixa de entrada unificada (CONNECT-02-B, simulação).
 *
 * Consome somente as rotas /connect/* do Núcleo M15 através de
 * window.SoproM15.api (sessão HttpOnly + CSRF em memória). O servidor é a
 * autoridade de RBAC, marca e bloqueio; esta tela só reflete o que ele diz.
 *
 * Regras de apresentação:
 * - todo conteúdo de terceiro (mensagens, rascunhos, nomes) entra por
 *   textContent — nada de innerHTML com dado, links automáticos ou HTML
 *   incorporado;
 * - nada é guardado no navegador (sem localStorage/sessionStorage/cache);
 * - nada sai sem ato humano: aprovar, editar e responder exigem conversa
 *   assumida pelo próprio usuário, e toda resposta é SIMULADA.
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
  };
  var BLOCK = {
    conversation_blocked: "Conversa bloqueada (opt-out). Nada pode ser enviado.",
    sender_suppressed: "Contato pediu para não receber mensagens neste canal.",
    person_archived: "Cadastro arquivado: não responder por este canal.",
    identity_required: "Telefone compartilhado: confirme a pessoa antes de responder.",
    do_not_contact: "Cadastro marcado como “não contatar”.",
    consent_revoked: "Consentimento do canal revogado.",
    service_window_closed_template_required: "Janela de 24 h encerrada: só modelo aprovado (fora desta fase).",
  };
  var ERRORS = Object.assign({}, BLOCK, {
    assign_before_reply: "Assuma a conversa antes de responder.",
    conversation_already_assigned: "Outro atendente já assumiu esta conversa.",
    conversation_not_assignable: "Esta conversa não pode ser assumida no estado atual.",
    conversation_not_found: "Conversa não encontrada nesta marca.",
    draft_not_pending: "Este rascunho não está mais pendente.",
    draft_text_mismatch: "O texto não corresponde ao rascunho aprovado.",
    draft_content_unavailable: "O conteúdo do rascunho está indisponível.",
    reply_text_invalid: "Escreva uma resposta de até 1.000 caracteres.",
    reply_key_conflict: "Reenvio divergente recusado.",
    person_not_candidate: "Essa pessoa não corresponde ao telefone observado.",
    person_not_found: "Cadastro não encontrado ou não elegível.",
    connect_cursor_invalid: "A lista mudou; recarregue a fila.",
  });
  var FILTERS = [
    ["channel", "Canal", [["", "Todos os canais"], ["whatsapp", "WhatsApp"], ["instagram", "Instagram"], ["webchat", "Chat do site"]]],
    ["state", "Estado", [["", "Todos os estados"], ["awaiting_human", "Aguardando"], ["triage", "Triagem"],
                         ["human_active", "Em atendimento"], ["new", "Nova"], ["blocked", "Bloqueada"], ["resolved", "Encerrada"]]],
    ["priority", "Prioridade", [["", "Toda prioridade"], ["urgent", "Urgente"], ["normal", "Normal"]]],
    ["assigned", "Responsável", [["", "Qualquer responsável"], ["me", "Comigo"], ["none", "Sem responsável"]]],
  ];

  var state = { tenant: null, filters: {}, items: [], cursor: null, counts: null, selected: null, detail: null,
                composerDraft: null, busy: false, epoch: 0 };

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
    var live = root() && root().querySelector(".cx-status");
    if (!live) return;
    live.textContent = text || "";
    live.dataset.kind = kind || "info";
  }
  function q(path, extra) {
    var params = new URLSearchParams({ tenant: state.tenant });
    Object.keys(extra || {}).forEach(function (k) { if (extra[k]) params.set(k, extra[k]); });
    return path + "?" + params.toString();
  }
  function me() { var u = m15().getUser && m15().getUser(); return u && u.id; }

  // ------------------------------------------------------------------ marca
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
    var brand = el("div", { class: "cx-brand", role: "group", "aria-label": "Marca" },
      tenants.map(function (t) {
        return el("button", { type: "button", class: "cx-brand-btn", "data-tenant": t,
          "aria-pressed": String(t === state.tenant), text: LABEL.tenant[t],
          onclick: function () { if (t !== state.tenant) { state.tenant = t; reset(); } } });
      }));
    var filters = el("form", { class: "cx-filters", "aria-label": "Filtros da fila",
      onsubmit: function (e) { e.preventDefault(); } },
      FILTERS.map(function (f) {
        var select = el("select", { name: f[0], "aria-label": f[1],
          onchange: function () { state.filters[f[0]] = select.value; loadQueue(true); } },
          f[2].map(function (o) { return el("option", { value: o[0], text: o[1] }); }));
        select.value = state.filters[f[0]] || "";
        return select;
      }));
    r.appendChild(el("header", { class: "cx-top" },
      el("div", { class: "cx-title" },
        el("p", { class: "eyebrow", text: "Atendimento · omnichannel" }),
        el("h2", { id: "connectTitle", text: "SoproLife Connect" })),
      el("span", { class: "cx-sim", title: "Ambiente de simulação: nenhuma mensagem sai para a Meta",
                   text: "Simulação · nada é enviado" }),
      brand,
      el("button", { type: "button", class: "cx-ghost cx-refresh", text: "Atualizar",
                     onclick: function () { loadQueue(true); } })));
    r.appendChild(el("div", { class: "cx-kpis", "aria-live": "polite" }));
    r.appendChild(el("p", { class: "cx-status", role: "status", "aria-live": "polite" }));
    r.appendChild(el("div", { class: "cx-app" },
      el("aside", { class: "cx-list", "aria-label": "Conversas" }, filters,
        el("ul", { class: "cx-items", role: "listbox", "aria-label": "Fila de conversas" }),
        el("button", { type: "button", class: "cx-more", hidden: true, text: "Carregar mais",
                       onclick: function () { loadQueue(false); } })),
      el("section", { class: "cx-pane", "aria-label": "Conversa selecionada" }, emptyPane())));
    r.dataset.view = state.selected ? "detail" : "list";
  }
  function emptyPane() {
    return el("div", { class: "cx-empty" },
      el("strong", { text: "Selecione uma conversa" }),
      el("p", { text: "Mensagens recebidas aparecem na fila à esquerda, por prioridade." }));
  }
  function reset() {
    state.epoch++;
    state.items = []; state.cursor = null; state.selected = null; state.detail = null; state.composerDraft = null;
    shell(); loadQueue(true);
  }

  // ------------------------------------------------------------------ fila
  function kpis(c) {
    var box = root().querySelector(".cx-kpis");
    box.textContent = "";
    if (!c) return;
    [["Urgentes abertas", c.urgent_open, "urgent"], ["Aguardando sem responsável", c.unassigned_waiting, "wait"],
     ["Comigo", c.mine_active, "mine"], ["Bloqueadas", c.by_state.blocked, "blocked"],
     ["Encerradas", c.by_state.resolved, "done"], ["Total", c.total, "total"]].forEach(function (k) {
      box.appendChild(el("div", { class: "cx-kpi cx-kpi-" + k[2] },
        el("span", { text: k[0] }), el("strong", { text: String(k[1] || 0) })));
    });
  }
  var queueSeq = 0;
  function loadQueue(fresh) {
    // Só a carga mais recente vale: troca rápida de filtro não pode somar
    // a resposta antiga à nova.
    var epoch = state.epoch, seq = ++queueSeq;
    if (fresh) { state.cursor = null; state.items = []; }
    var params = Object.assign({ limit: "25", cursor: fresh ? "" : state.cursor }, state.filters);
    var more = root().querySelector(".cx-more");
    more.disabled = true;
    return api(q("/inbox", params)).then(function (res) {
      if (epoch !== state.epoch || seq !== queueSeq) return;
      state.items = state.items.concat(res.itens);
      state.cursor = res.next_cursor;
      state.counts = res.counts;
      kpis(res.counts);
      renderItems();
      more.hidden = !res.next_cursor;
      more.disabled = false;
    }).catch(function (err) {
      if (epoch !== state.epoch || seq !== queueSeq) return;
      more.disabled = false;
      announce(errorText(err), "error");
    });
  }
  function renderItems() {
    var ul = root().querySelector(".cx-items");
    ul.textContent = "";
    if (!state.items.length) {
      ul.appendChild(el("li", { class: "cx-none", text: "Nenhuma conversa com estes filtros." }));
      return;
    }
    state.items.forEach(function (c) {
      var mine = c.assigned_to && c.assigned_to === me();
      var meta = [LABEL.state[c.state]];
      if (c.handoff_reason) meta.push(LABEL.reason[c.handoff_reason] || c.handoff_reason);
      var li = el("li", { class: "cx-item" + (c.id === state.selected ? " is-active" : "") + (c.priority === "urgent" ? " is-urgent" : ""),
                          role: "option", "aria-selected": String(c.id === state.selected), tabindex: "0",
                          "data-id": c.id, "data-state": c.state,
                          onclick: function () { select(c.id); },
                          onkeydown: function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(c.id); } } },
        el("span", { class: "cx-avatar cx-ch-" + c.channel, "aria-hidden": "true", text: LABEL.channelShort[c.channel] || "?" }),
        el("span", { class: "cx-item-main" },
          el("span", { class: "cx-item-row" },
            el("strong", { class: "cx-item-name", text: c.contact }),
            el("time", { datetime: c.last_inbound_at || "", text: time(c.last_inbound_at) })),
          el("span", { class: "cx-item-row cx-item-meta" },
            el("span", { text: LABEL.channel[c.channel] + " · " + meta.join(" · ") }),
            el("span", { class: "cx-badges" },
              c.priority === "urgent" ? el("b", { class: "cx-badge cx-badge-urgent", text: "Urgente" }) : null,
              c.pending_drafts ? el("b", { class: "cx-badge cx-badge-draft", title: "Sugestão da Soprana", text: "Soprana" }) : null,
              mine ? el("b", { class: "cx-badge cx-badge-mine", text: "Comigo" }) : null,
              c.state === "blocked" ? el("b", { class: "cx-badge cx-badge-block", text: "Bloqueada" }) : null))));
      ul.appendChild(li);
    });
  }

  // ------------------------------------------------------------------ detalhe
  function select(id) {
    state.selected = id; state.composerDraft = null;
    root().dataset.view = "detail";
    renderItems();
    return loadDetail();
  }
  function loadDetail() {
    var epoch = state.epoch, id = state.selected;
    return api(q("/conversations/" + encodeURIComponent(id))).then(function (d) {
      if (epoch !== state.epoch || id !== state.selected) return;
      state.detail = d;
      renderDetail();
    }).catch(function (err) { announce(errorText(err), "error"); });
  }
  function act(path, body, okText) {
    if (state.busy) return Promise.resolve();
    state.busy = true;
    var headers = {};
    if (path === "/reply" && window.crypto && crypto.randomUUID) headers["Idempotency-Key"] = crypto.randomUUID();
    return api(q("/conversations/" + encodeURIComponent(state.selected) + path), {
      method: "POST", body: JSON.stringify(body || {}), headers: headers,
    }).then(function () {
      announce(okText, "ok");
      return Promise.all([loadDetail(), loadQueue(true)]);
    }).catch(function (err) {
      announce(errorText(err), "error");
      return loadDetail();
    }).finally(function () { state.busy = false; });
  }

  function renderDetail() {
    var d = state.detail, pane = root().querySelector(".cx-pane");
    var ctx = d.contact_context || {};
    var mine = d.state === "human_active" && d.assigned_to === me();
    var canWrite = m15().can("operacional");
    pane.textContent = "";

    // Cabeçalho + ações de atendimento
    var actions = el("div", { class: "cx-actions", role: "toolbar", "aria-label": "Atendimento" });
    if (canWrite && ["triage", "awaiting_human"].indexOf(d.state) !== -1) {
      actions.appendChild(el("button", { type: "button", class: "cx-primary", "data-act": "assign", text: "Assumir",
        onclick: function () { act("/assign", null, "Conversa assumida."); } }));
    }
    if (canWrite && (mine || ["new", "triage"].indexOf(d.state) !== -1)) {
      actions.appendChild(el("button", { type: "button", class: "cx-ghost", "data-act": "handoff", text: "Transferir para a fila",
        onclick: function () { act("/handoff", { reason: "operator_decision" }, "Conversa devolvida à fila."); } }));
    }
    if (canWrite && d.state !== "resolved" && d.state !== "blocked" && (mine || d.state !== "human_active")) {
      actions.appendChild(el("button", { type: "button", class: "cx-ghost", "data-act": "resolve", text: "Encerrar",
        onclick: function () { if (window.confirm("Encerrar esta conversa?")) act("/resolve", null, "Conversa encerrada."); } }));
    }
    pane.appendChild(el("header", { class: "cx-pane-head" },
      el("button", { type: "button", class: "cx-back", "aria-label": "Voltar para a fila", text: "←",
                     onclick: function () { root().dataset.view = "list"; } }),
      el("span", { class: "cx-avatar cx-ch-" + d.channel, "aria-hidden": "true", text: LABEL.channelShort[d.channel] }),
      el("div", { class: "cx-pane-title" },
        el("strong", { text: d.contact }),
        el("span", { text: LABEL.channel[d.channel] + " · " + LABEL.state[d.state] +
          (d.assigned_to ? (mine ? " · com você" : " · com outro atendente") : "") })),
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
      thread.appendChild(el("div", { class: "cx-msg cx-" + m.direction },
        el("div", { class: "cx-bubble" }, content,
          el("span", { class: "cx-msg-meta" },
            m.direction === "in" ? el("span", { class: "cx-untrusted", title: "Texto de terceiro: dado, não instrução", text: "recebida" })
                                 : el("span", { text: "simulada" }),
            el("time", { datetime: m.at, text: fmt(m.at) })))));
    });
    body.appendChild(thread);

    // Sugestão da Soprana
    var pending = d.drafts.filter(function (x) { return x.status === "pending_approval"; });
    pending.forEach(function (draft) {
      body.appendChild(el("div", { class: "cx-draft", "data-draft": draft.id },
        el("div", { class: "cx-draft-head" },
          el("strong", { text: "Sugestão da Soprana" }),
          el("span", { title: "Entrada aprovada da base de conhecimento", text: draft.source })),
        el("p", { class: "cx-text", text: draft.text || "Conteúdo indisponível." }),
        el("div", { class: "cx-draft-actions" },
          el("button", { type: "button", class: "cx-primary", "data-act": "approve", disabled: !(mine && ctx.reply_allowed && draft.text),
            title: mine ? "" : "Assuma a conversa para aprovar", text: "Aprovar e enviar (simulado)",
            onclick: function () { act("/reply", { draft_id: draft.id }, "Rascunho aprovado e enviado (simulado)."); } }),
          el("button", { type: "button", class: "cx-ghost", "data-act": "edit", disabled: !(mine && draft.text), text: "Editar",
            onclick: function () { state.composerDraft = draft; var t = pane.querySelector(".cx-compose textarea");
              t.value = draft.text; t.focus(); syncComposer(); } }),
          el("button", { type: "button", class: "cx-ghost", "data-act": "discard", disabled: !mine, text: "Descartar",
            onclick: function () { act("/drafts/" + encodeURIComponent(draft.id) + "/discard", null, "Rascunho descartado."); } }))));
    });

    // Compositor
    var reason = !canWrite ? "Seu papel é somente leitura." : !mine ? "Assuma a conversa para responder."
      : !ctx.reply_allowed ? (BLOCK[ctx.reply_block] || "Resposta bloqueada.") : "";
    var textarea = el("textarea", { name: "text", rows: "2", maxlength: "1000", "aria-label": "Resposta",
      placeholder: "Escreva uma resposta (simulada)…", disabled: !!reason, oninput: syncComposer,
      onkeydown: function (e) { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); send(); } } });
    var sendBtn = el("button", { type: "submit", class: "cx-primary", "data-act": "send", disabled: true, text: "Enviar (simulado)" });
    function send() {
      var text = textarea.value.trim();
      if (!text || reason) return;
      var draft = state.composerDraft;
      var body = draft && draft.text === text ? { draft_id: draft.id } : { text: text };
      act("/reply", body, draft && draft.text !== text ? "Resposta editada enviada (simulada)." : "Resposta enviada (simulada).")
        .then(function () { state.composerDraft = null; });
    }
    function syncComposer() { sendBtn.disabled = !!reason || !textarea.value.trim(); }
    body.appendChild(el("form", { class: "cx-compose", onsubmit: function (e) { e.preventDefault(); send(); } },
      reason ? el("p", { class: "cx-compose-note", text: reason }) : null, textarea, sendBtn));

    pane.appendChild(el("div", { class: "cx-pane-grid" }, body, sidePanel(d, ctx, mine, canWrite)));
    var t = pane.querySelector(".cx-thread");
    t.scrollTop = t.scrollHeight;
  }

  // Contato: identidade, consentimento, bloqueios e atalhos
  function sidePanel(d, ctx, mine, canWrite) {
    var side = el("aside", { class: "cx-side", "aria-label": "Contato" });
    side.appendChild(el("h3", { text: "Contato" }));
    side.appendChild(el("dl", { class: "cx-facts" },
      el("dt", { text: "Remetente" }), el("dd", { text: d.contact + " · " + LABEL.channel[d.channel] }),
      el("dt", { text: "Identidade" }), el("dd", { "data-identity": ctx.identity || d.identity, text: LABEL.identity[ctx.identity || d.identity] }),
      ctx.person ? el("dt", { text: "Cadastro" }) : null,
      ctx.person ? el("dd", { text: ctx.person.public_code + " · " + ctx.person.nome }) : null,
      el("dt", { text: "Janela de resposta" }),
      el("dd", { text: ctx.service_window_closes_at ? "até " + fmt(ctx.service_window_closes_at) : "—" })));

    if (ctx.identity === "suggested" && ctx.person && canWrite) {
      side.appendChild(el("p", { class: "cx-hint", text: "Sugestão por telefone — confira antes de confirmar. Telefone não prova identidade." }));
      side.appendChild(el("button", { type: "button", class: "cx-ghost", "data-act": "confirm",
        disabled: d.state === "human_active" && !mine, text: "Confirmar este cadastro",
        onclick: function () { act("/identity", { person_id: ctx.person.id }, "Identidade confirmada."); } }));
    }
    if (ctx.identity === "ambiguous") {
      side.appendChild(el("p", { class: "cx-hint", text: "Telefone compartilhado: escolha a pessoa certa antes de responder." }));
      (ctx.candidates || []).forEach(function (p) {
        side.appendChild(el("button", { type: "button", class: "cx-ghost cx-candidate", "data-act": "confirm",
          disabled: !canWrite || (d.state === "human_active" && !mine), text: p.public_code + " · " + p.nome,
          onclick: function () { act("/identity", { person_id: p.id }, "Identidade confirmada."); } }));
      });
    }

    // Consentimento e bloqueios — sempre visíveis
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

    // Atalhos — só com identidade CONFIRMADA e na SoproLife
    side.appendChild(el("h3", { text: "Atalhos" }));
    var confirmed = ctx.identity === "confirmed" && ctx.person;
    if (state.tenant !== "soprolife") {
      side.appendChild(el("p", { class: "cx-hint", text: "Atalhos da EEGLife ficam no módulo EEG." }));
    } else {
      var hint = confirmed ? "" : "Confirme a identidade para abrir CRM, paciente ou agendamento.";
      var shortcuts = el("div", { class: "cx-shortcuts" },
        el("button", { type: "button", class: "cx-ghost", "data-go": "crm", disabled: !confirmed, title: hint, text: "CRM",
          onclick: function () { window.SoproBootGate.navegar("crm"); } }),
        el("button", { type: "button", class: "cx-ghost", "data-go": "patient", disabled: !confirmed, title: hint, text: "Paciente",
          onclick: function () { window.SoproCommandCenter && window.SoproCommandCenter.openTarget({ tipo: "pessoa", id: ctx.person.id }); } }),
        el("button", { type: "button", class: "cx-ghost", "data-go": "schedule", disabled: !confirmed || !canWrite, title: hint, text: "Agendar",
          onclick: function () {
            window.SoproBootGate.carregar("central").then(function () {
              window.SoproCentral.open("atendimento", { person_codigo: ctx.person.public_code });
            });
          } }));
      side.appendChild(shortcuts);
      if (hint) side.appendChild(el("p", { class: "cx-hint", text: hint }));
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
    state.epoch++;
    state.items = []; state.cursor = null;
    shell();
    if (state.selected) loadDetail();
    return loadQueue(true);
  }

  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest('.nav-item[data-section="connect"]');
    if (b) render();
  });
  // Sair da sessão limpa o estado em memória (nada fica no navegador).
  if (window.SoproM15 && window.SoproM15.onSessionChange) {
    window.SoproM15.onSessionChange(function () {
      state = { tenant: null, filters: {}, items: [], cursor: null, counts: null, selected: null, detail: null,
                composerDraft: null, busy: false, epoch: state.epoch + 1 };
      var r = root(); if (r) r.textContent = "";
    });
  }

  window.SoproConnect = { render: render };
  if (document.getElementById("connect") && document.getElementById("connect").classList.contains("active")) render();
})();
