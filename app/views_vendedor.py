"""Telas do vendedor: acompanha o andamento dos próprios pedidos (somente leitura)."""
from __future__ import annotations

from flask import Blueprint, abort, g, render_template, request, url_for

from . import services
from .auth import vendedor_required
from .db import get_db

bp = Blueprint("vendedor", __name__, url_prefix="/vendedor")


@bp.app_template_global()
def rotulo_status_vendedor(status: str) -> str:
    return services.ROTULO_STATUS_VENDEDOR.get(status, status)


@bp.get("")
@vendedor_required
def home():
    return render_template("vendedor_home.html")


@bp.get("/pedidos")
@vendedor_required
def pedidos():
    busca = request.args.get("q", "")[:80]
    status = request.args.get("status", "")
    lista = services.listar_pedidos_vendedor(get_db(), g.vendedor["id"], busca=busca, status=status)
    return render_template(
        "vendedor_pedidos.html",
        pedidos=lista,
        busca=busca,
        status=status if status in services.ROTULO_STATUS_VENDEDOR else "",
        rotulos=services.ROTULO_STATUS_VENDEDOR,
    )


@bp.get("/pedidos/<int:item_id>/resumo")
@vendedor_required
def resumo(item_id: int):
    """Resumo do pedido = cópia do pedido conferido pelo motorista (a mesma que ele vê)."""
    item = services.obter_resumo_vendedor(get_db(), item_id, g.vendedor["id"])
    if item is None:
        abort(404)
    return render_template(
        "conferido.html",
        titulo_pagina=f"Resumo do pedido · Nº{item['pedido_numero']}",
        cabecalho=f"Pedido Nº{item['pedido_numero']}",
        voltar_url=url_for("vendedor.pedidos"),
        voltar_texto="Voltar aos pedidos",
        entregue_em=item["entregue_em"],
        mercadorias=services.mercadorias_do_item(get_db(), item_id),
        motorista_nome=item["motorista_nome"],
        tem_problema=bool(item["tem_problema"]),
    )
