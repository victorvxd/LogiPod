/* Fila de envio do motorista (funciona sem internet).
   Cada ação (marcar mercadoria, finalizar pedido, reportar) é guardada no próprio aparelho (IndexedDB)
   e enviada ao servidor assim que houver sinal. Cada ação tem um identificador único e o servidor
   ignora repetições, então reenviar nunca duplica nada.
   Este arquivo roda tanto na tela quanto no service worker. */
(function (raiz) {
  "use strict";

  var BANCO = "delivery-fila";
  var LOJA = "acoes";
  var META = "meta";
  var dbPromessa = null;
  var emAndamento = null;

  function abrir() {
    if (dbPromessa) { return dbPromessa; }
    dbPromessa = new Promise(function (ok, falha) {
      var pedido = raiz.indexedDB.open(BANCO, 1);
      pedido.onupgradeneeded = function () {
        pedido.result.createObjectStore(LOJA, { keyPath: "id" });
        pedido.result.createObjectStore(META, { keyPath: "chave" });
      };
      pedido.onsuccess = function () { ok(pedido.result); };
      pedido.onerror = function () { falha(pedido.error); };
    });
    return dbPromessa;
  }

  function tx(loja, modo, fn) {
    return abrir().then(function (db) {
      return new Promise(function (ok, falha) {
        var t = db.transaction(loja, modo);
        var r = fn(t.objectStore(loja));
        t.oncomplete = function () { ok(r && r.result !== undefined ? r.result : undefined); };
        t.onerror = function () { falha(t.error); };
        t.onabort = function () { falha(t.error); };
      });
    });
  }

  function novoId() {
    if (raiz.crypto && raiz.crypto.randomUUID) { return raiz.crypto.randomUUID(); }
    return "a" + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
  }

  function listar() {
    return tx(LOJA, "readonly", function (s) { return s.getAll(); }).then(function (l) {
      return (l || []).sort(function (a, b) { return a.criadoEm < b.criadoEm ? -1 : 1; });
    });
  }

  function remover(id) { return tx(LOJA, "readwrite", function (s) { return s.delete(id); }); }
  function gravar(acao) { return tx(LOJA, "readwrite", function (s) { return s.put(acao); }); }

  function meta(chave, valor) {
    if (valor === undefined) {
      return tx(META, "readonly", function (s) { return s.get(chave); }).then(function (r) { return r ? r.valor : null; });
    }
    return tx(META, "readwrite", function (s) { return s.put({ chave: chave, valor: valor }); });
  }

  /* acao: {tipo, url, campos (objeto; listas viram campos repetidos), foto (Blob), json (bool), chave, itemId, rotulo} */
  function adicionar(acao) {
    acao.id = acao.id || novoId();
    acao.criadoEm = new Date().toISOString();
    acao.estado = "pendente";
    acao.feito_em = acao.feito_em || acao.criadoEm;
    var antes = Promise.resolve();
    if (acao.chave) {
      // Marcar a mesma mercadoria de novo substitui a marcação anterior que ainda não foi enviada.
      antes = listar().then(function (todas) {
        return Promise.all(todas.filter(function (a) { return a.chave === acao.chave && a.estado === "pendente"; })
          .map(function (a) { return remover(a.id); }));
      });
    }
    return antes.then(function () { return gravar(acao); }).then(function () {
      avisar();
      if (raiz.registration && raiz.registration.sync) { raiz.registration.sync.register("fila").catch(function () {}); }
      else if (raiz.navigator && raiz.navigator.serviceWorker && raiz.navigator.serviceWorker.ready) {
        raiz.navigator.serviceWorker.ready.then(function (r) { if (r.sync) { return r.sync.register("fila"); } }).catch(function () {});
      }
      return acao.id;
    });
  }

  function avisar() {
    if (raiz.dispatchEvent && typeof raiz.CustomEvent === "function") { raiz.dispatchEvent(new CustomEvent("fila:mudou")); }
  }

  // ---- sessão / token ------------------------------------------------------------------
  function pegarCsrf() {
    return fetch("/sessao", { credentials: "same-origin", headers: { "Accept": "application/json" }, cache: "no-store" }).then(function (r) {
      if (r.status === 401) { return reentrar().then(function (voltou) { return voltou ? pegarCsrf() : Promise.reject({ semSessao: true }); }); }
      if (!r.ok) { return Promise.reject({ rede: true }); }
      return r.json().then(function (d) { return d.csrf; });
    });
  }

  function reentrar() {
    // O link do motorista continua valendo: abrir de novo recria a sessão (o aparelho já está vinculado).
    return meta("reentrada").then(function (url) {
      if (!url) { return false; }
      return fetch(url, { credentials: "same-origin" }).then(function (r) { return r.ok; }).catch(function () { return false; });
    });
  }

  function montar(acao) {
    if (acao.json) {
      return { corpo: JSON.stringify(Object.assign({ feito_em: acao.feito_em }, acao.campos)), tipoConteudo: "application/json" };
    }
    var f = new FormData();
    Object.keys(acao.campos || {}).forEach(function (k) {
      var v = acao.campos[k];
      (Array.isArray(v) ? v : [v]).forEach(function (x) { if (x !== null && x !== undefined) { f.append(k, x); } });
    });
    f.append("feito_em", acao.feito_em);
    if (acao.clientId) { f.append("client_id", acao.clientId); }
    if (acao.foto) { f.append("foto", acao.foto, "canhoto.jpg"); }
    return { corpo: f, tipoConteudo: null };
  }

  function enviarUma(acao, csrf) {
    var m = montar(acao);
    var cab = { "Accept": "application/json", "X-CSRF-Token": csrf };
    if (m.tipoConteudo) { cab["Content-Type"] = m.tipoConteudo; }
    var c = new AbortController();
    var t = setTimeout(function () { c.abort(); }, 60000);
    return fetch(acao.url, { method: "POST", headers: cab, body: m.corpo, credentials: "same-origin", signal: c.signal })
      .then(function (r) {
        clearTimeout(t);
        return r.json().catch(function () { return {}; }).then(function (d) { return { status: r.status, dados: d }; });
      }, function () { clearTimeout(t); return Promise.reject({ rede: true }); });
  }

  /* Envia tudo o que está pendente, em ordem. Para no primeiro erro de rede.
     Devolve {resultados: {id: {ok, erro, dados}}, offline: bool}. */
  function processar() {
    if (emAndamento) { return emAndamento; }
    emAndamento = listar().then(function (todas) {
      var pendentes = todas.filter(function (a) { return a.estado === "pendente"; });
      var saida = { resultados: {}, offline: false };
      if (!pendentes.length) { return saida; }
      return pegarCsrf().then(function (csrf) {
        var seq = Promise.resolve();
        pendentes.forEach(function (acao) {
          seq = seq.then(function () {
            if (saida.offline) { return; }
            return enviarUma(acao, csrf).then(function (r) {
              if (r.status >= 200 && r.status < 300 && r.dados.ok) {
                saida.resultados[acao.id] = { ok: true, dados: r.dados };
                return remover(acao.id);
              }
              if (r.status === 401 || r.status >= 500) { saida.offline = true; return; }
              if (r.status === 400 && !r.dados.erro) { saida.offline = true; return; } // token vencido: tenta de novo
              var erro = r.dados.erro || "O servidor recusou esta ação.";
              saida.resultados[acao.id] = { ok: false, erro: erro };
              acao.estado = "rejeitada";
              acao.erro = erro;
              return gravar(acao);
            }, function () { saida.offline = true; });
          });
        });
        return seq.then(function () { return saida; });
      }, function (x) { saida.offline = true; saida.semSessao = !!(x && x.semSessao); return saida; });
    }).then(function (s) { emAndamento = null; avisar(); return s; }, function (x) { emAndamento = null; throw x; });
    return emAndamento;
  }

  raiz.Fila = { adicionar: adicionar, listar: listar, remover: remover, processar: processar, meta: meta };
})(typeof self !== "undefined" ? self : window);
