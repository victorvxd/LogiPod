/* Tela "Ocorrência de entrega": a caixa de detalhes só fica disponível depois de marcar um tipo.
   O envio passa pela fila do aparelho: funciona sem internet e nunca duplica (identificador único). */
(function () {
  "use strict";

  var form = document.getElementById("form-reporte");
  var texto = document.getElementById("texto");
  if (!form || !texto) { return; }
  var botao = form.querySelector('button[type="submit"]');
  var erro = document.getElementById("aviso-reporte");

  function atualizar() {
    texto.disabled = form.querySelector('input[name="tipos"]:checked') === null;
  }

  function uuid() {
    if (window.crypto && window.crypto.randomUUID) { return window.crypto.randomUUID(); }
    return "r" + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
  }

  var clientId = uuid();

  function falhar(msg) {
    erro.textContent = msg;
    erro.hidden = false;
    botao.disabled = false;
  }

  form.addEventListener("change", atualizar);
  form.addEventListener("submit", function (evento) {
    evento.preventDefault();
    var tipos = Array.prototype.map.call(form.querySelectorAll('input[name="tipos"]:checked'), function (c) { return c.value; });
    if (!tipos.length) { falhar("Selecione ao menos um tipo de ocorrência."); return; }
    erro.hidden = true;
    botao.disabled = true;
    window.Fila.adicionar({
      tipo: "reporte",
      url: form.getAttribute("action") || window.location.pathname,
      itemId: form.getAttribute("data-item-id"),
      clientId: clientId,
      campos: { tipos: tipos, texto: texto.value }
    }).then(function (id) {
      return window.Fila.processar().then(function (res) {
        var r = res.resultados[id];
        if (r && r.ok) { window.location.href = form.getAttribute("data-ok-url"); return; }
        if (r && !r.ok) { window.Fila.remover(id); falhar(r.erro); return; }
        try { sessionStorage.setItem("toast", "Ocorrência salva no aparelho. Será enviada quando houver internet."); } catch (e) { /* ok */ }
        window.location.href = form.getAttribute("data-volta-url");
      });
    }).catch(function () { falhar("Não foi possível guardar a ocorrência neste aparelho."); });
  });
  atualizar();
})();
