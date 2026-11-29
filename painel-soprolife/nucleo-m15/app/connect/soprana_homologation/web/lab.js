"use strict";

const get = id => document.getElementById(id);
const notice = get("notice");
const labels = {
  soprolife: "SoproLife", eeglife: "EEGLife", instagram: "Instagram Direct",
  whatsapp: "WhatsApp", webchat: "Chat do site",
  new: "Nova", triage: "Em triagem", awaiting_human: "Na fila humana",
  human_active: "Equipe assumiu", resolved: "Encerrada", blocked: "Bloqueada",
  unknown: "Identidade não confirmada", ambiguous: "Identificador compartilhado",
  urgency_signal: "Sinal de urgência", identity_required: "Identidade requer revisão",
  clinical_question: "Questão clínica", human_requested: "Encaminhada à equipe",
  untrusted_instruction_detected: "Instrução suspeita", opt_out_requested: "Solicitou saída",
  sent: "Entregue na simulação", cancelled: "Cancelada", retry_wait: "Aguardando nova tentativa",
  uncertain: "Entrega incerta", failed: "Falha", draft: "Rascunho", published: "Publicado no laboratório"
};
let id, view, busy = false;

function el(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

async function api(path, body) {
  const options = {headers: {"X-Soprana-Lab": "1"}};
  if (body) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "Falha ao consultar o laboratório");
  return data;
}

function updateControls() {
  get("send").disabled = !id || busy;
  get("assign").disabled = busy || !["triage", "awaiting_human"].includes(view?.state);
  get("resolve").disabled = busy || view?.state !== "human_active";
}

async function perform(task) {
  if (busy) return;
  busy = true;
  notice.textContent = "";
  updateControls();
  try {
    await task();
  } catch (error) {
    notice.textContent = "Operação recusada: " + error.message;
  } finally {
    busy = false;
    updateControls();
  }
}

function renderKnowledge(data) {
  const contents = data.articles.map(article => {
    const item = el("details");
    item.append(el("summary", article.title + " · " + labels[article.state]), el("p", article.body));
    for (const ref of article.references) {
      const line = el("p", ref);
      line.className = "source";
      item.append(line);
    }
    if (article.state === "draft") {
      const button = el("button", "Aprovar e publicar nesta simulação");
      button.type = "button";
      button.addEventListener("click", () => perform(async () => {
        const tenant = get("tenant").value;
        const data = await api("/api/review", {tenant, id: article.id, reviewed: true});
        if (get("tenant").value === tenant) renderKnowledge(data);
        notice.textContent = "Publicado neste laboratório.";
      }));
      item.append(button);
    }
    return item;
  });
  get("knowledge").replaceChildren(...contents);
  get("pending").replaceChildren(...data.pending.map(item => el("li", item)));
}

async function loadKnowledge() {
  const tenant = get("tenant").value;
  const data = await api("/api/knowledge?tenant=" + encodeURIComponent(tenant));
  if (get("tenant").value === tenant) renderKnowledge(data);
}

function renderConversation(data) {
  view = data;
  get("thread-title").textContent = labels[data.tenant] + " · " + labels[data.channel];
  get("state").textContent = [labels[data.state], labels[data.handoff], labels[data.identity]].filter(Boolean).join(" · ");
  get("clock").textContent = data.time.slice(11, 16) + (data.open ? " · no expediente simulado" : " · fora do expediente simulado");
  const messages = data.messages.map(message => {
    const incoming = message.direction === "in";
    const sender = incoming ? "Contato fictício" : message.origin === "soprana" ? "Soprana" : "Equipe simulada";
    const row = el("li");
    if (incoming) row.classList.add("patient");
    row.append(el("small", [sender, labels[message.state]].filter(Boolean).join(" · ")),
               document.createTextNode(message.text || "Conteúdo expirado"));
    return row;
  });
  const thread = get("messages");
  thread.replaceChildren(...messages);
  thread.scrollTop = thread.scrollHeight;
  updateControls();
}

get("tenant").addEventListener("change", () => {
  get("knowledge").replaceChildren();
  get("pending").replaceChildren();
  loadKnowledge().catch(error => { notice.textContent = error.message; });
});

get("setup").addEventListener("submit", event => {
  event.preventDefault();
  perform(async () => {
    const data = await api("/api/conversations", {
      tenant: get("tenant").value, channel: get("channel").value,
      outside: get("outside").value === "true", ambiguous: get("ambiguous").checked
    });
    id = data.id;
    get("actor").value = "patient";
    get("message").value = "";
    renderConversation(data);
    get("message").focus();
  });
});

get("composer").addEventListener("submit", event => {
  event.preventDefault();
  perform(async () => {
    const message = get("message").value;
    renderConversation(await api("/api/turn", {
      id, action: get("actor").value, message, seconds: Number(get("seconds").value)
    }));
    if (get("message").value === message) get("message").value = "";
  });
});

for (const action of ["assign", "resolve"]) {
  get(action).addEventListener("click", () => perform(async () => {
    renderConversation(await api("/api/turn", {id, action}));
    if (action === "assign") get("actor").value = "operator";
  }));
}

for (const button of document.querySelectorAll("[data-example]")) {
  button.addEventListener("click", () => {
    get("actor").value = "patient";
    get("message").value = button.dataset.example;
    get("message").focus();
  });
}

loadKnowledge().catch(error => { notice.textContent = error.message; });
