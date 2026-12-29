/* Tela "Rota": mapa (Google Maps) com a empresa (saída), as paradas numeradas e a posição do motorista em tempo real.
   - Se o gestor definiu a ordem no painel, o app só desenha o caminho;
   - se não, o botão "Calcular rota" descobre a localização dos clientes (CEP/endereço), escolhe a ordem mais curta
     partindo da empresa e terminando na última entrega, desenha o caminho pelas ruas e envia ao painel.
   Sem chave do Google, a tela mostra a lista de paradas e o botão "Abrir no Google Maps". */
(function () {
  "use strict";

  var raiz = document.getElementById("rota");
  if (!raiz) { return; }
  var urlDados = raiz.getAttribute("data-dados");
  var urlSalvar = raiz.getAttribute("data-salvar");
  var chave = raiz.getAttribute("data-chave");
  var nonce = raiz.getAttribute("data-nonce");
  var empresaOk = raiz.getAttribute("data-empresa-ok") === "1";

  var elMapa = document.getElementById("mapa");
  var elAviso = document.getElementById("rota-aviso");
  var elResumo = document.getElementById("rota-resumo");
  var elLista = document.getElementById("rota-lista");
  var btnCalcular = document.getElementById("rota-calcular");
  var btnAbrir = document.getElementById("rota-abrir");
  var elOrigem = document.getElementById("rota-origem");
  var meta = document.querySelector('meta[name="csrf-token"]');

  var dados = null;
  var mapa = null, servico = null, desenho = null, marcadores = [], meu = null;

  function aviso(texto) { elAviso.textContent = texto || ""; elAviso.hidden = !texto; }

  // ------------------------------------------------------------------ utilidades
  function dist(a, b) {
    var R = 6371, rad = Math.PI / 180;
    var dLat = (b.lat - a.lat) * rad, dLng = (b.lng - a.lng) * rad;
    var h = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
            Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * Math.sin(dLng / 2) * Math.sin(dLng / 2);
    return 2 * R * Math.asin(Math.sqrt(h));
  }

  /* Menor caminho que sai da empresa e passa por todas as paradas, terminando na última (qualquer uma).
     Até 12 paradas: resultado exato (programação dinâmica). Acima: vizinho mais próximo + melhoria 2-opt. */
  function ordenar(origem, pts) {
    var n = pts.length;
    if (n <= 1) { return pts.map(function (_, i) { return i; }); }
    var d = function (i, j) { return dist(pts[i], pts[j]); };
    if (n <= 12) {
      var total = 1 << n, INF = 1e18, custo = [], pai = [];
      for (var m = 0; m < total; m++) { custo.push(new Array(n).fill(INF)); pai.push(new Array(n).fill(-1)); }
      for (var i = 0; i < n; i++) { custo[1 << i][i] = dist(origem, pts[i]); }
      for (var mask = 1; mask < total; mask++) {
        for (var u = 0; u < n; u++) {
          if (!(mask & (1 << u)) || custo[mask][u] >= INF) { continue; }
          for (var v = 0; v < n; v++) {
            if (mask & (1 << v)) { continue; }
            var nm = mask | (1 << v), c = custo[mask][u] + d(u, v);
            if (c < custo[nm][v]) { custo[nm][v] = c; pai[nm][v] = u; }
          }
        }
      }
      var cheio = total - 1, fim = 0;
      for (var k = 1; k < n; k++) { if (custo[cheio][k] < custo[cheio][fim]) { fim = k; } }
      var seq = [], atual = fim, mk = cheio;
      while (atual !== -1) { seq.push(atual); var p = pai[mk][atual]; mk ^= (1 << atual); atual = p; }
      return seq.reverse();
    }
    var livres = pts.map(function (_, i) { return i; }), rota = [], ref = origem;
    while (livres.length) {
      var melhor = 0;
      for (var q = 1; q < livres.length; q++) { if (dist(ref, pts[livres[q]]) < dist(ref, pts[livres[melhor]])) { melhor = q; } }
      var esc = livres.splice(melhor, 1)[0]; rota.push(esc); ref = pts[esc];
    }
    var comp = function (r) { var t = dist(origem, pts[r[0]]); for (var x = 1; x < r.length; x++) { t += d(r[x - 1], r[x]); } return t; };
    var melhorou = true;
    while (melhorou) {
      melhorou = false;
      for (var a = 0; a < rota.length - 1; a++) {
        for (var b = a + 1; b < rota.length; b++) {
          var nova = rota.slice(0, a).concat(rota.slice(a, b + 1).reverse(), rota.slice(b + 1));
          if (comp(nova) + 1e-9 < comp(rota)) { rota = nova; melhorou = true; }
        }
      }
    }
    return rota;
  }

  function codificar(pontos) { // polyline codificada (formato do Google) a partir de [{lat,lng}]
    var saida = "", la = 0, ln = 0;
    function cod(v) {
      v = v < 0 ? ~(v << 1) : (v << 1);
      var s = "";
      while (v >= 0x20) { s += String.fromCharCode((0x20 | (v & 0x1f)) + 63); v >>= 5; }
      return s + String.fromCharCode(v + 63);
    }
    pontos.forEach(function (p) {
      var nla = Math.round(p.lat * 1e5), nln = Math.round(p.lng * 1e5);
      saida += cod(nla - la) + cod(nln - ln); la = nla; ln = nln;
    });
    return saida;
  }

  function enderecoDe(p) {
    return [p.endereco, p.bairro, p.cidade, p.cep, "Brasil"].filter(Boolean).join(", ");
  }

  function linkMapas() {
    var e = dados.empresa, ps = dados.paradas.filter(function (p) { return !p.entregue; });
    if (!ps.length) { return null; }
    var ponto = function (p) { return p.lat !== null && p.lng !== null ? p.lat + "," + p.lng : encodeURIComponent(enderecoDe(p)); };
    var origem = e.lat !== null && e.lng !== null ? e.lat + "," + e.lng : encodeURIComponent(e.endereco || e.nome);
    var ult = ps[ps.length - 1];
    var url = "https://www.google.com/maps/dir/?api=1&travelmode=driving&origin=" + origem + "&destination=" + ponto(ult);
    var meio = ps.slice(0, -1).slice(0, 8).map(ponto);
    if (meio.length) { url += "&waypoints=" + meio.join("%7C"); }
    return url;
  }

  // ------------------------------------------------------------------ lista
  function pintarLista() {
    elLista.textContent = "";
    dados.paradas.forEach(function (p, i) {
      var li = document.createElement("li");
      li.className = "rota-lista__item" + (p.entregue ? " rota-lista__item--feito" : "");
      var n = document.createElement("span");
      n.className = "rota-lista__num"; n.textContent = String(p.parada || i + 1);
      var corpo = document.createElement("div");
      var t = document.createElement("strong"); t.textContent = "Pedido Nº" + p.pedido + " · " + p.razao_social;
      var e = document.createElement("div"); e.textContent = [p.endereco, p.bairro, p.cidade].filter(Boolean).join(" · ");
      corpo.appendChild(t); corpo.appendChild(e);
      if (p.lat === null && !p.entregue && window.google) {
        var s = document.createElement("div"); s.className = "rota-lista__sem"; s.textContent = "Localização ainda não encontrada"; corpo.appendChild(s);
      }
      li.appendChild(n); li.appendChild(corpo); elLista.appendChild(li);
    });
    var url = linkMapas();
    btnAbrir.hidden = !url;
    if (url) { btnAbrir.href = url; }
    var o = dados.origem;
    elOrigem.hidden = !o;
    elOrigem.textContent = o === "gestor" ? "Ordem das paradas definida pela empresa." : o === "motorista" ? "Rota calculada neste aparelho." : "";
    btnCalcular.hidden = !(o !== "gestor" && chave && empresaOk && dados.paradas.length);
    btnCalcular.textContent = o === "motorista" ? "Recalcular rota" : "Calcular rota";
  }

  // ------------------------------------------------------------------ mapa
  function carregarMaps() {
    return new Promise(function (ok, falha) {
      if (window.google && window.google.maps) { ok(); return; }
      window.__mapaPronto = ok;
      var s = document.createElement("script");
      s.src = "https://maps.googleapis.com/maps/api/js?key=" + encodeURIComponent(chave) + "&callback=__mapaPronto&loading=async&language=pt-BR&region=BR";
      s.async = true; s.setAttribute("nonce", nonce);
      s.onerror = function () { falha(new Error("maps")); };
      document.head.appendChild(s);
    });
  }

  function geocodificar(geocoder, p) {
    return new Promise(function (ok) {
      geocoder.geocode({ address: enderecoDe(p), region: "BR" }, function (res, status) {
        if (status === "OK" && res && res[0]) {
          var l = res[0].geometry.location; ok({ lat: l.lat(), lng: l.lng() });
        } else { ok(null); }
      });
    });
  }

  function limparMarcadores() { marcadores.forEach(function (m) { m.setMap(null); }); marcadores = []; }

  function desenhar(ajustar) {
    limparMarcadores();
    var g = window.google.maps, limites = new g.LatLngBounds(), tem = false;
    var e = dados.empresa;
    if (e.lat !== null && e.lng !== null) {
      marcadores.push(new g.Marker({ map: mapa, position: { lat: e.lat, lng: e.lng }, title: e.nome, label: "E" }));
      limites.extend({ lat: e.lat, lng: e.lng }); tem = true;
    }
    dados.paradas.forEach(function (p, i) {
      if (p.lat === null || p.lng === null) { return; }
      marcadores.push(new g.Marker({
        map: mapa, position: { lat: p.lat, lng: p.lng }, title: p.razao_social,
        label: String(p.parada || i + 1), opacity: p.entregue ? 0.5 : 1
      }));
      limites.extend({ lat: p.lat, lng: p.lng }); tem = true;
    });
    if (tem && ajustar) { mapa.fitBounds(limites, 48); }
  }

  function tracar() {
    var g = window.google.maps, e = dados.empresa;
    var ps = dados.paradas.filter(function (p) { return !p.entregue && p.lat !== null && p.lng !== null; });
    if (!ps.length || e.lat === null || e.lng === null) { return Promise.resolve(null); }
    var meios = ps.slice(0, -1).slice(0, 23).map(function (p) { return { location: { lat: p.lat, lng: p.lng }, stopover: true }; });
    var ult = ps[Math.min(ps.length, 24) - 1];
    return new Promise(function (ok) {
      servico.route({
        origin: { lat: e.lat, lng: e.lng }, destination: { lat: ult.lat, lng: ult.lng },
        waypoints: meios, travelMode: g.TravelMode.DRIVING, optimizeWaypoints: false
      }, function (res, status) {
        if (status !== "OK" || !res.routes[0]) { ok(null); return; }
        desenho.setDirections(res);
        var r = res.routes[0], dist_ = 0, dur = 0;
        r.legs.forEach(function (l) { dist_ += l.distance.value; dur += l.duration.value; });
        ok({ distancia_m: dist_, duracao_s: dur, polilinha: codificar(r.overview_path.map(function (p) { return { lat: p.lat(), lng: p.lng() }; })) });
      });
    });
  }

  function resumo(t) {
    elResumo.hidden = !t;
    if (!t) { return; }
    var km = (t.distancia_m / 1000).toFixed(1).replace(".", ","), min = Math.round(t.duracao_s / 60);
    var h = Math.floor(min / 60), m = min % 60;
    elResumo.textContent = "Distância: " + km + " km · Tempo estimado: " + (h ? h + " h " : "") + m + " min (sem paradas)";
  }

  // ------------------------------------------------------------------ calcular
  function calcular() {
    aviso("");
    btnCalcular.disabled = true;
    btnCalcular.textContent = "Calculando…";
    var geocoder = new window.google.maps.Geocoder();
    var novos = [];
    var faltam = dados.paradas.filter(function (p) { return !p.entregue && (p.lat === null || p.lng === null); });
    faltam.reduce(function (seq, p) {
      return seq.then(function () {
        return geocodificar(geocoder, p).then(function (c) { if (c) { p.lat = c.lat; p.lng = c.lng; novos.push({ item_id: p.item_id, lat: c.lat, lng: c.lng }); } });
      });
    }, Promise.resolve()).then(function () {
      var abertas = dados.paradas.filter(function (p) { return !p.entregue; });
      var ok = abertas.filter(function (p) { return p.lat !== null; });
      var sem = abertas.length - ok.length;
      if (!ok.length) { throw new Error("Não foi possível localizar os endereços dos clientes."); }
      var ordem = ordenar(dados.empresa, ok).map(function (i) { return ok[i]; });
      var feitas = dados.paradas.filter(function (p) { return p.entregue; });
      var semLoc = abertas.filter(function (p) { return p.lat === null; });
      // Entregues ficam primeiro (já foram), depois a rota calculada, e por fim as sem localização.
      dados.paradas = feitas.concat(ordem, semLoc);
      dados.paradas.forEach(function (p, i) { p.parada = i + 1; });
      desenhar(true);
      return tracar().then(function (t) {
        resumo(t);
        dados.origem = "motorista";
        pintarLista();
        if (sem) { aviso(sem + " pedido(s) ficaram sem localização e foram colocados no fim da lista."); }
        return fetch(urlSalvar, {
          method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json", "Accept": "application/json", "X-CSRF-Token": meta ? meta.getAttribute("content") : "" },
          body: JSON.stringify({
            ordem: dados.paradas.map(function (p) { return p.item_id; }),
            polilinha: t ? t.polilinha : null, distancia_m: t ? t.distancia_m : null, duracao_s: t ? t.duracao_s : null, geocodes: novos
          })
        }).then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) {
          if (!r.ok || !d.ok) { aviso((d.erro || "Não foi possível enviar a rota ao painel.") + " A rota está só neste aparelho."); }
        }); }, function () { aviso("Sem internet para enviar a rota ao painel. Ela está só neste aparelho."); });
      });
    }).catch(function (x) {
      aviso(x && x.message ? x.message : "Não foi possível calcular a rota.");
    }).then(function () { btnCalcular.disabled = false; btnCalcular.textContent = "Recalcular rota"; });
  }

  // ------------------------------------------------------------------ posição do motorista
  function acompanharMotorista() {
    if (!("geolocation" in navigator)) { return; }
    var g = window.google.maps;
    navigator.geolocation.watchPosition(function (pos) {
      var ll = { lat: pos.coords.latitude, lng: pos.coords.longitude };
      if (!meu) {
        meu = new g.Marker({
          map: mapa, position: ll, title: "Você está aqui", zIndex: 999,
          icon: { path: g.SymbolPath.CIRCLE, scale: 8, fillColor: "#1a73e8", fillOpacity: 1, strokeColor: "#fff", strokeWeight: 3 }
        });
      } else { meu.setPosition(ll); }
    }, function () { /* sem permissão: o mapa funciona sem a bolinha azul */ }, { enableHighAccuracy: true, maximumAge: 5000 });
  }

  // ------------------------------------------------------------------ início
  fetch(urlDados, { credentials: "same-origin", headers: { "Accept": "application/json" } })
    .then(function (r) { if (!r.ok) { throw new Error("dados"); } return r.json(); })
    .then(function (d) {
      dados = d;
      pintarLista();
      if (!empresaOk) { aviso("O endereço de saída da empresa ainda não foi configurado no servidor; o mapa não pode traçar a rota."); }
      if (!chave) {
        elMapa.hidden = true;
        aviso("Mapa indisponível: a chave do Google Maps não foi configurada. Você ainda pode abrir a rota no Google Maps.");
        return;
      }
      return carregarMaps().then(function () {
        var g = window.google.maps;
        mapa = new g.Map(elMapa, { center: { lat: -14.2, lng: -51.9 }, zoom: 4, mapTypeControl: false, streetViewControl: false, fullscreenControl: false });
        servico = new g.DirectionsService();
        desenho = new g.DirectionsRenderer({ map: mapa, suppressMarkers: true, preserveViewport: true });
        desenhar(true);
        acompanharMotorista();
        if (dados.origem && empresaOk) { tracar().then(resumo); }
        btnCalcular.addEventListener("click", calcular);
      });
    })
    .catch(function () {
      elMapa.hidden = true;
      aviso("Não foi possível carregar o mapa. Verifique a internet. A lista de paradas continua abaixo.");
    });
})();
