"""Rota do embarque: ordem das paradas definida pelo gestor (painel) ou calculada pelo motorista (app). Sem Flask.

A rota SEMPRE parte da empresa e termina na última entrega. Aqui guardamos só a ORDEM das paradas
(`item_embarque.parada`) e o desenho do trajeto; o mapa em si é desenhado pelo navegador (Google Maps).
"""
from __future__ import annotations

import sqlite3

from . import timeutil
from .db import transaction
from .services import ErroRegra

MAX_PARADAS = 25            # limite de pontos intermediários de uma rota do Google
MAX_POLILINHA = 60_000


def _embarque(db, numero: str):
    e = db.execute("SELECT * FROM embarque WHERE numero = ?", (numero,)).fetchone()
    if e is None:
        raise ErroRegra("Embarque não encontrado.", 404, "nao_encontrado")
    return e


def _aberto(e) -> None:
    if e["status"] in ("finalizado", "finalizado_parcial"):
        raise ErroRegra("Embarque já encerrado: a rota não pode ser alterada.", 409, "embarque_fechado")


def definir_ordem_gestor(db: sqlite3.Connection, numero: str, pedidos: object, agora=None) -> dict:
    """O gestor diz a sequência: ["123", "125", ...] (números de pedido). Pedidos não citados vão para o fim."""
    e = _embarque(db, numero)
    _aberto(e)
    if not isinstance(pedidos, list) or not pedidos or not all(isinstance(p, str) for p in pedidos):
        raise ErroRegra("Envie 'pedidos': lista com os números dos pedidos na ordem das paradas.", 422, "validacao")
    if len(set(pedidos)) != len(pedidos):
        raise ErroRegra("Há pedido repetido na lista.", 422, "validacao")
    carimbo = timeutil.iso(agora or timeutil.agora())
    with transaction(db):
        itens = db.execute(
            """SELECT i.id, p.numero FROM item_embarque i JOIN pedido p ON p.id = i.pedido_id
                WHERE i.embarque_id = ? ORDER BY i.ordem, i.id""",
            (e["id"],),
        ).fetchall()
        por_numero = {i["numero"]: i["id"] for i in itens}
        desconhecidos = [p for p in pedidos if p not in por_numero]
        if desconhecidos:
            raise ErroRegra(f"Pedido(s) fora deste embarque: {', '.join(desconhecidos)}.", 422, "validacao")
        sequencia = [por_numero[p] for p in pedidos] + [i["id"] for i in itens if i["numero"] not in pedidos]
        for n, item_id in enumerate(sequencia, start=1):
            db.execute("UPDATE item_embarque SET parada = ? WHERE id = ?", (n, item_id))
        db.execute(
            """UPDATE embarque SET rota_origem = 'gestor', rota_polilinha = NULL, rota_distancia_m = NULL,
                      rota_duracao_s = NULL, rota_calculada_em = ?, atualizado_em = ? WHERE id = ?""",
            (carimbo, carimbo, e["id"]),
        )
    return {"embarque": numero, "paradas": len(sequencia), "origem": "gestor"}


def limpar_rota(db: sqlite3.Connection, numero: str, agora=None) -> dict:
    """Remove a rota (do gestor ou do motorista); o motorista volta a poder calcular a sua."""
    e = _embarque(db, numero)
    _aberto(e)
    carimbo = timeutil.iso(agora or timeutil.agora())
    with transaction(db):
        db.execute("UPDATE item_embarque SET parada = NULL WHERE embarque_id = ?", (e["id"],))
        db.execute(
            """UPDATE embarque SET rota_origem = NULL, rota_polilinha = NULL, rota_distancia_m = NULL,
                      rota_duracao_s = NULL, rota_calculada_em = NULL, atualizado_em = ? WHERE id = ?""",
            (carimbo, e["id"]),
        )
    return {"embarque": numero, "origem": None}


def salvar_calculada(
    db: sqlite3.Connection, embarque_id: int, motorista_id: int, ordem: object, polilinha: object = None,
    distancia_m: object = None, duracao_s: object = None, geocodes: object = None, agora=None,
) -> dict:
    """O motorista calculou a rota no celular: guarda a ordem, o trajeto e as coordenadas descobertas."""
    e = db.execute("SELECT * FROM embarque WHERE id = ? AND motorista_id = ?", (embarque_id, motorista_id)).fetchone()
    if e is None:
        raise ErroRegra("Embarque não encontrado.", 404, "nao_encontrado")
    _aberto(e)
    if e["rota_origem"] == "gestor":
        raise ErroRegra("A rota deste embarque foi definida pelo gestor e não pode ser alterada.", 409, "rota_do_gestor")
    ids = [r["id"] for r in db.execute("SELECT id FROM item_embarque WHERE embarque_id = ?", (embarque_id,))]
    if (not isinstance(ordem, list) or any(isinstance(x, bool) or not isinstance(x, int) for x in ordem)
            or sorted(ordem) != sorted(ids)):
        raise ErroRegra("A ordem deve conter todos os pedidos do embarque, uma vez cada.", 422, "validacao")
    if polilinha is not None and (not isinstance(polilinha, str) or len(polilinha) > MAX_POLILINHA):
        raise ErroRegra("Trajeto inválido.", 422, "validacao")

    def inteiro(v):
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 10**9 else None

    carimbo = timeutil.iso(agora or timeutil.agora())
    with transaction(db):
        for n, item_id in enumerate(ordem, start=1):
            db.execute("UPDATE item_embarque SET parada = ? WHERE id = ?", (n, item_id))
        if isinstance(geocodes, list):
            for g in geocodes[:500]:
                try:
                    item_id, lat, lng = int(g["item_id"]), float(g["lat"]), float(g["lng"])
                except (KeyError, TypeError, ValueError):
                    continue
                if item_id in ids and -90 <= lat <= 90 and -180 <= lng <= 180:
                    db.execute(
                        "UPDATE pedido SET lat = ?, lng = ? WHERE lat IS NULL AND id = (SELECT pedido_id FROM item_embarque WHERE id = ?)",
                        (lat, lng, item_id),
                    )
        db.execute(
            """UPDATE embarque SET rota_origem = 'motorista', rota_polilinha = ?, rota_distancia_m = ?, rota_duracao_s = ?,
                      rota_calculada_em = ?, atualizado_em = ? WHERE id = ?""",
            (polilinha, inteiro(distancia_m), inteiro(duracao_s), carimbo, carimbo, embarque_id),
        )
    return {"origem": "motorista", "paradas": len(ordem)}


def obter(db: sqlite3.Connection, cfg, e) -> dict:
    """Rota completa de um embarque (linha de `embarque`): empresa, paradas numeradas e trajeto."""
    itens = db.execute(
        """SELECT i.id AS item_id, i.parada, i.status, i.ordem, p.numero AS pedido, p.razao_social, p.endereco, p.bairro,
                  p.cidade, p.cep, p.lat, p.lng
             FROM item_embarque i JOIN pedido p ON p.id = i.pedido_id
            WHERE i.embarque_id = ? ORDER BY (i.parada IS NULL), i.parada, i.ordem, i.id""",
        (e["id"],),
    ).fetchall()
    return {
        "embarque": e["numero"],
        "origem": e["rota_origem"],
        "calculada_em": e["rota_calculada_em"],
        "distancia_m": e["rota_distancia_m"],
        "duracao_s": e["rota_duracao_s"],
        "polilinha": e["rota_polilinha"],
        "empresa": {
            "nome": cfg.get("EMPRESA_NOME") or "Empresa", "endereco": cfg.get("EMPRESA_ENDERECO") or "",
            "lat": cfg.get("EMPRESA_LAT"), "lng": cfg.get("EMPRESA_LNG"),
        },
        "paradas": [
            {
                "item_id": i["item_id"], "parada": i["parada"], "pedido": i["pedido"], "razao_social": i["razao_social"],
                "endereco": i["endereco"], "bairro": i["bairro"], "cidade": i["cidade"], "cep": i["cep"],
                "lat": i["lat"], "lng": i["lng"], "entregue": i["status"] == "entregue",
            }
            for i in itens
        ],
    }
