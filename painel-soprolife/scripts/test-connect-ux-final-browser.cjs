#!/usr/bin/env node
/* CONNECT-UX-FINAL — jornada visual contra a demonstração unificada AO VIVO (dados sintéticos).
 *
 *   CONNECT_DEMO_URL=http://127.0.0.1:18766 CONNECT_DEMO_SENHA=$(cat <pasta>/senha-demo.txt) \
 *   PLAYWRIGHT_MODULE=/caminho/playwright node painel-soprolife/scripts/test-connect-ux-final-browser.cjs
 *
 * Chromium e Firefox, desktop (1440) e celular (390):
 *  - menu: Connect e Soprana no grupo "Atendimento"; Pix sob Financeiro; Saúde sob o Núcleo;
 *  - fila com nome (só confirmado) e prévia autorizada com autoria; sensível sem texto;
 *  - ações compatíveis com o estado; compositor dá lugar a "Assumir conversa";
 *  - telefone compartilhado: só a pergunta NEUTRA sai (texto livre bloqueado);
 *  - sem cadastro: buscar → vincular → agendar/remarcar pela agenda canônica;
 *  - celular: cabeçalhos mínimos, conversa ocupando a tela, sem estouro horizontal;
 *  - Soprana: ajuda por aba, lista OU artigo no celular.
 * Idempotente o bastante para rodar de novo na mesma demo (escolhe conversas ainda livres).
 */
"use strict";
const assert = require("assert");
const pw = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const BASE = (process.env.CONNECT_DEMO_URL || "http://127.0.0.1:18766").replace(/\/$/, "");
const SENHA = process.env.CONNECT_DEMO_SENHA;
if (!SENHA) { console.error("Defina CONNECT_DEMO_SENHA (senha-demo.txt da demo)."); process.exit(2); }

async function login(browser, who, viewport, mobile) {
  const ctx = await browser.newContext({ locale: "pt-BR", viewport, hasTouch: !!mobile, ignoreHTTPSErrors: true });
  const page = await ctx.newPage(); const errors = [];
  page.on("pageerror", e => errors.push("pageerror " + String(e).slice(0, 160)));
  page.on("console", m => { if (m.type() === "error" && !/40[1349]|Failed to load resource/.test(m.text())) errors.push(m.text().slice(0, 160)); });
  page.on("dialog", d => d.accept());
  await page.goto(BASE + "/painel-soprolife/");
  await page.locator("#loginForm").waitFor();
  await page.fill("#loginForm [name=email]", who + "@connect.local");
  await page.fill("#loginForm [name=password]", SENHA);
  await page.click("#loginForm button[type=submit]");
  await page.waitForFunction(() => document.body.dataset.authPublished === "true", null, { timeout: 30000 });
  await page.waitForFunction(() => { const b = document.querySelector('.nav-item[data-section="connect"]'); return b && !b.hidden; }, null, { timeout: 20000 });
  return { page, ctx, errors };
}
const go = (page, s) => page.evaluate(x => window.SoproBootGate.navegar(x), s);
async function openConv(page, hint) {
  const done = page.waitForResponse(r => r.url().includes("/connect/inbox/search"));
  await page.fill("#connect .cx-search", hint); await done;
  const item = page.locator("#connect .cx-item", { hasText: hint }).first();
  await item.waitFor(); await item.click();
  await page.locator("#connect .cx-pane-head").waitFor();
  await page.waitForTimeout(400);
}
async function assume(page) {
  const btn = page.locator("#connect [data-act=assign-cta]");
  if (await btn.count()) { await btn.click(); await page.locator("#connect .cx-pane-title span", { hasText: "com você" }).waitFor(); }
}
async function side(page) {
  if (!(await page.locator("#connect .cx-side").count())) await page.click("#connect [data-act=toggle-side]");
  await page.locator("#connect .cx-side").waitFor();
}
const noOverflow = page => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 2);

async function desktop(browser, name, used) {
  const { page, ctx, errors } = await login(browser, "operacional", { width: 1440, height: 900 });
  // Menu: Atendimento logo após o Painel Geral.
  const order = await page.$$eval("#lifePanelSoproLife .sidebar .nav-item:not([hidden])", e => e.map(x => x.dataset.section));
  assert.deepEqual(order.slice(0, 3), ["overview", "connect", "soprana"], "Connect e Soprana no menu principal");
  assert(order.indexOf("connect-pix") === order.indexOf("financeiro") + 1, "Pix logo abaixo do Financeiro");
  await go(page, "connect");
  await page.waitForSelector("#connect .cx-item");
  // Fila: nome só de cadastro confirmado; prévia com autoria; sensível sem texto.
  const names = await page.$$eval("#connect .cx-item-name", e => e.map(x => x.textContent));
  assert(names.some(n => /^Paciente Sintético 00[78]$/.test(n)), "nome de cadastro confirmado na fila");
  const urgent = page.locator("#connect .cx-item.is-urgent").first();
  assert.equal(await urgent.locator(".cx-item-preview.is-hidden").count(), 1, "mensagem sensível sem prévia");
  assert((await page.$$eval("#connect .cx-item-preview:not(.is-hidden)", e => e.length)) > 5, "prévias autorizadas");

  // Telefone compartilhado: ações por estado, pergunta neutra e texto livre bloqueado.
  await openConv(page, "9102");
  if (await page.locator("#connect [data-act=assign-cta]").count()) {
    assert.equal(await page.locator("#connect [data-act=resolve]").count(), 0, "encerrar só com a conversa");
    assert.equal(await page.locator("#connect [data-act=handoff]").count(), 0, "devolver só com a conversa");
    assert.equal(await page.locator("#connect .cx-compose textarea").count(), 0, "sem compositor antes de assumir");
  }
  await assume(page);
  await side(page);
  assert.equal(await page.locator("#connect .cx-pane-head [data-act=assign]").count(), 0, "assumida: sem Assumir");
  assert(await page.locator("#connect .cx-compose textarea").isDisabled(), "texto livre bloqueado no telefone compartilhado");
  const before = await page.locator("#connect .cx-out").count();
  await page.click("#connect [data-act=identity-question]");
  await page.waitForFunction(n => document.querySelectorAll("#connect .cx-out").length > n, before, { timeout: 15000 });
  const q = await page.locator("#connect .cx-out .cx-text").last().textContent();
  assert(/nome completo e a data de nascimento/.test(q) && !/Sintético|PES-/.test(q), "pergunta neutra, sem revelar dados");
  assert.equal(await page.locator("#connect .cx-out .cx-author").last().getAttribute("data-by"), "human");
  await page.screenshot({ path: `${OUT}/${name}-1440-pergunta-neutra.png` });

  // Sem cadastro: buscar → vincular → agendar pela agenda canônica.
  let hint = null;
  for (let i = 0; i < 30 && !hint; i++) {
    const h = "94" + String(i).padStart(2, "0");
    if (used.has(h)) continue;
    await openConv(page, h);
    await side(page);
    if (await page.locator("#connect .cx-people-search").count() || await page.locator("#connect [data-act=assign-cta]").count()) {
      await assume(page); await side(page);
      if (await page.locator("#connect .cx-people-search").count()) hint = h;
    }
    used.add(h);
  }
  assert(hint, "conversa sem cadastro disponível");
  await page.fill("#connect .cx-people-search input", "Sintético 006");
  await page.click("#connect .cx-people-search button");
  await page.locator("#connect [data-act=link]").first().click();
  await page.locator("#connect .cx-linked", { hasText: "Paciente Sintético 006" }).waitFor();
  await page.locator("#connect .cx-agenda[data-agenda=ready]").waitFor({ timeout: 15000 });
  const day = new Date(Date.now() + (5 + Math.floor(Math.random() * 40)) * 864e5).toISOString().slice(0, 10);
  await page.fill("#connect .cx-agenda-form input[type=date]", day);
  const [y, m, d] = day.split("-");
  await page.click("#connect [data-act=schedule]");
  await page.locator("#connect .cx-agenda-item", { hasText: `${d}/${m}/${y}` }).waitFor({ timeout: 15000 });
  assert.equal(await page.locator("#connect [data-act=schedule]").textContent(), "Remarcar");
  await page.screenshot({ path: `${OUT}/${name}-1440-vinculo-agenda.png` });
  assert(await noOverflow(page));
  await ctx.close();
  return errors;
}

async function mobile(browser, name) {
  const { page, ctx, errors } = await login(browser, "gestor", { width: 390, height: 844 }, true);
  await go(page, "connect");
  await page.waitForSelector("#connect .cx-item");
  assert(await page.locator("#lifePanelSoproLife .topbar").isHidden(), "celular: sem cabeçalho do painel no Connect");
  assert(await page.locator(".life-masthead .cc-header-actions").isHidden(), "celular: sem busca global no Connect");
  await page.locator("#connect .cx-item").first().click();
  await page.locator("#connect .cx-pane-head").waitFor();
  const r = await page.evaluate(() => {
    const t = document.querySelector("#connect .cx-thread").getBoundingClientRect();
    return { thread: t.height, ih: innerHeight };
  });
  assert(r.thread >= r.ih * 0.55, "celular: conversa ocupa a maior parte da tela " + JSON.stringify(r));
  assert(await noOverflow(page), "celular: sem estouro horizontal");
  await page.screenshot({ path: `${OUT}/${name}-390-conversa.png` });
  // Pix dentro do Financeiro; Saúde dentro do Núcleo (gestor).
  await go(page, "financeiro");
  await page.locator("#financeiro [data-go-section=connect-pix]").click();
  await page.locator("#connect-pix.active .cc-crumbs").waitFor();
  assert.equal(await page.locator(".nav-item[data-section=financeiro].is-parent-active").count(), 1);
  await go(page, "m15-nucleo");
  await page.locator("#m15Tabs [data-go-section=connect-saude]").click();
  await page.locator("#connect-saude.active .hl-card").first().waitFor({ timeout: 15000 });
  assert.equal(await page.locator(".nav-item[data-section=m15-nucleo].is-parent-active").count(), 1);
  assert(await noOverflow(page));
  // Soprana: ajuda por aba e lista OU artigo.
  await go(page, "soprana");
  await page.locator("#soprana .si-item").first().waitFor({ timeout: 15000 });
  assert((await page.locator("#soprana .si-tab-help").textContent()).length > 20, "ajuda da aba");
  await page.locator("#soprana .si-item").first().click();
  await page.locator("#soprana .si-detail").waitFor();
  assert(await page.locator("#soprana .si-col-list").isHidden(), "celular: artigo no lugar da lista");
  await page.click("#soprana [data-act=back-to-list]");
  await page.locator("#soprana .si-col-list").waitFor();
  assert(await noOverflow(page));
  await page.screenshot({ path: `${OUT}/${name}-390-soprana.png` });
  await ctx.close();
  return errors;
}

const OUT = process.env.CONNECT_SCREENSHOT_DIR || require("fs").mkdtempSync(require("path").join(require("os").tmpdir(), "connect-ux-final-"));
(async () => {
  const used = new Set();
  for (const name of ["chromium", "firefox"]) {
    const browser = await pw[name].launch();
    try {
      const errs = (await desktop(browser, name, used)).concat(await mobile(browser, name));
      assert.deepEqual(errs, [], name + " sem erro de script");
      console.log(`${name}: menu (Atendimento, Pix⊂Financeiro, Saúde⊂Núcleo), fila com nome+prévia autorizada, ações por estado, ` +
                  "pergunta neutra, busca→vínculo→agenda canônica, celular compacto, Soprana lista/artigo, 1440/390 PASS");
    } finally { await browser.close(); }
  }
  console.log("Capturas: " + OUT);
})().catch(e => { console.error("FALHOU:", e.message); process.exit(1); });
