"""Entrada do motorista pelo link do embarque (sem login e sem escolher o embarque)."""
from __future__ import annotations

import secrets

from flask import Blueprint, current_app, make_response, redirect, render_template, request, session, url_for

from . import acesso, auth
from .db import get_db

bp = Blueprint("link", __name__)

_MENSAGENS = {
    acesso.INVALIDO: ("Link inválido", "Este endereço não existe. Peça ao gestor que envie o link novamente.", 404),
    acesso.CANCELADO: ("Link cancelado", "O gestor cancelou este link. Peça um novo link a ele.", 403),
    acesso.ENCERRADO: ("Embarque finalizado", "Este embarque já foi finalizado e o link não vale mais. Obrigado!", 410),
    acesso.OUTRO_APARELHO: (
        "Link em uso em outro aparelho",
        "Este link já foi aberto em outro celular (ou em outro navegador). "
        "Se você trocou de celular, peça ao gestor para liberar o link.",
        403,
    ),
    acesso.INATIVO: ("Acesso desativado", "O seu cadastro está desativado. Fale com o gestor.", 403),
}


@bp.get("/e/<token>")
def abrir(token: str):
    resultado, embarque, aparelho_novo = acesso.validar_acesso(get_db(), token, request.cookies.get(auth.COOKIE_APARELHO))
    if resultado not in (acesso.OK, acesso.NOVO_APARELHO):
        titulo, mensagem, codigo = _MENSAGENS[resultado]
        session.pop("link_token", None)
        return render_template("link_erro.html", titulo=titulo, mensagem=mensagem, codigo=resultado), codigo

    session.clear()
    session["perfil"] = "motorista"
    session["link_token"] = token
    session["csrf"] = secrets.token_urlsafe(32)
    session.permanent = True
    resposta = make_response(redirect(url_for("motorista.embarque", embarque_id=embarque["id"])))
    if aparelho_novo:
        resposta.set_cookie(
            auth.COOKIE_APARELHO, aparelho_novo, max_age=60 * 60 * 24 * 365, httponly=True,
            secure=bool(current_app.config.get("SESSION_COOKIE_SECURE")), samesite="Lax",
        )
    return resposta
