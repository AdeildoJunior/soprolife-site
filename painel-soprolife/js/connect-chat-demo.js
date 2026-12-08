/* PILOT-FINAL-01 — widget de teste do chat do site (demo sintética).
 * Fala com /connect/callback/webchat/{conta}/{session|messages|inbox} pelo proxy do painel.
 * A sessão vive só nesta aba (sessionStorage). Sem cookies, sem dados reais. */
(function () {
  var API = "./api/m15/connect/callback/webchat/";
  var brand = document.getElementById("cwBrand");
  var log = document.getElementById("cwLog");
  var status = document.getElementById("cwStatus");
  var last = null, timer = null, pending = [];

  function key() { return "cw-" + brand.value; }
  function sess() { try { return JSON.parse(sessionStorage.getItem(key()) || "null"); } catch (e) { return null; } }
  function say(who, text) {
    var li = document.createElement("li");
    li.className = "cw-msg cw-" + who;
    li.textContent = text;
    log.appendChild(li);
    log.scrollTop = log.scrollHeight;
  }
  function post(path, body, token) {
    var h = { "Content-Type": "application/json" };
    if (token) h["X-Connect-Session"] = token;
    return fetch(API + brand.value + "/" + path, { method: "POST", headers: h, body: JSON.stringify(body || {}), credentials: "omit" })
      .then(function (r) { if (!r.ok) throw new Error(String(r.status)); return r.json(); });
  }
  function ensure() {
    var s = sess();
    if (s && s.expires_at * 1000 > Date.now() + 60000) return Promise.resolve(s);
    return post("session", {}).then(function (n) { sessionStorage.setItem(key(), JSON.stringify(n)); return n; });
  }
  function poll() {
    var s = sess(); if (!s) return;
    var ack = pending; pending = [];
    post("inbox", { after: last, ack: ack }, s.token).then(function (r) {
      // A caixa é persistente: reabrir a página relê só o que ainda não foi mostrado nesta aba.
      r.messages.forEach(function (m) { say("bot", m.text); last = m.id; if (!m.received) pending.push(m.id); });
      status.textContent = "";
    }).catch(function () { pending = ack.concat(pending); status.textContent = "Sem conexão com o atendimento (tentando de novo)."; });
  }
  function start() {
    log.textContent = ""; last = null; pending = [];
    if (timer) clearInterval(timer);
    ensure().then(function () { poll(); timer = setInterval(poll, 4000); })
      .catch(function (e) { status.textContent = e.message === "404" ? "Chat desligado nesta instalação." : "Não foi possível abrir o chat (" + e.message + ")."; });
  }
  document.getElementById("cwForm").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var input = document.getElementById("cwText");
    var text = input.value.trim(); if (!text) return;
    input.value = "";
    ensure().then(function (s) {
      var id = "evt-" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
      return post("messages", { object: "connect.webchat.v1", account_id: brand.value, session: s.session,
        events: [{ id: id, type: "text", text: text, timestamp: Math.floor(Date.now() / 1000) }] }, s.token);
    }).then(function () { say("me", text); })
      .catch(function (e) { status.textContent = "Mensagem não enviada (" + e.message + ")."; });
  });
  brand.addEventListener("change", start);
  start();
})();
