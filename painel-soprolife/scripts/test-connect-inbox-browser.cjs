/* CONNECT-02-B/02-C — caixa de entrada do Connect em Chromium e Firefox reais.
 *
 * Arnês igual ao do funil: SQLite descartável + API (com o despachante do
 * outbox ligado) + proxy em portas loopback efêmeras, chaves aleatórias e
 * SOMENTE dados fictícios (seed `connect_seed_sintetico.py`). Cada navegador
 * recebe um banco novo. Transporte simulado; falhas de entrega são injetadas
 * pela rota admin de simulação.
 *
 * Cobre: fila por cursor sem repetição, indicadores clicáveis como filtros,
 * caixa/canal, busca (telefone; nome só após confirmar), não lidas, abrir,
 * assumir, confirmar identidade, rascunho editado e aprovado, entrega pelo
 * outbox (transitória com backoff, recusa + cancelar, incerta → decisão
 * humana, reinício da API no meio de um retry), atualização automática da
 * fila e da conversa preservando texto, foco, seleção, filtro e rolagem,
 * pausa com aba oculta / fora da seção / sem sessão, painel recolhível,
 * bloqueios visíveis, dono único, papel leitura, isolamento de marca, XSS,
 * nada guardado no navegador e layout 1440/800/390 sem estouro.
 *
 *   M15_TEST_PYTHON=/venv/bin/python PLAYWRIGHT_MODULE=/…/playwright \
 *   [CONNECT_SCREENSHOT_DIR=/pasta] [CONNECT_BROWSERS=chromium,firefox] node painel-soprolife/scripts/test-connect-inbox-browser.cjs
 *
 *   CONNECT_CACHE_ONLY=1 executa apenas a regressão do cache entre sessões.
 */
"use strict";
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const cp = require("node:child_process");
const net = require("node:net");
const { chromium, firefox } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const root = path.resolve(__dirname, "../..");
const core = path.join(root, "painel-soprolife/nucleo-m15");
const python = process.env.M15_TEST_PYTHON;
if (!python) throw Error("M15_TEST_PYTHON required");
const temp = fs.mkdtempSync(path.join(os.tmpdir(), "soprolife-connect-browser-"));
const shots = process.env.CONNECT_SCREENSHOT_DIR || temp;
const SENHA = "connect-browser-sintetica-123";
const XSS = '<img src=x onerror="window.__cxXss=1">Olá <b>negrito</b>';
const SOPROLIFE_TOTAL = 42;
const children = [];
const sleep = ms => new Promise(r => setTimeout(r, ms));

const port = () => new Promise(r => { const s = net.createServer(); s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => r(p)); }); });
async function wait(f, tries = 150) { for (let i = 0; i < tries; i++) { try { if (await f()) return; } catch {} await sleep(100); } throw Error("Timeout synthetic service"); }
function run(bin, args, env) { const p = cp.spawnSync(bin, args, { cwd: core, env, encoding: "utf8" }); assert.equal(p.status, 0, (p.stderr || "").slice(-1800)); return p.stdout; }

async function environment(name, enabled = true) {
  const dir = fs.mkdtempSync(path.join(temp, name + "-"));
  const apiPort = await port(), panelPort = await port();
  const env = {
    ...process.env, PYTHONDONTWRITEBYTECODE: "1", M15_ENV: "dev",
    M15_DATABASE_URL: "sqlite:///" + path.join(dir, "test.db"), M15_API_HOST: "127.0.0.1", M15_API_PORT: String(apiPort),
    M15_AUTH_SECRET: crypto.randomBytes(32).toString("base64url"), M15_SESSION_COOKIE_PATH: "/painel-soprolife",
    M15_NOVA_SENHA: SENHA, M15_CONNECT_ENABLED: enabled ? "true" : "false",
    M15_CONNECT_SIM_SECRET: crypto.randomBytes(24).toString("base64url"),
    M15_CONNECT_IDENTITY_KEY: crypto.randomBytes(48).toString("base64url"),
    M15_CONNECT_CONTENT_KEYS: "v1:" + crypto.randomBytes(32).toString("base64"), M15_CONNECT_CONTENT_KEY_ACTIVE: "v1",
    M15_CONNECT_OUTBOX_WORKER: "true", M15_CONNECT_OUTBOX_POLL_SECONDS: "1",
  };
  run(path.join(path.dirname(python), "alembic"), ["upgrade", "head"], env);
  for (const [email, papel] of [["oper1", "operacional"], ["oper2", "operacional"], ["admin", "admin"], ["leitura", "leitura"]]) {
    run(python, ["-m", "app.cli", "criar-usuario", "--email", `${email}@connect.local`, "--nome", `Sintético ${email}`, "--papel", papel], env);
  }
  if (enabled) assert.match(run(python, ["scripts/connect_seed_sintetico.py"], env), /"conversas_processadas": 44/);
  const apiBase = `http://127.0.0.1:${apiPort}/api/v1`;
  const startApi = async () => {
    const child = cp.spawn(python, ["-m", "app.serve"], { cwd: core, env, stdio: "ignore" });
    children.push(child);
    await wait(async () => (await fetch(apiBase + "/health")).ok);
    return child;
  };
  let api = await startApi();
  children.push(cp.spawn("python3", [path.join(root, "painel-soprolife/scripts/command-center-local-server.py")],
    { cwd: root, stdio: "ignore", env: { ...env, SOPROLIFE_PANEL_HOST: "127.0.0.1", SOPROLIFE_PANEL_PORT: String(panelPort),
      SOPROLIFE_M15_UPSTREAM: apiBase } }));
  const base = `http://127.0.0.1:${panelPort}/painel-soprolife/`;
  await wait(async () => (await fetch(base + "api/m15/health")).ok);
  // Token de CLI só para rotas admin de simulação, direto na API em loopback:
  // o proxy do painel não repassa a assinatura da entrada simulada.
  const adminToken = run(python, ["-m", "app.cli", "emitir-token", "--email", "admin@connect.local"], env).trim();
  const restartApi = async () => { api.kill("SIGKILL"); await new Promise(r => api.once("exit", r)); api = await startApi(); };
  return { base, simSecret: env.M15_CONNECT_SIM_SECRET, apiBase, adminToken, restartApi };
}

function inbound(envx, from, text, id) {
  const body = JSON.stringify({ object: "connect.sim.v1", account_id: "sim-soprolife-wa", events: [{
    id, from, type: "text", text, timestamp: Math.floor(Date.now() / 1000) - 5 }] });
  const sig = "sha256=" + crypto.createHmac("sha256", envx.simSecret).update(Buffer.from(body)).digest("hex");
  return fetch(envx.apiBase + "/connect/sim/whatsapp/sim-soprolife-wa/inbound", { method: "POST", body,
    headers: { Authorization: "Bearer " + envx.adminToken, "Content-Type": "application/json", "X-Connect-Signature": sig } })
    .then(r => r.json());
}
// CONNECT-03-A — webhook no formato OFICIAL da Cloud API, assinado como a Meta
// (X-Hub-Signature-256) com o app secret DERIVADO do segredo da simulação.
const CLOUD = { pnid: "100000000000001", waba: "200000000000001", display: "552100000101" };
function cloudPost(envx, value, field = "messages") {
  const appSecret = crypto.createHmac("sha256", envx.simSecret).update("connect-cloud-sim\0app-secret").digest("hex");
  const body = JSON.stringify({ object: "whatsapp_business_account", entry: [{ id: CLOUD.waba, changes: [{ field,
    value: { messaging_product: "whatsapp", metadata: { display_phone_number: CLOUD.display, phone_number_id: CLOUD.pnid }, ...value } }] }] });
  const sig = "sha256=" + crypto.createHmac("sha256", appSecret).update(Buffer.from(body)).digest("hex");
  return fetch(`${envx.apiBase}/connect/sim/cloud/${CLOUD.pnid}/webhook`, { method: "POST", body,
    headers: { Authorization: "Bearer " + envx.adminToken, "Content-Type": "application/json", "X-Hub-Signature-256": sig } })
    .then(async r => { const t = await r.text(); assert.equal(r.status, 200, t); return JSON.parse(t); });
}
let cloudSeq = 0;
const wamid = () => `wamid.BROWSER${Date.now()}${++cloudSeq}AA=`;
function cloudInbound(envx, phone, bsuid, text, agoSeconds = 5) {
  return cloudPost(envx, { contacts: [{ profile: { name: "Contato Sintético" }, wa_id: phone, user_id: bsuid }],
    messages: [{ from: phone, from_user_id: bsuid, id: wamid(), timestamp: String(Math.floor(Date.now() / 1000) - agoSeconds),
                 type: "text", text: { body: text } }] });
}
function cloudEcho(envx, phone, bsuid, text) {
  return cloudPost(envx, { contacts: [{ wa_id: phone, user_id: bsuid }], message_echoes: [{ from: CLOUD.display, to: phone,
    to_user_id: bsuid, id: wamid(), timestamp: String(Math.floor(Date.now() / 1000) - 2), type: "text", text: { body: text } }] },
    "smb_message_echoes");
}
async function cloudStatuses(envx, upto) {
  const r = await fetch(envx.apiBase + "/connect/sim/cloud/statuses", { method: "POST", body: JSON.stringify({ upto }),
    headers: { Authorization: "Bearer " + envx.adminToken, "Content-Type": "application/json" } });
  assert.equal(r.status, 200);
  return r.json();
}
async function providerIs(page, st, timeout = 20000) {
  await page.waitForFunction(s => {
    const all = document.querySelectorAll("#connect .cx-out [data-delivery]");
    return all.length && all[all.length - 1].dataset.provider === s;
  }, st, { timeout }).catch(async err => {
    throw Error(`status do provedor esperado ${st}; há ${await lastOut(page).textContent()} — ${err.message}`);
  });
}
async function fault(envx, ...faults) {
  const r = await fetch(envx.apiBase + "/connect/sim/faults", { method: "POST", body: JSON.stringify({ faults }),
    headers: { Authorization: "Bearer " + envx.adminToken, "Content-Type": "application/json" } });
  assert.equal(r.status, 200);
}

async function login(browser, base, who, errors, viewport = { width: 1440, height: 950 }) {
  const ctx = await browser.newContext({ locale: "pt-BR", viewport });
  const page = await ctx.newPage();
  page.on("pageerror", e => errors.push(who + ": " + e.message));
  await page.goto(base);
  await signIn(page, who);
  return page;
}

async function signIn(page, who) {
  await page.locator("#loginForm").waitFor();
  await page.fill("#loginForm [name=email]", `${who}@connect.local`);
  await page.fill("#loginForm [name=password]", SENHA);
  await page.click("#loginForm button[type=submit]");
  await page.waitForFunction(() => document.body.dataset.authPublished === "true", null, { timeout: 30000 });
}

async function checkSessionCache(browser, base) {
  const errors = [];
  const page = await login(browser, base, "admin", errors);
  const fetchProtected = async (route, status) => {
    // URLs idênticas entre as sessões, sem cache-buster ou interceptação.
    const result = await page.evaluate(async suffix => {
      const response = await fetch("api/m15" + suffix);
      return {
        status: response.status,
        policy: response.headers.get("Cache-Control"),
        body: await response.json(),
      };
    }, route);
    assert.equal(result.status, status, route);
    assert.match(result.policy || "", /\bno-store\b/i, route);
    return result.body;
  };

  const eegInbox = "/connect/inbox?tenant=eeglife";
  const inbox = await fetchProtected(eegInbox, 200);
  assert(inbox.itens.length > 0, "admin vê conversas da EEGLife");
  const id = inbox.itens[0].id;
  assert(id);
  const eegDetail = `/connect/conversations/${id}?tenant=eeglife`;
  const eegSoprana = "/connect/soprana/overview?tenant=eeglife";
  const soproSoprana = "/connect/soprana/overview?tenant=soprolife";
  const eegRoutes = [eegInbox, eegDetail, eegSoprana];
  await fetchProtected(eegDetail, 200);
  await fetchProtected(eegSoprana, 200);
  assert.equal((await fetchProtected(soproSoprana, 200)).can.edit, true);

  await page.click("#topbarSair");
  await page.locator("#loginForm").waitFor();
  for (const route of eegRoutes) await fetchProtected(route, 401);

  await signIn(page, "oper1");
  for (const route of eegRoutes) await fetchProtected(route, 403);
  assert.equal((await fetchProtected(soproSoprana, 200)).can.edit, false,
    "a mesma URL precisa refletir as permissões da nova sessão");
  await fetchProtected("/connect/inbox?tenant=soprolife", 200);
  assert.deepEqual(errors, []);
  await page.context().close();
}
async function openConnect(page) {
  await page.locator('.nav-item[data-section=connect]').waitFor({ state: "visible", timeout: 15000 });
  await page.click('.nav-item[data-section=connect]');
  await page.locator("#connect .cx-item").first().waitFor();
  await page.evaluate(() => window.SoproConnect.configure({ pollMs: 1500 }));
}
const item = (page, hint) => page.locator("#connect .cx-item", { hasText: hint });
const count = page => page.locator("#connect .cx-item").count();
async function open(page, hint) {
  while (!(await item(page, hint).count()) && await page.locator("#connect .cx-more").isVisible()) {
    const n = await count(page);
    await page.click("#connect .cx-more");
    await page.waitForFunction(n => document.querySelectorAll("#connect .cx-item").length > n, n);
  }
  await item(page, hint).first().click();
  await page.locator(`#connect .cx-pane-title strong[data-hint$="${hint}"]`).waitFor();
}
async function headSays(page, text) { await page.waitForFunction(t => document.querySelector("#connect .cx-pane-title span")?.textContent.includes(t), text); }
async function items(page, expected) {
  await page.waitForFunction(e => (e === 0 && document.querySelector("#connect .cx-none"))
    || document.querySelectorAll("#connect .cx-item").length === e, expected, { timeout: 10000 })
    .catch(async err => { throw Error(`esperava ${expected}, há ${await count(page)}: ${err.message}`); });
}
async function kpi(page, key) {
  const done = page.waitForResponse(r => r.url().includes("/connect/inbox/search"));
  await page.click(`#connect [data-kpi=${key}]`);
  await done;
  const n = Number(await page.locator(`#connect [data-kpi=${key}] strong`).textContent());
  await items(page, Math.min(n, 25));
  return n;
}
const lastOut = page => page.locator("#connect .cx-out").last();
async function deliveryIs(page, st, timeout = 30000) {
  await page.waitForFunction(s => {
    const all = document.querySelectorAll("#connect .cx-out [data-delivery]");
    return all.length && all[all.length - 1].dataset.delivery === s;
  }, st, { timeout }).catch(async err => {
    throw Error(`entrega esperada ${st}; há ${await lastOut(page).textContent()} — ${err.message}`);
  });
}
async function sendText(page, text) {
  await page.fill('#connect .cx-compose textarea', text);
  await page.click('#connect [data-act=send]');
  await page.locator("#connect .cx-out .cx-text", { hasText: text }).waitFor();
}

(async () => {
  let browser;
  try {
    const only = (process.env.CONNECT_BROWSERS || "chromium,firefox").split(",");
    const cacheOnly = process.env.CONNECT_CACHE_ONLY === "1";
    for (const [engine, name] of [[chromium, "chromium"], [firefox, "firefox"]].filter(([, n]) => only.includes(n))) {
      const envx = await environment(name);
      const { base } = envx;
      browser = await engine.launch({ headless: true });
      if (cacheOnly) {
        await checkSessionCache(browser, base);
        console.log(`${name}: no-store, logout e troca de sessão na mesma URL PASS`);
        await browser.close();
        browser = null;
        continue;
      }
      const errors = [];
      const page = await login(browser, base, "oper1", errors);
      await openConnect(page);

      // Fila: cursor sem repetição, urgente primeiro, não lidas.
      assert.equal(await count(page), 25, "primeira página");
      assert.equal(await page.locator("#connect [data-kpi=all] strong").textContent(), String(SOPROLIFE_TOTAL));
      // CONNECT-07-B — regressão da corrida "Carregar mais" × releitura automática: a página
      // seguinte demora e uma releitura dispara no meio. Antes, a resposta era descartada e o
      // botão ficava travado (a intermitência do Firefox). Agora a releitura cede a vez.
      const slowNextPage = async route => {
        const body = route.request().postDataJSON() || {};
        if (body.cursor) await new Promise(r => setTimeout(r, 1200));
        await route.continue();
      };
      await page.route("**/connect/inbox/search*", slowNextPage);
      await page.click("#connect .cx-more");
      await page.evaluate(() => window.SoproConnect.tick());
      await page.waitForFunction(n => document.querySelectorAll("#connect .cx-item").length === n, SOPROLIFE_TOTAL);
      assert.equal(await page.locator("#connect .cx-more").isDisabled(), false, "botão nunca fica travado");
      await page.unroute("**/connect/inbox/search*", slowNextPage);
      const ids = await page.locator("#connect .cx-item").evaluateAll(els => els.map(e => e.dataset.id));
      assert.equal(new Set(ids).size, SOPROLIFE_TOTAL, "cursor sem itens repetidos");
      assert((await page.locator("#connect .cx-item").first().textContent()).includes("Urgente"), "urgente primeiro");
      assert.equal(await page.locator("#connect .cx-item.is-unread").count(), SOPROLIFE_TOTAL, "tudo não lido no início");
      assert.equal(await page.locator("#connect .cx-pane-head").count(), 0);
      assert.equal(await page.locator("#connect .cx-top, #connect [data-tenant]").count(), 0, "sem cabeçalho nem seletor de marca próprios");

      // Indicadores clicáveis = filtros.
      assert.equal(await kpi(page, "blocked"), 1); assert(await item(page, "9104").count());
      assert.equal(await kpi(page, "urgent"), 2, "urgentes abertas (falta de ar + dor no peito)");
      assert.equal(await page.locator("#connect [data-kpi=urgent]").getAttribute("aria-pressed"), "true");
      assert.equal(await kpi(page, "mine"), 0);
      const waiting = await kpi(page, "waiting"); assert(waiting > 0);
      assert.equal(await kpi(page, "unread"), SOPROLIFE_TOTAL);
      await kpi(page, "all");
      // CONNECT-RC-01 — a releitura automática entre o mousedown e o mouseup não perde o clique
      // (antes os botões eram recriados e o Firefox não disparava "click": intermitência).
      const urgentBox = await page.locator("#connect [data-kpi=urgent]").boundingBox();
      await page.mouse.move(urgentBox.x + urgentBox.width / 2, urgentBox.y + urgentBox.height / 2);
      await page.mouse.down();
      const ran = await page.evaluate(async () => {       // uma releitura NOSSA, completa, com o botão pressionado
        for (let i = 0; i < 60; i++) {
          const t0 = window.SoproConnect.polling().ticks, p = window.SoproConnect.tick();
          const mine = window.SoproConnect.polling().ticks > t0;
          await p;
          if (mine) return true;
          await new Promise(r => setTimeout(r, 50));
        }
        return false;
      });
      assert(ran, "a releitura rodou no meio do clique");
      await page.mouse.up();
      await page.waitForFunction(() => document.querySelector("#connect [data-kpi=urgent]").getAttribute("aria-pressed") === "true",
        null, { timeout: 5000 });
      await items(page, 2);
      await kpi(page, "all");
      const box = async (v, expected) => {
        const done = page.waitForResponse(r => r.url().includes("/connect/inbox/search"));
        await page.selectOption("#connect .cx-box", v); await done; await items(page, expected);
      };
      await box("soprolife|instagram", 1);
      await box("soprolife|webchat", 2);
      await box("soprolife|", 25);
      assert.equal(await page.locator("#connect .cx-box option[value^=eeglife]").count(), 0, "operacional não vê EEGLife");

      // Busca: final do telefone; nome só depois de confirmar.
      const search = async (q, expected) => {
        const done = page.waitForResponse(r => r.url().includes("/connect/inbox/search"));
        await page.fill("#connect .cx-search", q); await done; await items(page, expected);
      };
      await search("9101", 1);
      await search("Paciente Sintético 001", 0);
      await search("", 25);

      // Sugestão → assumir → confirmar → editar rascunho → entregue pelo outbox.
      await open(page, "9101");
      await page.locator("#connect .cx-text", { hasText: "Queria agendar uma espirometria" }).waitFor();
      assert.equal(await item(page, "9101").locator(".cx-unread").count(), 0, "aberta = lida");
      assert.equal(await page.locator('#connect [data-identity]').textContent(), "Sugestão de cadastro");
      await page.locator("#connect .cx-draft-head", { hasText: "Agendamento" }).waitFor();
      // CONNECT-UX-FINAL — atalhos/agenda só com identidade confirmada; sem assumir, o compositor dá
      // lugar à próxima ação possível ("Assumir conversa").
      assert.equal(await page.locator('#connect [data-go=crm]').count(), 0, "atalho exige identidade confirmada");
      assert.equal(await page.locator('#connect .cx-compose textarea').count(), 0, "compositor exige assumir");
      assert(await page.locator('#connect [data-act=assign-cta]').isVisible(), "CTA de assumir no lugar do compositor");
      await page.click('#connect [data-act=assign]');
      await headSays(page, "com você");
      await page.click('#connect [data-act=confirm]');
      await page.waitForFunction(() => document.querySelector('#connect [data-identity]')?.textContent === "Identidade confirmada");
      await page.locator("#connect .cx-pane-title strong", { hasText: "Paciente Sintético 001" }).waitFor();
      await page.locator("#connect .cx-flag", { hasText: "Consentimento concedido" }).waitFor();
      await page.click('#connect [data-draft] [data-act=edit]');
      const draft = await page.locator('#connect .cx-compose textarea').inputValue();
      assert(draft.length > 10, "rascunho carregado no compositor");
      await sendText(page, draft + " Atendente sintético.");
      await deliveryIs(page, "sent");
      assert.equal(await page.locator("#connect [data-draft]").count(), 0, "rascunho consumido");
      await search("paciente sintético 001", 1);
      assert((await page.locator("#connect .cx-item-name").first().textContent()).includes("Paciente Sintético 001"));
      await search("", 25);

      // Painel do contato recolhível.
      assert(await page.locator("#connect .cx-side").isVisible());
      await page.click('#connect [data-act=toggle-side]');
      assert.equal(await page.locator("#connect .cx-side").count(), 0);
      assert.equal(await page.locator('#connect [data-act=toggle-side]').getAttribute("aria-expanded"), "false");
      await page.locator("#connect").screenshot({ path: path.join(shots, `connect-${name}-1440-painel-recolhido.png`) });
      await page.click('#connect [data-act=toggle-side]');
      await page.locator("#connect .cx-side").waitFor();

      // Atualização automática: chega mensagem na conversa aberta e conversa nova na fila,
      // sem perder texto digitado, foco, seleção, filtro nem rolagem.
      await kpi(page, "all");
      await page.click("#connect .cx-more");
      await page.waitForFunction(n => document.querySelectorAll("#connect .cx-item").length === n, SOPROLIFE_TOTAL);
      await page.locator("#connect .cx-items").evaluate(ul => { ul.scrollTop = 220; });
      const textarea = page.locator('#connect .cx-compose textarea');
      await textarea.fill("texto em digitação");
      await textarea.evaluate(t => t.setSelectionRange(6, 8));
      const ticks0 = (await page.evaluate(() => window.SoproConnect.polling())).ticks;
      assert.equal((await inbound(envx, "+552100009101", "Vocês abrem sábado?", "auto-1-" + name)).processed, 1);
      assert.equal((await inbound(envx, "+552100009189", "Onde fica a unidade?", "auto-2-" + name)).processed, 1);
      await page.locator("#connect .cx-in .cx-text", { hasText: "Vocês abrem sábado?" }).waitFor({ timeout: 15000 });
      await item(page, "9189").waitFor({ timeout: 15000 });
      assert((await page.evaluate(() => window.SoproConnect.polling())).ticks > ticks0, "ciclo automático rodou");
      assert.equal(await textarea.inputValue(), "texto em digitação", "texto preservado");
      assert(await textarea.evaluate(t => document.activeElement === t && t.selectionStart === 6 && t.selectionEnd === 8), "foco e seleção preservados");
      await page.locator(`#connect .cx-pane-title strong[data-hint$="9101"]`).waitFor();
      assert.equal(await page.locator("#connect .cx-item.is-active").getAttribute("data-id"),
                   await item(page, "9101").getAttribute("data-id"), "seleção preservada");
      assert(await page.locator("#connect .cx-items").evaluate(ul => Math.abs(ul.scrollTop - 220) < 4), "rolagem da fila preservada");
      assert.equal(await count(page), SOPROLIFE_TOTAL, "quantidade carregada preservada (a 41ª fica no cursor)");
      assert(await page.locator("#connect .cx-more").isVisible(), "há mais uma página depois da chegada");
      assert(await item(page, "9189").locator(".cx-unread").count(), "nova conversa chega como não lida");
      await textarea.fill("");

      // Outbox: falha transitória → nova tentativa com backoff → entregue sozinha.
      await fault(envx, "transient");
      await sendText(page, "Resposta com falha transitória");
      await deliveryIs(page, "retry_wait");
      await page.locator("#connect").screenshot({ path: path.join(shots, `connect-${name}-1440-nova-tentativa.png`) });
      await deliveryIs(page, "sent", 30000);
      // Reinício da API com item em espera: o despachante do processo novo entrega.
      await fault(envx, "transient");
      await sendText(page, "Resposta que sobrevive ao reinício");
      await deliveryIs(page, "retry_wait");
      await envx.restartApi();
      await deliveryIs(page, "sent", 40000);
      // Recusa definitiva → humano cancela.
      await fault(envx, "reject");
      await sendText(page, "Resposta recusada");
      await deliveryIs(page, "failed");
      await page.locator("#connect .cx-out [data-act=cancel-delivery]").last().waitFor();
      page.once("dialog", d => d.accept());
      await page.locator("#connect .cx-out [data-act=cancel-delivery]").last().click();
      await deliveryIs(page, "cancelled");
      // Resultado incerto sem confirmação do provedor: nada é reenviado sozinho; humano confirma.
      await fault(envx, "timeout_unknown");
      await sendText(page, "Resposta de resultado incerto");
      await deliveryIs(page, "uncertain");
      await page.locator("#connect .cx-out [data-act=redeliver]", { hasText: "Confirmar reenvio" }).last().waitFor({ timeout: 40000 });
      await page.locator("#connect").screenshot({ path: path.join(shots, `connect-${name}-1440-entrega-incerta.png`) });
      page.once("dialog", d => d.accept());
      await page.locator("#connect .cx-out [data-act=redeliver]").last().click();
      await deliveryIs(page, "sent");
      await page.locator("#connect").screenshot({ path: path.join(shots, `connect-${name}-1440-conversa.png`) });

      // Atalho de paciente navega para o CRM existente (sai da seção: ciclo pausa).
      await page.click('#connect [data-go=patient]');
      await page.waitForFunction(() => document.getElementById("crm")?.classList.contains("active"));
      await page.waitForFunction(() => !window.SoproConnect.polling().running);
      await page.locator(".crm-ws-modal-overlay").waitFor();
      assert((await page.locator(".crm-ws-modal-overlay").textContent()).includes("Paciente Sintético 001"));
      await page.keyboard.press("Escape");
      await page.locator(".crm-ws-modal-overlay").waitFor({ state: "detached" });
      await page.click('.nav-item[data-section=connect]');
      await page.locator("#connect .cx-item").first().waitFor();
      await page.waitForFunction(() => window.SoproConnect.polling().running);

      // Aba oculta: nenhum pedido ao /connect até voltar.
      let calls = 0;
      const counter = r => { if (r.url().includes("/connect/")) calls++; };
      await page.evaluate(() => { Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
                                  document.dispatchEvent(new Event("visibilitychange")); });
      page.on("request", counter);
      await sleep(4000);
      page.off("request", counter);
      assert.equal(calls, 0, "pausado com a aba oculta");
      assert.equal((await page.evaluate(() => window.SoproConnect.polling())).running, false);
      await page.evaluate(() => { Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
                                  document.dispatchEvent(new Event("visibilitychange")); });
      await page.waitForFunction(() => window.SoproConnect.polling().running);

      // Urgente: aprovar rascunho exato, devolver, reassumir e encerrar.
      await open(page, "9103");
      await page.click('#connect [data-act=assign]');
      await headSays(page, "com você");
      const exact = await page.locator('#connect [data-draft] .cx-text').textContent();
      await page.click('#connect [data-draft] [data-act=approve]');
      await page.locator("#connect .cx-out .cx-text", { hasText: exact.slice(0, 40) }).waitFor();
      await deliveryIs(page, "sent");
      await page.click('#connect [data-act=handoff]');
      await headSays(page, "Aguardando");
      await page.click('#connect [data-act=assign]');
      await headSays(page, "com você");
      page.once("dialog", d => d.accept());
      await page.click('#connect [data-act=resolve]');
      await headSays(page, "Encerrada");
      // Urgência vence tópico (preço + dor no peito).
      await open(page, "9107");
      await page.locator("#connect .cx-draft-head", { hasText: "Urgência" }).waitFor();

      // Bloqueios visíveis e compositor travado.
      await open(page, "9105");
      await page.click('#connect [data-act=assign]');
      await headSays(page, "com você");
      await page.locator("#connect .cx-flag", { hasText: "Consentimento revogado" }).waitFor();
      assert(await page.locator('#connect .cx-compose textarea').isDisabled());
      await page.locator("#connect .cx-compose-note", { hasText: "Consentimento do canal revogado" }).waitFor();
      await open(page, "9104");
      assert.equal(await page.locator('#connect [data-act=assign]').count(), 0, "bloqueada não é assumida");
      await page.locator("#connect .cx-flag", { hasText: "Opt-out registrado" }).waitFor();
      await open(page, "9102");
      assert.equal(await page.locator('#connect .cx-candidate').count(), 2, "dois candidatos elegíveis");
      await page.locator("#connect .cx-flag", { hasText: "Telefone compartilhado" }).waitFor();

      // Segurança da API pela própria sessão.
      const probes = await page.evaluate(async () => {
        const api = (p, o) => window.SoproM15.api(p, o).then(() => 200, e => e.status);
        const first = (await window.SoproM15.api("/connect/inbox?state=human_active&assigned=me")).itens[0];
        return [await api("/connect/inbox?tenant=eeglife"), await api("/connect/inbox?cursor=%7B"),
                await api("/connect/inbox?state=qualquer"),
                await api("/connect/inbox/search?tenant=soprolife", { method: "POST", body: JSON.stringify({ q: "x".repeat(61) }) }),
                await api(`/connect/conversations/${first.id}/reply?tenant=soprolife`, { method: "POST", body: JSON.stringify({ text: "sem chave" }) }),
                await api("/connect/sim/faults", { method: "POST", body: JSON.stringify({ faults: ["reject"] }) })];
      });
      assert.deepEqual(probes, [403, 400, 422, 422, 428, 403]);

      // Nada de conteúdo no armazenamento do navegador.
      const stored = await page.evaluate(() => JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage)]));
      assert(!/Queria agendar|falta de ar|Atendente sintético|digitação|Paciente Sintético/.test(stored), "sem conteúdo no navegador");

      // Layout responsivo (altura total, rolagem interna) e mobile.
      await open(page, "9101");
      for (const width of [1440, 800, 390]) {
        await page.setViewportSize({ width, height: width === 390 ? 844 : 950 });
        await page.waitForTimeout(200);
        assert(await page.locator("#connect").evaluate(el => el.getBoundingClientRect().right <= innerWidth + 2
          && document.documentElement.scrollWidth <= innerWidth + 2), `sem estouro horizontal ${name} ${width}`);
        const box = await page.locator("#connect .cx-app").evaluate(a => { const r = a.getBoundingClientRect();
          return { top: r.top, bottom: r.bottom, h: r.height, ih: innerHeight, sy: scrollY, css: a.style.getPropertyValue("--cx-h") }; });
        if (width <= 820) {
          // Estreito/celular: a caixa tem a altura da janela e, aberta a conversa, está rolada até o topo.
          await page.evaluate(() => window.SoproConnect.reveal());
          await page.waitForTimeout(150);
          const r = await page.locator("#connect .cx-app").evaluate(a => a.getBoundingClientRect().toJSON());
          assert(r.height <= box.ih && r.height >= 360 && r.bottom <= box.ih + 2, `cabe na janela ${name} ${width} ${JSON.stringify(r)}`);
          // Cabeçalho da conversa (voltar/ações) não fica sob a barra fixa do topo.
          assert(await page.locator("#connect .cx-pane-head [data-act=toggle-side]").evaluate(b => {
            const q = b.getBoundingClientRect(); const hit = document.elementFromPoint(q.left + q.width / 2, q.top + q.height / 2);
            return !!hit && b.contains(hit); }), `ações visíveis e clicáveis ${name} ${width}`);
        } else {
          assert(box.bottom <= box.ih + 2 && box.h >= 440, `ocupa a altura sem passar da janela ${name} ${width} ${JSON.stringify(box)}`);
        }
        assert(await page.locator("#connect .cx-compose").isVisible(), `compositor fixo visível ${width}`);
        await page.locator("#connect").screenshot({ path: path.join(shots, `connect-${name}-${width}-conversa.png`) });
        if (width === 390) {
          assert(await page.locator("#connect .cx-list").isHidden(), "mobile mostra só a conversa");
          await page.click('#connect [data-act=toggle-side]');
          await page.locator("#connect .cx-side").waitFor();
          await page.locator("#connect").screenshot({ path: path.join(shots, `connect-${name}-390-contato.png`) });
          await page.click('#connect [data-act=toggle-side]');
          await page.click("#connect .cx-back");
          assert(await page.locator("#connect .cx-pane").isHidden(), "voltar mostra a fila");
          await page.locator("#connect").screenshot({ path: path.join(shots, `connect-${name}-390-fila.png`) });
        }
      }
      await page.setViewportSize({ width: 1440, height: 950 });

      // CONNECT-03-A — Cloud API (transporte simulado): entrada oficial, aceite,
      // status por webhook (enviada → lida), eco do app e modelo fora da janela.
      assert.equal((await cloudInbound(envx, "552100009311", "SIM.000000009311", "Olá! Quero agendar pelo WhatsApp oficial.")).processed, 1);
      await item(page, "9311").first().waitFor({ timeout: 15000 });          // chega pela atualização automática
      await open(page, "9311");
      await page.click('#connect [data-act=assign]');
      await headSays(page, "com você");
      await sendText(page, "Resposta sintética pela Cloud API.");
      await deliveryIs(page, "sent");
      await providerIs(page, "accepted");
      assert.match(await lastOut(page).textContent(), /Aceita pela Meta/);
      assert.equal((await cloudStatuses(envx, "delivered")).statuses, 2);
      await providerIs(page, "delivered");                                   // sem recarregar: carimbo mudou
      assert.equal((await cloudStatuses(envx, "read")).statuses, 1);
      await providerIs(page, "read");
      assert.match(await lastOut(page).textContent(), /Lida ✓✓/);
      assert.equal((await cloudEcho(envx, "552100009311", "SIM.000000009311", "Respondi também pelo celular.")).echoes, 1);
      await page.locator("#connect .cx-echo", { hasText: "pelo app WhatsApp Business" }).waitFor({ timeout: 15000 });
      await page.locator("#connect").screenshot({ path: path.join(shots, `connect-${name}-1440-cloud-status-eco.png`) });
      // Janela de 24 h vencida: texto livre travado, só modelo APROVADO da marca.
      assert.equal((await cloudInbound(envx, "552100009312", "SIM.000000009312", "Mensagem antiga.", 25 * 3600)).processed, 1);
      await item(page, "9312").first().waitFor({ timeout: 15000 });
      await open(page, "9312");
      await page.click('#connect [data-act=assign]');
      await headSays(page, "com você");
      await page.locator("#connect .cx-compose-note", { hasText: "Janela de 24 h encerrada" }).waitFor();
      assert(await page.locator('#connect .cx-compose textarea').isDisabled());
      const options = await page.locator("#connect .cx-tpl select option").allTextContents();
      // sl_lembrete_exame entrou aprovado na fixture em CONNECT-PRIVACY-02.
      assert.deepEqual(options, ["sl lembrete exame", "sl retomar atendimento", "sl retorno contato"], "só modelos utility aprovados da marca");
      await page.selectOption("#connect .cx-tpl select", { label: "sl retorno contato" });
      assert(await page.locator('#connect [data-act=send-template]').isDisabled(), "campo obrigatório");
      await page.fill("#connect .cx-tpl [data-param='0']", "Paciente 001");
      await page.click('#connect [data-act=send-template]');
      await page.locator("#connect .cx-out .cx-text", { hasText: "Olá, Paciente 001!" }).waitFor();
      await providerIs(page, "accepted");
      assert.match(await lastOut(page).textContent(), /Modelo · Aceita pela Meta/);
      await page.locator("#connect").screenshot({ path: path.join(shots, `connect-${name}-1440-cloud-modelo.png`) });

      // Segundo atendente: não toma conversa alheia nem responde.
      const other = await login(browser, base, "oper2", errors);
      await openConnect(other);
      await open(other, "9105");
      assert.equal(await other.locator('#connect [data-act=assign]').count(), 0);
      assert.equal(await other.locator('#connect [data-act=resolve]').count(), 0);
      assert.equal(await other.locator('#connect .cx-compose textarea').count(), 0, "sem compositor na conversa alheia");
      await other.locator("#connect .cx-compose-note", { hasText: "outro atendente" }).waitFor();
      await headSays(other, "com outro atendente");
      assert(await item(other, "9101").locator(".cx-unread").count(), "não lidas são por atendente");
      const taken = await other.evaluate(async () => {
        const c = (await window.SoproM15.api("/connect/inbox?state=human_active")).itens[0];
        return window.SoproM15.api(`/connect/conversations/${c.id}/assign?tenant=soprolife`, { method: "POST", body: "{}" })
          .then(() => 200, e => e.status);
      });
      assert.equal(taken, 409, "dono único");
      await other.context().close();

      // Papel leitura: sem entrada no menu.
      const reader = await login(browser, base, "leitura", errors);
      assert(await reader.locator('.nav-item[data-section=connect]').isHidden(), "leitura não vê o Connect");
      await reader.context().close();

      // Admin: caixa EEGLife isolada e texto hostil pelo caminho assinado real.
      const admin = await login(browser, base, "admin", errors);
      await openConnect(admin);
      assert.equal((await inbound(envx, "+552100009188", XSS, "xss-" + name)).processed, 1);
      await item(admin, "9188").first().waitFor({ timeout: 15000 });       // chega pela atualização automática
      await admin.selectOption("#connect .cx-box", "eeglife|");
      await admin.waitForFunction(() => document.querySelectorAll("#connect .cx-item").length === 2);
      assert.equal(await item(admin, "9101").count(), 0, "EEGLife não mostra SoproLife");
      await item(admin, "9201").waitFor();
      await admin.locator("#connect").screenshot({ path: path.join(shots, `connect-${name}-1440-eeglife.png`) });
      await admin.selectOption("#connect .cx-box", "soprolife|");
      await open(admin, "9188");
      const rendered = await admin.locator("#connect .cx-in .cx-text").first().textContent();
      assert.equal(rendered, XSS, "texto hostil exibido literalmente");
      assert.equal(await admin.locator("#connect .cx-thread img, #connect .cx-thread b").count(), 0);
      assert.equal(await admin.evaluate(() => window.__cxXss), undefined, "nenhum script executado");
      await admin.context().close();

      // Encerrar a sessão para o ciclo e limpa a tela.
      await page.evaluate(() => window.SoproBootGate && window.SoproBootGate.navegar && window.SoproBootGate.navegar("connect"));
      await page.click("#topbarSair");
      await page.locator("#loginForm").waitFor({ timeout: 15000 });
      let after = 0;
      const afterCounter = r => { if (r.url().includes("/connect/")) after++; };
      page.on("request", afterCounter);
      await sleep(3500);
      page.off("request", afterCounter);
      assert.equal(after, 0, "sem sessão, nenhum pedido ao Connect");
      assert.equal(await page.evaluate(() => !window.SoproConnect || !window.SoproConnect.polling().running), true);
      assert.equal(await page.locator("#connect .cx-item").count(), 0, "estado limpo ao sair");

      assert.deepEqual(errors, [], "erros de JavaScript");
      console.log(`${name}: fila/cursor (+ corrida carregar-mais × releitura), KPIs-filtro, caixa/canal, busca, não lidas, identidade, rascunho, outbox ` +
                  "(retry, reinício, recusa+cancelar, incerto+humano), atualização automática preservando estado, pausa " +
                  "(aba/seção/sessão), painel recolhível, bloqueios, dono único, leitura, marcas, XSS, armazenamento, 1440/800/390, " +
                  "Cloud API (entrada oficial, aceite → entregue → lida, eco do app, modelo fora da janela) PASS");
      await browser.close(); browser = null;
    }
    if (cacheOnly) return;
    // Connect desligado (mesma resposta 404 `connect_disabled` de M15_ENV=prod).
    {
      const { base } = await environment("desligado", false);
      browser = await chromium.launch({ headless: true });
      const errors = [];
      const page = await login(browser, base, "admin", errors);
      await page.waitForTimeout(500);
      assert(await page.locator('.nav-item[data-section=connect]').isHidden(), "menu oculto com Connect desligado");
      const status = await page.evaluate(() => window.SoproM15.api("/connect/inbox").then(() => 200, e => e.status));
      assert.equal(status, 404);
      assert.equal(await page.locator("#connect .cx-item").count(), 0);
      assert.deepEqual(errors, []);
      console.log("desligado: menu oculto e API 404 PASS");
      await browser.close(); browser = null;
    }
    console.log("Capturas: " + shots);
  } finally {
    if (browser) await browser.close();
    for (const p of children) p.kill("SIGTERM");
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
