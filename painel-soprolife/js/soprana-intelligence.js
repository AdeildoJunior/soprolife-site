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
    soprana_content_approval_requires_gestor: "Conteúdo não clínico é aprovado por um gestor.",
    soprana_fact_links_invalid: "Fato ligado inexistente ou de tipo incompatível com a categoria.",
    soprana_fact_service_invalid: "Escolha um serviço do catálogo.", soprana_fact_amount_invalid: "Valor inválido.",
    soprana_fact_unit_required: "Escolha a unidade do cadastro.", soprana_fact_unit_invalid: "Unidade inexistente ou inativa.",
    soprana_fact_schedule_invalid: "Horário inválido: escolha dias e abertura antes do fechamento.",
    soprana_fact_payment_invalid: "Escolha ao menos uma forma de pagamento.",
    soprana_fact_label_invalid: "Rótulo de 3 a 80 caracteres.",
    soprana_proposal_already_reviewed: "Esta proposta já foi revisada.",
    // CONNECT-05-C
    soprana_note_invalid: "Escolha o motivo da lista.", soprana_fact_note_invalid: "Escolha a observação da lista.",
    soprana_fact_label_clinical: "Fato é dado operacional: orientação clínica ou de preparo vai num artigo revisado por médico.",
    soprana_clinical_approval_required: "Conteúdo fora das categorias operacionais (ou com orientação clínica) exige médico.",
    soprana_proposal_base_superseded: "A base mudou depois desta proposta: crie uma nova proposta sobre a versão atual.",
    soprana_proposal_version_not_found: "Versão de origem inexistente.",
    soprana_proposal_base_expired: "A validade do artigo venceu: aprovar exige definir uma nova validade.",
    contains_personal_data: "Parece ter nome, documento ou outro dado pessoal: a base é institucional.",
  };
  var KIND = { preco: "Preço", horario: "Horário", unidade: "Unidade e endereço", pagamento: "Pagamento" };
  var DAYS = [["seg", "Seg"], ["ter", "Ter"], ["qua", "Qua"], ["qui", "Qui"], ["sex", "Sex"], ["sab", "Sáb"], ["dom", "Dom"]];
  var ORIGIN = { draft_correction: "Correção no atendimento", knowledge_gap: "Lacuna", manual: "Manual" };
  var P_STATE = { pending: "Pendente", approved: "Aprovada", rejected: "Recusada", expired: "Expirada" };
  // CONNECT-05-C — justificativas e observações em vocabulário fechado (vêm do servidor).
  function choiceSelect(name, vocab, current, empty) {
    var sel = el("select", { name: name }, el("option", { value: "", text: empty || "—" }));
    Object.keys(vocab || {}).forEach(function (k) { sel.appendChild(el("option", { value: k, text: vocab[k] })); });
    if (current) {
      var hit = Object.keys(vocab || {}).find(function (k) { return vocab[k] === current; });
      sel.value = hit || "";
    }
    return sel;
  }
  var GUARD = {
    states_unapproved_fact: "não pode afirmar preço, horário, endereço ou número (só 192). O valor vem de fonte canônica ou de uma pessoa.",
    contains_contact_or_link: "não pode ter e-mail, telefone ou link.",
    contains_instruction: "parece uma instrução ao robô; reescreva como informação.",
  };

  function fresh() {
    return { tenant: null, tab: "kb", overview: null, items: [], category: "", query: "", selected: null,
             detail: null, editing: null, lab: null, persona: null, feedback: null, busy: false,
             facts: null, factsMeta: null, units: null, proposals: null, metrics: null, factForm: false };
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
  function lab(label, input) { return el("label", { class: "si-field" }, el("span", { text: label }), input); }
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
  var TABS = [["kb", "Conhecimento"], ["facts", "Fatos verificados"], ["lab", "Laboratório"], ["learning", "Aprendizado"],
              ["persona", "Persona"], ["feedback", "Retornos"], ["autonomy", "Autonomia"], ["copilot", "Copiloto"], ["sources", "Fontes e provedores"]];
  // CONNECT-UX-FINAL — uma linha que diz para que serve cada aba (avaliação humana: abas ambíguas).
  var TAB_HELP = {
    kb: "Artigos que a Soprana usa para sugerir respostas. Só versão publicada e dentro da validade vale no atendimento.",
    facts: "Dados operacionais conferidos (serviços, unidades, horários, pagamentos). O texto cita o fato; uma pessoa confirma o valor.",
    lab: "Teste uma pergunta como se fosse um contato. Nada é gravado e nada vai para o atendimento.",
    learning: "Sinais vindos da caixa (sugestões corrigidas pela equipe) para a equipe editorial revisar.",
    persona: "Tom e limites da Soprana por marca.",
    feedback: "Retornos sobre a base (falta resposta, desatualizado). Quem revisa é outra pessoa.",
    sources: "Fontes canônicas e provedores de redação (somente simulados nesta etapa).",
    copilot: "Copiloto interno: pergunte sobre indicadores, agenda, CRM, exames, laudos, relatórios e financeiro. Usa só as SUAS permissões; ações são preparadas e só gravam quando você confirma.",
    autonomy: "Respostas automáticas restritas da Soprana (só simulação): por canal e intenção, com artigo publicado. Nasce pausada; admin configura, gestor acompanha.",
  };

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
        el("span", { class: "si-kbsrc", "data-kb-source": "", text: "" }),
        brand),
      el("div", { class: "si-kpis", "aria-label": "Resumo" }),
      tabs,
      el("p", { class: "si-tab-help" }),
      el("p", { class: "si-status", role: "status", "aria-live": "polite" }),
      el("div", { class: "si-body" })));
  }

  function kpis() {
    var box = $(".si-kpis"), o = state.overview;
    if (!box || !o) return;
    var src = $(".si-kbsrc");
    if (src) {
      src.dataset.kbSource = o.kb_source || "fixture";
      src.textContent = o.kb_source === "published" ? "Atendimento: base publicada" : "Atendimento: base fixa (02-C)";
    }
    box.textContent = "";
    [["published", "Publicados", o.published], ["pending", "Em revisão", o.pending_review],
     ["expired", "Validade vencida", o.expired], ["feedback", "Retornos novos", o.feedback_new]].forEach(function (k) {
      // CONNECT-UX-FINAL — indicador clicável leva à aba onde se resolve.
      var target = k[0] === "feedback" ? "feedback" : "kb";
      box.appendChild(el("button", { type: "button", class: "si-kpi", "data-kpi": k[0], title: "Abrir " + (target === "kb" ? "Conhecimento" : "Retornos"),
                                     onclick: function () { state.tab = target; draw(); } },
                         el("strong", { text: String(k[2]) }), el("span", { text: k[1] })));
    });
  }

  function draw() {
    Array.prototype.forEach.call(root().querySelectorAll(".si-tab"), function (b) {
      b.setAttribute("aria-selected", String(b.dataset.tab === state.tab));
    });
    var help = $(".si-tab-help");
    if (help) help.textContent = TAB_HELP[state.tab] || "";
    var active = root().querySelector('.si-tab[aria-selected="true"]');
    if (active && active.scrollIntoView && window.innerWidth <= 640) active.scrollIntoView({ block: "nearest", inline: "nearest" });
    var body = $(".si-body");
    body.textContent = "";
    body.dataset.tab = state.tab;
    ({ kb: drawKb, facts: drawFacts, lab: drawLab, learning: drawLearning, persona: drawPersona,
       feedback: drawFeedback, sources: drawSources, autonomy: drawAutonomy, copilot: drawCopilot })[state.tab](body);
  }

  // ------------------------------------------------------------------ Conhecimento
  function drawKb(body) {
    // Redesenhar a lista não pode roubar o foco nem o texto de quem está digitando na busca.
    var old = $(".si-search"), typing = old && document.activeElement === old
      ? { start: old.selectionStart, end: old.selectionEnd } : null;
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
    // CONNECT-UX-FINAL — no celular, lista OU artigo (o artigo não fica escondido no fim da lista).
    var focused = !!(state.editing || state.detail);
    if (focused) pane.appendChild(el("button", { type: "button", class: "si-back", "data-act": "back-to-list", text: "← Voltar à lista",
      onclick: function () { state.editing = null; state.detail = null; state.selected = null; draw(); } }));
    if (state.editing) pane.appendChild(articleForm());
    else if (state.detail) pane.appendChild(articleDetail(state.detail));
    else pane.appendChild(el("div", { class: "si-empty si-hint" },
      el("strong", { text: "Selecione um artigo" }),
      el("p", { text: "Só versões publicadas e dentro da validade são usadas pela Soprana. Preço, horário e endereço " +
                      "nunca entram como texto: a resposta descreve a política e uma pessoa confirma o valor." })));
    body.appendChild(el("div", { class: "si-kb", "data-view": focused ? "detail" : "list" }, side, pane));
    if (focused && window.innerWidth <= 1100 && pane.scrollIntoView) pane.scrollIntoView({ block: "start" });
    if (typing) { search.focus(); try { search.setSelectionRange(typing.start, typing.end); } catch (e) {} }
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
      if (can("approve") && v.state === "draft") actions.appendChild(el("button", { type: "button", class: "si-primary",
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
          (v.fact_slugs || []).length ? el("dt", { text: "Fatos verificados" }) : null,
          (v.fact_slugs || []).length ? el("dd", { "data-facts": v.fact_slugs.join(","), text: v.fact_slugs.join(", ") +
            " (valores renderizados do cadastro verificado)" }) : null,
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
    var note = choiceSelect("change_note", state.overview && state.overview.change_reasons, null, "Motivo da alteração");
    // CONNECT-05-D — nas categorias operacionais, o gestor aprova só TEXTO PADRÃO; texto livre vai para médico.
    var tplPick = el("select", { name: "template", "aria-label": "Texto padrão operacional" });
    function fillTemplates() {
      var catNow = (cat && cat.value) || (state.detail && state.detail.category) || "";
      var t = (state.overview && state.overview.operational_templates || {})[catNow] || {};
      tplPick.textContent = "";
      tplPick.appendChild(el("option", { value: "", text: Object.keys(t).length ? "Texto livre (revisão médica)" : "Texto livre" }));
      Object.keys(t).forEach(function (k) { tplPick.appendChild(el("option", { value: k, text: t[k] })); });
      tplPick.disabled = !Object.keys(t).length;
      // CONNECT-05-E — títulos padrão do caminho administrativo (outro título = revisão médica).
      var titles = (state.overview && state.overview.operational_titles || {})[catNow] || [];
      var list = document.getElementById("siOperationalTitles");
      if (!list) { list = el("datalist", { id: "siOperationalTitles" }); document.body.appendChild(list); }
      list.textContent = "";
      titles.forEach(function (x) { list.appendChild(el("option", { value: x })); });
      if (title) title.setAttribute("list", "siOperationalTitles");
    }
    tplPick.addEventListener("change", function () {
      var catNow = (cat && cat.value) || (state.detail && state.detail.category) || "";
      var t = (state.overview && state.overview.operational_templates || {})[catNow] || {};
      if (tplPick.value && t[tplPick.value]) { bodyTa.value = t[tplPick.value]; bodyTa.dispatchEvent(new Event("input")); }
    });
    var linked = base.fact_slugs || [];
    var factBox = el("fieldset", { class: "si-factpick" }, el("legend", { text: "Fatos verificados ligados (valores vêm daqui, nunca do texto)" }));
    var pubFacts = (state.facts || []).filter(function (x) { return x.state === "published"; });
    pubFacts.forEach(function (x) {
      factBox.appendChild(el("label", null, el("input", { type: "checkbox", name: "fact", value: x.slug,
        checked: linked.indexOf(x.slug) !== -1 }), " " + KIND[x.kind] + ": " + (x.preview || x.label)));
    });
    if (!pubFacts.length) factBox.appendChild(el("small", { text: "Nenhum fato publicado ainda (aba Fatos verificados)." }));
    var counter = el("small", { class: "si-counter", text: bodyTa.value.length + "/2000" });
    bodyTa.addEventListener("input", function () { counter.textContent = bodyTa.value.length + "/2000"; });
    f.appendChild(el("h3", { text: e.mode === "create" ? "Novo artigo (rascunho)" : e.mode === "edit"
      ? "Editar rascunho v" + base.version : "Nova versão (rascunho)" }));
    f.appendChild(el("p", { class: "si-hint", text: "O texto é usado LITERALMENTE. Sem preço, horário, endereço, " +
      "telefone, e-mail ou link: descreva a política e deixe o valor para uma pessoa ou para uma fonte canônica." }));
    f.appendChild(el("div", { class: "si-grid2" }, field("Categoria", cat), field("Identificador", slug)));
    f.appendChild(field("Título", title));
    fillTemplates();
    cat.addEventListener("change", fillTemplates);
    f.appendChild(field("Texto padrão operacional", tplPick));
    f.appendChild(field("Texto aprovado", bodyTa, null));
    f.appendChild(counter);
    f.appendChild(el("div", { class: "si-grid2" }, field("Palavras-chave", kw), field("Fonte (obrigatória)", source)));
    f.appendChild(el("div", { class: "si-grid3" }, field("Fonte canônica", ref), field("Válido a partir de", vf),
                     field("Válido até", vu)));
    f.appendChild(factBox);
    f.appendChild(field("Nota da alteração", note));
    f.appendChild(el("div", { class: "si-actions" },
      el("button", { type: "button", class: "si-ghost", text: "Cancelar", onclick: function () { state.editing = null; draw(); } }),
      el("button", { type: "submit", class: "si-primary", "data-act": "save-article", text: "Salvar rascunho" })));
    f.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var payload = { title: title.value, body: bodyTa.value, source: source.value, change_note: note.value || null,
        keywords: kw.value.split(",").map(function (x) { return x.trim(); }).filter(Boolean),
        canonical_ref: ref.value || null, valid_from: vf.value || null, valid_until: vu.value || null,
        fact_slugs: Array.prototype.filter.call(factBox.querySelectorAll("input[name=fact]"), function (x) { return x.checked; })
          .map(function (x) { return x.value; }) };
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
    // CONNECT-05-D — redação assistida só aparece quando o provedor está ligado e autorizado.
    var prov = el("select", { class: "si-lab-provider", name: "provider", "aria-label": "Modo de resposta" },
      el("option", { value: "local", text: "Texto literal da base" }));
    ((state.overview && state.overview.providers) || []).forEach(function (p) {
      if (p.id === "llm" && p.enabled) prov.appendChild(el("option", { value: "llm", text: "Redação assistida (" + p.kind + ")" }));
    });
    prov.value = state.labProvider || "local";
    prov.addEventListener("change", function () { state.labProvider = prov.value; });
    var q = el("textarea", { class: "si-lab-q", rows: "3", maxlength: "500", "aria-label": "Pergunta de teste",
      placeholder: "Ex.: Quanto custa a espirometria? Vocês aceitam PIX?" });
    var form = el("form", { class: "si-lab-form", onsubmit: function (e) {
      e.preventDefault();
      if (!q.value.trim()) return;
      busy(post("/lab", { question: q.value, provider: prov.value }).then(function (r) { state.lab = r; draw(); }));
    } }, q, el("div", { class: "si-actions" }, prov,
      el("span", { class: "si-hint", text: "Processamento local · a pergunta não é gravada · não afeta o atendimento" }),
      el("button", { type: "submit", class: "si-primary", "data-act": "lab-run", text: "Testar" })));
    body.appendChild(el("div", { class: "si-lab" }, el("div", { class: "si-col" }, form, state.lab ? labResult(state.lab) : null)));
  }

  function labResult(r) {
    var card = el("section", { class: "si-result si-d-" + r.decision, "data-decision": r.decision, "aria-live": "polite" });
    card.appendChild(el("header", null, el("strong", { text: DECISION[r.decision] || r.decision }),
      el("span", { class: "si-pill", text: "provedor: " + r.provider }),
      r.llm ? el("span", { class: "si-pill", "data-llm-mode": r.llm.mode, text: r.llm.mode === "llm"
        ? "redação assistida · " + (r.llm.input_tokens + r.llm.output_tokens) + " tokens"
        : "texto literal (" + (r.llm.fallback_reason || "queda") + ")" }) : null,
      r.requires_human_confirmation ? el("span", { class: "si-pill si-pill-warn", text: "valor confirmado por pessoa" }) : null));
    card.appendChild(r.answer ? el("div", { class: "si-answer" },
      el("span", { class: "si-answer-who", text: r.persona.display_name }), el("p", { class: "si-text", text: r.answer }))
      : el("p", { class: "si-muted", text: "A Soprana não responde: uma pessoa da equipe assume." }));
    var chips = el("div", { class: "si-chips" }, el("span", { class: "si-pill", text: "intenção: " + r.triage.intent }));
    (r.triage.topics || []).forEach(function (t) { chips.appendChild(el("span", { class: "si-pill", text: "tópico: " + t })); });
    if (r.triage.priority === "urgent") chips.appendChild(el("span", { class: "si-pill si-pill-danger", text: "urgente" }));
    card.appendChild(chips);
    (r.notes || []).forEach(function (n) { card.appendChild(el("p", { class: "si-note", text: n })); });
    if ((r.facts || []).length) {
      card.appendChild(el("h4", { text: "Fatos verificados usados" }));
      card.appendChild(el("ul", { class: "si-facts-used" }, r.facts.map(function (f) {
        return el("li", { "data-fact": f.slug }, el("strong", { text: f.line }),
          el("small", { text: " · " + KIND[f.kind] + " v" + f.version + " · " + f.source + (f.valid_until ? " · até " + f.valid_until : "") }));
      })));
    }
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

  // ------------------------------------------------------------------ Fatos verificados (CONNECT-05-B)
  function drawFacts(body) {
    var list = el("div", { class: "si-card" }, el("h4", { text: "Fatos verificados" }),
      el("p", { class: "si-hint", text: "Preço, horário, unidade/endereço e pagamento ESTRUTURADOS, com fonte, validade e " +
        "aprovação de outra pessoa. Unidade e endereço vêm do cadastro de unidades (lidos ao vivo)." }));
    var ul = el("ul", { class: "si-facts" });
    (state.facts || []).forEach(function (f) {
      var acts = el("span", { class: "si-actions" });
      if (can("edit") && f.state === "draft") acts.appendChild(el("button", { type: "button", class: "si-primary",
        "data-act": "fact-approve", disabled: f.author_id === me(), title: f.author_id === me() ? "Outra pessoa precisa aprovar" : "",
        text: "Aprovar", onclick: function () { factAct(f.id, "approve", "Fato aprovado."); } }));
      if (can("edit") && f.state === "approved") acts.appendChild(el("button", { type: "button", class: "si-primary",
        "data-act": "fact-publish", text: "Publicar", onclick: function () { factAct(f.id, "publish", "Fato publicado."); } }));
      if (can("edit") && f.state !== "archived") acts.appendChild(el("button", { type: "button", class: "si-ghost",
        "data-act": "fact-archive", text: "Arquivar", onclick: function () { factAct(f.id, "archive", "Fato arquivado."); } }));
      ul.appendChild(el("li", { "data-fact": f.slug, "data-state": f.state },
        el("div", { class: "si-version-head" }, el("span", { class: "si-item-cat", text: KIND[f.kind] }),
          el("strong", { text: f.slug + " · v" + f.version }), badge(f.state), acts),
        el("p", { class: "si-text", text: f.preview || "Referência indisponível (unidade inativa)." }),
        el("small", { text: "Fonte: " + f.source + (f.valid_until ? " · válido até " + f.valid_until : "") })));
    });
    if (!(state.facts || []).length) ul.appendChild(el("li", { class: "si-muted", text: "Nenhum fato cadastrado." }));
    list.appendChild(ul);
    var wrap = el("div", { class: "si-fb" }, can("edit") ? factForm() : el("div", { class: "si-card si-muted",
      text: "Só gestor cadastra fatos." }), list);
    body.appendChild(wrap);
    if (can("units_admin")) body.appendChild(unitsPanel());
  }

  function factForm() {
    var meta = state.factsMeta || { services: {}, payment_methods: {} };
    var kind = el("select", { name: "kind", "aria-label": "Tipo" });
    Object.keys(KIND).forEach(function (k) { kind.appendChild(el("option", { value: k, text: KIND[k] })); });
    var slug = el("input", { name: "slug", maxlength: "60", placeholder: "ex.: preco-espirometria" });
    var label = el("input", { name: "label", maxlength: "80", placeholder: "ex.: Espirometria em domicílio" });
    var source = el("input", { name: "source", maxlength: "200", placeholder: "de onde vem este valor (obrigatório)" });
    var note = choiceSelect("note", state.overview && state.overview.fact_notes, null, "Sem observação");
    var vu = el("input", { type: "date", name: "valid_until" });
    var service = el("select", { name: "service_ref" });
    Object.keys(meta.services).forEach(function (k) { service.appendChild(el("option", { value: k, text: meta.services[k] })); });
    var amount = el("input", { name: "amount", inputmode: "decimal", placeholder: "ex.: 150,00" });
    var unit = el("select", { name: "partner_unit_id" }, el("option", { value: "", text: "Sem unidade" }));
    (state.units || []).forEach(function (u) { unit.appendChild(el("option", { value: u.id, text: u.linha })); });
    var days = el("div", { class: "si-days" });
    DAYS.forEach(function (d) { days.appendChild(el("label", null, el("input", { type: "checkbox", name: "day", value: d[0] }), " " + d[1])); });
    var opens = el("input", { type: "time", name: "abre", value: "08:00" });
    var closes = el("input", { type: "time", name: "fecha", value: "17:00" });
    var pays = el("div", { class: "si-days" });
    Object.keys(meta.payment_methods).forEach(function (m) {
      pays.appendChild(el("label", null, el("input", { type: "checkbox", name: "pay", value: m }), " " + meta.payment_methods[m]));
    });
    var blocks = { preco: el("div", { class: "si-grid2" }, lab("Serviço do catálogo", service), lab("Valor (R$)", amount)),
                   horario: el("div", { class: "si-grid2" }, lab("Unidade (opcional)", unit), el("div", null, days,
                     el("div", { class: "si-grid2" }, lab("Abre", opens), lab("Fecha", closes)))),
                   unidade: lab("Unidade do cadastro", unit.cloneNode(true)),
                   pagamento: lab("Formas aceitas (vocabulário do financeiro)", pays) };
    var holder = el("div", { class: "si-kind-fields" });
    function show() { holder.textContent = ""; holder.appendChild(blocks[kind.value]); }
    kind.addEventListener("change", show);
    show();
    return el("form", { class: "si-card si-form", "aria-label": "Novo fato", onsubmit: function (e) {
      e.preventDefault();
      var k = kind.value, data = { kind: k, slug: slug.value, label: label.value, source: source.value,
        note: note.value || null, valid_until: vu.value || null };
      if (k === "preco") { data.service_ref = service.value; data.amount = amount.value.replace(/\./g, "").replace(",", "."); }
      if (k === "horario") {
        data.partner_unit_id = unit.value || null;
        data.schedule = [{ dias: Array.prototype.filter.call(days.querySelectorAll("input"), function (x) { return x.checked; })
          .map(function (x) { return x.value; }), abre: opens.value, fecha: closes.value }];
      }
      if (k === "unidade") data.partner_unit_id = holder.querySelector("select").value || null;
      if (k === "pagamento") data.payment_methods = Array.prototype.filter.call(pays.querySelectorAll("input"),
        function (x) { return x.checked; }).map(function (x) { return x.value; });
      busy(post("/facts", data).then(function () { announce("Fato salvo como rascunho. Outra pessoa aprova.", "ok"); return loadFacts(); }));
    } }, el("h4", { text: "Novo fato verificado (rascunho)" }),
      el("div", { class: "si-grid2" }, lab("Tipo", kind), lab("Identificador", slug)), lab("Rótulo", label), holder,
      el("div", { class: "si-grid2" }, lab("Fonte", source), lab("Válido até", vu)), lab("Observação", note),
      el("div", { class: "si-actions" }, el("button", { type: "submit", class: "si-primary", "data-act": "fact-save",
        text: "Salvar rascunho" })));
  }

  // CONNECT-05-C — a marca só lista, liga e responde com unidade AUTORIZADA pelo admin.
  function unitsPanel() {
    var box = el("section", { class: "si-card", "data-units": "admin" }, el("h4", { text: "Unidades autorizadas para esta marca" }),
      el("p", { class: "si-hint", text: "Só unidades autorizadas aparecem nos fatos e nas respostas desta marca. " +
        "Revogar tira a unidade das respostas na hora." }));
    var ul = el("ul", { class: "si-feedback" });
    (state.unitsAvailable || []).forEach(function (u) {
      ul.appendChild(el("li", { "data-unit": u.authorized ? "authorized" : "not-authorized" },
        el("div", null, el("strong", { text: u.nome }), el("span", { class: "si-pill", text: u.authorized ? "Autorizada" : "Não autorizada" }),
          el("button", { type: "button", class: u.authorized ? "si-ghost" : "si-primary", "data-act": u.authorized ? "unit-revoke" : "unit-authorize",
            text: u.authorized ? "Revogar" : "Autorizar", onclick: function () {
              busy(post("/units/" + encodeURIComponent(u.id) + "/" + (u.authorized ? "revoke" : "authorize")).then(function () {
                announce(u.authorized ? "Unidade revogada para esta marca." : "Unidade autorizada para esta marca.", "ok");
                return loadFacts();
              }));
            } })),
        el("small", { text: u.linha })));
    });
    if (!(state.unitsAvailable || []).length) ul.appendChild(el("li", { class: "si-muted", text: "Nenhuma unidade ativa no cadastro." }));
    box.appendChild(ul);
    return box;
  }

  function factAct(id, action, ok) {
    busy(post("/facts/" + encodeURIComponent(id) + "/" + action).then(function () { announce(ok, "ok"); return loadFacts(); }));
  }

  // ------------------------------------------------------------------ Aprendizado (CONNECT-05-B)
  function drawLearning(body) {
    var props = el("section", { class: "si-card" }, el("h4", { text: "Propostas de aprendizado" }),
      el("p", { class: "si-hint", text: "Correção humana → proposta → aprovação por outra pessoa (médico se for orientação " +
        "clínica) → NOVA versão aprovada, que ainda precisa ser publicada. Nada muda sozinho." }));
    var ul = el("ul", { class: "si-feedback" });
    (state.proposals || []).forEach(function (p) {
      var acts = el("span", { class: "si-actions" });
      if (can("approve") && p.status === "pending" && p.created_by !== me()) {
        var signal = p.origin === "draft_correction";
        acts.appendChild(el("button", { type: "button", class: "si-primary", "data-act": "proposal-approve",
          text: signal ? "Aceitar sinal" : "Aprovar como nova versão",
          onclick: function () { reviewProposal(p.id, "approved", null, signal); } }));
        acts.appendChild(el("button", { type: "button", class: "si-ghost", "data-act": "proposal-reject", text: "Recusar",
          onclick: function () { reviewProposal(p.id, "rejected"); } }));
      }
      ul.appendChild(el("li", { "data-proposal": p.status },
        el("div", null, el("strong", { text: p.title }), el("span", { class: "si-pill", text: ORIGIN[p.origin] }),
          el("span", { class: "si-pill", text: P_STATE[p.status] }),
          p.origin_ref ? el("span", { class: "si-pill", text: p.origin_ref.replace("kb:", "") }) : null, acts),
        p.route === "medico" ? el("span", { class: "si-pill", "data-route": "medico", text: "revisão médica" }) : null,
        p.origin === "draft_correction" && p.status === "pending"
          ? el("p", { class: "si-muted", text: "Sinal do atendimento: " + (p.note || "correção") + ". Aceitar = revisar o artigo na aba Conhecimento (nenhum texto vem da conversa)." })
          : p.body ? el("p", { class: "si-text", text: p.body })
          : el("p", { class: "si-muted", text: p.redacted ? "Conteúdo descartado na decisão (o aprovado vive na nova versão)."
            : "Conteúdo visível só para quem revisa." }),
        el("small", { text: fmt(p.created_at) })));
    });
    if (!(state.proposals || []).length) ul.appendChild(el("li", { class: "si-muted", text: "Nenhuma proposta ainda." }));
    props.appendChild(ul);
    var m = state.metrics || { articles: [], gaps: {}, lab: {}, total_gaps: 0, total_suggested: 0, days: 30 };
    var table = el("table", { class: "si-cands si-metrics" }, el("thead", null, el("tr", null,
      [["Fonte", "Artigo@versão da base"], ["Sug.", "Sugeridas"], ["Aprov.", "Aprovadas sem mudança"],
       ["Corr.", "Corrigidas pelo atendente"], ["Desc.", "Descartadas"], ["Relev.", "Relevância média da busca"]]
        .map(function (h) { return el("th", { text: h[0], title: h[1], scope: "col" }); }))));
    var tb = el("tbody");
    m.articles.forEach(function (a) {
      tb.appendChild(el("tr", { "data-ref": a.ref }, el("td", { text: a.ref.replace("kb:", "") + (a.base === "fixture" ? " (base fixa)" : "") }),
        el("td", { text: String(a.suggested) }), el("td", { text: String(a.approved) }), el("td", { text: String(a.corrected) }),
        el("td", { text: String(a.discarded) }), el("td", { text: a.avg_score === null ? "—" : String(a.avg_score) })));
    });
    if (!m.articles.length) tb.appendChild(el("tr", null, el("td", { colspan: "6", class: "si-muted", text: "Sem uso registrado no período." })));
    table.appendChild(tb);
    var gaps = el("ul", { class: "si-limits" });
    Object.keys(m.gaps).forEach(function (k) { gaps.appendChild(el("li", { "data-gap": k }, el("strong", { text: k + ": " }), String(m.gaps[k]) + " mensagem(ns) sem resposta publicada")); });
    if (!Object.keys(m.gaps).length) gaps.appendChild(el("li", { class: "si-muted", text: "Nenhuma lacuna registrada." }));
    var metrics = el("section", { class: "si-card" }, el("h4", { text: "Uso no atendimento (últimos " + m.days + " dias)" }),
      el("div", { class: "si-kpis si-kpis-inline" },
        el("div", { class: "si-kpi" }, el("strong", { text: String(m.total_suggested) }), el("span", { text: "sugestões" })),
        el("div", { class: "si-kpi", "data-kpi": "gaps" }, el("strong", { text: String(m.total_gaps) }), el("span", { text: "lacunas" }))),
      el("div", { class: "si-table-wrap" }, table), el("h4", { text: "Ausência de conhecimento (por intenção)" }), gaps,
      el("p", { class: "si-hint", text: "Métricas da trilha de auditoria: só referências e contagens, nunca texto de conversa." }),
      llmUsage(m.llm));
    body.appendChild(el("div", { class: "si-fb si-learning" }, props, metrics));
  }

  // CONNECT-05-D — consumo da redação assistida (só contagens).
  function llmUsage(u) {
    if (!u) return null;
    var rows = el("tbody");
    (u.providers || []).forEach(function (p) {
      rows.appendChild(el("tr", { "data-llm-provider": p.provider }, el("td", { text: p.provider }),
        el("td", { text: String(p.requests) }), el("td", { text: String(p.input_tokens + p.output_tokens) }),
        el("td", { text: String(p.fallbacks) }), el("td", { text: String(p.rejected) })));
    });
    if (!(u.providers || []).length) rows.appendChild(el("tr", null, el("td", { colspan: "5", class: "si-muted", text: "Sem uso no período." })));
    return el("div", { class: "si-llm-usage", "data-llm": u.provider_configured },
      el("h4", { text: "Redação assistida (" + (u.provider_configured === "off" ? "desligada" : u.provider_configured) + ")" }),
      el("p", { class: "si-hint", text: "Hoje: " + u.today_tokens + " de " + u.daily_budget + " tokens. Ao passar do limite, " +
        "falhar ou não se fundamentar na base, a Soprana usa o texto literal publicado." }),
      el("div", { class: "si-table-wrap" }, el("table", { class: "si-cands si-metrics" },
        el("thead", null, el("tr", null, ["Provedor", "Req.", "Tokens", "Quedas", "Reprov."].map(function (h) {
          return el("th", { text: h, scope: "col" }); }))), rows)),
      llmBudget(u));
  }
  // SOPRANA-OPERATIONAL-01 — mês, alerta, custo estimado (só com preço configurado) e consumo por finalidade.
  var LEVEL = { ok: "dentro do orçamento", alerta: "alerta de orçamento", esgotado: "orçamento esgotado (texto literal)", sem_teto: "sem teto" };
  function llmBudget(u) {
    if (!u.alert) return null;
    var month = u.monthly_budget === null || u.monthly_budget === undefined ? "sem teto mensal"
      : u.month_tokens + " de " + u.monthly_budget + " tokens no mês";
    var cost = u.cost_known ? "custo estimado no mês: US$ " + Number(u.month_cost_usd || 0).toFixed(2)
      : "custo: preço não configurado (só tokens)";
    return el("div", { class: "si-llm-budget", "data-llm-alert": u.alert.level },
      el("p", { class: "si-hint" }, el("span", { class: "si-pill", text: LEVEL[u.alert.level] || u.alert.level }), " " + month + " · " + cost),
      (u.by_purpose || []).length ? el("ul", { class: "si-hint" }, u.by_purpose.map(function (p) {
        return el("li", { "data-llm-purpose": p.purpose, text: p.provider + " · " + p.purpose + ": " + p.requests + " req., " +
          (p.input_tokens + p.output_tokens) + " tokens" + (p.cost_usd !== null && p.cost_usd !== undefined ? " · US$ " + p.cost_usd.toFixed(4) : "") }); })) : null);
  }

  function reviewProposal(id, decision, renew, signal) {
    var body = { decision: decision };
    if (renew) body.renew_until = renew;
    busy(post("/proposals/" + encodeURIComponent(id) + "/review", body).catch(function (err) {
      // Vigência nunca some: base vencida só com nova validade DECIDIDA por quem revisa.
      if (decision === "approved" && !renew && /soprana_proposal_base_expired/.test((err && err.message) || "")) {
        var until = window.prompt("A validade do artigo venceu. Nova validade (AAAA-MM-DD) para aprovar:", "");
        if (until) return reviewProposal(id, decision, until, signal);
      }
      throw err;
    }).then(function () {
      announce(decision !== "approved" ? "Proposta recusada." : signal
        ? "Sinal aceito: revise o artigo na aba Conhecimento (nova versão, quatro olhos)."
        : "Proposta aprovada: nova versão criada (publique na aba Conhecimento).", "ok");
      return Promise.all([loadLearning(), refresh()]);
    }));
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
  // ------------------------------------------------------------------ Autonomia (CONNECT-CONSOLIDATION-FINAL)
  // Interface da autonomia restrita do Codex (/connect/autonomy/*): o servidor valida tudo (política
  // estrita, revisão otimista, auditoria, só simulação). A tela preserva expediente e feriados.
  var INTENTS = { saudacao: "Saudação", servicos: "Serviços", unidades: "Unidades", horarios: "Horários", precos: "Preços",
                  preparo: "Preparo", identificacao: "Identificação", comercial: "Comercial", transferencia: "Transferência",
                  fora_expediente: "Fora do expediente", urgencia: "Urgência (mensagem fixa)" };
  var MODES = { desligado: "Desligado", assistido: "Assistido (humano aprova)", automatico_restrito: "Automático restrito" };
  function aapi(path, opts) { return m15().api(tq("/connect/autonomy" + path), opts); }
  // CONNECT-SOPRANA-COPILOT/TOOLS — copiloto interno (permissões do próprio usuário; grava só a ação exata confirmada).
  var LABELS = ["nome", "name", "titulo", "title", "public_code", "status", "fila", "due_date", "data", "total"];
  function scalarLines(obj, deep) {
    var out = [];
    Object.keys(obj || {}).forEach(function (k) {
      var v = obj[k], label = k.replace(/_/g, " ");
      if (v !== null && typeof v !== "object") out.push(label + ": " + v);
      else if (deep && v && !Array.isArray(v)) scalarLines(v).forEach(function (t) { out.push(label + " › " + t); });
    });
    return out.slice(0, 16);
  }
  function drawData(data) {
    if (!data || typeof data !== "object") return null;
    var list = Array.isArray(data) ? data : (data.itens || data.items || null);
    var box = el("div", { class: "si-cop-data" });
    scalarLines(Array.isArray(data) ? {} : data, true).forEach(function (t) { box.appendChild(el("div", { class: "si-hint", text: t })); });
    if (list && !list.some(function (it) { return it && it.id; })) box.appendChild(el("ul", null, list.slice(0, 10).map(function (it) {
      var parts = LABELS.filter(function (k) { return it && it[k] != null && typeof it[k] !== "object"; })
        .map(function (k) { return String(it[k]); });
      return el("li", { text: parts.join(" · ") || scalarLines(it).slice(0, 3).join(" · ") }); })));
    return box;
  }
  function ask(q, extra) {
    var c = state.copilot, last = c.log[c.log.length - 1], ctx = { last_tool: last && last.r.tool || null, records: [] };
    if (c.focus) ctx.records = [c.focus];
    else if (last && last.r.records) ctx.records = last.r.records.map(function (r) { return { id: r.id, label: r.label }; });
    var body = Object.assign({ question: q, context: ctx }, extra || {});
    return post("/copilot", body).then(function (r) { c.log.push({ q: q, r: r }); c.draft = ""; c.focus = null; draw(); })
      .catch(function (err) { announce(errorText(err), "error"); });
  }
  function drawRecords(entry) {
    var recs = entry.r.records || [];
    if (!recs.length) return null;
    return el("ul", { class: "si-cop-records" }, recs.map(function (rec, i) {
      return el("li", { "data-record": rec.id }, el("span", { text: (i + 1) + ". " + rec.label }),
        el("button", { type: "button", class: "si-ghost", "data-act": "copilot-use", text: "Usar na próxima pergunta",
          onclick: function () { state.copilot.focus = { id: rec.id, label: rec.label }; announce(rec.label + " selecionado."); draw(); } }),
        el("button", { type: "button", class: "si-ghost", "data-act": "copilot-open", text: "Abrir no painel",
          onclick: function () {
            if (!window.SoproBootGate) return;
            window.SoproBootGate.navegar(rec.section).catch(function () { announce("Seção indisponível para seu usuário.", "error"); });
          } }));
    }));
  }
  function drawAction(entry) {
    var act = entry.action, inputs = {};
    var card = el("div", { class: "si-cop-action", "data-action": act.path });
    card.appendChild(el("strong", { text: act.label }));
    if (act.body && act.body.body) card.appendChild(el("pre", { class: "si-cop-draft", text: act.body.body }));
    (act.requires || []).forEach(function (k) {
      var choices = (act.choices || {})[k];
      inputs[k] = choices ? el("select", { "data-requires": k, "aria-label": k },
          [el("option", { value: "", text: "— escolha —" })].concat(choices.map(function (x) { return el("option", { value: x, text: x.replace(/_/g, " ") }); })))
        : el("input", { type: "text", "data-requires": k, "aria-label": k,
            placeholder: k === "slug" ? "identificador do artigo (ex.: preparo-exame)" : "id da pessoa (use “buscar <nome>”)" });
      card.appendChild(el("label", { class: "si-hint", text: k === "slug" ? "Identificador" : k === "resultado" ? "Resultado" : "Pessoa" }, inputs[k]));
    });
    if (entry.done) { card.appendChild(el("p", { class: "si-hint", "data-confirmed": "", text: entry.done })); return card; }
    card.appendChild(el("div", { class: "si-actions" },
      el("button", { type: "button", class: "si-primary", "data-act": "copilot-confirm", text: "Confirmar e gravar", onclick: function () {
        var fill = {};
        for (var k in inputs) { if (!inputs[k].value.trim()) { announce("Preencha: " + k, "error"); return; } fill[k] = inputs[k].value.trim(); }
        post("/copilot/confirm", { token: act.token, fill: fill })
          .then(function (r) { entry.done = r.answer; draw(); })
          .catch(function (err) { announce(errorText(err), "error"); });
      } }),
      el("button", { type: "button", class: "si-ghost", text: "Descartar", onclick: function () {
        entry.done = "Descartado. Nada foi gravado."; draw(); } })));
    return card;
  }
  function drawCopilot(body) {
    var c = state.copilot || (state.copilot = { log: [] });
    var box = el("div", { class: "si-copilot" });
    var log = el("div", { class: "si-cop-log", "aria-live": "polite" });
    c.log.forEach(function (e) {
      log.appendChild(el("div", { class: "si-cop-q", text: e.q }));
      var a = el("div", { class: "si-cop-a", "data-tool": e.r.tool || "" }, el("p", { text: e.r.answer }));
      if (e.r.clarify) a.appendChild(el("div", { class: "si-actions" }, e.r.clarify.map(function (o) {
        return el("button", { type: "button", class: "si-ghost", "data-clarify": o.tool, text: o.label,
          onclick: function () { ask(e.q, { tool: o.tool }); } }); })));
      if (e.r.clarify_records) a.appendChild(el("div", { class: "si-actions" }, e.r.clarify_records.map(function (rec) {
        return el("button", { type: "button", class: "si-ghost", "data-clarify-record": rec.id, text: rec.label,
          onclick: function () { c.focus = { id: rec.id, label: rec.label }; ask(e.q); } }); })));
      if (e.r.sources) a.appendChild(el("p", { class: "si-hint", text: "Fontes: " + e.r.sources.join(", ") }));
      if (e.r.omitted && e.r.omitted.length) a.appendChild(el("p", { class: "si-hint", "data-omitted": "1",
        text: "Sem permissão no seu usuário (omitido): " + e.r.omitted.join(", ") }));
      var d = drawData(e.r.data); if (d) a.appendChild(d);
      var rr = drawRecords(e); if (rr) a.appendChild(rr);
      if (e.r.action) { e.action = e.r.action; a.appendChild(drawAction(e)); }
      if (e.r.interpreter) a.appendChild(el("p", { class: "si-cop-via", text: "via " + e.r.interpreter +
        (e.r.interpreter_note ? " · " + e.r.interpreter_note : "") }));
      log.appendChild(a);
    });
    if (c.focus) log.appendChild(el("p", { class: "si-hint", "data-focus": c.focus.id, text: "Próxima pergunta sobre: " + c.focus.label }));
    var input = el("input", { type: "text", class: "si-cop-input", maxlength: "300", "aria-label": "Pergunte ao copiloto",
      placeholder: "Ex.: pendências operacionais · exames sem laudo · retornos atrasados · buscar Paciente 001 · relatório de laudos do mês",
      oninput: function () { c.draft = input.value; } });
    input.value = c.draft || "";               // o recarregamento da central não apaga o que foi digitado
    var form = el("form", { class: "si-cop-form", onsubmit: function (ev) {
      ev.preventDefault(); var q = input.value.trim(); if (q.length >= 2) ask(q);
    } }, input, el("button", { type: "submit", class: "si-primary", text: "Perguntar" }));
    box.appendChild(log); box.appendChild(form); body.appendChild(box);
  }
  var STAGES = { meta_test_number: "Teste Meta", official_homologation_1775: "Oficial 1775 (homologação assistida → operação gradual)", production_1775: "Operação gradual 1775" };
  var WINDOW = { not_onboarded: "coexistência ainda não feita", open: "janela aberta", closing: "janela fechando",
    expired: "janela perdida (exige novo onboarding)", requested: "histórico pedido" };
  var SOPRANA = { consulta: "consulta", rascunho: "rascunho para humano", nunca: "nunca (transfere)" };
  // Prontidão (CONNECT-SOPRANA-KNOWLEDGE): contas, janela de 24 h e capacidades — só códigos, nunca identificadores.
  function drawReadiness(box, a) {
    if (a.readiness === undefined) {
      a.readiness = null;
      m15().api("/connect/knowledge/readiness").then(function (r) { a.readiness = r; draw(); })
        .catch(function () { a.readiness = false; draw(); });
      return;
    }
    if (!a.readiness) return;
    var r = a.readiness, w = r.history_window;
    var det = el("details", { class: "si-readiness", "data-readiness": "" }, el("summary", { text: "Prontidão: contas, histórico e capacidades" }));
    det.appendChild(el("ul", { class: "si-readiness-accounts" }, r.transition.accounts.map(function (x) {
      return el("li", { "data-stage": x.stage, text: STAGES[x.stage] + ": " + (x.configured ? "configurada" : "pendente (" + x.problem + ")") +
        " · " + (x.build_authorized ? "liberada" : "bloqueada neste build") }); })));
    det.appendChild(el("p", { class: "si-hint", "data-history-window": w.state, text: "Histórico oficial (24 h da coexistência): " +
      WINDOW[w.state] + (w.remaining_minutes != null ? " · " + w.remaining_minutes + " min" : "") +
      (w.blocks.length ? " · bloqueios: " + w.blocks.join(", ") : "") }));
    det.appendChild(el("ul", { class: "si-readiness-caps" }, r.capabilities.modules.map(function (c) {
      return el("li", { "data-module": c.module }, el("strong", { text: c.label }),
        el("span", { text: " — " + SOPRANA[c.soprana] + " · " + c.approval })); })));
    det.appendChild(el("ul", { class: "si-hint" }, r.capabilities.principles.map(function (t) { return el("li", { text: t }); })));
    box.appendChild(det);
  }
  function drawAutonomy(body) {
    var a = state.autonomy || (state.autonomy = { channel: "whatsapp" });
    var box = el("div", { class: "si-autonomy" });
    body.appendChild(box);
    var pick = el("select", { "aria-label": "Canal", onchange: function () { a.channel = pick.value; a.policy = null; draw(); } },
      [["whatsapp", "WhatsApp"], ["instagram", "Instagram"], ["webchat", "Chat do site"]].map(function (c) {
        return el("option", { value: c[0], text: c[1] }); }));
    pick.value = a.channel;
    box.appendChild(el("div", { class: "si-list-head" }, pick));
    if (a.error) { box.appendChild(el("p", { class: "si-empty", text: a.error })); return; }
    if (a.metrics) {
      var m = (a.metrics.channels || {})[a.channel] || {};
      box.appendChild(el("p", { class: "si-hint", "data-autonomy-metrics": "", text: "Últimos 30 dias: " +
        ["queued", "assisted", "resolved", "handoff", "suppressed"].map(function (k) { return k + " " + (m[k] || 0); }).join(" · ") }));
    }
    if (!a.metrics) {
      aapi("/metrics").then(function (r) { a.metrics = r; draw(); }).catch(function (err) {
        a.error = err && err.status === 404 ? "Autonomia desligada nesta instalação (só existe em simulação com banco)."
          : err && err.status === 403 ? "A autonomia é acompanhada por gestor e configurada por admin." : errorText(err);
        draw(); });
      return;
    }
    drawReadiness(box, a);
    if (!(m15().can && m15().can("admin"))) { box.appendChild(el("p", { class: "si-hint", text: "Configuração: somente admin." })); return; }
    if (!a.policy) { aapi("/policy/" + a.channel).then(function (r) { a.policy = r.policy; a.revision = r.revision; draw(); })
      .catch(function (err) { announce(errorText(err), "error"); }); return; }
    var pol = a.policy, slugs = (state.items || []).filter(function (x) { return x.published_version; }).map(function (x) { return x.slug; });
    box.appendChild(el("p", { class: "si-autonomy-state", "data-paused": String(!!pol.paused),
      text: pol.paused ? "Pausada neste canal — nada sai automaticamente." : "Ativa neste canal (simulação), até " + pol.max_per_minute + " por minuto." }));
    var rate = el("input", { type: "number", min: "1", max: "20", value: String(pol.max_per_minute), "aria-label": "Máximo por minuto" });
    var rows = Object.keys(INTENTS).map(function (k) {
      var r = (pol.rules || {})[k] || { mode: "desligado" };
      var mode = el("select", { "data-intent": k, "aria-label": "Modo " + INTENTS[k] },
        Object.keys(MODES).map(function (x) { return el("option", { value: x, text: MODES[x] }); }));
      mode.value = r.mode;
      var art = k === "urgencia" ? el("span", { class: "si-hint", text: "mensagem fixa (192)" })
        : el("select", { "data-article-for": k, "aria-label": "Artigo de " + INTENTS[k] },
            [el("option", { value: "", text: "— artigo publicado —" })].concat(slugs.map(function (x) { return el("option", { value: x, text: x }); })));
      if (art.tagName === "SELECT") art.value = r.article || "";
      return el("tr", null, el("th", { text: INTENTS[k] }), el("td", null, mode), el("td", null, art));
    });
    function collect(paused) {
      var rules = {};
      rows.forEach(function (tr) {
        var mode = tr.querySelector("[data-intent]"), art = tr.querySelector("[data-article-for]");
        if (mode.value !== "desligado" || (art && art.value)) rules[mode.dataset.intent] = art && art.value ? { mode: mode.value, article: art.value } : { mode: mode.value };
      });
      return { paused: paused, schedule: pol.schedule || {}, closed_dates: pol.closed_dates || [],
               max_per_minute: Number(rate.value) || 10, rules: rules, expected_revision: a.revision };
    }
    function save(paused) {
      aapi("/policy/" + a.channel, { method: "PATCH", body: JSON.stringify(collect(paused)) })
        .then(function () { a.policy = null; a.metrics = null; announce(paused ? "Configuração salva (pausada)." : "Autonomia ativada neste canal (simulação).", "ok"); draw(); })
        .catch(function (err) { announce(err && err.status === 409 ? "Outra pessoa mudou a configuração: recarregue." :
          (err && err.message) || errorText(err), "error"); });
    }
    box.appendChild(el("div", { class: "si-table-wrap" }, el("table", { class: "si-metrics" },
      el("thead", null, el("tr", null, el("th", { text: "Intenção" }), el("th", { text: "Modo" }), el("th", { text: "Artigo" }))),
      el("tbody", null, rows))));
    box.appendChild(el("div", { class: "si-actions" }, el("label", { class: "si-field" }, el("span", { text: "Máximo por minuto" }), rate),
      el("button", { type: "button", class: "si-ghost", "data-act": "autonomy-save", text: "Salvar pausada", onclick: function () { save(true); } }),
      el("button", { type: "button", class: "si-primary", "data-act": "autonomy-activate", text: "Salvar e ativar",
        onclick: function () { if (window.confirm("Ativar respostas automáticas restritas neste canal (simulação)?")) save(false); } }),
      pol.paused ? null : el("button", { type: "button", class: "si-ghost", "data-act": "autonomy-pause", text: "Pausar agora",
        onclick: function () { aapi("/policy/" + a.channel + "/pause", { method: "POST", body: "{}" })
          .then(function () { a.policy = null; announce("Autonomia pausada.", "ok"); draw(); })
          .catch(function (err) { announce(errorText(err), "error"); }); } })));
    box.appendChild(el("p", { class: "si-hint", text: "Laboratório conversacional (homologação, isolado do painel): " +
      "python -m app.connect.soprana_homologation — conversa simulada com a mesma política, banco descartável próprio." }));
  }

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
  // Só a carga MAIS RECENTE da lista vale: clicar "Todas" e digitar na busca disparam duas
  // cargas, e a resposta antiga não pode sobrescrever a nova (mesma regra do Connect).
  var listSeq = 0;
  function loadList(silent) {
    var seq = ++listSeq;
    var body = { q: state.query || null, category: state.category || null };
    return post("/articles/search", body).then(function (r) {
      if (seq !== listSeq) return;
      state.items = r.itens;
      if (!silent) draw();
    });
  }
  function loadDetail() {
    if (!state.selected) return Promise.resolve();
    return api("/articles/" + encodeURIComponent(state.selected)).then(function (d) { state.detail = d; draw(); })
      .catch(function (err) { announce(errorText(err), "error"); });
  }
  function loadFacts() {
    return Promise.all([api("/facts").then(function (r) {
      state.facts = r.itens; state.factsMeta = { services: r.services, payment_methods: r.payment_methods };
    }), api("/units").then(function (r) { state.units = r.itens; }), loadUnitsAdmin()]).then(draw);
  }
  function loadUnitsAdmin() {
    if (!can("units_admin")) return Promise.resolve();
    return api("/units/available").then(function (r) { state.unitsAvailable = r.itens; });
  }
  function loadLearning() {
    return Promise.all([api("/proposals").then(function (r) { state.proposals = r.itens; }),
                        api("/metrics").then(function (m) { state.metrics = m; })]).then(draw);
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
    return Promise.all([api("/overview").then(function (o) { state.overview = o; kpis(); return loadUnitsAdmin(); }),
                        loadList(true),
                        api("/persona").then(function (p) { state.persona = p; }),
                        api("/feedback").then(function (r) { state.feedback = r.itens; }),
                        api("/facts").then(function (r) { state.facts = r.itens;
                          state.factsMeta = { services: r.services, payment_methods: r.payment_methods }; }),
                        api("/units").then(function (r) { state.units = r.itens; }),
                        api("/proposals").then(function (r) { state.proposals = r.itens; }),
                        api("/metrics").then(function (m) { state.metrics = m; })])
      .then(function () { draw(); requestAnimationFrame(reveal); })
      .catch(function (err) { announce(errorText(err), "error"); });
  }

  function render() {
    var r = root();
    if (!r) return Promise.resolve();
    if (!m15() || !m15().can("operacional")) {      // CONNECT-05-C — só médico usa a fila clínica, não a central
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
