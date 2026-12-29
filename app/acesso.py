"""Link direto do motorista para um embarque (acesso sem login). Sem Flask aqui.

- O painel gera o link por embarque (via API). O código do link é longo e aleatório.
- O link só vale para aquele embarque e fica preso ao PRIMEIRO aparelho que o abrir.
  O aparelho é reconhecido por um código guardado no navegador (cookie "dispositivo");
  no banco fica só o hash desse código.
- Não expira por tempo. Deixa de valer quando o embarque é finalizado ou quando o gestor o cancela.
- O gestor pode liberar o aparelho (o mesmo link passa a servir a outro celular) ou gerar um link novo.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3

from . import timeutil
from .db import transaction
from .services import ErroRegra

ENCERRADOS = ("finalizado", "finalizado_parcial")

# Resultados de validar_acesso()
OK, NOVO_APARELHO = "ok", "novo_aparelho"
INVALIDO, CANCELADO, ENCERRADO, OUTRO_APARELHO, INATIVO = "invalido", "cancelado", "encerrado", "outro_aparelho", "motorista_inativo"


def _hash(aparelho_id: str) -> str:
    return hashlib.sha256(aparelho_id.encode()).hexdigest()


def novo_codigo_aparelho() -> str:
    return secrets.token_urlsafe(24)


def _embarque_por_numero(db: sqlite3.Connection, numero: str) -> sqlite3.Row:
    e = db.execute("SELECT * FROM embarque WHERE numero = ?", (numero,)).fetchone()
    if e is None:
        raise ErroRegra("Embarque não encontrado.", 404, "nao_encontrado")
    return e


def estado(e: sqlite3.Row) -> dict:
    """Situação do link (sem o código)."""
    return {
        "status": e["link_status"],
        "aparelho_vinculado": e["link_aparelho_hash"] is not None,
        "criado_em": e["link_criado_em"],
        "aparelho_em": e["link_aparelho_em"],
        "encerrado": e["status"] in ENCERRADOS,
    }


def _novo_token(db: sqlite3.Connection) -> str:
    while True:
        token = secrets.token_urlsafe(24)  # 192 bits
        if db.execute("SELECT 1 FROM embarque WHERE link_token = ?", (token,)).fetchone() is None:
            return token


def obter_estado(db: sqlite3.Connection, numero: str) -> tuple[sqlite3.Row, dict]:
    e = _embarque_por_numero(db, numero)
    return e, estado(e)


def garantir_link(db: sqlite3.Connection, numero: str, regenerar: bool = False, agora=None) -> sqlite3.Row:
    """Cria o link se ainda não existir (e devolve o mesmo nas próximas vezes).
    `regenerar=True` troca o código (o link antigo para de funcionar) e solta o aparelho."""
    with transaction(db):
        e = _embarque_por_numero(db, numero)
        if e["status"] in ENCERRADOS:
            raise ErroRegra("O embarque já foi finalizado: não é possível gerar link.", 409, "embarque_encerrado")
        if e["link_token"] is None or regenerar:
            db.execute(
                """UPDATE embarque SET link_token = ?, link_status = 'ativo', link_criado_em = ?,
                          link_aparelho_hash = NULL, link_aparelho_em = NULL WHERE id = ?""",
                (_novo_token(db), timeutil.iso(agora or timeutil.agora()), e["id"]),
            )
        return db.execute("SELECT * FROM embarque WHERE id = ?", (e["id"],)).fetchone()


def cancelar_link(db: sqlite3.Connection, numero: str) -> sqlite3.Row:
    with transaction(db):
        e = _embarque_por_numero(db, numero)
        if e["link_token"] is not None:
            db.execute("UPDATE embarque SET link_status = 'cancelado' WHERE id = ?", (e["id"],))
        return db.execute("SELECT * FROM embarque WHERE id = ?", (e["id"],)).fetchone()


def reativar_link(db: sqlite3.Connection, numero: str) -> sqlite3.Row:
    """Desfaz o cancelamento (mesmo código)."""
    with transaction(db):
        e = _embarque_por_numero(db, numero)
        if e["link_token"] is None:
            raise ErroRegra("Este embarque ainda não tem link.", 409, "sem_link")
        if e["status"] in ENCERRADOS:
            raise ErroRegra("O embarque já foi finalizado.", 409, "embarque_encerrado")
        db.execute("UPDATE embarque SET link_status = 'ativo' WHERE id = ?", (e["id"],))
        return db.execute("SELECT * FROM embarque WHERE id = ?", (e["id"],)).fetchone()


def liberar_aparelho(db: sqlite3.Connection, numero: str) -> sqlite3.Row:
    """O mesmo link volta a poder ser aberto em outro celular (o próximo a abrir fica com ele)."""
    with transaction(db):
        e = _embarque_por_numero(db, numero)
        db.execute("UPDATE embarque SET link_aparelho_hash = NULL, link_aparelho_em = NULL WHERE id = ?", (e["id"],))
        return db.execute("SELECT * FROM embarque WHERE id = ?", (e["id"],)).fetchone()


def obter_por_token(db: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    if not token or len(token) > 100:
        return None
    return db.execute(
        """SELECT e.*, m.ativo AS motorista_ativo FROM embarque e JOIN motorista m ON m.id = e.motorista_id
            WHERE e.link_token = ?""",
        (token,),
    ).fetchone()


def validar_acesso(db: sqlite3.Connection, token: str, aparelho_id: str | None, agora=None) -> tuple[str, sqlite3.Row | None, str | None]:
    """Confere o link. Devolve (resultado, embarque, aparelho_id_a_gravar_no_cookie).

    NOVO_APARELHO: o aparelho acabou de ficar preso ao link (o cookie deve ser gravado)."""
    e = obter_por_token(db, token)
    if e is None:
        return INVALIDO, None, None
    if e["status"] in ENCERRADOS:
        return ENCERRADO, e, None
    if e["link_status"] != "ativo":
        return CANCELADO, e, None
    if not e["motorista_ativo"]:
        return INATIVO, e, None
    if e["link_aparelho_hash"] is not None:
        if aparelho_id and hmac.compare_digest(_hash(aparelho_id), e["link_aparelho_hash"]):
            return OK, e, None
        return OUTRO_APARELHO, e, None
    # Ninguém abriu ainda: prende este aparelho (o UPDATE condicional evita que dois abram ao mesmo tempo).
    codigo = aparelho_id or novo_codigo_aparelho()
    cursor = db.execute(
        """UPDATE embarque SET link_aparelho_hash = ?, link_aparelho_em = ?
            WHERE id = ? AND link_aparelho_hash IS NULL""",
        (_hash(codigo), timeutil.iso(agora or timeutil.agora()), e["id"]),
    )
    if cursor.rowcount == 0:
        return OUTRO_APARELHO, e, None
    return NOVO_APARELHO, e, codigo
