/* CONNECT-INTEGRATION-02/03 — capturas da demonstração unificada (dados sintéticos).
 *
 *   PLAYWRIGHT_MODULE=/…/playwright node painel-soprolife/scripts/connect-unified-demo-shots.cjs \
 *     http://127.0.0.1:18766/painel-soprolife/ /pasta/de/saida
 *
 * Exige a demo de connect-unified-demo.sh rodando. Só leitura e cliques de
 * navegação/consulta; nenhuma resposta é enviada.
 */
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const fs = require("fs");
const path = require("path");
const assert = require("assert");

const base = process.argv[2];
const out = process.argv[3];
const SENHA = process.env.CONNECT_DEMO_SENHA;   // RC-02: senha aleatória da execução (senha-demo.txt)
if (!SENHA) { console.error("Defina CONNECT_DEMO_SENHA com o conteúdo de senha-demo.txt da demo."); process.exit(2); }

async function login(browser, who) {
  const page = await (await browser.newContext({ locale: "pt-BR", viewport: { width: 1440, height: 950 } })).newPage();
  await page.goto(base);
  await page.locator("#loginForm").waitFor();
  await page.fill("#loginForm [name=email]", `${who}@connect.local`);
  await page.fill("#loginForm [name=password]", SENHA);
  await page.click("#loginForm button[type=submit]");
  await page.waitForFunction(() => document.body.dataset.authPublished === "true", null, { timeout: 30000 });
  return page;
}
const shot = (page, name) => page.screenshot({ path: path.join(out, name) });

(async () => {
  fs.mkdirSync(out, { recursive: true });
  const browser = await chromium.launch({ headless: true });
  try {
    const op = await login(browser, "operacional");
    await op.locator(".nav-item[data-section=connect]").waitFor({ state: "visible", timeout: 15000 });
    await op.evaluate(() => window.SoproBootGate.navegar("connect"));
    await op.locator("#connect .cx-item").first().waitFor();
    await shot(op, "01-caixa-unificada-todos-canais.png");
    const filter = op.locator('#connect select:has(option[value="soprolife|instagram"])');
    await filter.selectOption("soprolife|instagram");
    await op.waitForTimeout(600);
    await op.locator("#connect .cx-item").first().click();
    await op.locator("#connect .cx-draft-assisted").first().waitFor({ timeout: 15000 });
    await shot(op, "02-direct-crm-confirmado-rascunho-assistido.png");
    await filter.selectOption("soprolife|webchat");
    await op.waitForTimeout(600);
    await op.locator("#connect .cx-item").first().click();
    await op.waitForTimeout(800);
    await shot(op, "03-chat-do-site.png");
    await op.evaluate(() => window.SoproBootGate.navegar("leads"));
    await op.waitForTimeout(1500);
    await shot(op, "04-leads-agenda-canonicos.png");

    const g = await login(browser, "gestor");
    await g.locator(".nav-item[data-section=soprana]").waitFor({ state: "visible", timeout: 15000 });
    await g.evaluate(() => window.SoproBootGate.navegar("soprana"));
    await g.locator("#soprana .si-kpis .si-kpi").first().waitFor();
    await g.click("#soprana .si-tab[data-tab=lab]");
    await g.selectOption("#soprana .si-lab-provider", "llm");
    await g.fill("#soprana .si-lab-q", "Quanto custa a espirometria em clínica?");
    await g.click("#soprana [data-act=lab-run]");
    await g.locator("#soprana .si-result [data-llm-mode]").waitFor();
    await shot(g, "05-laboratorio-redacao-assistida.png");
    await g.click("#soprana .si-tab[data-tab=learning]");
    await g.locator("#soprana .si-llm-usage").waitFor();
    await g.locator("#soprana .si-llm-usage").scrollIntoViewIfNeeded();
    await shot(g, "06-consumo-llm-e-aprendizado.png");
    // CONNECT-INTEGRATION-03 — Pix de laboratório (só leitura: exceções, cobrança ativa, workers).
    await g.evaluate(() => window.SoproBootGate.navegar("connect-pix"));
    await g.locator("#connect-pix .px-exc").first().waitFor({ timeout: 15000 });
    await g.evaluate(() => window.scrollTo(0, 0));
    await shot(g, "07-pix-excecoes.png");
    await g.click("#connect-pix .px-tab[data-tab=charges]");
    await g.click("#connect-pix .px-chip[data-filter=active]");
    await g.locator("#connect-pix .px-chip.is-on[data-filter=active]").waitFor();
    // INTEGRATION-04 — a ativa SEM pagamento no PSP (lab_fin_003). A lab_fin_009 já tem pagamento
    // aguardando processamento: a SECURITY-02 esconde o QR dela (correto), então não serve aqui.
    await g.locator("#connect-pix .px-item", { hasText: "lab_fin_003" }).click();
    await g.locator("#connect-pix .px-qr img").waitFor();
    await shot(g, "08-pix-cobranca-ativa-qr-teste.png");
    // CONNECT-RC-02 — saúde operacional: estado real e um ensaio de alerta SIMULADO.
    await g.evaluate(() => window.SoproBootGate.navegar("connect-saude"));
    await g.evaluate(() => window.SoproConnectHealth.render());
    await g.locator("#connect-saude .hl-card[data-card=channels]").waitFor({ timeout: 15000 });
    await g.evaluate(() => window.scrollTo(0, 0));
    await shot(g, "10-saude-operacional.png");
    await g.selectOption("#connect-saude .hl-scenario", "canal_pausado");
    await g.click("#connect-saude .hl-run");
    await g.locator("#connect-saude .hl-sim .hl-alert[data-code=channel_paused]").waitFor();
    await g.locator("#connect-saude .hl-sim").scrollIntoViewIfNeeded();
    await shot(g, "11-ensaio-alerta-simulado.png");
    const a = await login(browser, "admin");
    await a.locator(".nav-item[data-section=connect-pix]").waitFor({ state: "visible", timeout: 15000 });
    await a.evaluate(() => window.SoproBootGate.navegar("connect-pix"));
    await a.locator("#connect-pix .px-kpis").waitFor();
    await a.click("#connect-pix .px-tab[data-tab=workers]");
    await a.locator("#connect-pix .px-workers").waitFor();
    await shot(a, "09-pix-workers-pausados.png");
    console.log("Capturas: " + out);
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
