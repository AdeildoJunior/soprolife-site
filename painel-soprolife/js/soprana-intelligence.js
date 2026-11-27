/* CONNECT-05-A — Soprana Intelligence: central administrativa do "cérebro" da Soprana.
 *
 * Abas: Conhecimento (base versionada: rascunho → aprovado → publicado →
 * arquivado), Laboratório (pergunta → guardas → busca → resposta e fontes),
 * Persona (tom e limites por marca), Retornos (aprendizado futuro, revisado
 * por outra pessoa) e Fontes (fontes canônicas vivas e provedores).
 *
 * Regras de tela:
 * - todo texto entra por textContent (helper el()); nada em localStorage;
 * - o servidor é a autoridade (RBAC, quatro olhos, guardas de conteúdo);
 *   a tela só esconde botões que o papel não pode usar;
 * - o laboratório NÃO afeta o atendimento e a pergunta não é gravada.
 */
(function () {
  "use strict";
  var m15 = function () { return window.SoproM15; };

  var CAT = { servicos: "Serviços", exames: "Exames", preparo: "Preparo", unidades: "Unidades", horarios: "Horários",
              precos: "Preços", pagamentos: "Pagamentos", telemedicina: "Telemedicina", faq: "Perguntas frequentes" };
  var STATE = { draft: "Rascunho", approved: "Aprovado", published: "Publicado", archived: "Arquivado",
                "default": "Padrão do sistema" };
  var DECISION = { answer: "Resposta aprovada", handoff: "Transferir para pessoa", urgent_handoff: "Urgência: 192 + pessoa",
                   no_answer: "Sem resposta aprovada", opt_out: "Opt-out" };
  var FEEDBACK = { correction: "Correção", missing_answer: "Falta resposta", outdated: "Desatualizado",
                   wrong_category: "Categoria errada" };
  var FB_STATE = { "new": "Novo", accepted: "Aceito", rejected: "Recusado" };
  var ERR = {
    soprana_four_eyes_required: "Quem aprova precisa ser outra pessoa (quatro olhos).",
    soprana_clinical_approval_required: "Preparo de exame só pode ser aprovado por médico ou admin.",
    soprana_review_already_open: "Já existe uma revisão aberta para este item.",
    soprana_only_author_edits_draft: "Só quem escreveu o rascunho pode editá-lo.",
    soprana_only_draft_is_editable: "Só rascunho pode ser editado; crie uma nova versão.",
    soprana_not_approved: "Publique só depois de aprovar.", soprana_not_draft: "Esta versão não é rascunho.",
    soprana_slug_taken: "Já existe um artigo com este identificador nesta marca.",
    soprana_slug_invalid: "Identificador: letras minúsculas, números e hífen (3 a 60).",
    soprana_title_invalid: "Título de 3 a 120 caracteres.", soprana_body_invalid: "Texto de 20 a 2.000 caracteres.",
    soprana_source_required: "Informe a fonte do texto.",
    soprana_validity_invalid: "Validade inválida (fim antes do início).",
    soprana_version_expired: "Validade vencida: crie uma nova versão.",
    soprana_canonical_ref_invalid: "Fonte canônica não pertence a esta categoria.",
    soprana_feedback_contains_personal_data: "O retorno descreve a base, nunca um paciente: sem números longos, e-mail ou link.",
    soprana_feedback_note_invalid: "Descreva o retorno (10 a 600 caracteres).",
    soprana_provider_disabled: "Provedor desligado nesta etapa.",
    soprana_question_invalid: "Pergunta de 2 a 500 caracteres.",
  };
  var GUARD = {
    states_unapproved_fact: "não pode afirmar preço, horário, endereço ou número (só 192). O valor vem de fonte canônica ou de uma pessoa.",
    contains_contact_or_link: "não pode ter e-mail, telefone ou link.",
    contains_instruction: "parece uma instrução ao robô; reescreva como informação.",
  };

  function fresh() {
    return { tenant: null, tab: "kb", overview: null, items: [], category: "", query: "", selected: null,
             detail: null, editing: null, lab: null, persona: null, feedback: null, busy: false };
  }
  var state = fresh();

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
  function root() { return document.getElementById("sopranaRoot"); }
  function $(sel) { var r = root(); return r && r.querySelector(sel); }
  function fmt(iso) {
    if (!iso) return "—";
    return new Date(iso).toLocaleString("pt-BR", { timeZone: "America/Sao_Paulo", dateStyle: "short", timeStyle: "short" });
  }
  function errorText(err) {
    var raw = (err && (err.message || "")) || "";
    var guard = raw.match(/soprana_(\w+?)_(states_unapproved_fact|contains_contact_or_link|contains_instruction)/);
    if (guard) return "Campo “" + ({ body: "texto", title: "título", keywords: "palavras-chave", source: "fonte",
      note: "nota", persona: "persona" }[guard[1]] || guard[1]) + "” " + GUARD[guard[2]];
    var key = Object.keys(ERR).find(function (k) { return raw.indexOf(k) !== -1; });
    if (key) return ERR[key];
    if (err && err.status === 403) return "Seu papel não permite esta ação.";
    return "Não foi possível concluir. Tente novamente.";
  }
  function announce(text, kind) {
    var live = $(".si-status");
    if (!live) return;
    live.textContent = text || "";
    live.dataset.kind = kind || "info";
  }
  function tq(path) { return path + (path.indexOf("?") === -1 ? "?" : "&") + "tenant=" + encodeURIComponent(state.tenant); }
  function api(path, opts) { return m15().api(tq("/connect/soprana" + path), opts); }
  function post(path, body, method) { return api(path, { method: method || "POST", body: JSON.stringify(body || {}) }); }
  function can(what) { return !!(state.overview && state.overview.can && state.overview.can[what]); }
  function me() { var u = m15().getUser && m15().getUser(); return u && u.id; }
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
  function badge(stateName) {
    return el("span", { class: "si-badge si-st-" + stateName, "data-state": stateName, text: STATE[stateName] || stateName });
  }

  // ------------------------------------------------------------------ esqueleto
  var TABS = [["kb", "Conhecimento"], ["lab", "Laboratório"], ["persona", "Persona"], ["feedback", "Retornos"],
              ["sources", "Fontes e provedores"]];

  function shell() {
    var r = root();
    r.textContent = "";
    var brand = el("select", { class: "si-brand", "aria-label": "Marca", onchange: function () {
      state = Object.assign(fresh(), { tenant: brand.value, tab: state.tab }); load(); } });
    allowedTenants().forEach(function (t) {
      brand.appendChild(el("option", { value: t, text: t === "eeglife" ? "EEGLife" : "SoproLife" }));
    });
    brand.value = state.tenant;
    var tabs = el("nav", { class: "si-tabs", role: "tablist", "aria-label": "Soprana Intelligence" });
    TABS.forEach(function (t) {
      tabs.appendChild(el("button", { type: "button", role: "tab", class: "si-tab", "data-tab": t[0],
        "aria-selected": String(state.tab === t[0]), text: t[1],
        onclick: function () { state.tab = t[0]; draw(); } }));
    });
    r.appendChild(el("div", { class: "si-app" },
      el("header", { class: "si-head" },
        el("div", { class: "si-title" }, el("span", { class: "si-mark", "aria-hidden": "true", text: "S" }),
          el("div", null, el("strong", { text: "Soprana Intelligence" }),
            el("span", { text: "Conhecimento aprovado, testado e com fonte — processamento local" }))),
        brand),
      el("div", { class: "si-kpis", "aria-label": "Resumo" }),
      tabs,
      el("p", { class: "si-status", role: "status", "aria-live": "polite" }),
      el("div", { class: "si-body" })));
  }

  function kpis() {
    var box = $(".si-kpis"), o = state.overview;
    if (!box || !o) return;
    box.textContent = "";
    [["published", "Publicados", o.published], ["pending", "Em revisão", o.pending_review],
     ["expired", "Validade vencida", o.expired], ["feedback", "Retornos novos", o.feedback_new]].forEach(function (k) {
      box.appendChild(el("div", { class: "si-kpi", "data-kpi": k[0] }, el("strong", { text: String(k[2]) }),
                         el("span", { text: k[1] })));
    });
  }

  function draw() {
    Array.prototype.forEach.call(root().querySelectorAll(".si-tab"), function (b) {
      b.setAttribute("aria-selected", String(b.dataset.tab === state.tab));
    });
    var body = $(".si-body");
    body.textContent = "";
    body.dataset.tab = state.tab;
    ({ kb: drawKb, lab: drawLab, persona: drawPersona, feedback: drawFeedback, sources: drawSources })[state.tab](body);
  }

  // ------------------------------------------------------------------ Conhecimento
  function drawKb(body) {
    var counts = (state.overview && state.overview.categories) || {};
    var cats = el("div", { class: "si-cats", role: "list" });
    [["", "Todas"]].concat(Object.keys(CAT).map(function (c) { return [c, CAT[c]]; })).forEach(function (c) {
      var n = c[0] ? (counts[c[0]] || {}).articles || 0 : (state.overview ? state.overview.articles : 0);
      cats.appendChild(el("button", { type: "button", class: "si-chip" + (state.category === c[0] ? " is-on" : ""),
        "data-cat": c[0] || "all", onclick: function () { state.category = c[0]; loadList(); } },
        c[1], el("b", { text: String(n) })));
    });
    var search = el("input", { type: "search", class: "si-search", placeholder: "Buscar artigo",
      "aria-label": "Buscar artigo", value: state.query, maxlength: "60",
      oninput: function () { state.query = search.value; clearTimeout(search._t); search._t = setTimeout(loadList, 250); } });
    var list = el("ul", { class: "si-list", "aria-label": "Artigos" });
    state.items.forEach(function (a) {
      list.appendChild(el("li", null, el("button", { type: "button", "data-article": a.slug,
        class: "si-item" + (state.selected === a.id ? " is-active" : ""),
        onclick: function () { state.selected = a.id; state.editing = null; loadDetail(); } },
        el("span", { class: "si-item-cat", text: CAT[a.category] }),
        el("strong", { text: a.title }),
        el("span", { class: "si-item-meta" },
          a.published_version ? badge("published") : badge(a.latest.state),
          a.pending_review ? el("span", { class: "si-pill", text: "revisão v" + a.latest.version }) : null,
          a.expired ? el("span", { class: "si-pill si-pill-warn", text: "vencido" }) : null))));
    });
    if (!state.items.length) list.appendChild(el("li", { class: "si-empty", text: "Nenhum artigo nesta seleção." }));
    var side = el("div", { class: "si-col si-col-list" },
      el("div", { class: "si-list-head" }, search,
        can("edit") ? el("button", { type: "button", class: "si-primary", "data-act": "new-article", text: "Novo artigo",
          onclick: function () { state.selected = null; state.editing = { mode: "create" }; draw(); } }) : null),
      cats, list);
    var pane = el("div", { class: "si-col si-col-detail" });
    if (state.editing) pane.appendChild(articleForm());
    else if (state.detail) pane.appendChild(articleDetail(state.detail));
    else pane.appendChild(el("div", { class: "si-empty si-hint" },
      el("strong", { text: "Selecione um artigo" }),
      el("p", { text: "Só versões publicadas e dentro da validade são usadas pela Soprana. Preço, horário e endereço " +
                      "nunca entram como texto: a resposta descreve a política e uma pessoa confirma o valor." })));
    body.appendChild(el("div", { class: "si-kb" }, side, pane));
  }

  function articleDetail(d) {
    var wrap = el("article", { class: "si-detail", "aria-label": "Artigo" });
    var latest = d.versions[0];
    wrap.appendChild(el("header", { class: "si-detail-head" },
      el("div", null, el("span", { class: "si-item-cat", text: CAT[d.category] + " · " + d.slug }),
        el("h3", { text: latest.title })),
      can("edit") && !d.versions.some(function (v) { return v.state === "draft" || v.state === "approved"; })
        ? el("button", { type: "button", class: "si-ghost", "data-act": "new-version", text: "Nova versão",
            onclick: function () { state.editing = { mode: "version", base: latest }; draw(); } }) : null));
    d.versions.forEach(function (v) {
      var actions = el("div", { class: "si-actions" });
      var mineDraft = v.state === "draft" && v.author_id === me();
      if (can("edit") && mineDraft) actions.appendChild(el("button", { type: "button", class: "si-ghost", "data-act": "edit",
        text: "Editar", onclick: function () { state.editing = { mode: "edit", base: v }; draw(); } }));
      if (can("edit") && v.state === "draft") actions.appendChild(el("button", { type: "button", class: "si-primary",
        "data-act": "approve", disabled: mineDraft, title: mineDraft ? "Outra pessoa precisa aprovar" : "",
        text: "Aprovar", onclick: function () { transition(v.id, "approve", "Versão aprovada."); } }));
      if (can("edit") && v.state === "approved") actions.appendChild(el("button", { type: "button", class: "si-primary",
        "data-act": "publish", text: "Publicar", onclick: function () { transition(v.id, "publish", "Versão publicada."); } }));
      if (can("edit") && v.state !== "archived") actions.appendChild(el("button", { type: "button", class: "si-ghost",
        "data-act": "archive", text: "Arquivar", onclick: function () {
          if (window.confirm("Arquivar a versão " + v.version + "?")) transition(v.id, "archive", "Versão arquivada."); } }));
      wrap.appendChild(el("section", { class: "si-version si-v-" + v.state, "data-version": String(v.version) },
        el("div", { class: "si-version-head" }, el("strong", { text: "v" + v.version }), badge(v.state),
          el("span", { text: v.change_note || "" }), actions),
        el("p", { class: "si-text", text: v.body }),
        el("dl", { class: "si-meta" },
          el("dt", { text: "Fonte" }), el("dd", { text: v.source }),
          el("dt", { text: "Validade" }), el("dd", { text: (v.valid_from || "—") + " até " + (v.valid_until || "sem fim") }),
          el("dt", { text: "Palavras-chave" }), el("dd", { text: (v.keywords || []).join(", ") || "—" }),
          v.canonical_ref ? el("dt", { text: "Fonte canônica" }) : null,
          v.canonical_ref ? el("dd", { text: v.canonical_ref + " (referência viva, não copiada)" }) : null,
          el("dt", { text: "Trilha" }), el("dd", { text: "criada " + fmt(v.created_at) +
            (v.approved_at ? " · aprovada " + fmt(v.approved_at) : "") +
            (v.published_at ? " · publicada " + fmt(v.published_at) : "") +
            (v.archived_at ? " · arquivada " + fmt(v.archived_at) : "") }))));
    });
    if (d.history && d.history.length) {
      wrap.appendChild(el("details", { class: "si-history" }, el("summary", { text: "Histórico (" + d.history.length + ")" }),
        el("ol", null, d.history.map(function (h) {
          return el("li", null, el("code", { text: h.action.replace("soprana.", "") }),
                    el("span", { text: " " + fmt(h.at) + (h.details && h.details.version ? " · v" + h.details.version : "") }));
        }))));
    }
    return wrap;
  }

  function articleForm() {
    var e = state.editing, base = e.base || {};
    var canon = ((state.overview && state.overview.canonical && state.overview.canonical.sources) || []);
    var f = el("form", { class: "si-form", "aria-label": "Artigo", novalidate: true });
    function field(label, input, hint) {
      return el("label", { class: "si-field" }, el("span", { text: label }), input, hint ? el("small", { text: hint }) : null);
    }
    var cat = el("select", { name: "category", disabled: e.mode !== "create" });
    Object.keys(CAT).forEach(function (c) { cat.appendChild(el("option", { value: c, text: CAT[c] })); });
    if (state.detail && e.mode !== "create") cat.value = state.detail.category;
    var slug = el("input", { name: "slug", maxlength: "60", placeholder: "ex.: preparo-espirometria",
                             disabled: e.mode !== "create" });
    var title = el("input", { name: "title", maxlength: "120", value: base.title || "" });
    var bodyTa = el("textarea", { name: "body", rows: "6", maxlength: "2000" });
    bodyTa.value = base.body || "";
    var kw = el("input", { name: "keywords", value: (base.keywords || []).join(", "), placeholder: "separe por vírgula" });
    var source = el("input", { name: "source", maxlength: "200", value: base.source || "" });
    var ref = el("select", { name: "canonical_ref" }, el("option", { value: "", text: "Nenhuma" }));
    canon.forEach(function (c) { ref.appendChild(el("option", { value: c.key, text: c.label })); });
    ref.value = base.canonical_ref || "";
    var vf = el("input", { type: "date", name: "valid_from", value: base.valid_from || "" });
    var vu = el("input", { type: "date", name: "valid_until", value: base.valid_until || "" });
    var note = el("input", { name: "change_note", maxlength: "200", placeholder: "o que mudou e por quê" });
    var counter = el("small", { class: "si-counter", text: bodyTa.value.length + "/2000" });
    bodyTa.addEventListener("input", function () { counter.textContent = bodyTa.value.length + "/2000"; });
    f.appendChild(el("h3", { text: e.mode === "create" ? "Novo artigo (rascunho)" : e.mode === "edit"
      ? "Editar rascunho v" + base.version : "Nova versão (rascunho)" }));
    f.appendChild(el("p", { class: "si-hint", text: "O texto é usado LITERALMENTE. Sem preço, horário, endereço, " +
      "telefone, e-mail ou link: descreva a política e deixe o valor para uma pessoa ou para uma fonte canônica." }));
    f.appendChild(el("div", { class: "si-grid2" }, field("Categoria", cat), field("Identificador", slug)));
    f.appendChild(field("Título", title));
    f.appendChild(field("Texto aprovado", bodyTa, null));
    f.appendChild(counter);
    f.appendChild(el("div", { class: "si-grid2" }, field("Palavras-chave", kw), field("Fonte (obrigatória)", source)));
    f.appendChild(el("div", { class: "si-grid3" }, field("Fonte canônica", ref), field("Válido a partir de", vf),
                     field("Válido até", vu)));
    f.appendChild(field("Nota da alteração", note));
    f.appendChild(el("div", { class: "si-actions" },
      el("button", { type: "button", class: "si-ghost", text: "Cancelar", onclick: function () { state.editing = null; draw(); } }),
      el("button", { type: "submit", class: "si-primary", "data-act": "save-article", text: "Salvar rascunho" })));
    f.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var payload = { title: title.value, body: bodyTa.value, source: source.value, change_note: note.value || null,
        keywords: kw.value.split(",").map(function (x) { return x.trim(); }).filter(Boolean),
        canonical_ref: ref.value || null, valid_from: vf.value || null, valid_until: vu.value || null };
      var req = e.mode === "create" ? post("/articles", Object.assign({ category: cat.value, slug: slug.value }, payload))
        : e.mode === "edit" ? post("/versions/" + encodeURIComponent(base.id), payload, "PUT")
        : post("/articles/" + encodeURIComponent(state.detail.id) + "/versions", payload);
      busy(req.then(function (d) {
        state.editing = null; state.detail = d; state.selected = d.id;
        announce("Rascunho salvo. Outra pessoa precisa aprovar.", "ok");
        return refresh();
      }));
    });
    return f;
  }

  function transition(versionId, action, ok) {
    busy(post("/versions/" + encodeURIComponent(versionId) + "/" + action).then(function () {
      announce(ok, "ok"); return Promise.all([refresh(), loadDetail()]);
    }));
  }

  // ------------------------------------------------------------------ Laboratório
  function drawLab(body) {
    var q = el("textarea", { class: "si-lab-q", rows: "3", maxlength: "500", "aria-label": "Pergunta de teste",
      placeholder: "Ex.: Quanto custa a espirometria? Vocês aceitam PIX?" });
    var form = el("form", { class: "si-lab-form", onsubmit: function (e) {
      e.preventDefault();
      if (!q.value.trim()) return;
      busy(post("/lab", { question: q.value, provider: "local" }).then(function (r) { state.lab = r; draw(); }));
    } }, q, el("div", { class: "si-actions" },
      el("span", { class: "si-hint", text: "Processamento local · a pergunta não é gravada · não afeta o atendimento" }),
      el("button", { type: "submit", class: "si-primary", "data-act": "lab-run", text: "Testar" })));
    body.appendChild(el("div", { class: "si-lab" }, el("div", { class: "si-col" }, form, state.lab ? labResult(state.lab) : null)));
  }

  function labResult(r) {
    var card = el("section", { class: "si-result si-d-" + r.decision, "data-decision": r.decision, "aria-live": "polite" });
    card.appendChild(el("header", null, el("strong", { text: DECISION[r.decision] || r.decision }),
      el("span", { class: "si-pill", text: "provedor: " + r.provider }),
      r.requires_human_confirmation ? el("span", { class: "si-pill si-pill-warn", text: "valor confirmado por pessoa" }) : null));
    card.appendChild(r.answer ? el("div", { class: "si-answer" },
      el("span", { class: "si-answer-who", text: r.persona.display_name }), el("p", { class: "si-text", text: r.answer }))
      : el("p", { class: "si-muted", text: "A Soprana não responde: uma pessoa da equipe assume." }));
    var chips = el("div", { class: "si-chips" }, el("span", { class: "si-pill", text: "intenção: " + r.triage.intent }));
    (r.triage.topics || []).forEach(function (t) { chips.appendChild(el("span", { class: "si-pill", text: "tópico: " + t })); });
    if (r.triage.priority === "urgent") chips.appendChild(el("span", { class: "si-pill si-pill-danger", text: "urgente" }));
    card.appendChild(chips);
    (r.notes || []).forEach(function (n) { card.appendChild(el("p", { class: "si-note", text: n })); });
    if (r.sources.length) {
      card.appendChild(el("h4", { text: "Fontes" }));
      r.sources.forEach(function (s) {
        card.appendChild(el("div", { class: "si-source", "data-source": s.slug },
          el("strong", { text: s.title + " · v" + s.version }),
          el("span", { text: CAT[s.category] + " · " + s.source + (s.valid_until ? " · válido até " + s.valid_until : "") }),
          s.canonical ? el("div", { class: "si-canon" },
            el("span", { text: "Fonte canônica viva: " + s.canonical.label }),
            el("small", { text: s.canonical.note }),
            el("ul", null, s.canonical.facts.map(function (f) { return el("li", { text: f }); }))) : null));
      });
    }
    if (r.candidates && r.candidates.length) {
      var table = el("table", { class: "si-cands" }, el("thead", null, el("tr", null,
        el("th", { text: "Candidato" }), el("th", { text: "Categoria" }), el("th", { text: "Relevância" }))));
      var tb = el("tbody");
      r.candidates.forEach(function (c) {
        tb.appendChild(el("tr", null, el("td", { text: c.title + " (v" + c.version + ")" }), el("td", { text: CAT[c.category] }),
                          el("td", { text: String(c.score) })));
      });
      table.appendChild(tb);
      card.appendChild(el("details", null, el("summary", { text: "Busca (BM25 local)" }), table));
    }
    return card;
  }

  // ------------------------------------------------------------------ Persona
  function drawPersona(body) {
    var p = state.persona;
    if (!p) { body.appendChild(el("p", { class: "si-muted", text: "Carregando…" })); return; }
    var c = p.current;
    var wrap = el("div", { class: "si-persona" });
    wrap.appendChild(el("section", { class: "si-card" },
      el("header", null, el("strong", { text: c.display_name }), badge(c.state)),
      el("p", { class: "si-text", text: c.tone }),
      el("dl", { class: "si-meta" }, el("dt", { text: "Saudação" }), el("dd", { text: c.greeting || "—" }),
        el("dt", { text: "Despedida" }), el("dd", { text: c.closing || "—" }),
        el("dt", { text: "Tamanho máximo" }), el("dd", { text: c.max_answer_chars + " caracteres" }))));
    wrap.appendChild(el("section", { class: "si-card" }, el("h4", { text: "Limites obrigatórios (fixos no código)" }),
      el("ul", { class: "si-limits" }, p.mandatory_limits.map(function (l) { return el("li", { class: "is-locked", text: l }); })),
      el("h4", { text: "Limites extras desta marca" }),
      el("ul", { class: "si-limits" }, (c.extra_limits || []).length ? c.extra_limits.map(function (l) { return el("li", { text: l }); })
        : [el("li", { class: "si-muted", text: "Nenhum." })])));
    var versions = el("section", { class: "si-card" }, el("h4", { text: "Versões" }));
    p.versions.forEach(function (v) {
      var acts = el("span", { class: "si-actions" });
      if (can("edit") && v.state === "draft") acts.appendChild(el("button", { type: "button", class: "si-primary",
        "data-act": "persona-approve", disabled: v.author_id === me(), text: "Aprovar",
        onclick: function () { personaAct(v.id, "approve"); } }));
      if (can("edit") && v.state === "approved") acts.appendChild(el("button", { type: "button", class: "si-primary",
        "data-act": "persona-publish", text: "Publicar", onclick: function () { personaAct(v.id, "publish"); } }));
      versions.appendChild(el("div", { class: "si-version-head" }, el("strong", { text: "v" + v.version }), badge(v.state),
        el("span", { text: v.tone }), acts));
    });
    if (!p.versions.length) versions.appendChild(el("p", { class: "si-muted", text: "Usando a persona padrão do sistema." }));
    wrap.appendChild(versions);
    if (can("persona_draft")) wrap.appendChild(personaForm(c));
    body.appendChild(wrap);
  }

  function lab(label, input) { return el("label", { class: "si-field" }, el("span", { text: label }), input); }
  function personaForm(c) {
    var name = el("input", { maxlength: "40", value: c.display_name, "aria-label": "Nome" });
    var tone = el("input", { maxlength: "200", value: c.tone, "aria-label": "Tom" });
    var greet = el("input", { maxlength: "300", value: c.greeting || "", "aria-label": "Saudação" });
    var close = el("input", { maxlength: "300", value: c.closing || "", "aria-label": "Despedida" });
    var limits = el("textarea", { rows: "3", "aria-label": "Limites extras (um por linha)" });
    limits.value = (c.extra_limits || []).join("\n");
    var max = el("input", { type: "number", min: "200", max: "1500", value: String(c.max_answer_chars), "aria-label": "Tamanho máximo" });
    return el("form", { class: "si-card si-form", onsubmit: function (e) {
      e.preventDefault();
      busy(post("/persona", { display_name: name.value, tone: tone.value, greeting: greet.value || null,
        closing: close.value || null, max_answer_chars: Number(max.value),
        extra_limits: limits.value.split("\n").map(function (x) { return x.trim(); }).filter(Boolean) })
        .then(function (p) { state.persona = p; announce("Rascunho da persona salvo. Outra pessoa aprova.", "ok"); draw(); }));
    } }, el("h4", { text: "Nova versão da persona (rascunho)" }),
      el("div", { class: "si-grid2" }, lab("Nome", name), lab("Tom", tone)),
      el("div", { class: "si-grid2" }, lab("Saudação", greet), lab("Despedida", close)),
      lab("Limites extras (um por linha)", limits), lab("Tamanho máximo da resposta", max),
      el("div", { class: "si-actions" }, el("button", { type: "submit", class: "si-primary", "data-act": "persona-save",
        text: "Salvar rascunho" })));
  }

  function personaAct(id, action) {
    busy(post("/persona/" + encodeURIComponent(id) + "/" + action).then(function (p) {
      state.persona = p; announce(action === "approve" ? "Persona aprovada." : "Persona publicada.", "ok"); draw();
    }));
  }

  // ------------------------------------------------------------------ Retornos
  function drawFeedback(body) {
    var kind = el("select", { "aria-label": "Tipo" });
    Object.keys(FEEDBACK).forEach(function (k) { kind.appendChild(el("option", { value: k, text: FEEDBACK[k] })); });
    var art = el("select", { "aria-label": "Artigo" }, el("option", { value: "", text: "Sem artigo (falta resposta)" }));
    state.items.forEach(function (a) { art.appendChild(el("option", { value: a.id, text: a.title })); });
    var note = el("textarea", { rows: "3", maxlength: "600", "aria-label": "Descrição",
      placeholder: "Descreva o que falta ou está errado NA BASE. Nunca dados de paciente." });
    var form = el("form", { class: "si-card si-form", onsubmit: function (e) {
      e.preventDefault();
      busy(post("/feedback", { kind: kind.value, note: note.value, article_id: art.value || null }).then(function () {
        announce("Retorno registrado. Outra pessoa revisa; nada muda sozinho.", "ok"); return loadFeedback();
      }));
    } }, el("h4", { text: "Novo retorno (aprendizado futuro)" }), el("div", { class: "si-grid2" }, kind, art), note,
      el("div", { class: "si-actions" }, el("button", { type: "submit", class: "si-primary", "data-act": "feedback-save",
        text: "Registrar" })));
    var list = el("ul", { class: "si-feedback" });
    (state.feedback || []).forEach(function (f) {
      var acts = el("span", { class: "si-actions" });
      if (can("edit") && f.status === "new" && f.created_by !== me()) {
        acts.appendChild(el("button", { type: "button", class: "si-ghost", "data-act": "feedback-accept", text: "Aceitar",
          onclick: function () { review(f.id, "accepted"); } }));
        acts.appendChild(el("button", { type: "button", class: "si-ghost", "data-act": "feedback-reject", text: "Recusar",
          onclick: function () { review(f.id, "rejected"); } }));
      }
      list.appendChild(el("li", { "data-feedback": f.status },
        el("div", null, el("strong", { text: FEEDBACK[f.kind] }), el("span", { class: "si-pill", text: FB_STATE[f.status] }),
          f.article_version ? el("span", { class: "si-pill", text: "artigo v" + f.article_version } ) : null, acts),
        el("p", { class: "si-text", text: f.note }), el("small", { text: fmt(f.created_at) })));
    });
    if (!(state.feedback || []).length) list.appendChild(el("li", { class: "si-muted", text: "Nenhum retorno ainda." }));
    body.appendChild(el("div", { class: "si-fb" }, form, el("section", { class: "si-card" },
      el("h4", { text: "Retornos" }), el("p", { class: "si-hint", text: "Aceitar não altera a base: quem edita cria " +
        "uma nova versão, que passa pela aprovação de outra pessoa." }), list)));
  }

  function review(id, decision) {
    busy(post("/feedback/" + encodeURIComponent(id) + "/review", { decision: decision }).then(function () {
      announce(decision === "accepted" ? "Retorno aceito." : "Retorno recusado.", "ok"); return loadFeedback();
    }));
  }

  // ------------------------------------------------------------------ Fontes e provedores
  function drawSources(body) {
    var o = state.overview || { canonical: { sources: [], gaps: [] }, providers: [] };
    body.appendChild(el("div", { class: "si-sources" },
      el("section", { class: "si-card" }, el("h4", { text: "Fontes canônicas (referência viva, nunca copiada)" }),
        o.canonical.sources.length ? o.canonical.sources.map(function (s) {
          return el("div", { class: "si-source" }, el("strong", { text: s.label }), el("small", { text: s.note }),
            el("ul", null, s.facts.map(function (f) { return el("li", { text: f }); })));
        }) : [el("p", { class: "si-muted", text: "Nenhuma fonte canônica para esta marca." })]),
      el("section", { class: "si-card" }, el("h4", { text: "Sem fonte canônica pública: uma pessoa confirma" }),
        el("ul", { class: "si-limits" }, o.canonical.gaps.map(function (g) {
          return el("li", null, el("strong", { text: CAT[g.category] + ": " }), g.note);
        }))),
      el("section", { class: "si-card" }, el("h4", { text: "Provedores" }),
        el("ul", { class: "si-providers" }, o.providers.map(function (p) {
          return el("li", { "data-provider": p.id, class: p.enabled ? "is-on" : "is-off" },
            el("strong", { text: p.label }), el("span", { class: "si-pill" + (p.enabled ? "" : " si-pill-warn"),
              text: p.enabled ? "ativo" : "desligado" }), p.reason ? el("small", { text: p.reason }) : null);
        })))));
  }

  // ------------------------------------------------------------------ dados
  function busy(promise) {
    if (state.busy) return Promise.resolve();
    state.busy = true;
    root().classList.add("is-busy");
    return promise.catch(function (err) { announce(errorText(err), "error"); })
      .finally(function () { state.busy = false; var r = root(); if (r) r.classList.remove("is-busy"); });
  }
  function refresh() {
    return Promise.all([api("/overview").then(function (o) { state.overview = o; kpis(); }), loadList(true)])
      .then(function () { draw(); });
  }
  function loadList(silent) {
    var body = { q: state.query || null, category: state.category || null };
    return post("/articles/search", body).then(function (r) { state.items = r.itens; if (!silent) draw(); });
  }
  function loadDetail() {
    if (!state.selected) return Promise.resolve();
    return api("/articles/" + encodeURIComponent(state.selected)).then(function (d) { state.detail = d; draw(); })
      .catch(function (err) { announce(errorText(err), "error"); });
  }
  function loadFeedback() {
    return api("/feedback").then(function (r) { state.feedback = r.itens; draw(); return refresh(); });
  }

  // Barra fixa do topo (mais alta no celular): posiciona a central logo abaixo dela.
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
  function reveal() {
    var section = document.getElementById("soprana");
    if (!section || !section.classList.contains("active")) return;
    var top = section.getBoundingClientRect().top - stickyOffset() - 8;
    if (Math.abs(top) > 2) window.scrollBy(0, top);
  }

  function load() {
    shell();
    return Promise.all([api("/overview").then(function (o) { state.overview = o; kpis(); }), loadList(true),
                        api("/persona").then(function (p) { state.persona = p; }),
                        api("/feedback").then(function (r) { state.feedback = r.itens; })])
      .then(function () { draw(); requestAnimationFrame(reveal); })
      .catch(function (err) { announce(errorText(err), "error"); });
  }

  function render() {
    var r = root();
    if (!r) return Promise.resolve();
    if (!m15() || !m15().can("operacional")) {
      r.textContent = "";
      r.appendChild(el("div", { class: "si-empty", text: "A Soprana Intelligence exige papel operacional." }));
      return Promise.resolve();
    }
    if (!state.tenant || allowedTenants().indexOf(state.tenant) === -1) state.tenant = defaultTenant();
    return load();
  }

  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest('.nav-item[data-section="soprana"]');
    if (b) setTimeout(render, 0);
  });
  if (window.SoproM15 && window.SoproM15.onSessionChange) {
    window.SoproM15.onSessionChange(function () { state = fresh(); var r = root(); if (r) r.textContent = ""; });
  }
  window.SoproSoprana = { render: render, reveal: reveal };
  if (document.getElementById("soprana") && document.getElementById("soprana").classList.contains("active")) render();
})();
