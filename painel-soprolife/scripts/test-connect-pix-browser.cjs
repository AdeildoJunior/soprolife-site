/* CONNECT-INTEGRATION-03 — teste de navegador do painel Pix de LABORATÓRIO (simulado).
 *
 * Núcleo em SQLite descartável (usuários e trilha) + banco de laboratório `pix_lab_*` criado
 * e REMOVIDO no servidor PostgreSQL de TESTE. Semente sintética (9 cobranças, PSP simulado).
 *
 *   M15_TEST_PYTHON=/venv/bin/python M15_TEST_POSTGRES_URL=postgresql+psycopg://…/postgres \
 *   PLAYWRIGHT_MODULE=/…/playwright node painel-soprolife/scripts/test-connect-pix-browser.cjs
 *
 * Cobre: menu só com o painel ligado; exceções (aceitar atrasado, devolver parcial e
 * adicional, reprocessar emissão incerta); quatro olhos na tela (quem preparou não vê
 * "Aprovar"); preparo sem digitar valor; aprovação por snapshot; workers só para admin
 * (pausado por padrão, ciclo manual); QR como imagem "NÃO PAGÁVEL"; 320/1024 sem estouro;
 * Chromium e Firefox; nenhum erro de JavaScript.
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
const temp = fs.mkdtempSync(path.join(os.tmpdir(), "soprolife-pix-browser-"));
const shots = process.env.CONNECT_SCREENSHOT_DIR || temp;
const SENHA = "pix-browser-sintetica-123";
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
  const pixDb = "pix_lab_browser_" + name + "_" + crypto.randomBytes(3).toString("hex");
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
async function openPix(page) {
  await page.waitForFunction(() => { const b = document.querySelector(".nav-item[data-section=connect-pix]"); return b && !b.hidden; },
                             null, { timeout: 15000 });
  await page.evaluate(() => window.SoproBootGate.navegar("connect-pix"));
  await page.locator("#connect-pix .px-kpis .px-kpi").first().waitFor({ timeout: 15000 });
}
const kpi = (page, k) => page.locator(`#connect-pix [data-kpi=${k}] strong`).textContent();
async function status(page, text) {
  await page.waitForFunction(t => (document.querySelector("#connect-pix .px-status")?.textContent || "").includes(t), text, { timeout: 15000 });
}
async function decide(page, kind, action) {
  const form = page.locator(`#connect-pix .px-exc[data-kind=${kind}] form[data-action=${action}]`);
  await form.locator("select").selectOption({ index: 1 });
  const done = page.waitForResponse(r => r.url().includes("/resolve"));
  await form.locator("button").click();
  assert.equal((await done).status(), 200, `${kind}/${action}`);
  await page.locator(`#connect-pix .px-exc[data-kind=${kind}]`).waitFor({ state: "detached" });
}
async function filter(page, s) {
  await page.click(`#connect-pix .px-chip[data-filter=${s}]`);
  await page.locator(`#connect-pix .px-chip.is-on[data-filter=${s}]`).waitFor();   // redesenho após a carga
}
const shot = (page, file) => page.screenshot({ path: path.join(shots, file), fullPage: false });

(async () => {
  let browser;
  try {
    for (const name of (process.env.CONNECT_BROWSERS || "chromium,firefox").split(",")) {
      const { base } = await environment(name);
      browser = await (name === "firefox" ? firefox : chromium).launch({ headless: true });
      const errors = [];

      // Leitura não vê o menu (o servidor recusa); gestor abre direto nas exceções.
      const leitura = await login(browser, base, "leitura", errors);
      await leitura.waitForTimeout(800);
      assert(await leitura.locator(".nav-item[data-section=connect-pix]").isHidden(), "leitura sem menu Pix");
      await leitura.context().close();

      const gestor = await login(browser, base, "gestor", errors);
      await openPix(gestor);
      assert.equal(await gestor.locator("#connect-pix .px-tab[aria-selected=true]").getAttribute("data-tab"), "exceptions");
      assert.equal(await kpi(gestor, "exceptions"), "4");
      assert((await gestor.locator("#connect-pix .px-sim").textContent()).includes("NÃO PAGÁVEL"));
      assert.equal(await gestor.locator("#connect-pix .px-exc[data-kind=partial_payment] form[data-action=accept_late]").count(), 0,
                   "parcial nunca oferece baixa");
      await shot(gestor, `pix-${name}-01-excecoes.png`);
      const before = await kpi(gestor, "received");
      await decide(gestor, "payment_outside_validity", "accept_late");
      assert.notEqual(await kpi(gestor, "received"), before, "baixa aceita soma ao recebido");
      await decide(gestor, "partial_payment", "refund_simulated");
      await decide(gestor, "additional_payment", "refund_simulated");
      await decide(gestor, "issue_uncertain", "reprocess");
      await gestor.locator("#connect-pix .px-empty").waitFor();
      assert.equal(await kpi(gestor, "exceptions"), "0");

      // Operacional prepara (valor vem do financeiro) e não pode aprovar a própria.
      const oper = await login(browser, base, "oper", errors);
      await openPix(oper);
      await oper.click("#connect-pix .px-tab[data-tab=new]");
      await oper.selectOption("#connect-pix .px-form select", "lab_fin_010");
      await oper.click("#connect-pix [data-act=prepare]");
      await status(oper, "aguarda aprovação");
      await oper.locator("#connect-pix .px-detail [data-status=awaiting_approval]").waitFor();
      assert.equal(await oper.locator("#connect-pix [data-act=approve]").count(), 0, "quem prepara não vê Aprovar");
      await oper.click("#connect-pix .px-tab[data-tab=workers]");
      assert.equal(await oper.locator("#connect-pix [data-act=run]").count(), 0, "workers só para admin");

      // Gestor confere e aprova a cobrança preparada por outra pessoa.
      await gestor.click("#connect-pix .px-tab[data-tab=charges]");
      await filter(gestor, "awaiting_approval");
      assert.equal(await gestor.locator("#connect-pix .px-item").count(), 2);
      await gestor.locator("#connect-pix .px-item").first().click();
      await gestor.locator("#connect-pix [data-act=approve]").click();
      await status(gestor, "fila de emissão");

      // Admin: laço pausado por padrão; um ciclo manual emite e processa o evento pendente.
      const adm = await login(browser, base, "admin", errors);
      await openPix(adm);
      await adm.click("#connect-pix .px-tab[data-tab=workers]");
      assert.equal(await adm.locator("#connect-pix .px-workers").getAttribute("data-paused"), "true");
      await adm.click("#connect-pix [data-act=run]");
      await status(adm, "Ciclo executado");
      await adm.waitForFunction(() => (document.querySelector("#connect-pix .px-workers")?.textContent || "").includes("Último resumo"));
      const summary = await adm.locator("#connect-pix .px-workers").textContent();
      assert(summary.includes("emissão: confirmed: 2") && summary.includes("eventos: paid: 1"), "emitiu 2 e processou o evento: " + summary);
      await shot(adm, `pix-${name}-02-workers.png`);
      await adm.click("#connect-pix [data-act=toggle]");
      await adm.locator('#connect-pix .px-workers[data-paused="false"]').waitFor();

      // QR de teste como imagem; larguras sem estouro.
      await filter(gestor, "active");
      await gestor.locator("#connect-pix .px-item").first().click();
      const qr = gestor.locator("#connect-pix .px-qr img");
      await qr.waitFor();
      assert((await qr.getAttribute("src")).startsWith("data:image/svg+xml"), "QR é imagem, não marcação");
      await shot(gestor, `pix-${name}-03-cobranca-ativa.png`);
      for (const width of [320, 1024]) {
        await gestor.setViewportSize({ width, height: 900 });
        await gestor.waitForTimeout(200);
        const over = await gestor.evaluate(() => {
          const s = document.getElementById("connect-pix"); return s.scrollWidth - s.clientWidth;
        });
        if (over > 1) {
          await gestor.screenshot({ path: path.join(shots, `pix-${name}-overflow-${width}.png`) });
          const culprits = await gestor.evaluate(() => {
            const sec = document.getElementById("connect-pix"), lim = sec.getBoundingClientRect().right + 1;
            return [...sec.querySelectorAll("*")].filter(e => e.getBoundingClientRect().right > lim)
              .slice(0, 6).map(e => e.tagName + "." + e.className + " w" + Math.round(e.getBoundingClientRect().width) + " r" + Math.round(e.getBoundingClientRect().right) + " lim" + Math.round(lim) + " parent:" + e.parentElement.className + " pw" + Math.round(e.parentElement.getBoundingClientRect().width) + " pov:" + getComputedStyle(e.parentElement).overflowX);
          });
          console.error("estouro:", JSON.stringify(culprits));
        }
        assert(over <= 1, `sem estouro horizontal em ${width}px (${over})`);
        await shot(gestor, `pix-${name}-04-${width}.png`);
      }
      assert.deepEqual(errors, [], "erros de JavaScript");
      console.log(`${name}: Pix — menu por papel, 4 exceções decididas (baixa só no exato), quatro olhos, ` +
                  "preparo sem digitação, aprovação por snapshot, workers admin/pausado/ciclo, QR imagem, 320/1024 PASS");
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
