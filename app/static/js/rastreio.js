/* Rastreio do motorista (opção A: aplicativo aberto).
   - só começa depois do aceite do motorista (LGPD), registrado no servidor;
   - envia a posição a cada ~20 s enquanto a tela está ligada e o embarque está em andamento;
   - sem sinal, guarda os pontos no aparelho e manda em lote quando voltar;
   - para sozinho quando o servidor avisa que o embarque terminou;
   - tenta manter a tela ligada (Wake Lock) enquanto o aplicativo está aberto. */
(function () {
  "use strict";

  var CHAVE = "rastreio";
  var INTERVALO_MS = 20000;
  var MAX_PENDENTES = 300;

  function ler() { try { return JSON.parse(localStorage.getItem(CHAVE) || "null"); } catch (e) { return null; } }
  function gravar(v) { try { if (v) { localStorage.setItem(CHAVE, JSON.stringify(v)); } else { localStorage.removeItem(CHAVE); } } catch (e) { /* ok */ } }

  var corpo = document.body;
  var posicaoUrl = corpo.getAttribute("data-rastreio-posicao");
  if (posicaoUrl) {
    // Estamos na tela do embarque em andamento: lembra para as outras telas.
    var atual = ler() || {};
    if (atual.posicao !== posicaoUrl) { atual = { posicao: posicaoUrl, consentir: corpo.getAttribute("data-rastreio-consentir"), estado: "novo", pendentes: [] }; }
    if (corpo.getAttribute("data-rastreio-ok") === "1" && atual.estado !== "aceito") { atual.estado = "aceito"; }
    gravar(atual);
  }
  var cfg = ler();
  if (!cfg || !("geolocation" in navigator)) { return; }

  var aviso = document.getElementById("rastreio-aviso");
  if (cfg.estado === "novo" && aviso) {
    aviso.hidden = false;
    document.getElementById("rastreio-aceitar").addEventListener("click", function () {
      fetch(cfg.consentir, { method: "POST", credentials: "same-origin", headers: { "Accept": "application/json", "X-CSRF-Token": csrf() } })
        .then(function (r) {
          if (!r.ok) { throw new Error(); }
          cfg.estado = "aceito"; gravar(cfg); aviso.hidden = true; iniciar();
        }).catch(function () { if (window.avisarMotorista) { window.avisarMotorista("Sem internet agora. Toque de novo quando houver sinal."); } });
    });
    document.getElementById("rastreio-recusar").addEventListener("click", function () {
      cfg.estado = "recusado"; gravar(cfg); aviso.hidden = true;
    });
  }

  function csrf() { var m = document.querySelector('meta[name="csrf-token"]'); return m ? m.getAttribute("content") : ""; }

  var ultimoEnvio = 0;
  var observador = null;
  var travaTela = null;

  function guardar(pos) {
    var c = pos.coords;
    cfg.pendentes.push({
      lat: c.latitude, lng: c.longitude, precisao: c.accuracy,
      velocidade: c.speed === null || isNaN(c.speed) ? null : Math.max(0, c.speed),
      rumo: c.heading === null || isNaN(c.heading) ? null : c.heading,
      registrado_em: new Date(pos.timestamp).toISOString()
    });
    if (cfg.pendentes.length > MAX_PENDENTES) { cfg.pendentes.splice(0, cfg.pendentes.length - MAX_PENDENTES); }
    gravar(cfg);
  }

  function parar() {
    if (observador !== null) { navigator.geolocation.clearWatch(observador); observador = null; }
    if (travaTela) { try { travaTela.release(); } catch (e) { /* ok */ } travaTela = null; }
    gravar(null);
  }

  function enviar() {
    if (!cfg.pendentes.length || !navigator.onLine) { return; }
    var lote = cfg.pendentes.slice(0, 100);
    fetch(cfg.posicao, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json", "X-CSRF-Token": csrf() },
      body: JSON.stringify({ pontos: lote })
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (r.ok && d.ok) { cfg.pendentes.splice(0, lote.length); gravar(cfg); return; }
        if (r.status === 409 || r.status === 404 || d.link) { parar(); }          // embarque terminou ou link encerrado
        else if (r.status === 403) { cfg.estado = "novo"; gravar(cfg); }          // aceite não registrado
      });
    }).catch(function () { /* sem sinal: tenta no próximo ciclo */ });
  }

  function iniciar() {
    if (cfg.estado !== "aceito" || observador !== null || document.hidden) { return; }
    observador = navigator.geolocation.watchPosition(function (pos) {
      var agora = Date.now();
      if (agora - ultimoEnvio < INTERVALO_MS) { return; }
      ultimoEnvio = agora;
      guardar(pos);
      enviar();
    }, function () { /* permissão negada ou sem GPS: segue tentando */ }, { enableHighAccuracy: true, maximumAge: 10000, timeout: 30000 });
    if (navigator.wakeLock && navigator.wakeLock.request) {
      navigator.wakeLock.request("screen").then(function (l) { travaTela = l; }).catch(function () {});
    }
  }

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) {
      if (observador !== null) { navigator.geolocation.clearWatch(observador); observador = null; }
      travaTela = null;
    } else { iniciar(); enviar(); }
  });
  window.addEventListener("online", enviar);
  setInterval(enviar, INTERVALO_MS);
  iniciar();
})();
