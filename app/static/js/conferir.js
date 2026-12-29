/* Tela de conferência do pedido.
   - OK marca a mercadoria como conferida (fundo verde);
   - o botão vermelho abre o pop-up lateral para escolher o tipo do problema (+ detalhe opcional);
   - cada marcação é guardada no aparelho e enviada ao servidor (mesmo sem internet, vai quando o sinal voltar);
   - "Continuar" só avança com todas as mercadorias marcadas (o servidor confere de novo). */
(function () {
  "use strict";

  var lista = document.getElementById("mercadorias");
  var aviso = document.getElementById("aviso-conferencia");
  var continuar = document.getElementById("continuar");
  var painel = document.getElementById("painel-problema");
  var MSG_INCOMPLETO = "Marque todas as mercadorias como OK ou PROBLEMA para continuar.";

  var rotulosTipos = {};
  var linhaAtual = null;

  if (painel) {
    Array.prototype.forEach.call(painel.querySelectorAll('input[name="tipos"]'), function (caixa) {
      rotulosTipos[caixa.value] = caixa.nextElementSibling ? caixa.nextElementSibling.textContent : caixa.value;
    });
  }

  function mostrarAviso(texto) {
    if (!aviso) { return; }
    aviso.textContent = texto;
    aviso.hidden = !texto;
  }

  function sinalizarErro(texto) {
    if (painel && !painel.hidden) {
      var avisoPainel = document.getElementById("painel-aviso");
      avisoPainel.textContent = texto;
      avisoPainel.hidden = false;
    } else {
      mostrarAviso(texto);
    }
  }

  function enviar(linha, corpo) {
    // Local-first: mostra na hora, guarda no aparelho e envia assim que possível (mesmo sem internet).
    var url = linha.getAttribute("data-url");
    aplicar(linha, corpo.resultado, corpo.tipos || [], corpo.detalhe || "");
    mostrarAviso("");
    return window.Fila.adicionar({ tipo: "mercadoria", url: url, chave: url, json: true, campos: corpo }).then(function (id) {
      return window.Fila.processar().then(function (res) {
        var r = res.resultados[id];
        if (r && !r.ok) {
          sinalizarErro(r.erro + " Esta marcação não foi salva.");
          window.Fila.remover(id);
          return false;
        }
        return true;
      });
    });
  }

  function aplicar(linha, resultado, tipos, detalhe) {
    linha.setAttribute("data-resultado", resultado);
    linha.setAttribute("data-tipos", tipos.join(","));
    linha.setAttribute("data-detalhe", detalhe);
    linha.classList.remove("merc--ok", "merc--problema", "merc--faltando");
    linha.classList.add("merc--" + resultado);
    var texto = linha.querySelector(".merc__problema");
    if (resultado === "problema") {
      var nomes = tipos.map(function (t) { return rotulosTipos[t] || t; }).join(", ");
      texto.textContent = detalhe ? nomes + ": " + detalhe : nomes;
      texto.hidden = false;
    } else {
      texto.textContent = "";
      texto.hidden = true;
    }
  }

  window.aplicarMarcacao = aplicar;

  // ---- pop-up lateral ----------------------------------------------------------------
  function atualizarDetalhe() {
    var marcada = painel.querySelector('input[name="tipos"]:checked') !== null;
    document.getElementById("painel-detalhe-bloco").hidden = !marcada;
  }

  function abrirPainel(linha) {
    linhaAtual = linha;
    var tipos = (linha.getAttribute("data-tipos") || "").split(",");
    Array.prototype.forEach.call(painel.querySelectorAll('input[name="tipos"]'), function (caixa) {
      caixa.checked = tipos.indexOf(caixa.value) !== -1;
    });
    document.getElementById("painel-detalhe").value = linha.getAttribute("data-detalhe") || "";
    document.getElementById("painel-mercadoria").textContent = linha.querySelector(".merc__desc").textContent;
    document.getElementById("painel-aviso").hidden = true;
    atualizarDetalhe();
    painel.hidden = false;
    var primeira = painel.querySelector('input[name="tipos"]');
    if (primeira) { primeira.focus(); }
  }

  function fecharPainel() {
    painel.hidden = true;
    var origem = linhaAtual && linhaAtual.querySelector('[data-acao="problema"]');
    linhaAtual = null;
    if (origem) { origem.focus(); }
  }

  if (lista) {
    lista.addEventListener("click", function (evento) {
      var botao = evento.target.closest("button[data-acao]");
      if (!botao) { return; }
      var linha = botao.closest(".merc");
      if (botao.getAttribute("data-acao") === "ok") {
        enviar(linha, { resultado: "ok" });
      } else {
        abrirPainel(linha);
      }
    });
  }

  if (painel) {
    painel.addEventListener("change", atualizarDetalhe);
    painel.addEventListener("click", function (evento) {
      if (evento.target.hasAttribute("data-fechar")) { fecharPainel(); }
    });
    document.addEventListener("keydown", function (evento) {
      if (evento.key === "Escape" && !painel.hidden) { fecharPainel(); }
    });
    document.getElementById("painel-salvar").addEventListener("click", function () {
      var tipos = Array.prototype.map.call(painel.querySelectorAll('input[name="tipos"]:checked'), function (c) { return c.value; });
      var avisoPainel = document.getElementById("painel-aviso");
      if (!tipos.length) {
        avisoPainel.textContent = "Marque ao menos um tipo de problema.";
        avisoPainel.hidden = false;
        return;
      }
      avisoPainel.hidden = true;
      var linha = linhaAtual;
      enviar(linha, { resultado: "problema", tipos: tipos, detalhe: document.getElementById("painel-detalhe").value }).then(function (ok) {
        if (ok) { fecharPainel(); }
      });
    });
  }

  // ---- continuar -----------------------------------------------------------------------
  if (continuar && lista) {
    continuar.addEventListener("click", function (evento) {
      var vazias = Array.prototype.filter.call(lista.querySelectorAll(".merc"), function (linha) {
        return !linha.getAttribute("data-resultado");
      });
      if (!vazias.length) { return; }
      evento.preventDefault();
      vazias.forEach(function (linha) { linha.classList.add("merc--faltando"); });
      mostrarAviso(MSG_INCOMPLETO);
      vazias[0].scrollIntoView({ block: "center" });
    });
  }
})();
