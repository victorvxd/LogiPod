"""Peças do aplicativo instalável (PWA): service worker, manifesto e dados para uso sem internet."""
from __future__ import annotations

from flask import Blueprint, current_app, g, jsonify, make_response, send_from_directory, session, url_for

from . import auth, services
from .auth import login_required
from .db import get_db

bp = Blueprint("pwa", __name__)


@bp.get("/sw.js")
def service_worker():
    # Fica na raiz para controlar o site todo; nunca deve ficar preso em cache.
    resp = send_from_directory(current_app.static_folder, "sw.js", mimetype="application/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


@bp.get("/manifest.webmanifest")
def manifesto():
    token = session.get("link_token")
    inicio = url_for("link.abrir", token=token) if token else url_for("motorista.home")
    dados = {
        "name": "Delivery Assistant",
        "short_name": "Entregas",
        "lang": "pt-BR",
        "start_url": inicio,
        "scope": "/",
        "display": "standalone",
        "background_color": "#15204a",
        "theme_color": "#15204a",
        "icons": [
            {"src": url_for("static", filename=f"icons/icone-{n}.png"), "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any"}
            for n in (192, 512)
        ],
    }
    resp = make_response(jsonify(dados))
    resp.headers["Content-Type"] = "application/manifest+json"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@bp.get("/sessao")
@login_required
def sessao():
    """Dá um token CSRF novo ao celular (a fila offline usa ao enviar o que ficou guardado)."""
    resp = jsonify(ok=True, csrf=auth.csrf_token())
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.get("/embarques/<int:embarque_id>/pacote")
@login_required
def pacote(embarque_id: int):
    """Lista de telas que o celular guarda para o motorista trabalhar sem internet."""
    if g.link_embarque_id and g.link_embarque_id != embarque_id:
        return jsonify(ok=False), 404
    if services.obter_embarque(get_db(), embarque_id, g.motorista["id"]) is None:
        return jsonify(ok=False), 404
    urls = [url_for("motorista.embarque", embarque_id=embarque_id)]
    itens = get_db().execute(
        """SELECT i.id, p.nf_arquivo FROM item_embarque i JOIN pedido p ON p.id = i.pedido_id
            WHERE i.embarque_id = ? ORDER BY i.ordem, i.id""",
        (embarque_id,),
    ).fetchall()
    for i in itens:
        urls.append(url_for("motorista.pedido", item_id=i["id"]))
        urls.append(url_for("motorista.conferir", item_id=i["id"]))
        urls.append(url_for("motorista.finalizar_pedido", item_id=i["id"]))
        urls.append(url_for("motorista.reporte", item_id=i["id"]))
        if i["nf_arquivo"]:
            urls.append(url_for("motorista.baixar_documento", item_id=i["id"], tipo="nf"))
    return jsonify(ok=True, urls=urls)
