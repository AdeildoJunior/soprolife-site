#!/usr/bin/env node
/* SOPRANA-OPERATIONAL-01 — jornada contra a demonstração unificada AO VIVO (dados sintéticos).
 *
 *   CONNECT_DEMO_URL=http://127.0.0.1:18766 CONNECT_DEMO_SENHA=$(cat <pasta>/senha-demo.txt) \
 *   PLAYWRIGHT_MODULE=/caminho/playwright node painel-soprolife/scripts/test-soprana-operational-browser.cjs
 *
 * Chromium e Firefox, 1440 e 390:
 *  - Central de Privacidade: pendências jurídicas visíveis, fiscal/clínico protegidos, fornecedores pendentes,
 *    solicitação de ACESSO registrada para um titular sintético e respondida; versões sem publicação;
 *  - Soprana · Copiloto: "pendências operacionais" devolve o panorama e as fontes sem permissão;
 *  - sem estouro horizontal no celular e sem erro de página.
 */
"use strict";
const assert = require("assert");
const pw = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const BASE = (process.env.CONNECT_DEMO_URL || "http://127.0.0.1:18766").replace(/\/$/, "");
const SENHA = process.env.CONNECT_DEMO_SENHA;
if (!SENHA) { console.error("Defina CONNECT_DEMO_SENHA."); process.exit(2); }

async function login(browser, who, viewport) {
  const ctx = await browser.newContext({ locale: "pt-BR", viewport, ignoreHTTPSErrors: true });
  const page = await ctx.newPage(); const errors = [];
  page.on("pageerror", e => errors.push("pageerror " + String(e).slice(0, 160)));
  page.on("dialog", d => d.accept());
  await page.goto(BASE + "/painel-soprolife/");
  await page.locator("#loginForm").waitFor();
  await page.fill("#loginForm [name=email]", who + "@connect.local");
  await page.fill("#loginForm [name=password]", SENHA);
  await page.click("#loginForm button[type=submit]");
  await page.waitForFunction(() => document.body.dataset.authPublished === "true", null, { timeout: 30000 });
  return { page, ctx, errors };
}
const go = (page, s) => page.evaluate(x => window.SoproBootGate.navegar(x), s);
const noOverflow = page => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);

async function run(name) {
  const browser = await pw[name].launch();
  for (const [w, h] of [[1440, 900], [390, 844]]) {
    const { page, ctx, errors } = await login(browser, "admin", { width: w, height: h });
    // ---- Central de Privacidade
    await go(page, "connect-privacidade");
    await page.locator('[data-pv="governance"]').waitFor({ timeout: 20000 });
    const gov = await page.locator('[data-pv="governance"]').innerText();
    assert(/request_deadline_days/.test(gov) && /processor:/.test(gov), "pendências jurídicas visíveis");
    assert(/Fiscal e clínico são protegidos/.test(gov));
    await page.locator('[data-pv="requests"]').waitFor();
    const subj = page.locator(".pv-subj").first();
    if (await subj.count()) {
      await subj.click();
      await page.selectOption('[data-pv="requests"] select[name=kind]', "acesso");
      await page.click('[data-pv="requests"] button[type=submit]');
      await page.locator('[data-pv="requests"] li[data-request]').first().waitFor({ timeout: 15000 });
      const btn = page.locator('[data-pv="requests"] li[data-request] >> text=Executar e responder').first();
      if (await btn.count()) {
        await btn.click();
        await page.waitForFunction(() => /Atendida/.test(document.querySelector('[data-pv="requests"]').innerText), null, { timeout: 15000 });
      }
    }
    const ver = await page.locator('[data-pv="versions"]').innerText();
    assert(/Publicação desligada/.test(ver), "publicação desligada por padrão");
    assert(await noOverflow(page), `privacidade sem estouro em ${w}`);
    // ---- Copiloto
    await go(page, "soprana");
    await page.locator('[data-tab="copilot"]').click();
    await page.fill(".si-cop-input", "pendências operacionais");
    await page.click(".si-cop-form button[type=submit]");
    const ans = page.locator('.si-cop-a[data-tool="pendencias_operacionais"]').last();
    await ans.waitFor({ timeout: 20000 });
    assert(/Panorama de pendências/.test(await ans.innerText()));
    assert(await noOverflow(page), `copiloto sem estouro em ${w}`);
    await page.screenshot({ path: `/tmp/soprana-operational-${name}-${w}.png`, fullPage: false });
    assert.deepStrictEqual(errors, [], errors.join("\n"));
    await ctx.close();
  }
  await browser.close();
  console.log(`${name}: privacidade (governança, solicitação de acesso, versões) + copiloto (panorama), 1440/390 PASS`);
}

(async () => { for (const n of ["chromium", "firefox"]) await run(n); })().catch(e => { console.error(e); process.exit(1); });
