/* CONNECT-RC-02 — painel visual de SAÚDE OPERACIONAL do Connect (11-A §3).
 *
 * Lê GET /connect/monitoring (só agregados: nada de conteúdo, telefone ou nome) e mostra
 * estado geral, cartões por área, alertas com responsável e ação do runbook. O "Ensaio de
 * alertas" chama POST /connect/monitoring/drills/{cenário}: resultado SINTÉTICO, marcado
 * como simulado e exibido à parte — nunca mistura com o estado real.
 *
 * Regras: texto só por textContent; nada guardado no navegador; o servidor decide RBAC e
 * escopo de marca (EEGLife só com acesso EEG). Atualiza sozinho a cada 30 s com a seção visível.
 */
(function () {
  "use strict";
  var m15 = function () { return window.SoproM15; };
  var SEV = { critical: "Crítico", warning: "Aviso", info: "Informativo", ok: "Normal" };
  var LABEL = {
    db_unavailable: "Banco indisponível", db_slow: "Banco lento",
    queue_backlog: "Fila acima do limite", unanswered_too_long: "Conversa sem resposta humana",
    urgent_open: "Urgência aberta", outbox_stalled: "Despachante parado (entregas vencidas)",
    outbox_failed: "Entrega com falha", outbox_uncertain: "Entrega incerta",
    outbox_lease_expired: "Envio interrompido (lease vencido)", status_parked_expired: "Status do provedor sem entrega",
    llm_budget_high: "Consumo do LLM perto do teto", llm_budget_closed: "Teto do LLM atingido",
    llm_rejected: "Respostas do LLM recusadas", pix_unavailable: "Banco Pix indisponível",
    pix_review: "Pix em revisão", pix_uncertain: "Emissão Pix incerta", pix_exceptions: "Exceções Pix abertas",
    pix_inbox_stalled: "Evento Pix parado", pix_worker_paused: "Worker Pix pausado", pix_worker_stale: "Worker Pix sem rodar",
    channel_paused: "Canal pausado", channel_inbound_only: "Canal só de entrada",
    send_rate_limited: "Cota de envio atingida", send_controls_unavailable: "Controles de canal indisponíveis",
    send_guard_lost: "Trava de envio perdida",
  };
  var MODE = { active: "ativo", inbound_only: "só entrada", paused: "pausado" };
  var POLL_MS = 30000;
  function fresh() { return { report: null, at: null, tenant: null, drills: null, drill: null, busy: false, timer: null }; }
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
  function root() { return document.getElementById("healthRoot"); }
  function section() { return document.getElementById("connect-saude"); }
  function visible() { var s = section(); return !!s && s.classList.contains("active") && document.visibilityState === "visible"; }
  function n(v) { return v === null || v === undefined ? "—" : String(v); }
  function minutes(s) { return s === null || s === undefined ? "—" : (s < 90 ? Math.round(s) + " s" : Math.round(s / 60) + " min"); }
  function hour(d) { return d ? d.toLocaleTimeString("pt-BR", { timeZone: "America/Sao_Paulo" }) : "—"; }

  function badge(status) {
    return el("span", { class: "hl-badge hl-" + status, "data-status": status, text: SEV[status] || status });
  }
  function metric(label, value, tone) {
    return el("div", { class: "hl-metric" + (tone ? " hl-tone-" + tone : "") }, el("strong", { text: value }), el("span", { text: label }));
  }
  function card(key, title, sev, metrics) {
    return el("article", { class: "hl-card", "data-card": key, "data-sev": sev || "ok" },
      el("header", null, el("h3", { text: title }), badge(sev || "ok")), el("div", { class: "hl-metrics" }, metrics));
  }
  function worstFor(alerts, codes) {
    var w = "ok";
    alerts.forEach(function (a) {
      if (codes.indexOf(a.code) === -1) return;
      if (a.severity === "critical") w = "critical";
      else if (a.severity === "warning" && w !== "critical") w = "warning";
      else if (a.severity === "info" && w === "ok") w = "info";
    });
    return w;
  }
  function alertsFor(report, tenant) {
    return (report.alerts || []).filter(function (a) { return a.tenant === null || a.tenant === tenant; });
  }

  function cards(report, tenant) {
    var t = (report.core && report.core.tenants && report.core.tenants[tenant]) || null;
    var db = (report.core && report.core.availability && report.core.availability.db) || {};
    var alerts = alertsFor(report, tenant);
    var grid = el("div", { class: "hl-grid" });
    grid.appendChild(card("availability", "Disponibilidade", worstFor(alerts, ["db_unavailable", "db_slow", "pix_unavailable"]), [
      metric("banco do núcleo", db.ok === false ? "fora" : "no ar", db.ok === false ? "bad" : "good"),
      metric("latência", db.latency_ms === null || db.latency_ms === undefined ? "—" : db.latency_ms + " ms"),
      metric("Pix (laboratório)", report.pix === null || report.pix === undefined ? "desligado" : (report.pix.ok ? "no ar" : "fora")),
    ]));
    if (!t) { return grid; }
    var c = t.conversations, o = t.outbox, bs = o.by_state || {}, deferred = o.deferred || {};
    var deferredTotal = Object.keys(deferred).reduce(function (s, k) { return s + deferred[k]; }, 0);
    grid.appendChild(card("queues", "Filas de atendimento", worstFor(alerts, ["queue_backlog", "unanswered_too_long", "urgent_open"]), [
      metric("abertas", n(c.open)), metric("aguardando humano", n(c.awaiting_human)),
      metric("urgentes", n(c.urgent_open), c.urgent_open ? "bad" : null),
      metric("mais antiga sem resposta", minutes(c.oldest_unanswered_s)),
    ]));
    grid.appendChild(card("outbox", "Entregas (outbox)", worstFor(alerts,
      ["outbox_stalled", "outbox_failed", "outbox_uncertain", "outbox_lease_expired", "status_parked_expired",
       "send_rate_limited", "send_controls_unavailable", "send_guard_lost"]), [
      metric("na fila", n((bs.queued || 0) + (bs.retry_wait || 0))), metric("vencida há", minutes(o.oldest_due_s)),
      metric("falhas", n(bs.failed || 0), bs.failed ? "bad" : null), metric("incertas", n(bs.uncertain || 0), bs.uncertain ? "bad" : null),
      metric("adiadas (cota/canal)", n(deferredTotal)), metric("enviadas", n(bs.sent || 0), "good"),
    ]));
    var chans = t.channels;
    var chanMetrics = [];
    if (chans === null || chans === undefined) chanMetrics.push(metric("controles do RC", "ausentes"));
    else if (!Object.keys(chans).length) chanMetrics.push(metric("contas controladas", "nenhuma"));
    else Object.keys(chans).sort().forEach(function (ch) {
      Object.keys(chans[ch]).forEach(function (mode) {
        chanMetrics.push(metric(ch, (MODE[mode] || mode) + (chans[ch][mode] > 1 ? " ×" + chans[ch][mode] : ""),
          mode === "active" ? "good" : (mode === "paused" ? "bad" : null)));
      });
    });
    grid.appendChild(card("channels", "Canais", worstFor(alerts, ["channel_paused", "channel_inbound_only"]), chanMetrics));
    var llm = t.llm;
    grid.appendChild(card("llm", "Consumo da Soprana (LLM)", worstFor(alerts, ["llm_budget_high", "llm_budget_closed", "llm_rejected"]), [
      metric("do teto diário", llm.budget_pct === null || llm.budget_pct === undefined ? "LLM desligado" : llm.budget_pct + "%"),
      metric("tokens hoje", n(llm.tokens_today)), metric("chamadas", n(llm.requests)),
      metric("recusadas", n(llm.rejected), llm.rejected ? "bad" : null), metric("fallback local", n(llm.fallbacks)),
    ]));
    var p = report.pix && report.pix.ok && report.pix.tenants ? report.pix.tenants[tenant] : null;
    if (p) {
      var w = report.pix.worker || {};
      grid.appendChild(card("pix", "Pagamentos Pix (laboratório)", worstFor(alerts,
        ["pix_review", "pix_uncertain", "pix_exceptions", "pix_inbox_stalled", "pix_worker_paused", "pix_worker_stale"]), [
        metric("em revisão", n(p.review), p.review ? "bad" : null), metric("emissão incerta", n(p.uncertain), p.uncertain ? "bad" : null),
        metric("exceções abertas", n(p.exceptions)), metric("worker", w.paused ? "pausado" : "ativo"),
        metric("último ciclo", minutes(w.last_run_s)),
      ]));
    }
    return grid;
  }

  function alertList(alerts, simulated) {
    if (!alerts.length) return el("p", { class: "hl-none", text: simulated ? "Nenhum alerta neste cenário." : "Nenhum alerta. Tudo dentro dos limites." });
    var order = { critical: 0, warning: 1, info: 2 };
    return el("ul", { class: "hl-alerts" }, alerts.slice().sort(function (a, b) { return order[a.severity] - order[b.severity]; })
      .map(function (a) {
        return el("li", { class: "hl-alert hl-" + a.severity, "data-code": a.code },
          el("div", { class: "hl-alert-top" }, badge(a.severity), el("strong", { text: LABEL[a.code] || a.code }),
            el("span", { class: "hl-alert-val", text: "valor " + a.value + " · limite " + a.threshold })),
          el("p", { class: "hl-alert-act", text: a.action }),
          el("p", { class: "hl-alert-owner", text: "Responsável: " + a.owner + (a.tenant ? " · marca " + a.tenant : "") }));
      }));
  }

  function draw() {
    var r = root();
    if (!r) return;
    r.textContent = "";
    var rep = state.report;
    var tenants = rep && rep.core && rep.core.tenants ? Object.keys(rep.core.tenants) : [];
    if (!state.tenant || tenants.indexOf(state.tenant) === -1) state.tenant = tenants[0] || "soprolife";
    var head = el("div", { class: "hl-head" },
      el("div", { class: "hl-title" }, el("strong", { text: "Saúde operacional · Connect" }),
        rep ? badge(rep.status) : null,
        el("span", { class: "hl-when", text: "Atualizado às " + hour(state.at) })),
      el("div", { class: "hl-tools" },
        tenants.length > 1 ? el("select", { class: "hl-tenant", "aria-label": "Marca",
          onchange: function (e) { state.tenant = e.target.value; draw(); } },
          tenants.map(function (t) { var o = el("option", { value: t, text: t === "eeglife" ? "EEGLife" : "SoproLife" });
            if (t === state.tenant) o.selected = true; return o; })) : null,
        el("button", { type: "button", class: "hl-refresh", text: "Atualizar", disabled: state.busy, onclick: function () { load(); } })));
    r.appendChild(head);
    r.appendChild(el("p", { class: "hl-status", role: "status", "aria-live": "polite" }));
    if (!rep) { r.appendChild(el("p", { class: "hl-none", text: "Carregando…" })); return; }
    r.appendChild(cards(rep, state.tenant));
    r.appendChild(el("section", { class: "hl-panel", "aria-label": "Alertas" },
      el("h3", { text: "Alertas" }), alertList(alertsFor(rep, state.tenant), false)));
    var integ = integrationsPanel(rep);
    if (integ) r.appendChild(integ);
    r.appendChild(drillPanel());
  }

  // PILOT-FINAL-01 — situação das integrações (só metadados). Pausa usa as rotas existentes (admin).
  var STATE_LABEL = { simulado: "simulado", widget_simulado: "simulado", desligado: "desligado", fechado: "fechado",
    aberto: "aberto", laboratorio: "laboratório", pausado: "PAUSADO", off: "desligado", mock: "simulado", local: "local", external: "externo" };
  function integrationsPanel(rep) {
    var list = rep.integrations; if (!list || !list.length) return null;
    var admin = m15() && m15().can && m15().can("admin");
    return el("section", { class: "hl-panel hl-integ", "aria-label": "Integrações", "data-hl": "integrations" },
      el("h3", { text: "Integrações" }),
      el("ul", { class: "hl-integ-list" }, list.map(function (it) {
        var budget = it.budget ? el("p", { class: "hl-integ-meta", text: "Orçamento: " + n(it.budget.daily_tokens) + " tokens/dia · " + n(it.budget.monthly_tokens) + " /mês" + (it.budget.monthly_usd ? " · teto US$ " + it.budget.monthly_usd : " · sem teto em US$") }) : null;
        var models = it.models ? el("p", { class: "hl-integ-meta", text: "Modelos: atendimento " + n(it.models.atendimento) + " · copiloto " + n(it.models.copiloto) }) : null;
        var pause = it.pause && it.id === "anthropic" && admin ? el("button", { type: "button", class: "hl-run", "data-integ-pause": it.id,
          text: it.state === "pausado" ? "Retomar IA" : "Pausar IA agora", onclick: function () { pauseAi(it.pause.path); } }) : null;
        var chanHint = it.pause && it.id !== "anthropic" ? el("p", { class: "hl-integ-meta", text: "Pausa do canal: Connect › conta › modo \"pausado\" (admin)." }) : null;
        return el("li", { "data-integ": it.id, "data-state": it.state },
          el("div", { class: "hl-integ-head" }, el("b", { text: it.label }), el("span", { class: "hl-integ-state", text: STATE_LABEL[it.state] || it.state }),
            el("span", { class: "hl-integ-avail", text: it.available ? "disponível" : "indisponível" })),
          el("p", { class: "hl-integ-meta", text: "Etapa liberada no código: " + n(it.authorized_up_to) + (it.sequence ? " · sequência: " + it.sequence.join(" → ") : "") }),
          el("p", { class: "hl-integ-meta", text: "Último evento: " + (it.last_event_at ? new Date(it.last_event_at).toLocaleString("pt-BR", { timeZone: "America/Sao_Paulo" }) : "—") }),
          models, budget,
          it.pending && it.pending.length ? el("details", {}, el("summary", { text: it.pending.length + " pendência(s)" }),
            el("ul", {}, it.pending.map(function (p) { return el("li", { text: p }); }))) : el("p", { class: "hl-integ-meta", text: "Sem pendências de configuração." }),
          pause, chanHint);
      })));
  }
  function pauseAi(path) {
    if (state.busy) return Promise.resolve();
    state.busy = true;
    return m15().api(path, { method: "POST", body: "{}" })
      .then(function () { state.busy = false; return load(); },
            function () { state.busy = false; announce("Não foi possível alterar a pausa da IA.", "error"); });
  }

  function drillPanel() {
    var box = el("section", { class: "hl-panel hl-drill", "aria-label": "Ensaio de alertas (simulado)" },
      el("h3", { text: "Ensaio de alertas" }),
      el("p", { class: "hl-hint", text: "Cenários sintéticos avaliados com as mesmas regras dos alertas reais. Não lê nem altera dados; serve para treinar a resposta do runbook." }));
    if (!state.drills) { box.appendChild(el("p", { class: "hl-none", text: "Ensaio indisponível neste ambiente." })); return box; }
    var sel = el("select", { class: "hl-scenario", "aria-label": "Cenário" },
      state.drills.map(function (d) { var o = el("option", { value: d.id, text: d.descricao });
        if (state.drill && state.drill.scenario === d.id) o.selected = true; return o; }));
    box.appendChild(el("div", { class: "hl-drill-tools" }, sel,
      el("button", { type: "button", class: "hl-run", text: "Simular", disabled: state.busy, onclick: function () { runDrill(sel.value); } })));
    if (state.drill) {
      box.appendChild(el("div", { class: "hl-sim", "data-scenario": state.drill.scenario },
        el("p", { class: "hl-sim-flag", text: "SIMULADO — não reflete o estado real" }),
        el("div", { class: "hl-sim-status" }, el("span", { text: "Resultado do cenário:" }), badge(state.drill.status)),
        alertList(state.drill.alerts || [], true)));
    }
    return box;
  }

  function announce(text, kind) { var s = root() && root().querySelector(".hl-status"); if (s) { s.textContent = text || ""; s.dataset.kind = kind || "info"; } }

  function load() {
    if (!m15() || state.busy) return Promise.resolve();
    state.busy = true;
    var drills = state.drills ? Promise.resolve(null) :
      m15().api("/connect/monitoring/drills").then(function (r) { state.drills = r.cenarios; }).catch(function () { state.drills = null; });
    return Promise.all([m15().api("/connect/monitoring"), drills]).then(function (res) {
      state.report = res[0]; state.at = new Date();
    }).catch(function () { state.report = state.report || null; }).then(function () {
      state.busy = false; draw();
      if (!state.report) announce("Não foi possível ler o monitoramento.", "error");
    });
  }
  function runDrill(id) {
    state.busy = true; draw();
    return m15().api("/connect/monitoring/drills/" + encodeURIComponent(id), { method: "POST", body: "{}" })
      .then(function (r) { state.drill = r; })
      .catch(function () { state.drill = null; })
      .then(function () { state.busy = false; draw(); if (!state.drill) announce("Não foi possível simular.", "error"); });
  }
  function tick() { if (visible()) load(); else stop(); }
  function start() { if (!state.timer) state.timer = setInterval(tick, POLL_MS); }
  function stop() { if (state.timer) clearInterval(state.timer); state.timer = null; }

  function render() {
    var r = root();
    if (!r) return Promise.resolve();
    if (!m15() || !m15().can || !m15().can("gestor")) { r.textContent = ""; return Promise.resolve(); }
    start();
    return load();
  }
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest('.nav-item[data-section="connect-saude"]');
    if (b) setTimeout(render, 0);
  });
  document.addEventListener("visibilitychange", function () { if (visible()) { start(); load(); } else stop(); });
  if (window.SoproM15 && window.SoproM15.onSessionChange) {
    window.SoproM15.onSessionChange(function () { stop(); state = fresh(); var r = root(); if (r) r.textContent = ""; });
  }
  window.SoproConnectHealth = { render: render, polling: function () { return { running: !!state.timer, ms: POLL_MS }; } };
  if (section() && section().classList.contains("active")) render();
})();
