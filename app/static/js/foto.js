/* Tela de finalização do pedido: foto obrigatória do canhoto assinado.
   - o botão abre direto a CÂMERA do celular;
   - a foto é reduzida no aparelho (lado maior 2000 px, JPEG) para enviar rápido;
   - ao finalizar, tudo é guardado na fila do aparelho e enviado na hora; sem internet, vai quando o sinal voltar. */
(function () {
  "use strict";

  var form = document.getElementById("form-finalizar");
  var entrada = document.getElementById("foto");
  var nome = document.getElementById("foto-nome");
  var previa = document.getElementById("foto-previa");
  var aviso = document.getElementById("aviso-foto");
  var botao = document.getElementById("finalizar");
  if (!form || !entrada) { return; }

  var LADO_MAX = 2000;
  var reduzida = null; // Blob JPEG pronto para enviar

  function reduzir(arquivo) {
    return new Promise(function (ok) {
      var img = new Image();
      var url = URL.createObjectURL(arquivo);
      img.onload = function () {
        var escala = Math.min(1, LADO_MAX / Math.max(img.naturalWidth, img.naturalHeight));
        var c = document.createElement("canvas");
        c.width = Math.max(1, Math.round(img.naturalWidth * escala));
        c.height = Math.max(1, Math.round(img.naturalHeight * escala));
        c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
        URL.revokeObjectURL(url);
        c.toBlob(function (b) { ok(b || arquivo); }, "image/jpeg", 0.85);
      };
      // Formato que o navegador não abre: manda o original e deixa o servidor validar.
      img.onerror = function () { URL.revokeObjectURL(url); ok(arquivo); };
      img.src = url;
    });
  }

  entrada.addEventListener("change", function () {
    var arquivo = entrada.files && entrada.files[0];
    aviso.hidden = true;
    reduzida = null;
    if (!arquivo) {
      nome.hidden = true;
      previa.hidden = true;
      return;
    }
    nome.textContent = "Foto tirada: " + arquivo.name;
    nome.hidden = false;
    reduzir(arquivo).then(function (b) {
      reduzida = b;
      var leitor = new FileReader();
      leitor.onload = function () { previa.src = leitor.result; previa.hidden = false; };
      leitor.readAsDataURL(b);
    });
  });

  function campo(id) { var e = document.getElementById(id); return e ? e.value : ""; }

  form.addEventListener("submit", function (evento) {
    evento.preventDefault();
    if (!entrada.files || !entrada.files.length) {
      aviso.hidden = false;
      aviso.scrollIntoView({ block: "center" });
      return;
    }
    botao.disabled = true;
    botao.textContent = "Salvando…";
    var itemId = form.getAttribute("data-item-id");
    var pronto = reduzida ? Promise.resolve(reduzida) : reduzir(entrada.files[0]);
    pronto.then(function (foto) {
      return window.Fila.adicionar({
        tipo: "finalizar",
        url: form.getAttribute("action") || window.location.pathname,
        itemId: itemId,
        campos: {
          recebedor_nome: campo("recebedor_nome"),
          recebedor_funcao: campo("recebedor_funcao"),
          recebedor_documento: campo("recebedor_documento")
        },
        foto: foto
      });
    }).then(function (id) {
      return window.Fila.processar().then(function (res) {
        var r = res.resultados[id];
        if (r && r.ok) { window.location.href = form.getAttribute("data-ok-url"); return; }
        if (r && !r.ok) {
          window.Fila.remover(id);
          aviso.textContent = r.erro;
          aviso.hidden = false;
          botao.disabled = false;
          botao.textContent = "Finalizar";
          return;
        }
        // Sem internet: fica guardado no aparelho e segue para a lista de pedidos.
        try { sessionStorage.setItem("toast", "Entrega salva no aparelho. Será enviada quando houver internet."); } catch (e) { /* ok */ }
        window.location.href = form.getAttribute("data-volta-url");
      });
    }).catch(function () {
      aviso.textContent = "Não foi possível guardar a entrega neste aparelho. Tente de novo.";
      aviso.hidden = false;
      botao.disabled = false;
      botao.textContent = "Finalizar";
    });
  });
})();
