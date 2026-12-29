/* Service worker: guarda as telas do embarque para uso sem internet e reenvia a fila em segundo plano. */
"use strict";

var ESTATICO = "estatico-v2";
var PAGINAS = "paginas-v1";
var ULTIMO = "/__ultimo_embarque";
var ESTATICOS = [
  "/static/css/app.css", "/static/js/fila.js", "/static/js/sincronizar.js", "/static/js/rastreio.js",
  "/static/js/conferir.js", "/static/js/foto.js", "/static/js/reporte.js"
];
var LIMITE_REDE_MS = 8000;

self.addEventListener("install", function (e) {
  e.waitUntil(caches.open(ESTATICO).then(function (c) { return c.addAll(ESTATICOS); }).then(function () { return self.skipWaiting(); }));
});

self.addEventListener("activate", function (e) {
  e.waitUntil(caches.keys().then(function (nomes) {
    return Promise.all(nomes.filter(function (n) { return n !== ESTATICO && n !== PAGINAS; }).map(function (n) { return caches.delete(n); }));
  }).then(function () { return self.clients.claim(); }));
});

function cabeNoCache(caminho) {
  return /^\/(embarques\/\d+|itens\/\d+(\/(conferir|finalizar|reporte|documentos\/nf\.pdf))?)$/.test(caminho);
}

function comLimite(requisicao) {
  var c = new AbortController();
  var t = setTimeout(function () { c.abort(); }, LIMITE_REDE_MS);
  return fetch(requisicao, { signal: c.signal }).then(function (r) { clearTimeout(t); return r; }, function (x) { clearTimeout(t); throw x; });
}

self.addEventListener("fetch", function (e) {
  var req = e.request;
  if (req.method !== "GET") { return; }
  var url = new URL(req.url);
  if (url.origin !== self.location.origin) { return; }

  if (url.pathname.indexOf("/static/") === 0) {
    e.respondWith(caches.open(ESTATICO).then(function (cache) {
      return cache.match(req).then(function (guardado) {
        var rede = fetch(req).then(function (r) { if (r.ok) { cache.put(req, r.clone()); } return r; }).catch(function () { return guardado; });
        return guardado || rede;
      });
    }));
    return;
  }

  if (cabeNoCache(url.pathname)) {
    e.respondWith(comLimite(req).then(function (r) {
      if (r.ok && !r.redirected) {
        var copia = r.clone();
        var copia2 = r.clone();
        caches.open(PAGINAS).then(function (c) {
          c.put(url.pathname, copia);
          if (/^\/embarques\/\d+$/.test(url.pathname)) { c.put(ULTIMO, copia2); }
        });
      }
      return r;
    }).catch(function () {
      return caches.open(PAGINAS).then(function (c) {
        return c.match(url.pathname).then(function (g) { return g || Response.error(); });
      });
    }));
    return;
  }

  // Abrir o link (/e/...) ou a raiz sem internet: mostra o último embarque guardado.
  if (req.mode === "navigate" && (url.pathname.indexOf("/e/") === 0 || url.pathname === "/")) {
    e.respondWith(fetch(req).catch(function () {
      return caches.open(PAGINAS).then(function (c) {
        return c.match(ULTIMO).then(function (g) { return g || Response.error(); });
      });
    }));
  }
});

self.addEventListener("sync", function (e) {
  if (e.tag === "fila") {
    importScripts("/static/js/fila.js");
    e.waitUntil(self.Fila.processar());
  }
});
