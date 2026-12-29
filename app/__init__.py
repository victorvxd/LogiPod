"""Delivery Assistant — aplicação web do motorista (Flask)."""
from __future__ import annotations

import logging
from pathlib import Path

from flask import Flask, g, jsonify, render_template, request

from . import auth, config as cfg_mod, db, timeutil

log = logging.getLogger(__name__)

_CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def _csp_mapas(nonce: str) -> str:
    """Política só da tela de rota: libera os endereços do Google Maps (nada de scripts/estilos inline)."""
    return (
        "default-src 'self'; "
        f"script-src 'self' 'nonce-{nonce}' https://maps.googleapis.com; "
        f"style-src 'self' 'nonce-{nonce}' https://fonts.googleapis.com; "
        "img-src 'self' data: blob: https://*.googleapis.com https://*.gstatic.com https://*.google.com; "
        "connect-src 'self' https://*.googleapis.com; font-src https://fonts.gstatic.com; worker-src 'self' blob:; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__, instance_path=str(cfg_mod.BASE_DIR / "instance"), instance_relative_config=True)
    instance_dir = Path(app.instance_path)
    app.config.from_mapping(cfg_mod.default_config(instance_dir))
    if test_config:
        app.config.update(test_config)
    if not app.config.get("SECRET_KEY"):
        app.config["SECRET_KEY"] = cfg_mod.load_secret_key(instance_dir)
    data_dir = Path(app.config["DATA_DIR"])
    data_dir.mkdir(parents=True, exist_ok=True)
    if not app.config.get("DATABASE"):
        app.config["DATABASE"] = str(data_dir / "delivery.sqlite3")

    db.init_app(app)
    with app.app_context():
        db.init_db()
    timeutil.registrar_filtros(app)
    auth.init_app(app)

    from . import api, cli, views_driver, views_link, views_pwa, views_vendedor

    app.register_blueprint(views_driver.bp)
    app.register_blueprint(views_vendedor.bp)
    app.register_blueprint(views_link.bp)
    app.register_blueprint(views_pwa.bp)
    app.register_blueprint(api.bp)
    cli.init_app(app)

    @app.after_request
    def _cabecalhos(resposta):
        resposta.headers.setdefault("X-Content-Type-Options", "nosniff")
        resposta.headers.setdefault("X-Frame-Options", "DENY")
        resposta.headers.setdefault("Referrer-Policy", "same-origin")
        nonce = g.get("maps_nonce")
        resposta.headers.setdefault("Content-Security-Policy", _csp_mapas(nonce) if nonce else _CSP)
        if request.endpoint != "static":
            resposta.headers.setdefault("Cache-Control", "no-store")
        return resposta

    _registrar_erros(app)
    return app


def _registrar_erros(app: Flask) -> None:
    titulos = {
        400: "Requisição inválida",
        403: "Acesso negado",
        404: "Página não encontrada",
        405: "Ação não permitida",
        413: "Arquivo grande demais",
    }

    def tratar(exc):
        codigo = getattr(exc, "code", 500) or 500
        descricao = getattr(exc, "description", None) if codigo != 500 else None
        mensagem = descricao or "Ocorreu um erro inesperado. Tente novamente."
        if auth.quer_json():
            return jsonify(ok=False, erro=mensagem if codigo != 404 else "Recurso não encontrado."), codigo
        return render_template("erro.html", codigo=codigo, titulo=titulos.get(codigo, "Erro"), mensagem=mensagem), codigo

    for codigo in titulos:
        app.register_error_handler(codigo, tratar)

    @app.errorhandler(500)
    def erro_interno(exc):
        log.exception("Erro interno", exc_info=exc)
        return tratar(exc)
