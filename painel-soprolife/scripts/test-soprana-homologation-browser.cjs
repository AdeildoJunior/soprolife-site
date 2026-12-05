"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {createServer} = require("node:net");
const path = require("node:path");
const {chromium, firefox} = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const python = process.env.M15_TEST_PYTHON;
assert(python, "Defina M15_TEST_PYTHON com o Python do Núcleo M15.");

async function port() {
  const server = createServer();
  await new Promise((resolve, reject) => server.once("error", reject).listen(0, "127.0.0.1", resolve));
  const result = server.address().port;
  await new Promise(resolve => server.close(resolve));
  return result;
}

async function journey(engine, name, base) {
  const browser = await engine.launch({headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1200, height: 850}});
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.route("**/*", route => route.request().url().startsWith(base + "/") ? route.continue() : route.abort());
    await page.goto(base);
    // Cada navegador usa uma marca distinta, com rascunhos nunca aprovados antes.
    await page.locator("#tenant").selectOption(name === "Chromium" ? "soprolife" : "eeglife");
    async function approve(title) {
      const item = page.locator("#knowledge details").filter({hasText: title});
      await item.locator("summary").click();
      await item.getByRole("button", {name: "Aprovar e publicar nesta simulação"}).click();
      await item.getByText("Publicado no laboratório", {exact: false}).waitFor();
    }
    await approve("Saudação");
    await approve("Serviços da marca");
    await page.getByRole("button", {name: "Nova conversa"}).click();
    await page.locator("#send:enabled").waitFor();
    async function send(message, seconds = "0") {
      await page.locator("#message").fill(message);
      await page.locator("#seconds").selectOption(seconds);
      await page.locator("#send").click();
      await page.locator("#send:enabled").waitFor();
    }
    await send("Olá");
    await page.locator("#messages").getByText("Sou a Soprana", {exact: false}).waitFor();
    await send("Quais serviços vocês oferecem?", "65");
    const service = name === "Chromium" ? "espirometria e telemedicina" : "exames de eletroencefalografia";
    await page.locator("#messages").getByText(service, {exact: false}).waitFor();
    await send("<b>texto do contato fictício</b>", "65");
    await page.locator("#messages").getByText("<b>texto do contato fictício</b>", {exact: false}).waitFor();
    assert.equal(await page.locator("#messages b").count(), 0);
    await page.locator("#state").getByText("Na fila humana", {exact: false}).waitFor();
    await page.getByRole("button", {name: "Assumir pela equipe"}).click();
    await page.locator("#state").getByText("Equipe assumiu", {exact: false}).waitFor();
    await send("Mensagem da equipe simulada.");
    await page.locator("#messages").getByText("Mensagem da equipe simulada.", {exact: false}).waitFor();
    await page.getByRole("button", {name: "Encerrar conversa"}).click();
    await page.locator("#state").getByText("Encerrada", {exact: false}).waitFor();
    await page.setViewportSize({width: 360, height: 800});
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.deepEqual(errors, []);
    console.log(name + ": revisão humana, conversa, transferência, texto literal e largura móvel OK");
  } finally {
    await browser.close();
  }
}

async function main() {
  const chosen = await port();
  const base = "http://127.0.0.1:" + chosen;
  const cwd = path.resolve(__dirname, "../nucleo-m15");
  const app = spawn(python, ["-m", "app.connect.soprana_homologation", "--port", String(chosen)], {cwd});
  let logs = "", failure;
  app.stderr.on("data", data => { logs = (logs + data).slice(-3500); });
  app.stdout.resume();
  app.once("error", error => { failure = error; });
  const stopped = new Promise(resolve => app.once("close", resolve));
  try {
    const deadline = Date.now() + 45000;
    while (!(await fetch(base).then(response => response.ok, () => false))) {
      if (failure) throw failure;
      if (app.exitCode !== null || Date.now() > deadline) throw new Error(logs || "Laboratório indisponível.");
      await new Promise(resolve => setTimeout(resolve, 200));
    }
    await journey(chromium, "Chromium", base);
    await journey(firefox, "Firefox", base);
  } finally {
    app.kill("SIGTERM");
    await stopped;
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
