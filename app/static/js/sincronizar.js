/* Sincronização automática do motorista.
   - registra o service worker (telas guardadas para uso sem internet);
   - baixa o "pacote" do embarque (todas as telas dos pedidos) enquanto há internet;
   - envia a fila sozinha ao voltar o sinal, ao abrir o app e a cada 20 s;
   - o botão do topo mostra o estado: "Sincronizado", "N aguardando envio" ou "Sem internet";
   - mostra o que ficou pendente nas telas e avisa quando o servidor recusou alguma ação. */
(function () {
  "use strict";

  var botao = document.getElementById("sincronizar");
  var avisoFila = document.getElementById("fila-aviso");
  if (!botao || !window.Fila) { return; }

  var motivoReentrada = document.querySelector('meta[name="reentrada"]');
  if (motivoReentrada) { window.Fila.meta("reentrada", motivoReentrada.getAttribute("content")).catch(function () {}); }

  // ---- service worker + pacote ---------------------------------------------------------
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).then(function () {
      return navigator.serviceWorker.ready;
    }).then(baixarPacote).catch(function () {});
  }

  function baixarPacote() {
    var url = document.body.getAttribute("data-pacote");
    if (!url || !navigator.onLine) { return; }
    fetch(url, { credentials: "same-origin", headers: { "Accept": "application/json" } }).then(function (r) {
      return r.ok ? r.json() : null;
    }).then(function (d) {
      if (!d || !d.urls) { return; }
      return d.urls.reduce(function (seq, u) {
        return seq.then(function () { return fetch(u, { credentials: "same-origin" }).catch(function () {}); });
      }, Promise.resolve());
    }).catch(function () {});
  }

  // ---- aviso rápido (toast) -------------------------------------------------------------
  function toast(texto) {
    var el = document.createElement("div");
    el.className = "toast";
    el.setAttribute("role", "status");
    el.textContent = texto;
    document.body.appendChild(el);
    setTimeout(function () { el.classList.add("toast--some"); }, 4200);
    setTimeout(function () { if (el.parentNode) { el.parentNode.removeChild(el); } }, 5000);
  }
  window.avisarMotorista = toast;
  try {
    var guardado = sessionStorage.getItem("toast");
    if (guardado) { sessionStorage.removeItem("toast"); toast(guardado); }
  } catch (e) { /* sem armazenamento: ignora */ }

  // ---- indicador --------------------------------------------------------------------------
  var enviando = false;
  var contagem = { pendentes: 0, rejeitadas: [] };

  function pintar() {
    var offline = !navigator.onLine;
    var texto;
    if (enviando) { texto = "Enviando…"; }
    else if (contagem.pendentes) { texto = contagem.pendentes + (contagem.pendentes > 1 ? " itens aguardando envio" : " item aguardando envio"); }
    else if (offline) { texto = "Sem internet"; }
    else { texto = "Sincronizado"; }
    botao.textContent = texto;
    botao.classList.toggle("pilula--sinc-pendente", contagem.pendentes > 0 || offline);
    botao.disabled = enviando;

    if (avisoFila) {
      var rej = contagem.rejeitadas;
      avisoFila.hidden = !rej.length;
      var txt = avisoFila.querySelector(".fila-aviso__texto");
      if (txt) {
        txt.textContent = rej.length
          ? (rej.length > 1 ? rej.length + " ações não foram aceitas pelo servidor. " : "Uma ação não foi aceita pelo servidor. ") + rej[0].erro
          : "";
      }
    }
    sobrepor();
  }

  function atualizar() {
    return window.Fila.listar().then(function (todas) {
      contagem.pendentes = todas.filter(function (a) { return a.estado === "pendente"; }).length;
      contagem.rejeitadas = todas.filter(function (a) { return a.estado === "rejeitada"; });
      contagem.todas = todas;
      pintar();
    }).catch(function () {});
  }

  // ---- marcações locais sobre as telas guardadas -------------------------------------------
  function sobrepor() {
    var todas = contagem.todas || [];
    // Lista de pedidos do embarque: "Aguardando envio" nos pedidos finalizados offline.
    Array.prototype.forEach.call(document.querySelectorAll("[data-item-id]"), function (card) {
      var id = card.getAttribute("data-item-id");
      var tem = todas.some(function (a) { return a.estado === "pendente" && a.tipo === "finalizar" && String(a.itemId) === id; });
      var selo = card.querySelector(".selo--aguardando");
      if (tem && !selo) {
        var onde = card.querySelector(".selos");
        if (onde) {
          selo = document.createElement("span");
          selo.className = "selo selo--alerta selo--aguardando";
          selo.textContent = "Aguardando envio";
          onde.appendChild(selo);
        }
      } else if (!tem && selo) { selo.parentNode.removeChild(selo); }
    });
    // Tela de conferência: reaplica marcações que ainda não chegaram ao servidor.
    Array.prototype.forEach.call(document.querySelectorAll("#mercadorias .merc"), function (linha) {
      var url = linha.getAttribute("data-url");
      todas.forEach(function (a) {
        if (a.tipo === "mercadoria" && a.estado === "pendente" && a.url === url && window.aplicarMarcacao) {
          window.aplicarMarcacao(linha, a.campos.resultado, a.campos.tipos || [], a.campos.detalhe || "");
        }
      });
    });
  }

  // ---- envio -------------------------------------------------------------------------------
  function enviarFila() {
    if (enviando) { return Promise.resolve(); }
    enviando = true;
    pintar();
    return window.Fila.processar().then(function (res) {
      enviando = false;
      return atualizar().then(function () {
        var ok = Object.keys(res.resultados).filter(function (k) { return res.resultados[k].ok; }).length;
        if (ok && document.body.getAttribute("data-recarregar-ao-enviar") === "1") { window.location.reload(); }
        return res;
      });
    }).catch(function () { enviando = false; return atualizar(); });
  }
  window.enviarFila = enviarFila;

  function haDadosNaoEnviados() {
    var campos = document.querySelectorAll("main form input, main form textarea");
    return Array.prototype.some.call(campos, function (c) {
      if (c.type === "hidden" || c.type === "submit") { return false; }
      if (c.type === "file") { return c.files && c.files.length > 0; }
      if (c.type === "checkbox" || c.type === "radio") { return c.checked !== c.defaultChecked; }
      return c.value !== c.defaultValue;
    });
  }

  botao.addEventListener("click", function () {
    if (contagem.pendentes || !navigator.onLine) { enviarFila(); return; }
    if (haDadosNaoEnviados() &&
        !window.confirm("Há informações digitadas que ainda não foram enviadas. Atualizar a tela vai apagá-las. Continuar?")) {
      return;
    }
    enviarFila().then(function () { window.location.reload(); });
  });

  if (avisoFila) {
    var descartar = avisoFila.querySelector("[data-descartar]");
    if (descartar) {
      descartar.addEventListener("click", function () {
        Promise.all(contagem.rejeitadas.map(function (a) { return window.Fila.remover(a.id); })).then(atualizar);
      });
    }
  }

  window.addEventListener("online", function () { enviarFila().then(baixarPacote); });
  window.addEventListener("offline", pintar);
  window.addEventListener("fila:mudou", atualizar);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) { enviarFila(); } });
  setInterval(function () { if (navigator.onLine && contagem.pendentes) { enviarFila(); } }, 20000);

  atualizar().then(function () { if (navigator.onLine) { enviarFila(); } });
})();
