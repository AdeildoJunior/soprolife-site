/* CONNECT-05-A — Soprana Intelligence em Chromium e Firefox reais.
 *
 * Arnês igual ao do Connect: SQLite descartável + API + proxy em portas
 * loopback efêmeras, chaves aleatórias, SOMENTE textos sintéticos (seed
 * `soprana_seed_sintetico.py`). Processamento local; nenhuma rede externa.
 *
 * Cobre: menu e portão, KPIs, categorias, busca, detalhe com versões e
 * histórico, criação de rascunho (gestor), guarda de preço/horário na tela,
 * quatro olhos (autor não aprova), aprovação e publicação (admin),
 * laboratório (resposta literal + fontes; urgência 192 vence; fonte canônica
 * viva na EEGLife), persona (limites fixos), retornos (outra pessoa revisa),
 * fontes/provedores (LLM externo desligado), papel leitura sem menu, XSS
 * exibido literalmente, nada no armazenamento do navegador e 1440/800/390.
 *
 *   M15_TEST_PYTHON=/venv/bin/python PLAYWRIGHT_MODULE=/…/playwright \
 *   [CONNECT_SCREENSHOT_DIR=/pasta] [CONNECT_BROWSERS=chromium,firefox] node painel-soprolife/scripts/test-soprana-intelligence-browser.cjs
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
const temp = fs.mkdtempSync(path.join(os.tmpdir(), "soprolife-soprana-browser-"));
const shots = process.env.CONNECT_SCREENSHOT_DIR || temp;
const SENHA = "soprana-browser-sintetica-123";
const XSS = '<img src=x onerror="window.__siXss=true">Texto <b>negrito</b> sintético';
const children = [];
const sleep = ms => new Promise(r => setTimeout(r, ms));
const port = () => new Promise(r => { const s = net.createServer(); s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => r(p)); }); });
async function wait(f, tries = 150) { for (let i = 0; i < tries; i++) { try { if (await f()) return; } catch {} await sleep(100); } throw Error("Timeout synthetic service"); }
function run(bin, args, env) { const p = cp.spawnSync(bin, args, { cwd: core, env, encoding: "utf8" }); assert.equal(p.status, 0, (p.stderr || "").slice(-1800)); return p.stdout; }

async function environment(name) {
  const dir = fs.mkdtempSync(path.join(temp, name + "-"));
  const apiPort = await port(), panelPort = await port();
  const env = {
    ...process.env, PYTHONDONTWRITEBYTECODE: "1", M15_ENV: "dev",
    M15_DATABASE_URL: "sqlite:///" + path.join(dir, "test.db"), M15_API_HOST: "127.0.0.1", M15_API_PORT: String(apiPort),
    M15_AUTH_SECRET: crypto.randomBytes(32).toString("base64url"), M15_SESSION_COOKIE_PATH: "/painel-soprolife",
    M15_NOVA_SENHA: SENHA, M15_CONNECT_ENABLED: "true",
    M15_CONNECT_SIM_SECRET: crypto.randomBytes(24).toString("base64url"),
    M15_CONNECT_IDENTITY_KEY: crypto.randomBytes(48).toString("base64url"),
    M15_CONNECT_CONTENT_KEYS: "v1:" + crypto.randomBytes(32).toString("base64"), M15_CONNECT_CONTENT_KEY_ACTIVE: "v1",
    // CONNECT-05-B — rascunhos do atendimento a partir da base PUBLICADA.
    M15_CONNECT_SOPRANA_KB_SOURCE: "published", M15_CONNECT_SOPRANA_LLM_PROVIDER: "mock",
  };
  run(path.join(path.dirname(python), "alembic"), ["upgrade", "head"], env);
  for (const [email, papel] of [["gestor", "gestor"], ["admin", "admin"], ["oper", "operacional"], ["leitura", "leitura"]]) {
    run(python, ["-m", "app.cli", "criar-usuario", "--email", `${email}@soprana.local`, "--nome", `Sintético ${email}`, "--papel", papel], env);
  }
  // Médico sintético com acesso operacional (a central exige o shell administrativo).
  run(python, ["-m", "app.cli", "criar-usuario", "--email", "medico@soprana.local", "--nome", "Médico Sintético", "--papel", "medico"], env);
  // CONNECT-05-C — médico SEM papel administrativo: usa só a revisão médica no shell clínico.
  run(python, ["-m", "app.cli", "criar-usuario", "--email", "medicoclin@soprana.local", "--nome", "Médica Clínica Sintética", "--papel", "medico"], env);
  run(python, ["-c", "from app.db import get_sessionmaker\nfrom app.models import User\nfrom app.security import get_role\n" +
    "s=get_sessionmaker()()\nu=s.query(User).filter_by(email='medico@soprana.local').one()\nu.roles.append(get_role(s,'operacional'))\ns.commit()"], env);
  assert.match(run(python, ["scripts/soprana_seed_sintetico.py", "--autor", "gestor@soprana.local", "--aprovador", "admin@soprana.local",
                            "--medico", "medico@soprana.local"], env), /"artigos_publicados": 12.*"fatos": 5/);
  assert.match(run(python, ["scripts/connect_seed_sintetico.py"], env), /"conversas_processadas": 42/);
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
  const ctx = await browser.newContext({ locale: "pt-BR", viewport });
  const page = await ctx.newPage();
  page.on("pageerror", e => errors.push(who + ": " + e.message));
  await page.goto(base);
  await page.locator("#loginForm").waitFor();
  await page.fill("#loginForm [name=email]", `${who}@soprana.local`);
  await page.fill("#loginForm [name=password]", SENHA);
  await page.click("#loginForm button[type=submit]");
  await page.waitForFunction(() => document.body.dataset.authPublished === "true", null, { timeout: 30000 });
  return page;
}
async function openSoprana(page) {
  await page.waitForFunction(() => {
    const b = document.querySelector('.nav-item[data-section=soprana]'); return b && !b.hidden; }, null, { timeout: 15000 });
  await page.evaluate(() => window.SoproBootGate.navegar("soprana"));
  await page.locator("#soprana .si-kpis .si-kpi").first().waitFor({ timeout: 15000 });
}
async function shot2(page, file) { await page.screenshot({ path: path.join(shots, file) }); }
// Captura da JANELA com a seção rolada como o painel rola (scroll-margin sob a barra fixa).
async function shot(page, file) {
  await page.evaluate(() => { window.scrollTo(0, 0); window.SoproSoprana.reveal(); });
  await page.waitForTimeout(120);
  await page.screenshot({ path: path.join(shots, file) });
}
const tab = (page, t) => page.click(`#soprana .si-tab[data-tab=${t}]`);
async function status(page, text) {
  await page.waitForFunction(t => (document.querySelector("#soprana .si-status")?.textContent || "").includes(t), text, { timeout: 10000 });
}
async function ask(page, q) {
  await tab(page, "lab");
  await page.fill("#soprana .si-lab-q", q);
  const done = page.waitForResponse(r => r.url().includes("/connect/soprana/lab"));
  await page.click("#soprana [data-act=lab-run]");
  await done;
  await page.locator("#soprana .si-result").waitFor();
  return page.locator("#soprana .si-result").getAttribute("data-decision");
}

(async () => {
  let browser;
  try {
    const names = (process.env.CONNECT_BROWSERS || "chromium,firefox").split(",");
    for (const name of names) {
      const { base } = await environment(name);
      browser = await (name === "firefox" ? firefox : chromium).launch({ headless: true });
      const errors = [];

      // Gestor: visão geral, categorias, busca, detalhe.
      const gestor = await login(browser, base, "gestor", errors);
      await openSoprana(gestor);
      assert.equal(await gestor.locator('#soprana [data-kpi=published] strong').textContent(), "10");   // só SoproLife (EEGLife isolada)
      assert.equal(await gestor.locator('#soprana [data-kpi=pending] strong').textContent(), "1");
      await gestor.click('#soprana .si-chip[data-cat=precos]');
      await gestor.waitForFunction(() => document.querySelectorAll("#soprana .si-item").length === 1);
      await gestor.click('#soprana .si-chip[data-cat=all]');
      await gestor.waitForFunction(() => document.querySelectorAll("#soprana .si-item").length > 1);   // "Todas" carregou
      await gestor.fill("#soprana .si-search", "teleconsulta");
      await gestor.waitForFunction(() => document.querySelectorAll("#soprana .si-item").length === 1);
      await gestor.click("#soprana .si-item[data-article=teleconsulta]");
      await gestor.locator("#soprana .si-version[data-version='1'] .si-badge[data-state=published]").waitFor();
      await gestor.locator("#soprana .si-history").waitFor();
      await gestor.fill("#soprana .si-search", "");
      await shot(gestor, `soprana-${name}-1440-conhecimento.png`);

      // Novo artigo: guarda de preço na tela, depois rascunho válido; autor não aprova.
      await gestor.click("#soprana [data-act=new-article]");
      await gestor.selectOption("#soprana .si-form select[name=category]", "faq");
      await gestor.fill("#soprana .si-form input[name=slug]", "estacionamento");
      await gestor.fill("#soprana .si-form input[name=title]", "Estacionamento");
      await gestor.fill("#soprana .si-form textarea[name=body]", "O estacionamento custa R$ 15,00 por hora na unidade.");
      await gestor.fill("#soprana .si-form input[name=source]", "Texto sintético de teste");
      await gestor.fill("#soprana .si-form input[name=keywords]", "estacionamento, carro");
      await gestor.click("#soprana [data-act=save-article]");
      await status(gestor, "não pode afirmar preço");
      await gestor.fill("#soprana .si-form textarea[name=body]", XSS + " Há opções de estacionamento perto da unidade; a equipe confirma.");
      await gestor.click("#soprana [data-act=save-article]");
      await status(gestor, "Outra pessoa precisa aprovar");
      await gestor.locator("#soprana .si-version .si-badge[data-state=draft]").waitFor();
      assert(await gestor.locator("#soprana [data-act=approve]").isDisabled(), "autor não aprova o próprio rascunho");
      assert.equal(await gestor.locator("#soprana .si-version .si-text").first().textContent(),
        XSS + " Há opções de estacionamento perto da unidade; a equipe confirma.", "texto hostil exibido literalmente");
      assert.equal(await gestor.evaluate(() => window.__siXss), undefined);
      await shot(gestor, `soprana-${name}-1440-rascunho.png`);
      // Retorno registrado pelo gestor (o admin revisa depois).
      await tab(gestor, "feedback");
      await gestor.selectOption("#soprana .si-fb select >> nth=0", "missing_answer");
      await gestor.fill("#soprana .si-fb textarea", "Falta um texto sobre acessibilidade para cadeirantes.");
      await gestor.click("#soprana [data-act=feedback-save]");
      await status(gestor, "Retorno registrado");
      assert.equal(await gestor.locator("#soprana [data-act=feedback-accept]").count(), 0, "quem criou não revisa");
      await gestor.context().close();

      // Admin: aprova e publica; revisa o retorno; vê persona e provedores; EEGLife com fonte canônica.
      const admin = await login(browser, base, "admin", errors);
      await openSoprana(admin);
      await admin.fill("#soprana .si-search", "estacionamento");
      await admin.waitForFunction(() => document.querySelectorAll("#soprana .si-item").length === 1);
      await admin.click("#soprana .si-item[data-article=estacionamento]");
      // CONNECT-05-C — FAQ é orientação livre: admin/gestor NÃO aprova, mesmo sem termo clínico.
      await admin.click("#soprana [data-act=approve]");
      await status(admin, "exige médico");
      await tab(admin, "feedback");
      await admin.click("#soprana [data-act=feedback-accept]");
      await status(admin, "Retorno aceito");
      await tab(admin, "persona");
      assert.equal(await admin.locator("#soprana .si-limits li.is-locked").count(), 6, "limites obrigatórios fixos");
      await shot(admin, `soprana-${name}-1440-persona.png`);
      await tab(admin, "sources");
      await admin.locator('#soprana .si-providers li[data-provider=llm_externo].is-off').waitFor();
      await admin.selectOption("#soprana .si-brand", "eeglife");
      await admin.locator("#soprana .si-kpis .si-kpi").first().waitFor();
      await tab(admin, "sources");
      assert((await admin.locator("#soprana .si-source li").count()) >= 3, "fatos do catálogo canônico de EEG");
      assert.equal(await ask(admin, "quais tipos de eeg vocês fazem?"), "answer");
      await admin.locator("#soprana .si-canon").waitFor();
      await shot(admin, `soprana-${name}-1440-eeglife-canonico.png`);
      await admin.context().close();
      const med0 = await login(browser, base, "medico", errors);
      await openSoprana(med0);
      await med0.fill("#soprana .si-search", "estacionamento");
      await med0.waitForFunction(() => document.querySelectorAll("#soprana .si-item").length === 1);
      await med0.click("#soprana .si-item[data-article=estacionamento]");
      await med0.click("#soprana [data-act=approve]");
      await status(med0, "Versão aprovada");
      await med0.context().close();
      const admin2 = await login(browser, base, "admin", errors);
      await openSoprana(admin2);
      await admin2.fill("#soprana .si-search", "estacionamento");
      await admin2.waitForFunction(() => document.querySelectorAll("#soprana .si-item").length === 1);
      await admin2.click("#soprana .si-item[data-article=estacionamento]");
      await admin2.click("#soprana [data-act=publish]");
      await status(admin2, "Versão publicada");
      await admin2.locator("#soprana .si-version .si-badge[data-state=published]").waitFor();
      await admin2.context().close();

      // Operacional: laboratório (leitura), sem botões de edição.
      const oper = await login(browser, base, "oper", errors);
      await openSoprana(oper);
      assert.equal(await oper.locator("#soprana [data-act=new-article]").count(), 0, "operacional não edita");
      assert.equal(await ask(oper, "Quanto custa a espirometria? Vocês aceitam PIX?"), "answer");
      assert.match(await oper.locator("#soprana .si-answer .si-text").textContent(), /Espirometria em clínica parceira: R\$ 150,00/);
      await oper.locator("#soprana .si-facts-used li[data-fact=preco-espirometria-clinica]").waitFor();   // fato verificado
      await oper.locator("#soprana .si-source[data-source=valores]").waitFor();
      await shot(oper, `soprana-${name}-1440-laboratorio.png`);
      // CONNECT-05-D — redação assistida no laboratório (mock): fundamentada, com consumo; urgência não chama modelo.
      await oper.selectOption("#soprana .si-lab-provider", "llm");
      assert.equal(await ask(oper, "Quanto custa a espirometria em clínica?"), "answer");
      await oper.locator("#soprana .si-result [data-llm-mode=llm]").waitFor();
      assert.match(await oper.locator("#soprana .si-answer .si-text").textContent(), /R\$ 150,00/);
      assert.equal(await ask(oper, "Quanto custa? Meu pai está com dor no peito"), "urgent_handoff");
      assert.match(await oper.locator("#soprana .si-answer .si-text").textContent(), /192/);
      assert.equal(await ask(oper, "tem estacionamento perto?"), "answer");
      assert.equal(await ask(oper, "posso levar acompanhante?"), "no_answer", "rascunho nunca responde");
      const stored = await oper.evaluate(() => JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage)]));
      assert(!/espirometria|estacionamento|dor no peito/.test(stored), "nada no armazenamento do navegador");

      // Responsivo.
      for (const width of [1440, 800, 390]) {
        await oper.setViewportSize({ width, height: width === 390 ? 844 : 950 });
        await oper.waitForTimeout(200);
        assert(await oper.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 2), `sem estouro ${name} ${width}`);
        await oper.evaluate(() => { window.scrollTo(0, 0); window.SoproSoprana.reveal(); });
        await oper.waitForTimeout(120);
        assert(await oper.locator("#soprana .si-brand").evaluate(b => {
          const q = b.getBoundingClientRect(); const hit = document.elementFromPoint(q.left + q.width / 2, q.top + q.height / 2);
          return !!hit && b.contains(hit); }), `cabeçalho da central visível e clicável ${name} ${width}`);
        if (width !== 1440) await shot(oper, `soprana-${name}-${width}-laboratorio.png`);
      }
      await tab(oper, "kb");
      await shot(oper, `soprana-${name}-390-conhecimento.png`);
      await oper.context().close();

      // CONNECT-05-B — fatos verificados, aprovação médica, inteligência no atendimento e aprendizado.
      const g2 = await login(browser, base, "gestor", errors);
      await openSoprana(g2);
      await tab(g2, "facts");
      await g2.locator("#soprana .si-facts li[data-fact=preco-espirometria-clinica][data-state=published]").waitFor();
      assert.match(await g2.locator("#soprana .si-facts li[data-fact=unidade-centro] .si-text").textContent(),
                   /Unidade Exemplo Centro — Rua Exemplo Sintética, 100, Centro, Rio de Janeiro\/RJ/, "endereço vivo do cadastro");
      await g2.selectOption("#soprana .si-form select[name=kind]", "pagamento");
      await g2.fill("#soprana .si-form input[name=slug]", "pagamento-teleconsulta");
      await g2.fill("#soprana .si-form input[name=label]", "Teleconsulta aceita");
      await g2.fill("#soprana .si-form input[name=source]", "Valores fictícios do teste");
      await g2.check("#soprana .si-form input[name=pay][value=Pix]");
      await g2.click("#soprana [data-act=fact-save]");
      await status(g2, "Fato salvo como rascunho");
      await g2.locator("#soprana .si-facts li[data-fact=pagamento-teleconsulta][data-state=draft]").waitFor();
      assert(await g2.locator("#soprana .si-facts li[data-fact=pagamento-teleconsulta] [data-act=fact-approve]").isDisabled());
      // Preparo (clínico): gestor escreve; admin NÃO aprova; médico aprova.
      await tab(g2, "kb");
      await g2.click("#soprana [data-act=new-article]");
      await g2.selectOption("#soprana .si-form select[name=category]", "preparo");
      await g2.fill("#soprana .si-form input[name=slug]", "preparo-teleconsulta");
      await g2.fill("#soprana .si-form input[name=title]", "Preparo para a teleconsulta");
      await g2.fill("#soprana .si-form textarea[name=body]", "Tenha à mão seus exames anteriores e a lista dos remédios que você usa.");
      await g2.fill("#soprana .si-form input[name=source]", "Texto sintético de teste");
      await g2.click("#soprana [data-act=save-article]");
      await status(g2, "Outra pessoa precisa aprovar");
      await g2.context().close();
      const a2 = await login(browser, base, "admin", errors);
      await openSoprana(a2);
      await tab(a2, "facts");
      await a2.click("#soprana .si-facts li[data-fact=pagamento-teleconsulta] [data-act=fact-approve]");
      await status(a2, "Fato aprovado");
      await a2.click("#soprana .si-facts li[data-fact=pagamento-teleconsulta] [data-act=fact-publish]");
      await status(a2, "Fato publicado");
      // CONNECT-05-C — unidades autorizadas por marca (admin decide).
      await a2.locator("#soprana [data-units=admin] li[data-unit=authorized]").first().waitFor();
      await shot(a2, `soprana-${name}-1440-fatos.png`);
      await tab(a2, "kb");
      await a2.fill("#soprana .si-search", "teleconsulta");
      await a2.click("#soprana .si-item[data-article=preparo-teleconsulta]");
      await a2.click("#soprana [data-act=approve]");
      await status(a2, "exige médico");
      await a2.context().close();
      const med = await login(browser, base, "medico", errors);
      await openSoprana(med);
      await med.fill("#soprana .si-search", "teleconsulta");
      await med.click("#soprana .si-item[data-article=preparo-teleconsulta]");
      assert.equal(await med.locator("#soprana [data-act=publish]").count(), 0, "médico aprova, não publica");
      await med.click("#soprana [data-act=approve]");
      await status(med, "Versão aprovada");
      await med.locator("#soprana .si-version .si-badge[data-state=approved]").waitFor();
      await med.context().close();

      // Atendimento: sugestão da base publicada com fonte e fatos; correção vira proposta.
      const op2 = await login(browser, base, "oper", errors);
      await op2.locator('.nav-item[data-section=connect]').waitFor({ state: "visible", timeout: 15000 });
      await op2.evaluate(() => window.SoproBootGate.navegar("connect"));
      await op2.locator("#connect .cx-item").first().waitFor();
      await op2.fill("#connect .cx-search", "9404");                     // "Qual o valor da espirometria?"
      await op2.locator("#connect .cx-item", { hasText: "9404" }).first().click();
      await op2.locator("#connect .cx-draft-kb[data-kb='kb:valores@1']").waitFor();
      assert.match(await op2.locator("#connect .cx-draft .cx-text").textContent(), /R\$ 150,00/);
      await op2.locator("#connect .cx-draft-assisted[data-assisted=mock]").waitFor();   // 05-D — redação assistida (mock)
      await op2.click('#connect [data-act=assign]');
      await op2.locator("#connect [data-act=edit]").waitFor();
      await op2.click("#connect [data-act=edit]");
      const fixed = "Os valores dependem do exame e do local; confirmo agora o valor certo para você.";
      await op2.fill("#connect .cx-compose textarea", fixed);
      await op2.click("#connect [data-act=send]");
      await op2.locator("#connect .cx-proposal").waitFor();
      // CONNECT-05-D — do atendimento sai só um SINAL (motivo da lista), sem nenhum campo de texto.
      assert.equal(await op2.locator("#connect .cx-proposal textarea").count(), 0, "sinal não tem texto");
      await op2.selectOption("#connect .cx-proposal select[name=note]", "incompleto");
      await shot2(op2, `soprana-${name}-1440-atendimento-correcao.png`);
      await op2.click("#connect [data-act=propose]");
      await op2.waitForFunction(() => (document.querySelector("#connect .cx-status")?.textContent || "").includes("Sinal enviado"));
      // Lacuna: "Bom dia, tudo bem?" não tem texto publicado relevante ⇒ sem sugestão.
      await op2.fill("#connect .cx-search", "9400");
      await op2.locator("#connect .cx-item", { hasText: "9400" }).first().click();
      await op2.waitForTimeout(400);
      assert.equal(await op2.locator("#connect .cx-draft").count(), 0, "lacuna: sem sugestão inventada");
      await op2.context().close();

      // Gestor aprova a proposta (nova versão) e vê as métricas.
      const g3 = await login(browser, base, "gestor", errors);
      await openSoprana(g3);
      await tab(g3, "learning");
      await g3.locator("#soprana li[data-proposal=pending]").waitFor();
      await g3.click("#soprana [data-act=proposal-approve]");
      await status(g3, "Sinal aceito");
      await g3.locator("#soprana li[data-proposal=approved]").waitFor();
      const row = g3.locator("#soprana .si-metrics tr[data-ref='kb:valores@1']");
      await row.waitFor();
      assert.equal(await row.locator("td").nth(3).textContent(), "1", "correção contada");
      assert(Number(await g3.locator('#soprana [data-kpi=gaps] strong').textContent()) >= 1, "lacunas registradas");
      await g3.locator("#soprana .si-llm-usage").waitFor();             // INTEGRATION-02 — consumo LLM sem transbordo
      for (const width of [1440, 800, 390]) {
        await g3.setViewportSize({ width, height: 950 });
        await g3.waitForTimeout(150);
        assert(await g3.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 2), `aprendizado sem estouro ${name} ${width}`);
      }
      await g3.setViewportSize({ width: 1440, height: 950 });
      await shot(g3, `soprana-${name}-1440-aprendizado.png`);
      await tab(g3, "kb");
      await g3.fill("#soprana .si-search", "valores");
      await g3.click("#soprana .si-item[data-article=valores]");
      await g3.locator("#soprana .si-version").first().waitFor();
      assert.equal(await g3.locator("#soprana .si-version[data-version='2']").count(), 0, "sinal não cria texto na base");
      await g3.context().close();

      // CONNECT-05-C — médico SEM papel administrativo: só a revisão médica no shell clínico.
      const clin = await login(browser, base, "medicoclin", errors);
      await clin.locator('.nav-item[data-section=soprana-revisao-medica]').waitFor({ state: "visible", timeout: 15000 });
      const navs = await clin.locator(".nav-item").evaluateAll(ns => ns.map(n => n.dataset.section));
      assert(!navs.includes("soprana") && !navs.includes("connect") && !navs.includes("overview"), "sem central nem atendimento: " + navs);
      await clin.evaluate(() => window.SoproBootGate.navegar("soprana-revisao-medica"));
      const card = clin.locator("#soprana-revisao-medica .smr-card[data-kind=version]", { hasText: "acompanhante" });
      await card.waitFor({ timeout: 15000 });
      assert.equal(await clin.locator("#soprana-revisao-medica [data-act=publish]").count(), 0, "médico não publica");
      await card.locator("[data-act=medical-approve]").click();
      await clin.waitForFunction(() => (document.querySelector("#soprana-revisao-medica .smr-status")?.textContent || "").includes("Aprovado"));
      await clin.locator("#soprana-revisao-medica .smr-card", { hasText: "acompanhante" }).waitFor({ state: "detached" });
      assert.equal((await clin.evaluate(async () => (await fetch("/painel-soprolife/api/m15/connect/soprana/overview?tenant=soprolife")).status)), 403,
                   "médico sem papel administrativo não lê a central");
      await shot2(clin, `soprana-${name}-1440-revisao-medica.png`);
      await clin.context().close();

      // Leitura: sem menu.
      const reader = await login(browser, base, "leitura", errors);
      await reader.waitForTimeout(600);
      assert(await reader.locator('.nav-item[data-section=soprana]').isHidden(), "leitura não vê a Soprana Intelligence");
      await reader.context().close();

      assert.deepEqual(errors, [], "erros de JavaScript");
      console.log(`${name}: [05-D] sinal sem texto, redação assistida (mock) no atendimento e no laboratório; [05-C] FAQ só médico, unidades por marca, proposta em branco e sem cópia, revisão médica no ` +
                  "shell clínico (sem central); " +
                  `[05-B] fatos verificados (endereço vivo), preparo só médico, sugestão da base publicada com ` +
                  "fonte/fatos, correção → proposta → nova versão, lacunas e métricas; " +
                  `[05-A] menu/portão, KPIs, categorias, busca, versões/histórico, guarda de preço, quatro olhos, ` +
                  "publicação, laboratório (resposta+fontes, urgência 192, rascunho nunca responde, canônico EEG), persona, " +
                  "retornos, provedores, leitura, XSS, armazenamento, 1440/800/390 PASS");
      await browser.close(); browser = null;
    }
    console.log("Capturas: " + shots);
  } finally {
    if (browser) await browser.close();
    for (const p of children) p.kill("SIGTERM");
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
