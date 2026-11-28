/* CONNECT-05-C — Revisão médica da Soprana no shell clínico.
 *
 * Superfície mínima para quem tem o papel `medico`: SÓ a fila do que exige
 * médico (GET /connect/soprana/clinical-queue) e as decisões aprovar/devolver.
 * Não lê a central, não edita, não publica, não vê fatos, métricas nem
 * conversas. O backend continua sendo a autoridade (RBAC, marca, quatro olhos).
 */
(function () {
  "use strict";
  var TENANT = "soprolife";
  var CAT = { servicos: "Serviços", exames: "Exames", preparo: "Preparo", unidades: "Unidades", horarios: "Horários",
              precos: "Preços", pagamentos: "Pagamentos", telemedicina: "Telemedicina", faq: "Perguntas frequentes" };
  var ERR = {
    soprana_four_eyes_required: "Quem escreveu não aprova: outra pessoa decide.",
    soprana_clinical_approval_required: "Exige médico.",
    soprana_content_approval_requires_gestor: "Este conteúdo é operacional: quem aprova é um gestor.",
    soprana_proposal_base_superseded: "A base mudou depois desta proposta: ela precisa ser refeita sobre a versão atual.",
    soprana_proposal_base_expired: "A validade do artigo venceu: a renovação é decidida na central por um gestor.",
    soprana_proposal_already_reviewed: "Já decidida por outra pessoa.", soprana_not_draft: "Já decidida por outra pessoa.",
    soprana_review_already_open: "Já existe uma revisão aberta para este artigo.",
    soprana_version_expired: "Validade vencida.",
  };
  var state = { busy: false, queue: null, seq: 0, msg: null };

  function m15() { return window.SoproM15; }
  function root() { return document.getElementById("sopranaMedicalRoot"); }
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
      node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    }
    return node;
  }
  function api(path, opts) {
    return m15().api("/connect/soprana" + path + (path.indexOf("?") === -1 ? "?" : "&") + "tenant=" + TENANT, opts);
  }
  function errorText(err) {
    var raw = (err && err.message) || "";
    var key = Object.keys(ERR).find(function (k) { return raw.indexOf(k) !== -1; });
    return key ? ERR[key] : (err && err.status === 403 ? "Seu papel não permite esta ação." : "Não foi possível concluir.");
  }
  // A mensagem vive no estado: redesenhar a fila depois de decidir não a apaga.
  function announce(text, kind) {
    state.msg = text ? { text: text, kind: kind || "info" } : null;
    var live = root() && root().querySelector(".smr-status");
    if (live) { live.textContent = text || ""; live.dataset.kind = kind || "info"; }
  }

  function decide(path, body, ok) {
    if (state.busy) return;
    state.busy = true;
    api(path, { method: "POST", body: JSON.stringify(body || {}) })
      .then(function () { announce(ok, "ok"); return load(); })
      .catch(function (err) { announce(errorText(err), "error"); })
      .then(function () { state.busy = false; });
  }

  function card(kind, item) {
    var acts = el("div", { class: "smr-actions" });
    if (item.own) {
      acts.appendChild(el("small", { class: "smr-muted", text: "Você escreveu este item: outra pessoa decide." }));
    } else if (kind === "version") {
      acts.appendChild(el("button", { type: "button", class: "smr-primary", "data-act": "medical-approve", text: "Aprovar",
        onclick: function () { decide("/versions/" + encodeURIComponent(item.id) + "/approve", null,
          "Aprovado. A publicação continua com a gestão."); } }));
      acts.appendChild(el("button", { type: "button", class: "smr-ghost", "data-act": "medical-return", text: "Devolver",
        onclick: function () { if (window.confirm("Devolver este rascunho sem aprovar?"))
          decide("/versions/" + encodeURIComponent(item.id) + "/return", null, "Rascunho devolvido."); } }));
    } else {
      acts.appendChild(el("button", { type: "button", class: "smr-primary", "data-act": "medical-approve-proposal",
        text: "Aprovar como nova versão", onclick: function () {
          decide("/proposals/" + encodeURIComponent(item.id) + "/review", { decision: "approved" },
                 "Proposta aprovada: nova versão aguardando publicação pela gestão."); } }));
      acts.appendChild(el("button", { type: "button", class: "smr-ghost", "data-act": "medical-reject-proposal", text: "Recusar",
        onclick: function () { decide("/proposals/" + encodeURIComponent(item.id) + "/review", { decision: "rejected" },
          "Proposta recusada; o conteúdo foi descartado."); } }));
    }
    var facts = el("ul", { class: "smr-facts" });
    (item.facts || []).forEach(function (f) { facts.appendChild(el("li", { text: f })); });
    var validity = (item.valid_from || item.valid_until)
      ? "Vigência: " + (item.valid_from || "—") + " a " + (item.valid_until || "sem fim") : null;
    return el("article", { class: "smr-card", "data-kind": kind, "data-id": item.id },
      el("header", null, el("strong", { text: item.title || "—" }),
        el("span", { class: "smr-pill", text: CAT[item.category] || item.category || "Novo artigo" }),
        el("span", { class: "smr-pill", text: kind === "version" ? "Versão v" + item.version : "Proposta de aprendizado" })),
      el("p", { class: "smr-body", text: item.body || "" }),
      (item.facts || []).length ? facts : null,
      item.source ? el("small", { class: "smr-muted", text: "Fonte: " + item.source }) : null,
      validity ? el("small", { class: "smr-muted", text: validity }) : null,
      acts);
  }

  function draw() {
    var r = root();
    if (!r) return;
    r.textContent = "";
    var q = state.queue || { versions: [], proposals: [] };
    var list = el("div", { class: "smr-list" });
    q.versions.forEach(function (v) { list.appendChild(card("version", v)); });
    q.proposals.forEach(function (p) { list.appendChild(card("proposal", p)); });
    if (!q.versions.length && !q.proposals.length)
      list.appendChild(el("p", { class: "smr-empty", text: "Nada aguardando revisão médica." }));
    r.appendChild(el("div", { class: "smr-app" },
      el("div", { class: "smr-head" }, el("h2", { text: "Revisão médica da Soprana" }),
        el("span", { class: "smr-count", text: (q.versions.length + q.proposals.length) + " pendente(s)" })),
      el("p", { class: "smr-hint", text: "Só aparece aqui o que exige médico: orientação, preparo e todo conteúdo " +
        "fora das categorias operacionais. Aprovar não publica; a publicação continua com a gestão." }),
      el("p", { class: "smr-status", role: "status", "aria-live": "polite", "data-kind": state.msg ? state.msg.kind : "info",
                text: state.msg ? state.msg.text : "" }),
      list));
  }

  function load() {
    var seq = ++state.seq;
    return api("/clinical-queue").then(function (q) {
      if (seq !== state.seq) return;
      state.queue = q;
      draw();
    }).catch(function (err) { draw(); announce(errorText(err), "error"); });
  }

  function render() {
    if (!root() || !m15() || !m15().can("medico")) return Promise.resolve();
    return load();
  }

  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest('.nav-item[data-section="soprana-revisao-medica"]');
    if (b) setTimeout(render, 0);
  });
  if (window.SoproM15 && window.SoproM15.onSessionChange) {
    window.SoproM15.onSessionChange(function () { state = { busy: false, queue: null, seq: state.seq + 1, msg: null };
      var r = root(); if (r) r.textContent = ""; });
  }
  window.SoproSopranaMedical = { render: render };
  var section = document.getElementById("soprana-revisao-medica");
  if (section && section.classList.contains("active")) render();
})();
