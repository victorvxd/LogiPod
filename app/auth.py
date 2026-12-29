"""Login (motorista ou vendedor, pelo mesmo formulário), sessão, proteção CSRF e limite de tentativas."""
from __future__ import annotations

import hmac
import secrets
import threading
import time
from functools import wraps
from urllib.parse import urlparse

from flask import abort, current_app, g, jsonify, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from . import acesso
from .db import get_db

# Perfis que entram pelo mesmo formulário (nomes de tabela fixos, nunca vindos de fora).
PERFIS = {"motorista": "motorista", "vendedor": "vendedor"}

# Hash fictício: usado quando o usuário não existe, para o tempo de resposta não revelar isso.
_HASH_FALSO = generate_password_hash("senha-fictícia-para-igualar-o-tempo")

COOKIE_APARELHO = "dispositivo"

_falhas: dict[tuple[str, str], list[float]] = {}
_trava = threading.Lock()


def init_app(app) -> None:
    app.before_request(_carregar_usuario)
    app.before_request(_verificar_csrf)
    app.jinja_env.globals["csrf_token"] = csrf_token


# --------------------------------------------------------------------------- helpers
def quer_json() -> bool:
    return (
        request.path.startswith("/api/")
        or request.is_json
        or request.headers.get("Accept", "").startswith("application/json")
    )


def csrf_token() -> str:
    token = session.get("csrf")
    if not token:
        token = session["csrf"] = secrets.token_urlsafe(32)
    return token


def destino_seguro(destino: str | None) -> str | None:
    """Só aceita caminhos relativos do próprio site (evita redirecionamento aberto)."""
    if not destino or not destino.startswith("/") or destino.startswith("//") or "\\" in destino:
        return None
    partes = urlparse(destino)
    if partes.scheme or partes.netloc:
        return None
    return destino


# --------------------------------------------------------------------------- hooks
def _carregar_usuario() -> None:
    """Carrega g.motorista ou g.vendedor conforme o perfil guardado na sessão."""
    g.motorista = None
    g.vendedor = None
    g.link_embarque_id = None   # preenchido quando o motorista entrou pelo link de um embarque
    g.link_token_invalido = None
    if request.endpoint == "static" or request.blueprint == "api":
        return
    token = session.get("link_token")
    if token:
        _carregar_por_link(token)
        return
    perfil = session.get("perfil")
    usuario_id = session.get(f"{perfil}_id") if perfil in PERFIS else None
    if usuario_id:
        linha = get_db().execute(
            f"SELECT id, usuario, nome FROM {PERFIS[perfil]} WHERE id = ? AND ativo = 1", (usuario_id,)
        ).fetchone()
        if linha is None:
            session.clear()
        elif perfil == "motorista":
            g.motorista = linha
        else:
            g.vendedor = linha


def _carregar_por_link(token: str) -> None:
    """Sessão aberta pelo link do embarque: confere a cada pedido se o link ainda vale
    (não cancelado, embarque não finalizado, mesmo aparelho)."""
    resultado, embarque, _ = acesso.validar_acesso(get_db(), token, request.cookies.get(COOKIE_APARELHO))
    if resultado != acesso.OK or embarque is None:
        session.clear()
        g.link_token_invalido = token  # as telas redirecionam para /e/<token>, que explica o motivo
        return
    g.motorista = {"id": embarque["motorista_id"], "usuario": "", "nome": _nome_motorista(embarque["motorista_id"])}
    g.link_embarque_id = embarque["id"]


def _nome_motorista(motorista_id: int) -> str:
    linha = get_db().execute("SELECT nome FROM motorista WHERE id = ?", (motorista_id,)).fetchone()
    return linha["nome"] if linha else ""


def _verificar_csrf() -> None:
    if request.method in ("GET", "HEAD", "OPTIONS") or request.blueprint == "api":
        return
    enviado = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token") or ""
    esperado = session.get("csrf") or ""
    if not esperado or not hmac.compare_digest(str(enviado), esperado):
        abort(400, "Sessão expirada ou formulário inválido. Recarregue a página e tente de novo.")


def _exigir_perfil(perfil: str, destino_do_outro: str):
    def decorador(visao):
        @wraps(visao)
        def envolvida(*args, **kwargs):
            if getattr(g, perfil) is None:
                if perfil == "motorista" and g.get("link_token_invalido"):
                    if quer_json():
                        return jsonify(ok=False, erro="Este link não vale mais.", link=True), 401
                    return redirect(url_for("link.abrir", token=g.link_token_invalido))
                if quer_json():
                    return jsonify(ok=False, erro="Sessão expirada. Entre novamente."), 401
                if g.motorista is not None or g.vendedor is not None:
                    return redirect(url_for(destino_do_outro))  # perfil errado: volta para a própria tela
                return redirect(url_for("motorista.login", next=request.full_path.rstrip("?")))
            return visao(*args, **kwargs)

        return envolvida

    return decorador


def login_required(visao):
    """Telas do motorista."""
    return _exigir_perfil("motorista", "vendedor.home")(visao)


def vendedor_required(visao):
    """Telas do vendedor."""
    return _exigir_perfil("vendedor", "motorista.home")(visao)


def tela_inicial() -> str:
    """Endereço da primeira tela de quem está logado (depende do perfil)."""
    if g.get("link_embarque_id"):
        return url_for("motorista.embarque", embarque_id=g.link_embarque_id)
    return url_for("vendedor.home") if g.get("vendedor") is not None else url_for("motorista.home")


# --------------------------------------------------------------------------- login
def autenticar(db, usuario: str, senha: str):
    """Procura o usuário entre motoristas e vendedores. Devolve (perfil, linha) ou None."""
    for perfil, tabela in PERFIS.items():
        linha = db.execute(
            f"SELECT id, usuario, nome, senha_hash FROM {tabela} WHERE usuario = ? AND ativo = 1", (usuario,)
        ).fetchone()
        if linha is not None:
            return (perfil, linha) if check_password_hash(linha["senha_hash"], senha) else None
    check_password_hash(_HASH_FALSO, senha)
    return None


def iniciar_sessao(perfil: str, usuario) -> None:
    session.clear()
    session["perfil"] = perfil
    session[f"{perfil}_id"] = usuario["id"]
    session["csrf"] = secrets.token_urlsafe(32)
    session.permanent = True


def _chave(usuario: str) -> tuple[str, str]:
    return (usuario.strip().lower(), request.remote_addr or "")


def segundos_bloqueado(usuario: str) -> int:
    with _trava:
        registro = _falhas.get(_chave(usuario))
        if not registro:
            return 0
        _tentativas, bloqueado_ate = registro
        restante = bloqueado_ate - time.monotonic()
        if restante > 0:
            return int(restante) + 1
        if bloqueado_ate and restante <= 0:
            _falhas.pop(_chave(usuario), None)
        return 0


def registrar_falha(usuario: str) -> None:
    limite = current_app.config["LOGIN_MAX_FAILS"]
    espera = current_app.config["LOGIN_LOCK_SECONDS"]
    with _trava:
        registro = _falhas.setdefault(_chave(usuario), [0, 0.0])
        registro[0] += 1
        if registro[0] >= limite:
            registro[1] = time.monotonic() + espera
            registro[0] = 0


def limpar_falhas(usuario: str) -> None:
    with _trava:
        _falhas.pop(_chave(usuario), None)


def limpar_todas_as_falhas() -> None:
    with _trava:
        _falhas.clear()
