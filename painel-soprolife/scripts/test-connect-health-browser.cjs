/* CONNECT-RC-02 — teste de navegador do painel de SAÚDE OPERACIONAL do Connect.
 *
 * Núcleo em SQLite descartável + banco Pix de laboratório criado e REMOVIDO no PostgreSQL de
 * TESTE, com a semente sintética (cobranças em revisão, incerta e exceções => alertas reais).
 *
 *   M15_TEST_PYTHON=/venv/bin/python M15_TEST_POSTGRES_URL=postgresql+psycopg://…/postgres \
 *   PLAYWRIGHT_MODULE=/…/playwright node painel-soprolife/scripts/test-connect-health-browser.cjs
 *
 * Cobre: menu só para gestor/admin com o monitoramento respondendo; estado geral e cartões
 * (disponibilidade, filas, entregas, canais, consumo LLM, Pix); alertas com responsável e ação;
 * escopo de marca (gestor só SoproLife, admin escolhe EEGLife); ensaio de alertas para TODOS
 * os cenários, marcado SIMULADO e sem alterar o estado real; nenhum telefone ou nome na tela;
 * 320/1024/1440 sem estouro; Chromium e Firefox; nenhum erro de JavaScript.
 */
const assert = require("assert");
const cp = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const net = require("net");
const os = require("os");
const path = require("path");
const { chromium, firefox } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const root = path.resolve(__dirname, "../..");
const core = path.join(root, "painel-soprolife/nucleo-m15");
const python = process.env.M15_TEST_PYTHON;
const server = process.env.M15_TEST_POSTGRES_URL;
const temp = fs.mkdtempSync(path.join(os.tmpdir(), "soprolife-health-browser-"));
const shots = process.env.CONNECT_SCREENSHOT_DIR || temp;
const SENHA = "health-browser-sintetica-123";
const children = [];
const cleanups = [];
const sleep = ms => new Promise(r => setTimeout(r, ms));
const port = () => new Promise(r => { const s = net.createServer(); s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => r(p)); }); });
async function wait(f, tries = 150) { for (let i = 0; i < tries; i++) { try { if (await f()) return; } catch {} await sleep(100); } throw Error("Timeout synthetic service"); }
function run(bin, args, env) { const p = cp.spawnSync(bin, args, { cwd: core, env, encoding: "utf8" }); assert.equal(p.status, 0, (p.stderr || "").slice(-1800)); return p.stdout; }
if (!python || !server) { console.error("Defina M15_TEST_PYTHON e M15_TEST_POSTGRES_URL (PostgreSQL de TESTE)."); process.exit(2); }
const admin = sql => run(python, ["-c", `import psycopg\nwith psycopg.connect(${JSON.stringify(server.replace("postgresql+psycopg:", "postgresql:"))}, autocommit=True) as c: c.execute(${JSON.stringify(sql)})`], process.env);

async function environment(name) {
  const dir = fs.mkdtempSync(path.join(temp, name + "-"));
  const pixDb = "pix_lab_health_" + name + "_" + crypto.randomBytes(3).toString("hex");
  admin(`CREATE DATABASE ${pixDb}`);
  cleanups.push(() => { try { admin(`DROP DATABASE IF EXISTS ${pixDb} WITH (FORCE)`); } catch {} });
  const pixUrl = server.replace(/\/[^/?]+$/, "/" + pixDb);
  const apiPort = await port(), panelPort = await port();
  const env = {
    ...process.env, PYTHONDONTWRITEBYTECODE: "1", M15_ENV: "dev",
    M15_DATABASE_URL: "sqlite:///" + path.join(dir, "core.db"), M15_API_HOST: "127.0.0.1", M15_API_PORT: String(apiPort),
    M15_AUTH_SECRET: crypto.randomBytes(32).toString("base64url"), M15_SESSION_COOKIE_PATH: "/painel-soprolife",
    M15_NOVA_SENHA: SENHA, M15_CONNECT_ENABLED: "true",
    M15_CONNECT_SIM_SECRET: crypto.randomBytes(24).toString("base64url"),
    M15_CONNECT_IDENTITY_KEY: crypto.randomBytes(48).toString("base64url"),
    M15_CONNECT_CONTENT_KEYS: "v1:" + crypto.randomBytes(32).toString("base64"), M15_CONNECT_CONTENT_KEY_ACTIVE: "v1",
    M15_CONNECT_PIX_LAB: "true", M15_PIX_LAB_DATABASE_URL: pixUrl,
    M15_PIX_LAB_SIGNING_KEY: crypto.randomBytes(36).toString("base64url"),
  };
  const alembic = path.join(path.dirname(python), "alembic");
  run(alembic, ["upgrade", "head"], env);
  run(alembic, ["upgrade", "head"], { ...env, M15_DATABASE_URL: pixUrl });
  for (const [email, papel] of [["admin", "admin"], ["gestor", "gestor"], ["oper", "operacional"], ["leitura", "leitura"]]) {
    run(python, ["-m", "app.cli", "criar-usuario", "--email", `${email}@pix.local`, "--nome", `Sintético ${email}`, "--papel", papel], env);
  }
  assert.match(run(python, ["scripts/pix_lab_seed_sintetico.py", "--preparador", "oper@pix.local", "--aprovador", "gestor@pix.local"], env),
               /9 cobranças sintéticas/);
  const apiBase = `http://127.0.0.1:${apiPort}/api/v1`;
  children.push(cp.spawn(python, ["-m", "app.serve"], { cwd: core, env, stdio: "ignore" }));
  await wait(async () => (await fetch(apiBase + "/health")).ok);
  children.push(cp.spawn("python3", [path.join(root, "painel-soprolife/scripts/command-center-local-server.py")],
    { cwd: root, stdio: "ignore", env: { ...env, SOPROLIFE_PANEL_HOST: "127.0.0.1", SOPROLIFE_PANEL_PORT: String(panelPort),
      SOPROLIFE_M15_UPSTREAM: apiBase } }));
  const base = `http://127.0.0.1:${panelPort}/painel-soprolife/`;
  await wait(async () => (await fetch(base + "api/m15/health")).ok);
  return { base };
}

async function login(browser, base, who, errors, viewport = { width: 1440, height: 950 }) {
  const page = await (await browser.newContext({ locale: "pt-BR", viewport })).newPage();
  page.on("pageerror", e => errors.push(who + ": " + e.message));
  await page.goto(base);
  await page.locator("#loginForm").waitFor();
  await page.fill("#loginForm [name=email]", `${who}@pix.local`);
  await page.fill("#loginForm [name=password]", SENHA);
  await page.click("#loginForm button[type=submit]");
  await page.waitForFunction(() => document.body.dataset.authPublished === "true", null, { timeout: 30000 });
  return page;
}

async function openHealth(page) {
  await page.waitForFunction(() => { const b = document.querySelector(".nav-item[data-section=connect-saude]"); return b && !b.hidden; },
                             null, { timeout: 15000 });
  await page.evaluate(() => window.SoproBootGate.navegar("connect-saude"));
  await page.evaluate(() => window.SoproConnectHealth && window.SoproConnectHealth.render());
  await page.locator("#connect-saude .hl-card[data-card=availability]").waitFor({ timeout: 15000 });
}
const shot = (page, file) => page.screenshot({ path: path.join(shots, file), fullPage: true });
const SCENARIOS = { fila_parada: "outbox_stalled", canal_pausado: "channel_paused", urgencia_sem_resposta: "urgent_open",
                    pix_revisao: "pix_review", consumo_llm: "llm_budget_closed", banco_fora: "db_unavailable" };

(async () => {
  let browser;
  try {
    for (const name of (process.env.CONNECT_BROWSERS || "chromium,firefox").split(",")) {
      const { base } = await environment(name);
      browser = await (name === "firefox" ? firefox : chromium).launch({ headless: true });
      const errors = [];

      for (const who of ["leitura", "oper"]) {           // sem papel de gestor: nenhum menu de saúde
        const p = await login(browser, base, who, errors);
        await p.waitForTimeout(800);
        assert(await p.locator(".nav-item[data-section=connect-saude]").isHidden(), who + " sem menu de saúde");
        await p.context().close();
      }

      const gestor = await login(browser, base, "gestor", errors);
      await openHealth(gestor);
      const cards = await gestor.locator("#connect-saude .hl-card").evaluateAll(n => n.map(e => e.dataset.card));
      assert.deepEqual(cards, ["availability", "queues", "outbox", "channels", "llm", "pix"]);
      assert.equal(await gestor.locator("#connect-saude .hl-tenant").count(), 0, "gestor vê só SoproLife");
      const real = await gestor.locator("#connect-saude .hl-head .hl-badge").getAttribute("data-status");
      assert.notEqual(real, "ok", "semente Pix gera alertas reais");
      const codes = await gestor.locator("#connect-saude .hl-panel:not(.hl-drill) .hl-alert").evaluateAll(n => n.map(e => e.dataset.code));
      for (const c of ["pix_review", "pix_uncertain", "pix_exceptions", "pix_worker_paused"]) assert(codes.includes(c), "alerta real " + c);
      assert.equal(await gestor.locator("#connect-saude .hl-card[data-card=pix]").getAttribute("data-sev"), "critical");
      const act = await gestor.locator("#connect-saude .hl-alert[data-code=pix_uncertain] .hl-alert-act").textContent();
      assert(act.startsWith("R5"), "ação do runbook");
      await shot(gestor, `health-${name}-01-estado-real.png`);

      for (const [sid, code] of Object.entries(SCENARIOS)) {
        await gestor.selectOption("#connect-saude .hl-scenario", sid);
        const done = gestor.waitForResponse(r => r.url().includes("/monitoring/drills/" + sid));
        await gestor.click("#connect-saude .hl-run");
        assert.equal((await done).status(), 200);
        await gestor.locator(`#connect-saude .hl-sim[data-scenario=${sid}] .hl-alert[data-code=${code}]`).waitFor();
        assert((await gestor.locator("#connect-saude .hl-sim-flag").textContent()).includes("SIMULADO"));
        assert.equal(await gestor.locator("#connect-saude .hl-head .hl-badge").getAttribute("data-status"), real,
                     "ensaio não altera o estado real");
        if (sid === "canal_pausado") await shot(gestor, `health-${name}-02-ensaio-canal-pausado.png`);
      }
      const text = await gestor.locator("#connect-saude").textContent();
      assert(!/\+?55\d{10,11}|Sintético oper|Pessoa/.test(text), "sem telefone ou nome na tela");

      for (const width of [320, 1024, 1440]) {
        await gestor.setViewportSize({ width, height: 900 });
        await gestor.waitForTimeout(150);
        const over = await gestor.evaluate(() => { const s = document.getElementById("connect-saude"); return s.scrollWidth - s.clientWidth; });
        assert(over <= 1, `estouro horizontal em ${width}px: ${over}`);
        if (width === 320) await shot(gestor, `health-${name}-03-320.png`);
      }
      await gestor.context().close();

      const admin = await login(browser, base, "admin", errors);
      await openHealth(admin);
      await admin.locator("#connect-saude .hl-tenant").selectOption("eeglife");
      await admin.locator("#connect-saude .hl-card[data-card=queues]").waitFor();
      assert.equal(await admin.locator("#connect-saude .hl-tenant").inputValue(), "eeglife");
      await admin.context().close();

      assert.deepEqual(errors, [], "erros de JavaScript");
      console.log(`${name}: saúde — menu por papel, 6 cartões, alertas reais do Pix com ação do runbook, ` +
                  "6 ensaios SIMULADOS sem alterar o estado real, escopo de marca, sem PII, 320/1024/1440 PASS");
      await browser.close(); browser = null;
      for (const c of children.splice(0)) c.kill("SIGTERM");
    }
    console.log("Capturas: " + shots);
  } finally {
    if (browser) await browser.close();
    for (const c of children) c.kill("SIGTERM");
    await sleep(500);
    for (const c of cleanups) c();
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
