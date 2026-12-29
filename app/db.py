"""Acesso ao banco SQLite.

A conexão roda em modo autocommit (isolation_level=None) e as regras de negócio
abrem transações explícitas com `transaction(db)`; assim cada operação é
atômica e simultaneidade entre motoristas não corrompe estados.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from flask import current_app, g

SCHEMA = Path(__file__).with_name("schema.sql")


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        conn = sqlite3.connect(current_app.config["DATABASE"], timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        g.db = conn
    return g.db


def close_db(_exc=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


# Colunas acrescentadas depois da primeira versão. Bancos antigos as recebem aqui
# (o schema.sql só cria tabelas que ainda não existem).
_COLUNAS_NOVAS = {
    "pedido": [
        ("cliente_codigo", "TEXT NOT NULL DEFAULT ''"),
        ("telefone", "TEXT NOT NULL DEFAULT ''"),
        ("vendedor_id", "INTEGER REFERENCES vendedor(id)"),
        ("criado_em", "TEXT NOT NULL DEFAULT ''"),
        ("cep", "TEXT NOT NULL DEFAULT ''"),
        ("lat", "REAL"),
        ("lng", "REAL"),
    ],
    "item_embarque": [
        ("recebedor_nome", "TEXT NOT NULL DEFAULT ''"),
        ("recebedor_funcao", "TEXT NOT NULL DEFAULT ''"),
        ("recebedor_documento", "TEXT NOT NULL DEFAULT ''"),
        ("foto_canhoto_arquivo", "TEXT"),
        ("parada", "INTEGER"),
    ],
    "reporte": [("tipos", "TEXT NOT NULL DEFAULT ''"), ("client_id", "TEXT"), ("recebido_em", "TEXT")],
    "embarque": [
        ("link_token", "TEXT"),
        ("link_status", "TEXT NOT NULL DEFAULT 'sem_link'"),
        ("link_criado_em", "TEXT"),
        ("link_aparelho_hash", "TEXT"),
        ("link_aparelho_em", "TEXT"),
        ("rastreio_consentido_em", "TEXT"),
        ("rota_origem", "TEXT"),
        ("rota_polilinha", "TEXT"),
        ("rota_distancia_m", "INTEGER"),
        ("rota_duracao_s", "INTEGER"),
        ("rota_calculada_em", "TEXT"),
    ],
}
_INDICES_NOVOS = (
    "CREATE INDEX IF NOT EXISTS ix_pedido_vendedor ON pedido (vendedor_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_reporte_client ON reporte (item_id, client_id) WHERE client_id IS NOT NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_embarque_link ON embarque (link_token) WHERE link_token IS NOT NULL",
)


def init_db() -> None:
    db = get_db()
    db.executescript(SCHEMA.read_text(encoding="utf-8"))
    for tabela, colunas in _COLUNAS_NOVAS.items():  # nomes fixos acima, nunca vindos de fora
        existentes = {linha["name"] for linha in db.execute(f"PRAGMA table_info({tabela})")}
        for nome, definicao in colunas:
            if nome not in existentes:
                db.execute(f"ALTER TABLE {tabela} ADD COLUMN {nome} {definicao}")
    for comando in _INDICES_NOVOS:
        db.execute(comando)
    # O boleto saiu do sistema: remove a coluna de bancos antigos (se o SQLite for antigo demais, ela só fica sem uso).
    if "boleto_arquivo" in {linha["name"] for linha in db.execute("PRAGMA table_info(pedido)")}:
        try:
            db.execute("ALTER TABLE pedido DROP COLUMN boleto_arquivo")
        except sqlite3.OperationalError:
            pass


def init_app(app) -> None:
    app.teardown_appcontext(close_db)


@contextmanager
def transaction(db: sqlite3.Connection):
    """BEGIN IMMEDIATE ... COMMIT; qualquer exceção desfaz tudo (ROLLBACK)."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
        db.execute("COMMIT")
    except BaseException:
        try:
            db.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
