"""Telas do motorista (fluxo do protótipo) e o formulário de login, que serve também ao vendedor."""
from __future__ import annotations

import re
import secrets
from math import ceil
from urllib.parse import quote

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

from . import auth, documents, rastreio, rota as rota_svc, services, timeutil
from .auth import login_required
from .db import get_db
from .services import ConfirmacaoNecessaria, ErroRegra

bp = Blueprint("motorista", __name__)

_DOCUMENTOS = {"nf": "nf_arquivo"}


# --------------------------------------------------------------------------- ajudantes de template
@bp.app_template_global()
def rotulo_status(status: str) -> str:
    return services.ROTULO_STATUS.get(status, status)


@bp.app_template_global()
def mapa_url(item) -> str:
    partes = [item["endereco"], item["bairro"], item["cidade"]]
    consulta = ", ".join(p for p in partes if p)
    return "https://www.google.com/maps/search/?api=1&query=" + quote(consulta)


def _numero_internacional(telefone: str | None) -> str:
    """Só dígitos, com o código do Brasil (55) quando o número vier sem ele. '' se não der para usar."""
    digitos = re.sub(r"\D", "", telefone or "").lstrip("0")
    if len(digitos) in (10, 11):
        digitos = "55" + digitos
    return digitos if 12 <= len(digitos) <= 15 else ""


@bp.app_template_global()
def link_ligar(telefone: str | None) -> str:
    numero = _numero_internacional(telefone)
    return f"tel:+{numero}" if numero else ""


@bp.app_template_global()
def link_whatsapp(telefone: str | None) -> str:
    numero = _numero_internacional(telefone)
    return f"https://wa.me/{numero}" if numero else ""


@bp.app_template_global()
def rotulos_conferencia(tipos) -> list[str]:
    return [services.TIPOS_CONFERENCIA.get(t, t) for t in tipos or []]


@bp.app_template_global()
def rotulos_reporte(tipos_csv: str | None) -> list[str]:
    return services.rotulos_dos_tipos(tipos_csv, services.TIPOS_REPORTE)


@bp.app_template_filter("qtd")
def formatar_quantidade(valor) -> str:
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return str(valor or "")
    return str(int(numero)) if numero.is_integer() else f"{numero:.3f}".rstrip("0").replace(".", ",")


def _feito_em(corpo=None):
    """Hora em que o motorista fez a ação (vem do celular; pode chegar atrasada se ele estava sem internet)."""
    bruto = (corpo or {}).get("feito_em") if isinstance(corpo, dict) else request.form.get("feito_em")
    return timeutil.instante_do_cliente(bruto)


def _erro_json(exc: ErroRegra):
    return jsonify(ok=False, erro=exc.mensagem, codigo=exc.codigo), exc.http


def _fora_do_link(embarque_id: int) -> bool:
    """Quem entrou pelo link só enxerga o embarque do link."""
    return g.get("link_embarque_id") is not None and g.link_embarque_id != embarque_id


def _item_ou_404(item_id: int):
    item = services.obter_item(get_db(), item_id, g.motorista["id"])
    if item is None or _fora_do_link(item["embarque_id"]):
        abort(404)
    return item


def _embarque_ou_404(embarque_id: int):
    embarque = services.obter_embarque(get_db(), embarque_id, g.motorista["id"])
    if embarque is None or _fora_do_link(embarque_id):
        abort(404)
    return embarque


# --------------------------------------------------------------------------- sessão
@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.motorista is not None or g.vendedor is not None:
        return redirect(auth.tela_inicial())
    erro, status = None, 200
    if request.method == "POST":
        usuario = (request.form.get("usuario") or "").strip()
        senha = request.form.get("senha") or ""
        espera = auth.segundos_bloqueado(usuario)
        if espera:
            erro, status = f"Muitas tentativas. Tente novamente em {ceil(espera / 60)} min.", 429
        else:
            achado = auth.autenticar(get_db(), usuario, senha)
            if achado is None:
                auth.registrar_falha(usuario)
                erro, status = "Usuário ou senha incorretos.", 401
            else:
                perfil, pessoa = achado
                auth.limpar_falhas(usuario)
                auth.iniciar_sessao(perfil, pessoa)
                destino = auth.destino_seguro(request.args.get("next"))
                if perfil == "vendedor":
                    # O vendedor só tem a própria área; qualquer outro destino é ignorado.
                    destino = destino if destino and destino.startswith("/vendedor") else url_for("vendedor.home")
                return redirect(destino or url_for("motorista.home"))
    return render_template("login.html", erro=erro), status


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("motorista.login"))


# --------------------------------------------------------------------------- embarques
@bp.get("/")
def home():
    if g.vendedor is not None:
        return redirect(url_for("vendedor.home"))
    if g.motorista is None:
        return redirect(url_for("motorista.login"))
    if g.link_embarque_id:
        return redirect(auth.tela_inicial())
    return render_template("home.html")


@bp.get("/embarques/ativos")
@login_required
def embarques_ativos():
    if g.link_embarque_id:
        return redirect(auth.tela_inicial())
    lista = services.listar_embarques(get_db(), g.motorista["id"], ativos=True)
    return render_template("embarques_lista.html", titulo="Embarques ativos", embarques=lista, fechados=False)


@bp.get("/embarques/fechados")
@login_required
def embarques_fechados():
    if g.link_embarque_id:
        return redirect(auth.tela_inicial())
    lista = services.listar_embarques(get_db(), g.motorista["id"], ativos=False)
    return render_template("embarques_lista.html", titulo="Embarques fechados", embarques=lista, fechados=True)


@bp.post("/embarques/<int:embarque_id>/abrir")
@login_required
def abrir_embarque(embarque_id: int):
    if _fora_do_link(embarque_id):
        abort(404)
    try:
        services.abrir_embarque(get_db(), embarque_id, g.motorista["id"])
    except ErroRegra as exc:
        if exc.http == 404:
            abort(404)
        flash(exc.mensagem, "erro")
        return redirect(auth.tela_inicial() if g.link_embarque_id else url_for("motorista.embarques_ativos"))
    return redirect(url_for("motorista.embarque", embarque_id=embarque_id))


@bp.get("/embarques/<int:embarque_id>")
@login_required
def embarque(embarque_id: int):
    e = _embarque_ou_404(embarque_id)
    itens = services.itens_do_embarque(get_db(), embarque_id)
    abertos = sum(1 for i in itens if i["status"] == "aberto")
    return render_template(
        "embarque.html", e=e, itens=itens, abertos=abertos,
        pacote_url=url_for("pwa.pacote", embarque_id=embarque_id) if e["status"] == "em_andamento" else None,
        rastreio={
            "posicao": url_for("motorista.rastreio_posicao", embarque_id=embarque_id),
            "consentir": url_for("motorista.rastreio_consentir", embarque_id=embarque_id),
            "consentido": bool(e["rastreio_consentido_em"]),
        } if e["status"] == "em_andamento" else None,
    )


@bp.post("/embarques/<int:embarque_id>/finalizar")
@login_required
def finalizar_embarque(embarque_id: int):
    if _fora_do_link(embarque_id):
        abort(404)
    confirmar = request.form.get("confirmar") == "1"
    json_ = auth.quer_json()
    try:
        novo = services.finalizar_embarque(
            get_db(), embarque_id, g.motorista["id"], confirmar_parcial=confirmar,
            agora=_feito_em(), momento_servidor=timeutil.agora(),
        )
    except ConfirmacaoNecessaria as exc:
        if json_:
            return jsonify(ok=False, codigo="confirmacao_necessaria", abertos=exc.abertos, erro="Há pedidos em aberto."), 409
        e = _embarque_ou_404(embarque_id)
        return render_template("finalizar_confirmar.html", e=e, abertos=exc.abertos)
    except ErroRegra as exc:
        if json_:
            return _erro_json(exc)
        if exc.http == 404:
            abort(404)
        flash(exc.mensagem, "erro")
        return redirect(url_for("motorista.embarque", embarque_id=embarque_id))
    if g.link_embarque_id:
        # O link deixa de valer ao finalizar: a sessão acaba e a tela explica.
        token = session.get("link_token")
        session.clear()
        destino = url_for("link.abrir", token=token)
        if json_:
            return jsonify(ok=True, status=novo, encerrado=True, redirecionar=destino)
        return redirect(destino)
    if json_:
        return jsonify(ok=True, status=novo, encerrado=False)
    if novo == "finalizado":
        flash("Embarque finalizado.", "ok")
    else:
        flash("Embarque finalizado parcialmente: restaram pedidos pendentes.", "ok")
    return redirect(url_for("motorista.embarques_fechados"))


# --------------------------------------------------------------------------- rota
@bp.get("/embarques/<int:embarque_id>/rota")
@login_required
def rota(embarque_id: int):
    e = _embarque_ou_404(embarque_id)
    g.maps_nonce = secrets.token_urlsafe(16)  # a política de segurança desta tela libera só o Google Maps
    return render_template(
        "rota.html", e=e, nonce=g.maps_nonce, chave=current_app.config.get("GOOGLE_MAPS_KEY") or "",
        empresa_ok=current_app.config.get("EMPRESA_LAT") is not None and current_app.config.get("EMPRESA_LNG") is not None,
    )


@bp.get("/embarques/<int:embarque_id>/rota.json")
@login_required
def rota_dados(embarque_id: int):
    e = _embarque_ou_404(embarque_id)
    return jsonify(rota_svc.obter(get_db(), current_app.config, e))


@bp.post("/embarques/<int:embarque_id>/rota/calculada")
@login_required
def rota_calculada(embarque_id: int):
    _embarque_ou_404(embarque_id)
    c = request.get_json(silent=True) or {}
    try:
        res = rota_svc.salvar_calculada(
            get_db(), embarque_id, g.motorista["id"], c.get("ordem"), c.get("polilinha"),
            c.get("distancia_m"), c.get("duracao_s"), c.get("geocodes"), timeutil.agora(),
        )
    except ErroRegra as exc:
        return _erro_json(exc)
    return jsonify(ok=True, **res)


# --------------------------------------------------------------------------- rastreio
@bp.post("/embarques/<int:embarque_id>/rastreio/consentir")
@login_required
def rastreio_consentir(embarque_id: int):
    _embarque_ou_404(embarque_id)
    rastreio.consentir(get_db(), embarque_id, g.motorista["id"])
    return jsonify(ok=True)


@bp.post("/embarques/<int:embarque_id>/posicao")
@login_required
def rastreio_posicao(embarque_id: int):
    """O celular manda a posição a cada ~20 s enquanto o app está aberto (aceita lote de pontos atrasados)."""
    _embarque_ou_404(embarque_id)
    corpo = request.get_json(silent=True) or {}
    try:
        res = rastreio.registrar_posicoes(get_db(), embarque_id, g.motorista["id"], corpo.get("pontos"), timeutil.agora())
    except ErroRegra as exc:
        return _erro_json(exc)
    return jsonify(ok=True, **res)


# --------------------------------------------------------------------------- pedido
@bp.get("/itens/<int:item_id>")
@login_required
def pedido(item_id: int):
    item = _item_ou_404(item_id)
    base = current_app.config["DATA_DIR"]
    return render_template(
        "pedido.html",
        item=item,
        tem_nf=documents.resolver(base, item["nf_arquivo"]) is not None,
    )


@bp.get("/itens/<int:item_id>/documentos/<tipo>.pdf")
@login_required
def baixar_documento(item_id: int, tipo: str):
    """Botão NF: baixa a cópia em PDF emitida pelo sistema da empresa."""
    coluna = _DOCUMENTOS.get(tipo)
    if coluna is None:
        abort(404)
    item = _item_ou_404(item_id)
    caminho = documents.resolver(current_app.config["DATA_DIR"], item[coluna])
    if caminho is None:
        abort(404)
    return send_file(
        caminho, mimetype="application/pdf", as_attachment=True, download_name=f"{tipo}_pedido_{item['pedido_numero']}.pdf"
    )


# --------------------------------------------------------------------------- conferência
def _tela_conferencia(item_id: int, **extras):
    item = _item_ou_404(item_id)
    mercadorias = services.mercadorias_do_item(get_db(), item_id)
    return render_template(
        "conferir.html",
        item=item,
        mercadorias=mercadorias,
        tipos_conferencia=services.TIPOS_CONFERENCIA,
        **extras,
    )


@bp.get("/itens/<int:item_id>/conferir")
@login_required
def conferir(item_id: int):
    item = _item_ou_404(item_id)
    if item["status"] == "entregue":
        return redirect(url_for("motorista.pedido_conferido", item_id=item_id))
    if item["embarque_status"] != "em_andamento":
        flash("Só é possível conferir pedidos de embarques em andamento.", "erro")
        return redirect(url_for("motorista.pedido", item_id=item_id))
    return _tela_conferencia(item_id, incompleto=request.args.get("incompleto") == "1")


@bp.post("/itens/<int:item_id>/conferir/<int:mercadoria_id>")
@login_required
def marcar_mercadoria(item_id: int, mercadoria_id: int):
    """Chamado por fetch() da tela de conferência (cada marcação é salva direto no servidor)."""
    corpo = request.get_json(silent=True)
    if not isinstance(corpo, dict):
        return jsonify(ok=False, erro="Requisição inválida."), 400
    try:
        dados = services.marcar_mercadoria(
            get_db(), current_app.config, item_id, g.motorista["id"], mercadoria_id,
            corpo.get("resultado"), corpo.get("tipos"), corpo.get("detalhe"),
            agora=_feito_em(corpo), momento_servidor=timeutil.agora(),
        )
    except ErroRegra as exc:
        return jsonify(ok=False, erro=exc.mensagem, codigo=exc.codigo), exc.http
    return jsonify(ok=True, **dados)


@bp.get("/itens/<int:item_id>/conferido")
@login_required
def pedido_conferido(item_id: int):
    item = _item_ou_404(item_id)
    if item["status"] != "entregue":
        return redirect(url_for("motorista.pedido", item_id=item_id))
    return render_template(
        "conferido.html",
        titulo_pagina=f"Pedido conferido · Nº{item['pedido_numero']}",
        cabecalho=f"Pedido Nº{item['pedido_numero']}",
        voltar_url=url_for("motorista.embarque", embarque_id=item["embarque_id"]),
        voltar_texto="Voltar ao embarque",
        entregue_em=item["entregue_em"],
        mercadorias=services.mercadorias_do_item(get_db(), item_id),
        motorista_nome=None,
        tem_problema=bool(item["tem_problema"]),
    )


# --------------------------------------------------------------------------- finalização do pedido
@bp.route("/itens/<int:item_id>/finalizar", methods=["GET", "POST"])
@login_required
def finalizar_pedido(item_id: int):
    item = _item_ou_404(item_id)
    if item["status"] == "entregue":
        return redirect(url_for("motorista.entrega_confirmada", item_id=item_id))
    if item["embarque_status"] != "em_andamento":
        flash("Só é possível finalizar pedidos de embarques em andamento.", "erro")
        return redirect(url_for("motorista.pedido", item_id=item_id))
    json_ = auth.quer_json()
    if request.method == "POST" and not json_ and services.mercadorias_sem_marcar(services.mercadorias_do_item(get_db(), item_id)):
        flash("Marque todas as mercadorias como OK ou PROBLEMA para continuar.", "erro")
        return redirect(url_for("motorista.conferir", item_id=item_id, incompleto=1))
    # (No GET a tela abre sempre: o celular confere a conferência e pode estar sem internet;
    #  o servidor confere de novo ao receber a finalização.)

    erro = None
    campos = {"recebedor_nome": "", "recebedor_funcao": "", "recebedor_documento": ""}
    if request.method == "POST":
        campos = {nome: request.form.get(nome, "") for nome in campos}
        arquivo = request.files.get("foto")
        foto = arquivo.read(current_app.config["MAX_FOTO_BYTES"] + 1) if arquivo and arquivo.filename else None
        try:
            _, novo = services.finalizar_pedido(
                get_db(), current_app.config, item_id, g.motorista["id"], foto,
                agora=_feito_em(), momento_servidor=timeutil.agora(), **campos,
            )
        except ErroRegra as exc:
            if json_:
                return _erro_json(exc)
            if exc.http == 404:
                abort(404)
            if exc.codigo == "conferencia_incompleta":
                flash(exc.mensagem, "erro")
                return redirect(url_for("motorista.conferir", item_id=item_id, incompleto=1))
            erro = exc.mensagem
        else:
            if json_:
                return jsonify(ok=True, novo=novo)
            return redirect(url_for("motorista.entrega_confirmada", item_id=item_id))
    return render_template("finalizar_pedido.html", item=item, erro=erro, **campos), (422 if erro else 200)


@bp.get("/itens/<int:item_id>/entrega-confirmada")
@login_required
def entrega_confirmada(item_id: int):
    item = _item_ou_404(item_id)
    if item["status"] != "entregue":
        return redirect(url_for("motorista.pedido", item_id=item_id))
    return render_template("entrega_ok.html", item=item)


# --------------------------------------------------------------------------- reportes
@bp.route("/itens/<int:item_id>/reporte", methods=["GET", "POST"])
@login_required
def reporte(item_id: int):
    item = _item_ou_404(item_id)
    tipos: list[str] = []
    texto = ""
    erro = None
    if request.method == "POST":
        tipos = request.form.getlist("tipos")
        texto = request.form.get("texto", "")
        try:
            novo = services.registrar_reporte(
                get_db(), current_app.config, item_id, g.motorista["id"], tipos, texto,
                agora=_feito_em(), client_id=request.form.get("client_id") or None, momento_servidor=timeutil.agora(),
            )
        except ErroRegra as exc:
            if auth.quer_json():
                return _erro_json(exc)
            if exc.http == 404:
                abort(404)
            erro = exc.mensagem
        else:
            if auth.quer_json():
                return jsonify(ok=True, novo=novo)
            return redirect(url_for("motorista.reporte_enviado", item_id=item_id))
    elif item["embarque_status"] != "em_andamento":
        flash("Só é possível reportar problemas em embarques em andamento.", "erro")
        return redirect(url_for("motorista.pedido", item_id=item_id))
    return render_template(
        "reporte_form.html", item=item, tipos=tipos, texto=texto, erro=erro, tipos_reporte=services.TIPOS_REPORTE
    ), (422 if erro else 200)


@bp.get("/itens/<int:item_id>/reporte/enviado")
@login_required
def reporte_enviado(item_id: int):
    return render_template("reporte_ok.html", item=_item_ou_404(item_id))


@bp.get("/itens/<int:item_id>/reportes")
@login_required
def reportes(item_id: int):
    item = _item_ou_404(item_id)
    return render_template("reportes_lista.html", item=item, reportes=services.reportes_do_item(get_db(), item_id))
