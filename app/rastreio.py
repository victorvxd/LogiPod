"""Rastreio do motorista e fila de ocorrências para o painel. Sem Flask (regras reutilizáveis)."""
from __future__ import annotations

import sqlite3
import time

from . import timeutil
from .db import transaction
from .services import TIPOS_REPORTE, ErroRegra

MAX_PONTOS_POR_ENVIO = 100


def _num(valor, minimo, maximo, obrigatorio=False):
    if valor is None or valor == "":
        if obrigatorio:
            raise ValueError
        return None
    v = float(valor)
    if v != v or not (minimo <= v <= maximo):  # NaN ou fora do intervalo
        raise ValueError
    return v


def consentir(db: sqlite3.Connection, embarque_id: int, motorista_id: int, momento=None) -> None:
    """Registra o aceite do motorista em compartilhar a localização neste embarque."""
    with transaction(db):
        db.execute(
            "UPDATE embarque SET rastreio_consentido_em = COALESCE(rastreio_consentido_em, ?) WHERE id = ? AND motorista_id = ?",
            (timeutil.iso(momento or timeutil.agora()), embarque_id, motorista_id),
        )


def registrar_posicoes(db: sqlite3.Connection, embarque_id: int, motorista_id: int, pontos, momento=None) -> dict:
    """Guarda os pontos de GPS enviados pelo celular (podem chegar em lote, depois de ficar sem sinal).

    Só aceita com o aceite do motorista e com o embarque em andamento. Pontos repetidos são ignorados.
    """
    agora = momento or timeutil.agora()
    e = db.execute(
        "SELECT status, rastreio_consentido_em FROM embarque WHERE id = ? AND motorista_id = ?", (embarque_id, motorista_id)
    ).fetchone()
    if e is None:
        raise ErroRegra("Embarque não encontrado.", 404, "nao_encontrado")
    if e["status"] != "em_andamento":
        raise ErroRegra("O embarque não está em andamento.", 409, "embarque_nao_iniciado")
    if not e["rastreio_consentido_em"]:
        raise ErroRegra("O motorista ainda não autorizou o compartilhamento da localização.", 403, "sem_consentimento")
    if not isinstance(pontos, list) or not pontos:
        raise ErroRegra("Envie ao menos um ponto.", 422, "validacao")
    if len(pontos) > MAX_PONTOS_POR_ENVIO:
        raise ErroRegra(f"Envie no máximo {MAX_PONTOS_POR_ENVIO} pontos por vez.", 422, "validacao")

    salvos = 0
    with transaction(db):
        for p in pontos:
            try:
                lat = _num(p.get("lat"), -90, 90, True)
                lng = _num(p.get("lng"), -180, 180, True)
                precisao = _num(p.get("precisao"), 0, 100000)
                velocidade = _num(p.get("velocidade"), 0, 200)
                rumo = _num(p.get("rumo"), 0, 360)
            except (ValueError, TypeError, AttributeError):
                continue  # ponto malformado: ignora, não derruba o lote
            quando = timeutil.iso(timeutil.instante_do_cliente(p.get("registrado_em"), agora, max_dias=2))
            cur = db.execute(
                """INSERT OR IGNORE INTO posicao (embarque_id, lat, lng, precisao, velocidade, rumo, registrado_em, recebido_em)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (embarque_id, lat, lng, precisao, velocidade, rumo, quando, timeutil.iso(agora)),
            )
            salvos += cur.rowcount
    return {"recebidos": len(pontos), "salvos": salvos}


# ---------------------------------------------------------------- leitura para o painel
def _posicao_json(r) -> dict:
    return {
        "id": r["id"], "embarque": r["numero"], "lat": r["lat"], "lng": r["lng"], "precisao": r["precisao"],
        "velocidade": r["velocidade"], "rumo": r["rumo"], "registrado_em": r["registrado_em"], "recebido_em": r["recebido_em"],
    }


def ao_vivo(db: sqlite3.Connection) -> list[dict]:
    """Última posição conhecida de cada embarque em andamento (para o mapa 'tempo real' do painel)."""
    linhas = db.execute(
        """SELECT p.*, e.numero, m.usuario AS motorista, m.nome AS motorista_nome
             FROM embarque e
             JOIN motorista m ON m.id = e.motorista_id
             LEFT JOIN posicao p ON p.id = (SELECT MAX(id) FROM posicao WHERE embarque_id = e.id)
            WHERE e.status = 'em_andamento'
            ORDER BY e.numero"""
    ).fetchall()
    saida = []
    for r in linhas:
        item = {"embarque": r["numero"], "motorista": r["motorista"], "motorista_nome": r["motorista_nome"], "posicao": None}
        if r["id"] is not None:
            item["posicao"] = _posicao_json(r)
        saida.append(item)
    return saida


def trajeto(db: sqlite3.Connection, numero: str, apos: int = 0, limite: int = 1000) -> dict:
    """Pontos percorridos (rota feita pelo motorista), em ordem de hora. `apos` = último id já recebido."""
    e = db.execute("SELECT id, numero, status FROM embarque WHERE numero = ?", (numero,)).fetchone()
    if e is None:
        raise ErroRegra("Embarque não encontrado.", 404, "nao_encontrado")
    limite = max(1, min(int(limite), 5000))
    linhas = db.execute(
        """SELECT p.*, ? AS numero FROM posicao p WHERE embarque_id = ? AND id > ? ORDER BY registrado_em, id LIMIT ?""",
        (e["numero"], e["id"], apos, limite),
    ).fetchall()
    pontos = [_posicao_json(r) for r in linhas]
    return {"embarque": e["numero"], "status": e["status"], "pontos": pontos, "cursor": max([apos] + [p["id"] for p in pontos])}


def ocorrencias(db: sqlite3.Connection, apos: int | None, limite: int = 100, aguardar: float = 0) -> dict:
    """Ocorrências (reportes) novas, em ordem de chegada. `aguardar` (s) segura a resposta até chegar algo novo.

    Sem `apos`, devolve só o cursor atual (o painel começa a ouvir dali em diante).
    """
    limite = max(1, min(int(limite), 200))
    if apos is None:
        atual = db.execute("SELECT COALESCE(MAX(id), 0) AS m FROM reporte").fetchone()["m"]
        return {"cursor": atual, "ocorrencias": []}

    fim = time.monotonic() + max(0.0, min(float(aguardar), 25.0))
    while True:
        linhas = db.execute(
            """SELECT r.id, r.tipos, r.texto, r.criado_em, r.recebido_em, i.id AS item_id,
                      p.numero AS pedido, p.razao_social, e.numero AS embarque, m.usuario AS motorista
                 FROM reporte r
                 JOIN item_embarque i ON i.id = r.item_id
                 JOIN pedido p ON p.id = i.pedido_id
                 JOIN embarque e ON e.id = i.embarque_id
                 JOIN motorista m ON m.id = e.motorista_id
                WHERE r.id > ? ORDER BY r.id LIMIT ?""",
            (apos, limite),
        ).fetchall()
        if linhas or time.monotonic() >= fim:
            break
        time.sleep(1)
    itens = []
    for r in linhas:
        tipos = [t for t in (r["tipos"] or "").split(",") if t]
        itens.append({
            "id": r["id"], "embarque": r["embarque"], "pedido": r["pedido"], "razao_social": r["razao_social"],
            "motorista": r["motorista"], "item_id": r["item_id"],
            "tipos": tipos, "rotulos": [TIPOS_REPORTE.get(t, t) for t in tipos], "texto": r["texto"],
            "criado_em": r["criado_em"], "recebido_em": r["recebido_em"] or r["criado_em"],
        })
    return {"cursor": max([apos] + [o["id"] for o in itens]), "ocorrencias": itens}
