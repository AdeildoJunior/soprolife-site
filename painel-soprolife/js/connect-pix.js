/* CONNECT-INTEGRATION-03 — painel operacional do laboratório Pix (SIMULADO, não pagável).
 *
 * Abas: Exceções (fila derivada do estado, decisão humana com motivo fechado),
 * Cobranças (lista, detalhe, aprovação por snapshot), Nova cobrança (receita
 * sintética, valor vindo do financeiro) e Workers (pausa, ciclo manual, último resumo).
 *
 * Regras de tela: texto só por textContent; QR entra como <img> de data-URL SVG (nunca
 * innerHTML); nada em localStorage; o servidor decide RBAC, quatro olhos e marca — a
 * tela só esconde o que o papel não pode usar.
 */
(function () {
  "use strict";
  var m15 = function () { return window.SoproM15; };
  var STATUS = { awaiting_approval: "Aguardando aprovação", queued: "Na fila de emissão", active: "Ativa",
                 uncertain: "Emissão incerta", review: "Em revisão", paid: "Paga", expired: "Expirada", closed: "Encerrada" };
  var KIND = {
    issue_uncertain: "Emissão incerta: o PSP não respondeu", worker_interrupted: "Worker interrompido na emissão",
    awaiting_provider: "Evento aguardando confirmação do PSP", provider_mismatch: "Evento diverge do PSP",
    partial_payment: "Pagamento parcial", excess_payment: "Pagamento acima do valor",
    payment_outside_validity: "Pagamento fora da validade", additional_payment: "Pagamento adicional (já estava paga)",
    prior_payment_requires_review: "Pagamento depois de outro já registrado",
    canonical_financial_conflict: "A receita mudou no financeiro", review_without_item: "Revisão sem item aberto",
  };
  var ERR = {
    independent_approval_required: "Quem preparou a cobrança não pode aprová-la (quatro olhos).",
    independent_resolution_required: "Quem preparou a cobrança não pode decidir a exceção.",
    approval_snapshot_mismatch: "Os dados mudaram desde a conferência. Abra a cobrança de novo.",
    charge_already_approved: "Esta cobrança já foi aprovada.",
    canonical_obligation_mismatch: "A receita mudou no financeiro: valor ou situação não conferem.",
    resolution_not_applicable: "Esta decisão não se aplica mais. A lista foi atualizada.",
    resolution_reason_invalid: "Escolha o motivo da lista.", financial_entry_not_available: "Receita indisponível.",
    charge_already_exists: "Esta receita já tem cobrança.", idempotency_conflict: "Pedido repetido com dados diferentes.",
    charge_not_found: "Cobrança não encontrada nesta marca.",
  };
  function fresh() { return { tenant: null, tab: null, ov: null, charges: null, exc: null, revenues: null,
                              filter: null, selected: null, detail: null, busy: false }; }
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
  function root() { return document.getElementById("pixRoot"); }
  function $(sel) { var r = root(); return r && r.querySelector(sel); }
  function money(v) { return Number(v || 0).toLocaleString("pt-BR", { style: "currency", currency: "BRL" }); }
  function fmt(iso) {
    if (!iso) return "—";
    return new Date(iso).toLocaleString("pt-BR", { timeZone: "America/Sao_Paulo", dateStyle: "short", timeStyle: "short" });
  }
  function short(txid) { return txid ? txid.slice(0, 8) + "…" : "—"; }
  function errorText(err) {
    var raw = (err && err.message) || "";
    var key = Object.keys(ERR).find(function (k) { return raw.indexOf(k) !== -1; });
    if (key) return ERR[key];
    if (err && err.status === 403) return "Seu papel não permite esta ação.";
    return "Não foi possível concluir. Tente novamente.";
  }
  function announce(text, kind) { var s = $(".px-status"); if (s) { s.textContent = text || ""; s.dataset.kind = kind || "info"; } }
  function tq(p) { return p + (p.indexOf("?") === -1 ? "?" : "&") + "tenant=" + encodeURIComponent(state.tenant); }
  function api(p, opts) { return m15().api(tq("/connect/pix-lab" + p), opts); }
  function post(p, body) { return api(p, { method: "POST", body: JSON.stringify(body || {}) }); }
  function can(k) { return !!(state.ov && state.ov.can && state.ov.can[k]); }
  function tenants() {
    var life = window.LifeCommandCenter;
    var ctx = life && life.allowedContexts ? life.allowedContexts() : ["soprolife"];
    return ctx.filter(function (t) { return t === "soprolife" || t === "eeglife"; });
  }
  function badge(s) { return el("span", { class: "px-badge px-st-" + s, "data-status": s, text: STATUS[s] || s }); }

  function busy(on) { state.busy = on; var r = root(); if (r) r.classList.toggle("is-busy", on);
    (r ? r.querySelectorAll("button[data-act]") : []).forEach(function (b) { b.disabled = on; }); }
  function act(promise, ok) {
    busy(true);
    return promise.then(function (res) { announce(ok, "ok"); return res; })
      .catch(function (err) { announce(errorText(err), "error"); return null; })
      .then(function (res) { busy(false); return load(true).then(function () { return res; }); });
  }

  function load(keep) {
    return Promise.all([api("/overview"), api("/exceptions"), api("/charges" + (state.filter ? "?status=" + state.filter : "")),
                        api("/revenues")])
      .then(function (r) {
        state.ov = r[0]; state.exc = r[1].itens; state.charges = r[2].itens; state.revenues = r[3].itens;
        if (!state.tab) state.tab = state.exc.length ? "exceptions" : "charges";
        var keepMsg = keep && $(".px-status") ? [$(".px-status").textContent, $(".px-status").dataset.kind] : null;
        draw();
        if (keepMsg) announce(keepMsg[0], keepMsg[1]);
        if (state.selected) return openCharge(state.selected, true);
      })
      .catch(function (err) { announce(errorText(err), "error"); });
  }

  function draw() {
    var r = root(); if (!r) return;
    r.textContent = "";
    var ov = state.ov, brand = el("select", { class: "px-brand", "aria-label": "Marca",
      onchange: function (e) { state.tenant = e.target.value; state.selected = null; state.detail = null; load(); } });
    tenants().forEach(function (t) { brand.appendChild(el("option", { value: t, text: t === "eeglife" ? "EEGLife" : "SoproLife" })); });
    brand.value = state.tenant;
    var tabs = [["exceptions", "Exceções", state.exc.length], ["charges", "Cobranças"], ["new", "Nova cobrança"], ["workers", "Workers"]];
    r.appendChild(el("div", { class: "px-app" },
      el("header", { class: "px-head" },
        el("div", { class: "px-title" }, el("strong", { text: "Pix · laboratório" }),
          el("span", { class: "px-sim", text: "SIMULADO — NÃO PAGÁVEL" })),
        brand),
      el("div", { class: "px-kpis" },
        kpi("awaiting", ov.counts.awaiting_approval, "aguardando aprovação"),
        kpi("active", ov.counts.active, "ativas"),
        kpi("exceptions", state.exc.length, "exceções"),
        kpi("received", money(ov.received_total), "recebido")),
      el("div", { class: "px-tabs", role: "tablist" }, tabs.map(function (t) {
        return el("button", { type: "button", class: "px-tab", role: "tab", "data-tab": t[0],
          "aria-selected": state.tab === t[0] ? "true" : "false",
          onclick: function () { state.tab = t[0]; draw(); } }, t[1], t[2] ? el("b", { text: String(t[2]) }) : null);
      })),
      el("p", { class: "px-status", role: "status", "aria-live": "polite" }),
      el("div", { class: "px-body" }, ({ exceptions: drawExceptions, charges: drawCharges, "new": drawNew,
                                          workers: drawWorkers })[state.tab]())));
  }
  function kpi(k, v, label) { return el("div", { class: "px-kpi", "data-kpi": k }, el("strong", { text: String(v) }), el("span", { text: label })); }

  // ------------------------------------------------------------------ exceções
  function decisionForm(item) {
    var reasons = state.ov.vocab.reasons, actions = state.ov.vocab.actions;
    var box = el("div", { class: "px-decide" });
    item.actions.forEach(function (a) {
      var sel = el("select", { "aria-label": "Motivo", name: "reason" }, el("option", { value: "", text: "Motivo…" }));
      Object.keys(reasons[a] || {}).forEach(function (k) { sel.appendChild(el("option", { value: k, text: reasons[a][k] })); });
      box.appendChild(el("form", { class: "px-decision", "data-action": a, onsubmit: function (e) {
        e.preventDefault();
        if (!sel.value) { announce("Escolha o motivo da lista.", "error"); return; }
        act(post("/charges/" + item.charge_id + "/resolve", { action: a, reason_code: sel.value,
          payment_ref: item.payment_ref || null, event_id: item.event_id || null }), "Decisão registrada.");
      } }, sel, el("button", { type: "submit", class: a === "accept_late" ? "px-primary" : "px-secondary", "data-act": a,
        text: actions[a] })));
    });
    return box;
  }
  function drawExceptions() {
    if (!state.exc.length) return el("div", { class: "px-empty", text: "Nenhuma exceção aberta nesta marca." });
    return el("ul", { class: "px-list" }, state.exc.map(function (item) {
      var charge = (state.charges || []).find(function (c) { return c.id === item.charge_id; });
      return el("li", { class: "px-card px-exc", "data-kind": item.kind },
        el("div", { class: "px-card-head" }, el("strong", { text: KIND[item.kind] || item.kind }),
          el("button", { type: "button", class: "px-link", text: "Ver cobrança",
            onclick: function () { state.tab = "charges"; openCharge(item.charge_id); } })),
        el("p", { class: "px-meta" },
          charge ? "Receita " + charge.financial_entry_id + " · cobrado " + money(charge.amount) : "Cobrança " + item.charge_id.slice(0, 8),
          item.amount ? " · pago " + money(item.amount) : "", item.paid_at ? " em " + fmt(item.paid_at) : ""),
        can("approve") ? decisionForm(item)
          : el("p", { class: "px-hint", text: "Decisão de gestor: outra pessoa, não quem preparou." }));
    }));
  }

  // ------------------------------------------------------------------ cobranças
  function drawCharges() {
    var chips = el("div", { class: "px-chips" }, [null].concat(state.ov.statuses).map(function (s) {
      var n = s ? state.ov.counts[s] : null;
      return el("button", { type: "button", class: "px-chip" + (state.filter === s ? " is-on" : ""), "data-filter": s || "all",
        onclick: function () { state.filter = s; load(); } }, s ? STATUS[s] : "Todas", n !== null ? el("b", { text: String(n) }) : null);
    }));
    var list = el("ul", { class: "px-list px-charges" }, (state.charges || []).map(function (c) {
      return el("li", null, el("button", { type: "button", class: "px-item" + (state.selected === c.id ? " is-active" : ""),
        "data-id": c.id, onclick: function () { openCharge(c.id); } },
        el("span", { class: "px-item-top" }, el("strong", { text: money(c.amount) }), badge(c.status)),
        el("span", { class: "px-meta", text: c.financial_entry_id + " · txid " + short(c.txid) + " · preparada por " + (c.prepared_by_nome || "—") })));
    }));
    if (!state.charges.length) list = el("div", { class: "px-empty", text: "Nenhuma cobrança neste filtro." });
    return el("div", { class: "px-split" }, el("div", { class: "px-col" }, chips, list),
      el("div", { class: "px-col px-detail" }, state.detail ? drawDetail(state.detail)
        : el("div", { class: "px-empty", text: "Escolha uma cobrança para ver detalhes." })));
  }
  function openCharge(id, quiet) {
    state.selected = id;
    return api("/charges/" + encodeURIComponent(id)).then(function (d) { state.detail = d; draw(); })
      .catch(function (err) { if (!quiet) announce(errorText(err), "error"); });
  }
  function row(label, value) { return el("div", { class: "px-row" }, el("dt", { text: label }), el("dd", { text: value })); }
  function drawDetail(d) {
    var parts = [el("div", { class: "px-card-head" }, el("strong", { text: money(d.amount) }), badge(d.status)),
      el("dl", { class: "px-dl" }, row("Receita (laboratório)", d.financial_entry_id), row("Destino", d.destination),
        row("txid", d.txid), row("Preparada por", d.prepared_by_nome || "—"), row("Aprovada por", d.approved_by_nome || "—"),
        row("Validade", fmt(d.expires_at)), d.reason ? row("Motivo", d.reason) : null)];
    if (d.qr_svg) {
      parts.push(el("figure", { class: "px-qr" },
        el("img", { alt: "QR de laboratório (não pagável)", src: "data:image/svg+xml;charset=utf-8," + encodeURIComponent(d.qr_svg) }),
        el("figcaption", { text: "TESTE — NÃO PAGÁVEL" })));
    }
    if (d.status === "awaiting_approval") {
      if (!can("approve")) parts.push(el("p", { class: "px-hint", text: "Aguardando um gestor aprovar." }));
      else if (d.prepared_by_eu) parts.push(el("p", { class: "px-hint", text: "Você preparou esta cobrança: outra pessoa precisa aprovar." }));
      else parts.push(el("div", { class: "px-approve" },
        el("p", { text: "Confira receita, valor, destino e marca antes de aprovar. A aprovação vale para estes dados exatos." }),
        el("button", { type: "button", class: "px-primary", "data-act": "approve", text: "Aprovar cobrança",
          onclick: function () { act(post("/charges/" + d.id + "/approve", { snapshot: d.snapshot }), "Cobrança aprovada: entra na fila de emissão."); } })));
    }
    function section(title, items, render) {
      return items.length ? el("section", { class: "px-sub" }, el("h4", { text: title }), el("ul", { class: "px-mini" }, items.map(render))) : null;
    }
    parts.push(section("Pagamentos recebidos", d.settlements, function (s) {
      return el("li", { text: money(s.amount) + " · " + fmt(s.paid_at) + " · " + (KIND[s.outcome] || (s.outcome === "paid" ? "baixa automática" : s.outcome))
        + (s.resolution ? " · decisão: " + (state.ov.vocab.actions[s.resolution] || s.resolution) : "") });
    }));
    parts.push(section("Decisões", d.resolutions, function (r) {
      return el("li", { text: (state.ov.vocab.actions[r.action] || r.action) + " · " + ((state.ov.vocab.reasons[r.action] || {})[r.reason_code] || r.reason_code)
        + " · " + r.resolved_by_nome + " · " + fmt(r.resolved_at) });
    }));
    return el("article", { class: "px-card", "data-charge": d.id }, parts);
  }

  // ------------------------------------------------------------------ nova cobrança
  function drawNew() {
    if (!state.revenues.length) return el("div", { class: "px-empty", text: "Nenhuma receita sintética pendente sem cobrança nesta marca." });
    var sel = el("select", { name: "entry", "aria-label": "Receita" });
    state.revenues.forEach(function (r) { sel.appendChild(el("option", { value: r.id, text: r.public_code + " · " + money(r.amount) })); });
    return el("form", { class: "px-card px-form", onsubmit: function (e) {
      e.preventDefault();
      var key = "lab_idem_" + Array.from(crypto.getRandomValues(new Uint8Array(8)), function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
      act(post("/charges", { financial_entry_id: sel.value, idempotency_key: key }), "Cobrança preparada: aguarda aprovação de outra pessoa.")
        .then(function (res) { if (res) { state.tab = "charges"; openCharge(res.id); } });
    } }, el("label", { class: "px-field" }, el("span", { text: "Receita do laboratório" }), sel),
      el("p", { class: "px-hint", text: "O valor vem do financeiro; ninguém digita. Destino de teste fixo da marca." }),
      el("button", { type: "submit", class: "px-primary", "data-act": "prepare", text: "Preparar cobrança" }));
  }

  // ------------------------------------------------------------------ workers
  function drawWorkers() {
    var w = state.ov.workers, s = w.last_summary;
    function counts(obj) { var k = Object.keys(obj || {}); return k.length ? k.map(function (x) { return x + ": " + obj[x]; }).join(", ") : "nada"; }
    var card = el("div", { class: "px-card px-workers", "data-paused": w.paused ? "true" : "false" },
      el("div", { class: "px-card-head" }, el("strong", { text: w.paused ? "Laço automático pausado" : "Laço automático ligado" }),
        el("span", { class: "px-badge " + (w.paused ? "px-st-review" : "px-st-active"), text: w.paused ? "Pausado" : "Ligado" })),
      el("dl", { class: "px-dl" },
        row("Fila de emissão", String(state.ov.backlog.issue)), row("Fila de aviso", String(state.ov.backlog.notify)),
        row("Eventos a processar", String(state.ov.backlog.inbox)),
        row("Alterado por", (w.changed_by_nome || "—") + (w.changed_at ? " · " + fmt(w.changed_at) : "")),
        row("Último ciclo", w.last_run_at ? fmt(w.last_run_at) + " · " + (w.last_run_by_nome || "—") : "nunca")),
      s ? el("p", { class: "px-meta", text: "Último resumo — emissão: " + counts(s.issue) + "; aviso: " + counts(s.notify)
        + "; eventos: " + counts(s.inbox) + "; novas tentativas: " + counts(s.retry) + "; expiradas: " + s.expired }) : null);
    if (can("workers")) {
      card.appendChild(el("div", { class: "px-actions" },
        el("button", { type: "button", class: "px-secondary", "data-act": "toggle", text: w.paused ? "Retomar laço automático" : "Pausar laço automático",
          onclick: function () { act(m15().api("/connect/pix-lab/workers/control", { method: "POST", body: JSON.stringify({ paused: !w.paused }) }),
            w.paused ? "Laço retomado." : "Laço pausado."); } }),
        el("button", { type: "button", class: "px-primary", "data-act": "run", text: "Executar um ciclo agora",
          onclick: function () { act(m15().api("/connect/pix-lab/workers/run", { method: "POST", body: JSON.stringify({ budget: 20 }) }),
            "Ciclo executado."); } })));
      card.appendChild(el("p", { class: "px-hint", text: "O ciclo manual é limitado (20 itens por fila) e roda mesmo pausado. Um executor por vez." }));
    } else {
      card.appendChild(el("p", { class: "px-hint", text: "Só administradores controlam os workers." }));
    }
    return card;
  }

  function render() {
    var r = root();
    if (!r) return Promise.resolve();
    if (!m15() || !m15().can("operacional")) { r.textContent = ""; return Promise.resolve(); }
    if (!state.tenant || tenants().indexOf(state.tenant) === -1) state.tenant = tenants()[0] || "soprolife";
    return load();
  }
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest('.nav-item[data-section="connect-pix"]');
    if (b) setTimeout(render, 0);
  });
  if (window.SoproM15 && window.SoproM15.onSessionChange) {
    window.SoproM15.onSessionChange(function () { state = fresh(); var r = root(); if (r) r.textContent = ""; });
  }
  window.SoproConnectPix = { render: render };
  if (document.getElementById("connect-pix") && document.getElementById("connect-pix").classList.contains("active")) render();
})();
