/* PILOT-FINAL-01 — teste de navegador das telas novas, contra a DEMO UNIFICADA no ar (sintética).
 *
 *   CONNECT_DEMO_URL=http://127.0.0.1:18766/painel-soprolife/ CONNECT_DEMO_SENHA=$(cat <pasta>/senha-demo.txt) \
 *   PLAYWRIGHT_MODULE=/…/playwright node painel-soprolife/scripts/test-connect-pilot-final-browser.cjs
 *
 * Cobre: Saúde operacional › Integrações (6 cartões, sem segredo; pausa/retomada da IA pelo admin);
 * Privacidade › formulário de governança (salva RASCUNHO, que não vale até a aprovação humana);
 * widget de teste do chat do site (sessão, envio, origem própria), em 390/1440 sem estouro;
 * Chromium e Firefox; nenhum erro de JavaScript.
 */
const assert = require("assert");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { chromium, firefox } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const BASE = process.env.CONNECT_DEMO_URL || "http://127.0.0.1:18766/painel-soprolife/";
const SENHA = process.env.CONNECT_DEMO_SENHA;
const shots = process.env.CONNECT_SCREENSHOT_DIR || fs.mkdtempSync(path.join(os.tmpdir(), "pilot-final-browser-"));
if (!SENHA) { console.error("Defina CONNECT_DEMO_SENHA (senha da demo no ar)."); process.exit(2); }

async function login(browser, who, errors, viewport) {
  const page = await (await browser.newContext({ locale: "pt-BR", viewport })).newPage();
  page.on("pageerror", e => errors.push(who + ": " + e.message));
  await page.goto(BASE);
  await page.locator("#loginForm").waitFor();
  await page.fill("#loginForm [name=email]", `${who}@connect.local`);
  await page.fill("#loginForm [name=password]", SENHA);
  await page.click("#loginForm button[type=submit]");
  await page.waitForFunction(() => document.body.dataset.authPublished === "true", null, { timeout: 30000 });
  return page;
}
async function go(page, section) {
  await page.waitForFunction(s => { const b = document.querySelector(".nav-item[data-section=" + s + "]"); return b && !b.hidden; },
                             section, { timeout: 15000 });
  await page.evaluate(s => window.SoproBootGate.navegar(s), section);
}
const overflow = page => page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1);

(async () => {
  for (const [name, type] of [["chromium", chromium], ["firefox", firefox]]) {
    const browser = await type.launch();
    const errors = [];
    try {
      for (const width of [1440, 390]) {
        const vp = { width, height: 900 };
        const admin = await login(browser, "admin", errors, vp);
        await go(admin, "connect-saude");
        await admin.evaluate(() => window.SoproConnectHealth && window.SoproConnectHealth.render());
        await admin.locator("#connect-saude [data-hl=integrations] li[data-integ]").first().waitFor({ timeout: 20000 });
        const ids = await admin.$$eval("#connect-saude [data-integ]", els => els.map(e => e.dataset.integ));
        assert.deepStrictEqual(ids.sort(), ["anthropic", "instagram", "pix", "webchat", "webhooks", "whatsapp"]);
        const txt = await admin.locator("#connect-saude [data-hl=integrations]").innerText();
        assert(!/sk-|secret|token=/i.test(txt), "sem segredo na tela");
        await admin.click("#connect-saude [data-integ-pause=anthropic]");
        await admin.locator('#connect-saude li[data-integ=anthropic][data-state=pausado]').waitFor({ timeout: 15000 });
        await admin.screenshot({ path: path.join(shots, `${name}-${width}-integracoes.png`), fullPage: true });
        await admin.click("#connect-saude [data-integ-pause=anthropic]");
        await admin.locator('#connect-saude li[data-integ=anthropic]:not([data-state=pausado])').waitFor({ timeout: 15000 });
        assert(!(await overflow(admin)), `${name} ${width}: saúde sem estouro`);

        await go(admin, "connect-privacidade");
        await admin.locator("#privacyRoot [data-pv=governance-form]").waitFor({ timeout: 20000 });
        await admin.fill('#privacyRoot [name="controller.name"]', "Controlador Fictício " + name + width);
        await admin.click("#privacyRoot [data-pv=governance-form] button[type=submit]");
        await admin.locator("#privacyRoot [data-pv=governance-approve]").waitFor({ timeout: 15000 });
        const pend = await admin.locator("#privacyRoot [data-pv=governance] .pv-pend").innerText();
        assert(pend.includes("controller:name") || pend.includes("pendentes"), "rascunho não vale");
        await admin.screenshot({ path: path.join(shots, `${name}-${width}-governanca.png`), fullPage: true });
        assert(!(await overflow(admin)), `${name} ${width}: privacidade sem estouro`);

        // Arquivo estático do painel exige sessão (gate M25.23): o widget de teste abre na sessão
        // já autenticada; as chamadas do widget saem SEM cookie (credentials: "omit").
        const w = await admin.context().newPage();
        w.on("pageerror", e => errors.push("widget: " + e.message));
        await w.goto(new URL("connect-chat-demo.html", BASE).href);
        await w.fill("#cwText", "Vocês atendem sábado? (" + name + width + ")");
        await w.click("#cwForm button");
        await w.locator(".cw-me").waitFor({ timeout: 15000 });
        assert.strictEqual(await w.locator("#cwStatus").innerText(), "");
        await w.screenshot({ path: path.join(shots, `${name}-${width}-widget.png`), fullPage: true });
        assert(!(await overflow(w)), `${name} ${width}: widget sem estouro`);
      }
      assert.deepStrictEqual(errors, []);
      console.log(`ok ${name}`);
    } finally {
      await browser.close();
    }
  }
  console.log("capturas em", shots);
})().catch(e => { console.error(e); process.exit(1); });
