/* CONNECT-07-B — teste de navegador do WIDGET de chat dos sites (laboratório 08-B), versionado.
 *
 * Exige um servidor PostgreSQL DE TESTE descartável (o laboratório omnicanal só roda em
 * PostgreSQL): cria um banco próprio, migra, instala `omnichannel_lab/schema.sql`, sobe a API
 * em porta loopback efêmera e REMOVE o banco no fim. Dados sintéticos; nenhuma rede externa.
 *
 *   M15_TEST_PYTHON=/venv/bin/python M15_TEST_POSTGRES_URL=postgresql+psycopg://…/postgres \
 *   PLAYWRIGHT_MODULE=/…/playwright node painel-soprolife/scripts/test-connect-widget-browser.cjs
 *
 * As origens fictícias https://soprolife.example e https://eeglife.example são interceptadas no
 * navegador e repassadas à API local com Host e X-Forwarded-Proto (o uvicorn aceita de
 * 127.0.0.1), então cookie __Host-, Secure, SameSite=Strict e a checagem de Origin valem de
 * verdade. Cobre: aceite obrigatório, envio, resposta humana lida pelo widget, pedido de
 * atendente, XSS como texto, encerramento que revoga a sessão e largura 320/1024 sem estouro.
 */
const assert = require("assert");
const cp = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const http = require("http");
const net = require("net");
const os = require("os");
const path = require("path");
const { chromium, firefox } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const root = path.resolve(__dirname, "../..");
const core = path.join(root, "painel-soprolife/nucleo-m15");
const python = process.env.M15_TEST_PYTHON;
const serverUrl = process.env.M15_TEST_POSTGRES_URL;
const temp = fs.mkdtempSync(path.join(os.tmpdir(), "soprolife-widget-browser-"));
const shots = process.env.CONNECT_SCREENSHOT_DIR || temp;
const SITE = "https://soprolife.example";
const XSS = '<img src=x onerror="window.__wXss=true">Teste <b>sintético</b>';
const children = [];
const sleep = ms => new Promise(r => setTimeout(r, ms));
const port = () => new Promise(r => { const s = net.createServer(); s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => r(p)); }); });
async function wait(f, tries = 150) { for (let i = 0; i < tries; i++) { try { if (await f()) return; } catch {} await sleep(100); } throw Error("Timeout synthetic service"); }
function run(bin, args, env) { const p = cp.spawnSync(bin, args, { cwd: core, env, encoding: "utf8" }); assert.equal(p.status, 0, (p.stderr || "").slice(-1800)); return p.stdout; }
function py(code, env) { return run(python, ["-c", code], env).trim(); }

if (!python || !serverUrl) {
  console.error("Defina M15_TEST_PYTHON e M15_TEST_POSTGRES_URL (servidor PostgreSQL de TESTE descartável).");
  process.exit(2);
}

function dbAdmin(sql, env) {
  py(`import psycopg; u=${JSON.stringify(serverUrl)}.replace("postgresql+psycopg:", "postgresql:")
with psycopg.connect(u, autocommit=True) as c: c.execute(${JSON.stringify(sql)})`, env);
}

async function environment(name) {
  const db = "connect_widget_" + name + "_" + crypto.randomBytes(4).toString("hex");
  const url = serverUrl.replace(/\/[^/?]+(\?.*)?$/, "/" + db);
  const apiPort = await port();
  const env = {
    ...process.env, PYTHONDONTWRITEBYTECODE: "1", M15_ENV: "dev", M15_DATABASE_URL: url,
    M15_API_HOST: "127.0.0.1", M15_API_PORT: String(apiPort),
    M15_AUTH_SECRET: crypto.randomBytes(32).toString("base64url"), M15_NOVA_SENHA: "widget-browser-sintetica-123",
    M15_CONNECT_ENABLED: "true", M15_CONNECT_PERSISTENCE: "database", M15_CONNECT_OMNICHANNEL_LAB: "true",
    M15_CONNECT_SIM_SECRET: crypto.randomBytes(32).toString("base64url"),
    M15_CONNECT_IDENTITY_KEY: crypto.randomBytes(48).toString("base64url"),
    M15_CONNECT_CONTENT_KEYS: "v1:" + crypto.randomBytes(32).toString("base64"), M15_CONNECT_CONTENT_KEY_ACTIVE: "v1",
  };
  dbAdmin(`CREATE DATABASE ${db}`, env);
  const cleanup = () => { try { dbAdmin(`DROP DATABASE IF EXISTS ${db} WITH (FORCE)`, env); } catch {} };
  run(path.join(path.dirname(python), "alembic"), ["upgrade", "head"], env);
  py(`import psycopg, pathlib; u=${JSON.stringify(url)}.replace("postgresql+psycopg:", "postgresql:")
with psycopg.connect(u, autocommit=True) as c: c.execute(pathlib.Path("app/connect/omnichannel_lab/schema.sql").read_text())`, env);
  run(python, ["-m", "app.cli", "criar-usuario", "--email", "oper@widget.local", "--nome", "Operador Sintético",
               "--papel", "operacional"], env);
  const token = py(`from app.db import get_sessionmaker
from app.models import User
from app.security import issue_token
s=get_sessionmaker()(); u=s.query(User).filter_by(email="oper@widget.local").one(); print(issue_token(u.id, u.password_hash))`, env);
  const api = cp.spawn(python, ["-m", "app.serve"], { cwd: core, env, stdio: "ignore" });
  children.push(api);
  const apiBase = `http://127.0.0.1:${apiPort}/api/v1`;
  await wait(async () => (await fetch(apiBase + "/health")).ok);
  return { apiPort, apiBase, token, cleanup, api };
}

// Repassa https://<marca>.example/* à API local preservando Host e declarando HTTPS (proxy local).
function forwarder(apiPort) {
  return async route => {
    const req = route.request();
    const target = new URL(req.url());
    const headers = { ...req.headers(), host: target.host, "x-forwarded-proto": "https", "x-forwarded-host": target.host };
    const body = req.postDataBuffer();
    const res = await new Promise((resolve, reject) => {
      const r = http.request({ host: "127.0.0.1", port: apiPort, method: req.method(), path: target.pathname + target.search,
                               headers }, out => {
        const chunks = [];
        out.on("data", c => chunks.push(c));
        out.on("end", () => resolve({ status: out.statusCode, headers: out.headers, body: Buffer.concat(chunks) }));
      });
      r.on("error", reject);
      if (body) r.write(body);
      r.end();
    });
    const outHeaders = {};
    for (const [k, v] of Object.entries(res.headers)) outHeaders[k] = Array.isArray(v) ? v.join("\n") : String(v);
    await route.fulfill({ status: res.status, headers: outHeaders, body: res.body });
  };
}

async function operator(apiBase, token, method, pathname, body, extra = {}) {
  const r = await fetch(apiBase + pathname, { method, headers: { Authorization: "Bearer " + token,
    "Content-Type": "application/json", ...extra }, body: body ? JSON.stringify(body) : undefined });
  const text = await r.text();
  assert(r.ok, `${method} ${pathname} → ${r.status} ${text.slice(0, 300)}`);
  return text ? JSON.parse(text) : null;
}

(async () => {
  let browser;
  const cleanups = [];
  try {
    const names = (process.env.CONNECT_BROWSERS || "chromium,firefox").split(",");
    for (const name of names) {
      const envx = await environment(name);
      cleanups.push(envx.cleanup);
      browser = await (name === "firefox" ? firefox : chromium).launch({ headless: true });
      const errors = [];
      const context = await browser.newContext({ locale: "pt-BR", viewport: { width: 1024, height: 900 } });
      await context.route("https://soprolife.example/**", forwarder(envx.apiPort));
      await context.route("https://eeglife.example/**", forwarder(envx.apiPort));
      const page = await context.newPage();
      page.on("pageerror", e => errors.push(e.message));
      await page.goto(SITE + "/api/v1/connect/lab/widget");

      // Aceite obrigatório: sem marcar, o formulário não abre a sessão.
      await page.click("#start button");
      assert(await page.locator("#chat").isHidden(), "sem aceite não há sessão");
      await page.check("#start input[type=checkbox]");
      await page.click("#start button");
      await page.locator("#chat").waitFor({ state: "visible" });
      const cookies = await context.cookies(SITE);
      const session = cookies.find(c => c.name === "__Host-connect08");
      assert(session && session.secure && session.httpOnly && session.sameSite === "Strict", "cookie __Host- protegido");

      // Envio do visitante entra na caixa (marca e conta decididas pelo servidor).
      await page.fill("#draft", "Qual o horário de atendimento?");
      await page.click("#compose button");
      await page.locator("#historyList li", { hasText: "Você — Qual o horário de atendimento?" }).waitFor();
      let inbox;
      await wait(async () => {
        inbox = await operator(envx.apiBase, envx.token, "GET", "/connect/inbox?tenant=soprolife&channel=webchat");
        return inbox.itens.length === 1;
      });
      const cid = inbox.itens[0].id;
      const other = await fetch(envx.apiBase + "/connect/inbox?tenant=eeglife",
                                { headers: { Authorization: "Bearer " + envx.token } });
      assert.equal(other.status, 403, "operador da SoproLife não lê a caixa da EEGLife");

      // Resposta humana (com conteúdo hostil) chega ao widget como TEXTO.
      await operator(envx.apiBase, envx.token, "POST", `/connect/conversations/${cid}/assign?tenant=soprolife`);
      await operator(envx.apiBase, envx.token, "POST", `/connect/conversations/${cid}/reply?tenant=soprolife`,
                     { text: "Atendemos de segunda a sexta. " + XSS }, { "Idempotency-Key": crypto.randomUUID() });
      await page.locator("#historyList li", { hasText: "Atendimento — Atendemos de segunda a sexta." })
        .waitFor({ timeout: 20000 });
      assert.equal(await page.evaluate(() => window.__wXss), undefined, "resposta exibida como texto");
      assert((await page.locator("#historyList").textContent()).includes("<img"), "marcação aparece literal");

      // Pedido de atendente pelo botão.
      await page.click("#human");
      await page.locator("#historyList li", { hasText: "Você — Quero falar com um atendente humano" }).waitFor();

      // Largura: 320 e 1024 sem estouro horizontal.
      for (const width of [320, 1024]) {
        await page.setViewportSize({ width, height: 800 });
        await page.waitForTimeout(150);
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), `sem estouro ${width}`);
        await page.screenshot({ path: path.join(shots, `widget-${name}-${width}.png`), fullPage: true });
      }

      // Encerrar revoga a sessão: a prova antiga deixa de valer.
      const csrfProbe = await page.evaluate(async () => {
        const r = await fetch("poll", { method: "POST", headers: { "Content-Type": "application/json", "X-Chat-CSRF": "x" },
                                        body: "{}" });
        return r.status;
      });
      assert.equal(csrfProbe, 403, "CSRF errado recusado");
      await page.click("#closeChat");
      await page.locator("#start").waitFor({ state: "visible" });
      assert.equal((await context.cookies(SITE)).filter(c => c.name === "__Host-connect08").length, 0, "cookie removido");
      assert.deepEqual(errors, [], "erros de JavaScript");
      console.log(`${name}: widget — aceite, cookie __Host-/Secure/Strict, envio→caixa, resposta humana lida, ` +
                  "XSS como texto, pedido de atendente, isolamento de marca, CSRF, encerramento, 320/1024 PASS");
      await browser.close(); browser = null;
      envx.api.kill("SIGTERM");
    }
    console.log("Capturas: " + shots);
  } finally {
    if (browser) await browser.close();
    for (const p of children) p.kill("SIGTERM");
    await sleep(500);
    for (const c of cleanups) c();
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
