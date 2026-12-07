/* CONNECT-PRIVACY-ONBOARDING — Central de Privacidade dentro do CRM + simulador de celular.
 *
 * Lê /connect/privacy/* (só referências mascaradas e códigos; nunca telefone, nome ou conteúdo).
 * O simulador chama /connect/privacy/lab/message com remetente SINTÉTICO (sim-*) e mostra a
 * mensagem como cada canal a receberia (botões do WhatsApp, respostas rápidas do Direct,
 * botões do chat do site). Regras: texto só por textContent; nada guardado no navegador;
 * o servidor decide RBAC, marca e se o laboratório existe (fora de prod, admin).
 */
(function () {
  "use strict";
  var m15 = function () { return window.SoproM15; };
  var P = { lembretes: "Lembretes", marketing: "Novidades / marketing", aprendizado_ia: "Aprendizado de IA (desabilitado)" };
  var ST = { concedido: "Concedido", recusado: "Recusado", revogado: "Revogado", pendente: "Pendente", reconsentir: "Reconsentir" };
  var ACK = { ciente: "Ciente", nao_concorda: "Não concorda", pendente: "Pendente", desatualizada: "Versão antiga" };
  var CH = { whatsapp: "WhatsApp", instagram: "Direct", webchat: "Chat do site" };
  var WHY = {
    consentimento_vigente: "consentimento vigente", menor_de_idade: "menor de idade",
    contato_compartilhado_sem_vinculo: "telefone compartilhado sem vínculo humano",
    consentimento_pendente: "sem resposta", consentimento_recusado: "recusado",
    consentimento_revogado: "revogado", consentimento_reconsentir: "pedir de novo (versão nova)",
    ciente: "ciente da política", ciencia_pendente: "ainda não leu a política",
    ciencia_nao_concorda: "não concordou — só humano", ciencia_desatualizada: "política mudou",
  };
  var state = { tenant: null, data: null, selected: null, detail: null, lab: null, sim: freshSim(), busy: false };
  function freshSim() { return { channel: "whatsapp", sender: "sim-" + Math.random().toString(36).slice(2, 8), shared: false, minor: false, log: [], step: null, auto: false }; }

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
  function root() { return document.getElementById("privacyRoot"); }
  function tenant() {
    var lc = window.LifeCommandCenter;
    return lc && lc.getContext && lc.getContext() === "eeglife" ? "eeglife" : "soprolife";
  }
  function when(iso) { return iso ? new Date(iso).toLocaleString("pt-BR", { timeZone: "America/Sao_Paulo", dateStyle: "short", timeStyle: "short" }) : "—"; }
  function pill(code, map) { return el("span", { class: "pv-pill pv-" + code, "data-status": code, text: (map || ST)[code] || code }); }
  function api(path, opts) { return m15().api(path, opts); }

  async function load() {
    state.tenant = tenant();
    try {
      state.data = await api("/connect/privacy/overview?tenant=" + state.tenant);
      state.data.policyText = await api("/connect/privacy/policies?tenant=" + state.tenant);
    } catch (e) { state.data = { error: e.message || "Central indisponível" }; }
    // SOPRANA-OPERATIONAL-01 — governança e solicitações (exigem persistência em banco; ausentes = ocultas).
    state.gov = null; state.reqs = null; state.versions = null;
    try { state.gov = await api("/connect/privacy/governance"); } catch (e) { state.gov = null; }
    try { state.govForm = await api("/connect/privacy/governance/draft"); } catch (e) { state.govForm = null; }
    try { state.reqs = await api("/connect/privacy/requests?tenant=" + state.tenant); } catch (e) { state.reqs = null; }
    try { state.versions = await api("/connect/privacy/policy-versions?tenant=" + state.tenant); } catch (e) { state.versions = null; }
    if (state.lab === null) {
      // Simulador só para admin (o servidor também recusa os demais e some em produção).
      var g = window.SoproBootGate;
      state.lab = !!(g && g.can && g.can("admin"));
    }
    if (state.selected) await openSubject(state.selected, true);
    render();
  }

  async function openSubject(ref, silent) {
    state.selected = ref;
    try { state.detail = await api("/connect/privacy/subjects/" + ref + "?tenant=" + state.tenant); }
    catch (e) { state.detail = { error: e.message }; }
    if (!silent) render();
  }

  async function staffRecord(form) {
    var body = { tenant: state.tenant, purpose: form.purpose.value, decision: form.decision.value, reason: form.reason.value };
    try {
      state.detail = await api("/connect/privacy/subjects/" + state.selected + "/record", { method: "POST", body: JSON.stringify(body) });
      await load();
    } catch (e) { form.querySelector(".pv-err").textContent = e.message || "Não foi possível registrar."; }
  }

  async function send(input) {
    var s = state.sim, body = { tenant: state.tenant, channel: s.channel, sender: s.sender, shared: s.shared, minor: s.minor };
    if (input.button) { body.button_id = input.button.id; s.log.push({ who: "me", text: input.button.title }); }
    else { body.text = input.text; s.log.push({ who: "me", text: input.text }); }
    render();
    try {
      var r = await api("/connect/privacy/lab/message", { method: "POST", body: JSON.stringify(body) });
      var before = s.step; s.step = r.step; s.auto = r.automation_allowed;
      if (r.held_message) s.log.push({ who: "sys", text: "Mensagem retida na caixa para a equipe até a ciência da política." });
      r.messages.forEach(function (m) { s.log.push({ who: "bot", payload: m.payload }); });
      if (r.recorded.length) s.log.push({ who: "sys", text: "Registrado: " + r.recorded.join(", ") });
      if (r.handoff) s.log.push({ who: "sys", text: "Transferido para atendimento humano." });
      if (r.step === "pronto" && r.automation_allowed && before !== "pronto") s.log.push({ who: "sys", text: "Onboarding concluído — segue a triagem normal da Soprana." });
      await load();
    } catch (e) {
      if (String(e.message || "").indexOf("403") >= 0 || /Permiss/.test(e.message || "")) state.lab = false;
      s.log.push({ who: "sys", text: "Laboratório indisponível: " + (e.message || "erro") });
      render();
    }
  }

  // payload do canal -> {text, options:[{id,title}]}
  function unpack(p) {
    if (p.type === "text") return { text: p.text.body, options: [] };
    if (p.type === "interactive") {
      var i = p.interactive;
      if (i.type === "button") return { text: i.body.text, options: i.action.buttons.map(function (b) { return { id: b.reply.id, title: b.reply.title }; }) };
      return { text: i.body.text, options: i.action.sections[0].rows, list: i.action.button };
    }
    if (p.quick_replies || p.text !== undefined && !p.buttons) return { text: p.text, options: (p.quick_replies || []).map(function (q) { return { id: q.payload, title: q.title }; }) };
    return { text: p.text, options: (p.buttons || []).map(function (b) { return { id: b.id, title: b.label }; }) };
  }

  function bubble(entry, last) {
    if (entry.who === "sys") return el("div", { class: "pv-sys", text: entry.text });
    if (entry.who === "me") return el("div", { class: "pv-b pv-me", text: entry.text });
    var u = unpack(entry.payload);
    var opts = u.options.map(function (o) {
      return el("button", { type: "button", class: "pv-opt", disabled: !last, "data-id": o.id, text: o.title,
        onclick: function () { send({ button: o }); } });
    });
    return el("div", { class: "pv-b pv-bot" }, el("div", { class: "pv-text", text: u.text }),
      opts.length ? el("div", { class: "pv-opts pv-opts-" + state.sim.channel + (u.list ? " pv-list" : "") },
        u.list ? el("div", { class: "pv-list-h", text: "☰ " + u.list }) : null, opts) : null);
  }

  function phone() {
    var s = state.sim;
    var lastBot = -1; s.log.forEach(function (e, i) { if (e.who === "bot") lastBot = i; });
    var input = el("input", { class: "pv-input", type: "text", maxlength: "500", placeholder: "Escreva (ex.: oi, PRIVACIDADE, SAIR, atendente)", "aria-label": "Mensagem simulada" });
    var form = el("form", { class: "pv-compose", onsubmit: function (e) { e.preventDefault(); var t = input.value.trim(); if (t) { input.value = ""; send({ text: t }); } } },
      input, el("button", { type: "submit", class: "pv-send", text: "Enviar" }));
    var tabs = el("div", { class: "pv-tabs", role: "tablist" }, Object.keys(CH).map(function (c) {
      return el("button", { type: "button", role: "tab", "aria-selected": String(s.channel === c), class: "pv-tab" + (s.channel === c ? " on" : ""), text: CH[c],
        onclick: function () { state.sim = freshSim(); state.sim.channel = c; render(); } });
    }));
    var toggles = el("div", { class: "pv-toggles" },
      el("label", {}, el("input", { type: "checkbox", checked: s.shared, onchange: function (e) { s.shared = e.target.checked; } }), " Telefone compartilhado"),
      el("label", {}, el("input", { type: "checkbox", checked: s.minor, onchange: function (e) { s.minor = e.target.checked; } }), " Cadastro de menor"),
      el("button", { type: "button", class: "pv-link", text: "Nova conversa", onclick: function () { var c = s.channel; state.sim = freshSim(); state.sim.channel = c; render(); } }));
    return el("section", { class: "pv-lab", "aria-label": "Simulador de primeiro atendimento" },
      el("h3", { text: "Simulador do primeiro atendimento" }),
      el("p", { class: "pv-muted", text: "Laboratório sintético: nada é enviado a WhatsApp, Instagram ou site. Remetente " + s.sender + "." }),
      tabs, toggles,
      el("div", { class: "pv-phone pv-ph-" + s.channel },
        el("div", { class: "pv-ph-top", text: (state.tenant === "eeglife" ? "EEGLife" : "SoproLife") + " · " + CH[s.channel] }),
        stickBottom(el("div", { class: "pv-chat", "aria-live": "polite" }, s.log.length ? s.log.map(function (e, i) { return bubble(e, i === lastBot); })
          : el("div", { class: "pv-sys", text: "Escreva a primeira mensagem como se fosse o paciente." }))),
        form),
      el("p", { class: "pv-muted", text: "Etapa: " + (s.step || "—") + " · automação " + (s.auto ? "liberada" : "aguardando o primeiro atendimento") }));
  }

  // CONNECT-PRIVACY-03 — o chat acompanha a última mensagem (antes ficava parado na boas-vindas).
  function stickBottom(node) {
    requestAnimationFrame(function () { node.scrollTop = node.scrollHeight; });
    return node;
  }

  function overview(d) {
    var c = d.counts, pol = d.policy;
    var cards = [["Interlocutores", c.total], ["Cientes", c.ciente], ["Não concordam", c.nao_concorda],
      ["Versão antiga", c.desatualizada], ["Menores", c.menores], ["Tel. compartilhado", c.compartilhados], ["Pediram humano", c.humano_solicitado]];
    var head = el("div", { class: "pv-policy" },
      el("div", {}, el("strong", { text: "Política " + (state.tenant === "eeglife" ? "EEGLife" : "SoproLife") + " · " + pol.version }),
        " ", pill(pol.approved ? "aprovada" : "rascunho", { aprovada: "Aprovada", rascunho: "Rascunho — não aprovada" })),
      el("p", { class: "pv-muted", text: pol.approved ? "Publicada em " + pol.url
        : "Ativação real bloqueada até revisão jurídica, aprovação registrada e URL pública da política." }));
    var grid = el("div", { class: "pv-cards" }, cards.map(function (x) { return el("div", { class: "pv-card" }, el("span", { text: x[0] }), el("b", { text: String(x[1]) })); }));
    var table = el("table", { class: "pv-table" },
      el("thead", {}, el("tr", {}, el("th", { text: "Finalidade" }), ["concedido", "recusado", "revogado", "pendente", "reconsentir"].map(function (k) { return el("th", { text: ST[k] }); }))),
      el("tbody", {}, Object.keys(P).map(function (p) {
        return el("tr", {}, el("th", { text: P[p] }), ["concedido", "recusado", "revogado", "pendente", "reconsentir"].map(function (k) {
          var off = (pol.disabled || []).indexOf(p) >= 0;   // desabilitada: nada a contar
          return el("td", { text: off ? "—" : String(d.purposes[p][k]) }); }));
      })));
    var list = el("ul", { class: "pv-subjects" }, d.subjects.length ? d.subjects.map(function (s) {
      return el("li", {}, el("button", { type: "button", class: "pv-subj" + (state.selected === s.ref ? " on" : ""), onclick: function () { openSubject(s.ref); } },
        el("code", { text: s.masked }), " ", el("span", { class: "pv-muted", text: CH[s.channel] }), " ", pill(s.ack, ACK),
        s.minor ? pill("menor", { menor: "Menor" }) : null, s.shared ? pill("compart", { compart: "Compartilhado" }) : null,
        el("span", { class: "pv-muted pv-when", text: when(s.last_at) })));
    }) : el("li", { class: "pv-muted", text: "Nenhum registro ainda. Use o simulador." }));
    return [head, grid, el("h3", { text: "Consentimentos por finalidade" }), el("div", { class: "pv-scroll" }, table), el("h3", { text: "Interlocutores" }), list];
  }

  function detail(x) {
    if (!x) return el("p", { class: "pv-muted", text: "Selecione um interlocutor para ver histórico e permissões." });
    if (x.error) return el("p", { class: "pv-err", text: x.error });
    var s = x.snapshot;
    var gates = el("ul", { class: "pv-gates" }, Object.keys(x.gates).map(function (k) {
      var g = x.gates[k];
      return el("li", {}, el("span", { class: "pv-dot " + (g.allowed ? "ok" : "no"), "aria-hidden": "true" }),
        el("b", { text: (P[k] || "Automação (Soprana)") + ": " }), (g.allowed ? "permitido" : "bloqueado") + " — " + (WHY[g.reason] || g.reason));
    }));
    var hist = el("ol", { class: "pv-hist" }, x.history.slice().reverse().map(function (h) {
      return el("li", {}, el("span", { class: "pv-muted", text: when(h.at) }), " ", el("b", { text: h.purpose }), " → " + h.decision + " · " + h.actor
        + (h.reason ? " (" + h.reason + ")" : "") + " · política " + h.policy_version + (h.purpose_version ? " / finalidade v" + h.purpose_version : ""));
    }));
    var form = el("form", { class: "pv-form", onsubmit: function (e) { e.preventDefault(); staffRecord(e.target); } },
      el("strong", { text: "Registrar pedido do titular" }),
      el("p", { class: "pv-muted", text: "A equipe só registra recusa ou revogação. Conceder é sempre ato do próprio titular no canal." }),
      el("label", {}, "Finalidade ", el("select", { name: "purpose" }, Object.keys(P).map(function (p) { return el("option", { value: p, text: P[p] }); }))),
      el("label", {}, "Decisão ", el("select", { name: "decision" }, el("option", { value: "revogado", text: "Revogar" }), el("option", { value: "recusado", text: "Recusar" }))),
      el("label", {}, "Como pediu ", el("select", { name: "reason" }, [["pedido_por_telefone", "Por telefone"], ["pedido_presencial", "Presencial"], ["pedido_por_email", "Por e-mail"], ["pedido_no_canal", "Na conversa"], ["outro", "Outro"]].map(function (r) { return el("option", { value: r[0], text: r[1] }); }))),
      el("button", { type: "submit", class: "pv-send", text: "Registrar" }), el("p", { class: "pv-err" }));
    return el("div", { class: "pv-detail" },
      el("h3", {}, "Interlocutor ", el("code", { text: x.masked })),
      el("p", {}, pill(s.ack, ACK), " ", s.role ? (s.role === "responsavel" ? "Responsável por menor" : "Próprio paciente") : "Perfil não informado",
        s.person_id ? " · vinculado a cadastro" : " · sem vínculo a cadastro"),
      gates, form, el("h4", { text: "Histórico (append-only)" }), hist);
  }

  var KIND = { acesso: "Acesso", eliminacao: "Eliminação", revogacao: "Revogação", correcao: "Correção" };
  var RST = { recebida: "Recebida", em_analise: "Em análise", atendida: "Atendida", atendida_parcial: "Atendida em parte",
    negada_motivada: "Negada (motivada)", pendente_decisao_juridica: "Aguardando decisão jurídica" };

  async function openRequest(form) {
    var f = new FormData(form);
    var body = { tenant: state.tenant, kind: f.get("kind"), origin: f.get("origin") };
    if (state.selected) body.subject_ref = state.selected;
    try { await api("/connect/privacy/requests", { method: "POST", body: JSON.stringify(body) }); await load(); }
    catch (e) { alertMsg(e.message); }
  }
  async function decideRequest(id) {
    try { await api("/connect/privacy-requests/" + id + "/decide?tenant=" + state.tenant, { method: "POST" }); await load(); }
    catch (e) { alertMsg(e.message); }
  }
  function alertMsg(m) { state.msg = m || "Falha"; render(); }

  // PILOT-FINAL-01 — formulário consolidado (admin). Rascunho não vale; aprovação exige nome e referência.
  var CTRL = { name: "Controlador (razão social)", cnpj: "CNPJ", dpo_name: "Encarregado (DPO)", dpo_contact: "Contato do encarregado",
    institutional_email: "E-mail institucional", institutional_phone: "Telefone institucional", address: "Endereço institucional", approved_by: "Responsável pela decisão" };
  var TRIG = { ultimo_atendimento: "último atendimento", emissao_documento: "emissão do documento", encerramento_relacao: "fim da relação", revogacao: "revogação" };
  function govValue(src, path) { return path.reduce(function (o, k) { return o && o[k] !== undefined ? o[k] : null; }, src); }
  function governanceForm() {
    var f = state.govForm; if (!f) return null;
    var src = (f.draft || f.approved || {}).content || {};
    var eff = f.effective, o = f.options;
    function inp(name, val, attrs) { return el("input", Object.assign({ name: name, value: val == null ? "" : val, class: "pv-in" }, attrs || {})); }
    function sel(name, opts, val, labels) { return el("select", { name: name, class: "pv-in" }, [el("option", { value: "", text: "—" })].concat(opts.map(function (x) { return el("option", { value: x, text: (labels || {})[x] || x, selected: x === val }); }))); }
    var ctrl = el("fieldset", { class: "pv-fs" }, el("legend", { text: "Controlador, encarregado e contatos" }),
      o.controller_fields.map(function (k) { return el("label", {}, (CTRL[k] || k) + " ", inp("controller." + k, govValue(src, ["controller", k]))); }),
      el("label", {}, "Prazo de resposta ao titular (dias) ", inp("request_deadline_days", src.request_deadline_days, { type: "number", min: 1, max: 90 })));
    var cats = el("fieldset", { class: "pv-fs" }, el("legend", { text: "Retenção e base legal por categoria" }),
      el("p", { class: "pv-muted", text: "Prazo sempre finito, com referência legal. Fiscal e clínico só podem ser retidos." }),
      Object.keys(eff.categories).map(function (k) {
        var c = eff.categories[k], d = govValue(src, ["categories", k]) || {}, r = d.retention || {}, prot = f.protected.indexOf(k) >= 0;
        return el("div", { class: "pv-cat", "data-cat": k }, el("b", { text: c.label + (prot ? " (protegida)" : "") }),
          el("label", {}, "Ação ", prot ? el("span", { text: "reter" }) : sel("categories." + k + ".action", o.actions, d.action || c.action)),
          el("label", {}, "Base legal ", inp("categories." + k + ".legal_basis", d.legal_basis)),
          el("label", {}, "Prazo (meses) ", inp("categories." + k + ".retention.months", r.months, { type: "number", min: 1, max: 1200 })),
          el("label", {}, "Contado a partir de ", sel("categories." + k + ".retention.trigger", o.triggers, r.trigger, TRIG)),
          el("label", {}, "Referência legal ", inp("categories." + k + ".retention.legal_reference", r.legal_reference)));
      }));
    var bases = el("fieldset", { class: "pv-fs" }, el("legend", { text: "Bases legais (aprovadas pelo controlador)" }),
      o.bases.map(function (k) { var b = govValue(src, ["bases", k]) || {};
        return el("div", { class: "pv-cat" }, el("b", { text: k }), el("label", {}, "Fundamento ", inp("bases." + k + ".basis", b.basis)),
          el("label", {}, el("input", { type: "checkbox", name: "bases." + k + ".approved", checked: b.approved === true }), " aprovada")); }));
    var procs = el("fieldset", { class: "pv-fs" }, el("legend", { text: "Fornecedores, contratos e DPA" }),
      eff.processors.map(function (p) { var d = govValue(src, ["processors", p.name]) || {}, n = "processors." + p.name + ".";
        return el("div", { class: "pv-cat", "data-proc": p.name }, el("b", { text: p.name }), el("span", { class: "pv-muted", text: " " + p.purpose }),
          el("label", {}, "Papel ", sel(n + "role", o.roles, d.role)), el("label", {}, "País ", inp(n + "country", d.country)),
          el("label", {}, "Contrato ", inp(n + "contract", d.contract)), el("label", {}, "DPA ", inp(n + "dpa", d.dpa)),
          el("label", {}, "Situação ", sel(n + "status", o.processor_status, d.status || "pendente"))); }));
    var form = el("form", { class: "pv-form pv-govform", "data-pv": "governance-form", onsubmit: function (e) { e.preventDefault(); saveGov(e.target); } },
      ctrl, cats, bases, procs, el("button", { type: "submit", class: "pv-btn", text: "Salvar rascunho" }));
    var approve = f.draft ? el("form", { class: "pv-form", "data-pv": "governance-approve", onsubmit: function (e) { e.preventDefault(); approveGov(e.target, f.draft.revision); } },
      el("p", { text: "Rascunho nº " + f.draft.revision + " salvo em " + when(f.draft.saved_at) + " — ainda NÃO vale." }),
      el("label", {}, "Quem aprova ", el("input", { name: "approver_name", required: true, minlength: 3, class: "pv-in" })),
      el("label", {}, "Referência (ata, e-mail, parecer) ", el("input", { name: "approval_reference", required: true, minlength: 3, class: "pv-in" })),
      el("button", { type: "submit", class: "pv-btn", text: "Aprovar esta revisão" })) : null;
    return el("section", { class: "pv-gov", "data-pv": "governance" }, el("h3", { text: "Decisões institucionais e jurídicas" }),
      el("p", { class: "pv-muted", text: f.approved ? "Em vigor: revisão " + f.approved.revision + ", aprovada por " + f.approved.approved_by_name + " (" + f.approved.approval_reference + ")." : "Nenhuma revisão aprovada: vale o arquivo do repositório, com as decisões em aberto." }),
      f.pending_decisions.length ? el("details", { class: "pv-pend" }, el("summary", { text: f.pending_decisions.length + " decisões pendentes" }),
        el("ul", {}, f.pending_decisions.map(function (x) { return el("li", { text: x }); }))) : el("p", { text: "Nenhuma decisão pendente." }),
      form, approve);
  }
  function collectGov(form) {
    var out = {};
    Array.prototype.forEach.call(form.elements, function (x) {
      if (!x.name) return;
      var v = x.type === "checkbox" ? x.checked : x.value.trim();
      if (v === "" || v === false && x.name.indexOf(".approved") < 0) return;
      if (x.type === "number") v = parseInt(v, 10);
      var path = x.name.indexOf("processors.") === 0 ? ["processors", x.name.slice(11, x.name.lastIndexOf(".")), x.name.slice(x.name.lastIndexOf(".") + 1)] : x.name.split(".");
      var o = out; path.slice(0, -1).forEach(function (k) { o = o[k] = o[k] || {}; }); o[path[path.length - 1]] = v;
    });
    return out;
  }
  async function saveGov(form) {
    try { await api("/connect/privacy/governance/draft", { method: "POST", body: JSON.stringify({ content: collectGov(form) }) }); await load(); }
    catch (e) { var d = e && e.detalhe; alertMsg("Rascunho recusado: " + ((d && d.errors) ? d.errors.join(", ") : (e && e.message) || "erro")); }
  }
  async function approveGov(form, rev) {
    var body = { approver_name: form.approver_name.value.trim(), approval_reference: form.approval_reference.value.trim() };
    try { await api("/connect/privacy/governance/draft/" + rev + "/approve", { method: "POST", body: JSON.stringify(body) }); await load(); }
    catch (e) { alertMsg((e && e.message) || "Falha ao aprovar"); }
  }

  function governancePanel() {
    if (state.govForm) return governanceForm();
    var g = state.gov; if (!g) return null;
    var pend = g.pending_decisions || [];
    return el("section", { class: "pv-gov", "data-pv": "governance" }, el("h3", { text: "Decisões institucionais e jurídicas" }),
      el("p", { class: "pv-muted", text: "Fiscal e clínico são protegidos (nunca eliminados pelo sistema). Nada abaixo é preenchido automaticamente." }),
      pend.length ? el("ul", { class: "pv-pend" }, pend.map(function (x) { return el("li", { text: x }); }))
        : el("p", { text: "Nenhuma decisão pendente." }),
      el("h4", { text: "Fornecedores e operadores" }),
      el("ul", { class: "pv-proc" }, (g.processors || []).map(function (p) { return el("li", {}, el("b", { text: p.name }), " — " + p.purpose + " · ", pill(p.status, { pendente: "pendente", aprovado: "aprovado" })); })));
  }

  function requestsPanel() {
    if (!state.reqs) return null;
    var form = el("form", { class: "pv-form", onsubmit: function (e) { e.preventDefault(); openRequest(e.target); } },
      el("label", {}, "Pedido ", el("select", { name: "kind" }, Object.keys(KIND).map(function (k) { return el("option", { value: k, text: KIND[k] }); }))),
      el("label", {}, "Como pediu ", el("select", { name: "origin" }, [["pedido_no_canal", "Na conversa"], ["pedido_por_telefone", "Por telefone"], ["pedido_presencial", "Presencial"], ["pedido_por_email", "Por e-mail"], ["outro", "Outro"]].map(function (r) { return el("option", { value: r[0], text: r[1] }); }))),
      el("button", { type: "submit", class: "pv-btn", disabled: !state.selected, text: state.selected ? "Registrar para o titular selecionado" : "Selecione um titular" }));
    var list = el("ul", { class: "pv-reqs" }, state.reqs.items.length ? state.reqs.items.map(function (r) {
      var open = ["em_analise", "pendente_decisao_juridica"].indexOf(r.status) >= 0;
      return el("li", { "data-request": r.id }, el("b", { text: KIND[r.kind] || r.kind }), " · ", pill(r.status, RST), " · recebida " + when(r.received_at),
        r.missing_decisions.length ? el("p", { class: "pv-muted", text: "Falta decidir: " + r.missing_decisions.join(", ") }) : null,
        r.retained.length ? el("p", { class: "pv-muted", text: "Retido com fundamento: " + r.retained.map(function (x) { return x.category; }).join(", ") }) : null,
        open && r.status === "em_analise" ? el("button", { type: "button", class: "pv-link", text: "Executar e responder", onclick: function () { decideRequest(r.id); } }) : null);
    }) : [el("li", { class: "pv-muted", text: "Nenhuma solicitação." })]);
    return el("section", { class: "pv-req", "data-pv": "requests" }, el("h3", { text: "Solicitações do titular" }), form, list);
  }

  function versionsPanel() {
    var v = state.versions; if (!v) return null;
    return el("section", { class: "pv-ver", "data-pv": "versions" }, el("h3", { text: "Versões da política" }),
      el("p", { class: "pv-muted", text: v.publish_enabled ? "Publicação habilitada para versões aprovadas." : "Publicação desligada: nenhuma versão é publicada sem aprovação e liberação." }),
      el("ul", {}, v.items.length ? v.items.map(function (x) { return el("li", {}, el("b", { text: x.version }), " · " + x.status + (x.approved_by_name ? " · aprovada por " + x.approved_by_name : "")); })
        : [el("li", { class: "pv-muted", text: "Nenhuma versão administrada ainda (vale o catálogo do repositório)." })]));
  }

  function render() {
    var r = root();
    if (!r) return;
    r.textContent = "";
    var d = state.data;
    r.appendChild(el("header", { class: "pv-head" }, el("h2", { text: "Central de Privacidade" }),
      el("p", { class: "pv-muted", text: "Ciência da política, consentimentos por finalidade, recusas e revogações dos canais WhatsApp, Direct e chat. Sem telefone, nome ou conteúdo." })));
    if (!d) { r.appendChild(el("p", { class: "pv-muted", text: "Carregando…" })); return; }
    if (d.error) { r.appendChild(el("p", { class: "pv-err", text: d.error })); return; }
    if (state.msg) { r.appendChild(el("p", { class: "pv-err", text: state.msg })); state.msg = null; }
    r.appendChild(el("div", { class: "pv-grid" },
      el("div", { class: "pv-col" }, overview(d), detail(state.detail), requestsPanel(), governancePanel(), versionsPanel()),
      state.lab ? el("div", { class: "pv-col pv-col-lab" }, phone()) : null));
  }

  function enter() { state.sim = freshSim(); state.detail = null; state.selected = null; render(); return load(); }
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest('[data-section="connect-privacidade"], [data-go-section="connect-privacidade"]');
    if (b) setTimeout(enter, 0);
  });
  if (window.SoproM15 && window.SoproM15.onSessionChange) {
    window.SoproM15.onSessionChange(function () { state = { tenant: null, data: null, selected: null, detail: null, lab: null, sim: freshSim(), busy: false }; var x = root(); if (x) x.textContent = ""; });
  }
  window.SoproConnectPrivacy = { render: render, load: load, unpack: unpack };
  var sec = document.getElementById("connect-privacidade");
  if (sec && sec.classList.contains("active")) enter();
})();
