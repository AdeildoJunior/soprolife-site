/* CONNECT-02-B — caixa de entrada do Connect em Chromium e Firefox reais.
 *
 * Arnês igual ao do funil: SQLite descartável + API + proxy em portas
 * loopback efêmeras, chaves aleatórias e SOMENTE dados fictícios (seed
 * `connect_seed_sintetico.py`). Cada navegador recebe um banco novo.
 *
 * Cobre: fila paginada por cursor sem repetição, filtros, abertura, assumir,
 * confirmar identidade, rascunho editado e aprovado, resposta simulada,
 * transferir, encerrar, bloqueios visíveis (opt-out, consentimento revogado,
 * telefone compartilhado), dono único entre dois atendentes, isolamento
 * SoproLife/EEGLife, papel leitura sem entrada, XSS por texto recebido,
 * nada guardado no navegador e layout 1440/800/390 sem estouro.
 *
 *   M15_TEST_PYTHON=/venv/bin/python PLAYWRIGHT_MODULE=/…/playwright \
 *   [CONNECT_SCREENSHOT_DIR=/pasta] node painel-soprolife/scripts/test-connect-inbox-browser.cjs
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
const children = [];

const port = () => new Promise(r => { const s = net.createServer(); s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => r(p)); }); });
async function wait(f) { for (let i = 0; i < 150; i++) { try { if (await f()) return; } catch {} await new Promise(r => setTimeout(r, 100)); } throw Error("Timeout synthetic service"); }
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
  };
  run(path.join(path.dirname(python), "alembic"), ["upgrade", "head"], env);
  for (const [email, papel] of [["oper1", "operacional"], ["oper2", "operacional"], ["admin", "admin"], ["leitura", "leitura"]]) {
    run(python, ["-m", "app.cli", "criar-usuario", "--email", `${email}@connect.local`, "--nome", `Sintético ${email}`, "--papel", papel], env);
  }
  if (enabled) assert.match(run(python, ["scripts/connect_seed_sintetico.py"], env), /"conversas_processadas": 40/);
  children.push(cp.spawn(python, ["-m", "app.serve"], { cwd: core, env, stdio: "ignore" }));
  children.push(cp.spawn("python3", [path.join(root, "painel-soprolife/scripts/command-center-local-server.py")],
    { cwd: root, stdio: "ignore", env: { ...env, SOPROLIFE_PANEL_HOST: "127.0.0.1", SOPROLIFE_PANEL_PORT: String(panelPort),
      SOPROLIFE_M15_UPSTREAM: `http://127.0.0.1:${apiPort}/api/v1` } }));
  const base = `http://127.0.0.1:${panelPort}/painel-soprolife/`;
  await wait(async () => (await fetch(base + "api/m15/health")).ok);
  // Token de CLI só para a entrada simulada (rota admin, assinada), feita
  // direto na API em loopback: o proxy do painel não repassa a assinatura.
  const adminToken = run(python, ["-m", "app.cli", "emitir-token", "--email", "admin@connect.local"], env).trim();
  return { base, simSecret: env.M15_CONNECT_SIM_SECRET, apiBase: `http://127.0.0.1:${apiPort}/api/v1`, adminToken };
}

async function login(browser, base, who, errors) {
  const ctx = await browser.newContext({ locale: "pt-BR", viewport: { width: 1440, height: 950 } });
  const page = await ctx.newPage();
  page.on("pageerror", e => errors.push(who + ": " + e.message));
  await page.goto(base);
  await page.locator("#loginForm").waitFor();
  await page.fill("#loginForm [name=email]", `${who}@connect.local`);
  await page.fill("#loginForm [name=password]", SENHA);
  await page.click("#loginForm button[type=submit]");
  await page.waitForFunction(() => document.body.dataset.authPublished === "true", null, { timeout: 30000 });
  return page;
}
async function openConnect(page) {
  await page.locator('.nav-item[data-section=connect]').waitFor({ state: "visible", timeout: 15000 });
  await page.click('.nav-item[data-section=connect]');
  await page.locator("#connect .cx-item").first().waitFor();
}
const item = (page, hint) => page.locator("#connect .cx-item", { hasText: hint });
async function open(page, hint) {
  // A fila é paginada: segue o cursor até achar a conversa.
  while (!(await item(page, hint).count()) && await page.locator("#connect .cx-more").isVisible()) {
    const n = await page.locator("#connect .cx-item").count();
    await page.click("#connect .cx-more");
    await page.waitForFunction(n => document.querySelectorAll("#connect .cx-item").length > n, n);
  }
  await item(page, hint).first().click();
  await page.locator("#connect .cx-pane-title strong", { hasText: hint }).waitFor();
}
const head = page => page.locator("#connect .cx-pane-title span");
async function headSays(page, text) { await page.waitForFunction(t => document.querySelector("#connect .cx-pane-title span")?.textContent.includes(t), text); }

(async () => {
  let browser;
  try {
    for (const [engine, name] of [[chromium, "chromium"], [firefox, "firefox"]]) {
      const { base, simSecret, apiBase, adminToken } = await environment(name);
      browser = await engine.launch({ headless: true });
      const errors = [];
      const page = await login(browser, base, "oper1", errors);
      await openConnect(page);

      // Fila: cursor, sem repetição, contadores.
      assert.equal(await page.locator("#connect .cx-item").count(), 25, "primeira página");
      assert.equal(await page.locator("#connect .cx-kpi-total strong").textContent(), "38");
      await page.click("#connect .cx-more");
      await page.waitForFunction(() => document.querySelectorAll("#connect .cx-item").length === 38);
      const ids = await page.locator("#connect .cx-item").evaluateAll(els => els.map(e => e.dataset.id));
      assert.equal(new Set(ids).size, 38, "cursor sem itens repetidos");
      assert(await page.locator("#connect .cx-more").isHidden(), "fim da fila");
      assert((await page.locator("#connect .cx-item").first().textContent()).includes("Urgente"), "urgente primeiro");

      // Filtros.
      const filter = async (n, v, expected) => {
        const done = page.waitForResponse(r => r.url().includes("/connect/inbox?"));
        await page.selectOption(`#connect .cx-filters [name=${n}]`, v);
        await done;
        await page.waitForFunction(e => document.querySelectorAll("#connect .cx-item").length === e
          || (e === 0 && document.querySelector("#connect .cx-none")), expected, { timeout: 10000 })
          .catch(async err => { throw Error(`filtro ${n}=${v}: ${await page.locator("#connect .cx-item").count()} itens; ` +
            (await page.locator("#connect .cx-status").textContent()) + " " + err.message); });
      };
      await filter("state", "blocked", 1); assert(await item(page, "9104").count());
      await filter("state", "", 25);
      await filter("channel", "instagram", 1);
      await filter("channel", "webchat", 1);
      await filter("channel", "", 25);
      await filter("assigned", "me", 0);
      await filter("assigned", "", 25);
      await filter("priority", "urgent", 1);
      await filter("priority", "", 25);

      // Sugestão de cadastro → assumir → confirmar → editar rascunho → enviar.
      await open(page, "9101");
      await page.locator("#connect .cx-text", { hasText: "Queria agendar uma espirometria" }).waitFor();
      assert.equal(await page.locator('#connect [data-identity]').textContent(), "Sugestão de cadastro");
      assert(await page.locator('#connect [data-go=crm]').isDisabled(), "atalho exige identidade confirmada");
      assert(await page.locator('#connect .cx-compose textarea').isDisabled(), "compositor exige assumir");
      await page.click('#connect [data-act=assign]');
      await headSays(page, "com você");
      await page.click('#connect [data-act=confirm]');
      await page.waitForFunction(() => document.querySelector('#connect [data-identity]')?.textContent === "Identidade confirmada");
      await page.locator("#connect .cx-flag", { hasText: "Consentimento concedido" }).waitFor();
      assert(!(await page.locator('#connect [data-go=schedule]').isDisabled()), "atalhos liberados após confirmar");
      await page.click('#connect [data-draft] [data-act=edit]');
      const draft = await page.locator('#connect .cx-compose textarea').inputValue();
      assert(draft.length > 10, "rascunho carregado no compositor");
      await page.fill('#connect .cx-compose textarea', draft + " Atendente sintético.");
      await page.click('#connect [data-act=send]');
      await page.locator("#connect .cx-out .cx-text", { hasText: "Atendente sintético." }).waitFor();
      assert.equal(await page.locator("#connect [data-draft]").count(), 0, "rascunho consumido");

      // Atalho de paciente navega para o CRM existente.
      await page.click('#connect [data-go=patient]');
      await page.waitForFunction(() => document.getElementById("crm")?.classList.contains("active"));
      await page.locator(".crm-ws-modal-overlay").waitFor();          // histórico do paciente no CRM existente
      assert((await page.locator(".crm-ws-modal-overlay").textContent()).includes("Paciente Sintético 001"));
      await page.keyboard.press("Escape");
      await page.locator(".crm-ws-modal-overlay").waitFor({ state: "detached" });
      await page.click('.nav-item[data-section=connect]');
      await page.locator("#connect .cx-item").first().waitFor();

      // Urgente: aprovar rascunho exato, transferir, reassumir e encerrar.
      await open(page, "9103");
      await page.click('#connect [data-act=assign]');
      await headSays(page, "com você");
      const exact = await page.locator('#connect [data-draft] .cx-text').textContent();
      await page.click('#connect [data-draft] [data-act=approve]');
      await page.locator("#connect .cx-out .cx-text", { hasText: exact.slice(0, 40) }).waitFor();
      await page.click('#connect [data-act=handoff]');
      await headSays(page, "Aguardando");
      await page.click('#connect [data-act=assign]');
      await headSays(page, "com você");
      page.once("dialog", d => d.accept());
      await page.click('#connect [data-act=resolve]');
      await headSays(page, "Encerrada");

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

      // Segurança da API pela própria sessão: marca sem permissão e filtro/cursor inválidos.
      const probes = await page.evaluate(async () => {
        const api = p => window.SoproM15.api(p).then(() => 200, e => e.status);
        return [await api("/connect/inbox?tenant=eeglife"), await api("/connect/inbox?cursor=%7B"),
                await api("/connect/inbox?state=qualquer")];
      });
      assert.deepEqual(probes, [403, 400, 422]);

      // Nada de conteúdo no armazenamento do navegador.
      const stored = await page.evaluate(() => JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage)]));
      assert(!/Queria agendar|falta de ar|Atendente sintético/.test(stored), "sem conteúdo no navegador");

      // Layout responsivo.
      await open(page, "9101");
      for (const width of [1440, 800, 390]) {
        await page.setViewportSize({ width, height: width === 390 ? 844 : 950 });
        await page.waitForTimeout(150);
        assert(await page.locator("#connect").evaluate(el => el.getBoundingClientRect().right <= innerWidth + 2
          && document.documentElement.scrollWidth <= innerWidth + 2), `sem estouro horizontal ${name} ${width}`);
        await page.locator("#connect").screenshot({ path: path.join(shots, `connect-${name}-${width}-conversa.png`) });
        if (width === 390) {
          assert(await page.locator("#connect .cx-list").isHidden(), "mobile mostra só a conversa");
          await page.click("#connect .cx-back");
          assert(await page.locator("#connect .cx-pane").isHidden(), "voltar mostra a fila");
          await page.locator("#connect").screenshot({ path: path.join(shots, `connect-${name}-390-fila.png`) });
        }
      }
      await page.setViewportSize({ width: 1440, height: 950 });

      // Segundo atendente: não toma conversa alheia nem responde.
      const other = await login(browser, base, "oper2", errors);
      await openConnect(other);
      await open(other, "9105");
      assert.equal(await other.locator('#connect [data-act=assign]').count(), 0);
      assert.equal(await other.locator('#connect [data-act=resolve]').count(), 0);
      assert(await other.locator('#connect .cx-compose textarea').isDisabled());
      await headSays(other, "com outro atendente");
      const taken = await other.evaluate(async () => {
        const c = (await window.SoproM15.api("/connect/inbox?assigned=&state=human_active")).itens[0];
        return window.SoproM15.api(`/connect/conversations/${c.id}/assign?tenant=soprolife`, { method: "POST", body: "{}" })
          .then(() => 200, e => e.status);
      });
      assert.equal(taken, 409, "dono único");
      await other.context().close();

      // Papel leitura: sem entrada no menu.
      const reader = await login(browser, base, "leitura", errors);
      assert(await reader.locator('.nav-item[data-section=connect]').isHidden(), "leitura não vê o Connect");
      await reader.context().close();

      // Admin: alterna marca (isolamento) e injeta texto hostil pelo caminho assinado real.
      const admin = await login(browser, base, "admin", errors);
      await openConnect(admin);
      const body = JSON.stringify({ object: "connect.sim.v1", account_id: "sim-soprolife-wa", events: [{
        id: "xss-" + name, from: "+552100009188", type: "text", text: XSS, timestamp: Math.floor(Date.now() / 1000) - 30 }] });
      const sig = "sha256=" + crypto.createHmac("sha256", simSecret).update(Buffer.from(body)).digest("hex");
      const injected = await fetch(apiBase + "/connect/sim/whatsapp/sim-soprolife-wa/inbound", { method: "POST", body,
        headers: { Authorization: "Bearer " + adminToken, "Content-Type": "application/json", "X-Connect-Signature": sig } });
      assert.equal((await injected.json()).processed, 1);
      await admin.click("#connect .cx-refresh");
      await admin.click('#connect [data-tenant=eeglife]');
      await admin.waitForFunction(() => document.querySelectorAll("#connect .cx-item").length === 2);
      assert.equal(await item(admin, "9101").count(), 0, "EEGLife não mostra SoproLife");
      await item(admin, "9201").waitFor();
      await admin.click('#connect [data-tenant=soprolife]');
      await item(admin, "9188").first().waitFor();
      await open(admin, "9188");
      const rendered = await admin.locator("#connect .cx-in .cx-text").first().textContent();
      assert.equal(rendered, XSS, "texto hostil exibido literalmente");
      assert.equal(await admin.locator("#connect .cx-thread img, #connect .cx-thread b").count(), 0);
      assert.equal(await admin.evaluate(() => window.__cxXss), undefined, "nenhum script executado");
      await admin.locator("#connect").screenshot({ path: path.join(shots, `connect-${name}-1440-admin-xss.png`) });

      assert.deepEqual(errors, [], "erros de JavaScript");
      console.log(`${name}: fila/cursor, filtros, assumir, identidade, rascunho editado e aprovado, resposta simulada, ` +
                  "transferir, encerrar, bloqueios, dono único, leitura, marcas, XSS, armazenamento, 1440/800/390 PASS");
      await browser.close(); browser = null;
    }
    // Connect desligado (mesma resposta 404 `connect_disabled` de M15_ENV=prod):
    // a entrada não aparece e a seção não abre nem forçando a navegação.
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
