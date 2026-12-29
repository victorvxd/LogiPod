"""Regras da API usada pelo painel de controle (programa que roda no servidor da empresa).

O sistema da empresa é a fonte dos motoristas, vendedores, pedidos, embarques e PDFs; o
app devolve os resultados (entregas, conferência, fotos dos canhotos, reportes). Todas as
operações de escrita são idempotentes (upsert), então o painel pode reenviar sem medo.
"""
from __future__ import annotations

import re
import secrets
import sqlite3
from datetime import date
from pathlib import Path

from werkzeug.security import generate_password_hash

from . import documents, timeutil
from .db import transaction
from .services import TEM_PROBLEMA_SQL, ErroRegra, PENDENCIA_SQL, lista_de_tipos

_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,40}")
CAMPOS_PEDIDO = {
    "controle": 60,
    "cliente_codigo": 40,
    "razao_social": 200,
    "telefone": 30,
    "endereco": 250,
    "cidade": 100,
    "bairro": 100,
    "ponto_referencia": 250,
    "cep": 9,
}
TIPOS_DOCUMENTO = {"nf": "nf_arquivo"}
MAX_PEDIDOS_POR_EMBARQUE = 500
MAX_MERCADORIAS_POR_PEDIDO = 500


def _invalido(mensagem: str) -> ErroRegra:
    return ErroRegra(mensagem, 422, "validacao")


def validar_id(valor: object, rotulo: str) -> str:
    if not isinstance(valor, str) or not _ID_RE.fullmatch(valor):
        raise _invalido(f"{rotulo} inválido: use letras, números, ponto, hífen ou sublinhado (até 40 caracteres).")
    return valor


def _validar_senha(senha: object) -> str:
    if not isinstance(senha, str) or not (8 <= len(senha) <= 200):
        raise _invalido("A senha deve ter entre 8 e 200 caracteres.")
    return senha


# --------------------------------------------------------------------------- motoristas e vendedores
def _upsert_usuario(
    db: sqlite3.Connection, tabela: str, outra: str, rotulo: str,
    usuario: str, nome: str, senha: str | None, ativo: bool | None, agora,
    senha_opcional: bool = False,
) -> str:
    """Cria ou atualiza um usuário. `tabela`/`outra` são nomes fixos (motorista/vendedor)."""
    validar_id(usuario, "Usuário")
    nome = (nome or "").strip() if isinstance(nome, str) or nome is None else ""
    if not nome or len(nome) > 120:
        raise _invalido(f"Informe o nome do {rotulo} (até 120 caracteres).")
    agora = agora or timeutil.agora()
    with transaction(db):
        if db.execute(f"SELECT 1 FROM {outra} WHERE usuario = ?", (usuario,)).fetchone():
            raise ErroRegra(f"O usuário '{usuario}' já existe com outro perfil. Escolha outro nome de usuário.", 409, "usuario_em_uso")
        atual = db.execute(f"SELECT id FROM {tabela} WHERE usuario = ?", (usuario,)).fetchone()
        if atual is None:
            if senha is None and not senha_opcional:
                raise _invalido(f"A senha é obrigatória ao criar um {rotulo}.")
            # Motorista entra pelo link do embarque: sem senha informada, fica uma senha aleatória (ninguém a conhece).
            senha_hash = generate_password_hash(_validar_senha(senha) if senha is not None else secrets.token_urlsafe(32))
            db.execute(
                f"INSERT INTO {tabela} (usuario, nome, senha_hash, ativo, criado_em) VALUES (?, ?, ?, ?, ?)",
                (usuario, nome, senha_hash, 1 if ativo is None or ativo else 0, timeutil.iso(agora)),
            )
            return "criado"
        db.execute(f"UPDATE {tabela} SET nome = ? WHERE id = ?", (nome, atual["id"]))
        if ativo is not None:
            db.execute(f"UPDATE {tabela} SET ativo = ? WHERE id = ?", (1 if ativo else 0, atual["id"]))
        if senha is not None:
            db.execute(f"UPDATE {tabela} SET senha_hash = ? WHERE id = ?", (generate_password_hash(_validar_senha(senha)), atual["id"]))
        return "atualizado"


def upsert_motorista(db: sqlite3.Connection, usuario: str, nome: str, senha: str | None = None, ativo: bool | None = None, agora=None) -> str:
    return _upsert_usuario(db, "motorista", "vendedor", "motorista", usuario, nome, senha, ativo, agora, senha_opcional=True)


def upsert_vendedor(db: sqlite3.Connection, usuario: str, nome: str, senha: str | None = None, ativo: bool | None = None, agora=None) -> str:
    return _upsert_usuario(db, "vendedor", "motorista", "vendedor", usuario, nome, senha, ativo, agora)


# --------------------------------------------------------------------------- pedidos
def _normalizar_mercadorias(brutas: object, rotulo: str) -> list[dict]:
    if not isinstance(brutas, list) or len(brutas) > MAX_MERCADORIAS_POR_PEDIDO:
        raise _invalido(f"{rotulo}: 'itens' deve ser uma lista com até {MAX_MERCADORIAS_POR_PEDIDO} mercadorias.")
    saida = []
    for posicao, bruta in enumerate(brutas):
        if not isinstance(bruta, dict):
            raise _invalido(f"{rotulo}: item #{posicao + 1} em formato inválido.")
        descricao = bruta.get("descricao")
        if not isinstance(descricao, str) or not descricao.strip() or len(descricao.strip()) > 200:
            raise _invalido(f"{rotulo}: item #{posicao + 1} precisa de 'descricao' (até 200 caracteres).")
        unidade = bruta.get("unidade", "")
        if unidade is None:
            unidade = ""
        if not isinstance(unidade, str) or len(unidade.strip()) > 10:
            raise _invalido(f"{rotulo}: item #{posicao + 1}, 'unidade' deve ter até 10 caracteres.")
        quantidade = bruta.get("quantidade", 0)
        if isinstance(quantidade, bool) or not isinstance(quantidade, (int, float)) or not 0 <= quantidade <= 1_000_000:
            raise _invalido(f"{rotulo}: item #{posicao + 1}, 'quantidade' deve ser um número de 0 a 1.000.000.")
        saida.append({"descricao": descricao.strip(), "unidade": unidade.strip(), "quantidade": float(quantidade)})
    return saida


def _normalizar_pedido(bruto: object, rotulo: str, numero: str | None = None) -> dict:
    """Valida os dados de um pedido (os mesmos no embarque e no envio avulso)."""
    if not isinstance(bruto, dict):
        raise _invalido(f"{rotulo}: formato inválido.")
    numero = validar_id(numero if numero is not None else bruto.get("numero"), f"Número do {rotulo.lower()}")
    campos = {}
    for nome, limite in CAMPOS_PEDIDO.items():
        if nome in bruto:
            valor = bruto[nome]
            if valor is None:
                valor = ""
            if not isinstance(valor, str) or len(valor) > limite:
                raise _invalido(f"Pedido {numero}: '{nome}' inválido (texto de até {limite} caracteres).")
            campos[nome] = valor.strip()
    for nome, minimo, maximo in (("lat", -90, 90), ("lng", -180, 180)):
        if nome in bruto:
            v = bruto[nome]
            if v is None:
                campos[nome] = None
            elif isinstance(v, bool) or not isinstance(v, (int, float)) or not (minimo <= v <= maximo):
                raise _invalido(f"Pedido {numero}: '{nome}' inválido (número entre {minimo} e {maximo}).")
            else:
                campos[nome] = float(v)
    if "cep" in campos and campos["cep"] and not re.fullmatch(r"\d{5}-?\d{3}", campos["cep"]):
        raise _invalido(f"Pedido {numero}: 'cep' inválido (use 00000-000).")
    vendedor = bruto.get("vendedor")
    if vendedor is not None:
        vendedor = validar_id(vendedor, f"Vendedor do pedido {numero}")
    itens = _normalizar_mercadorias(bruto["itens"], f"Pedido {numero}") if "itens" in bruto else None
    return {"numero": numero, "campos": campos, "vendedor": vendedor, "itens": itens}


def _gravar_pedido(db: sqlite3.Connection, pedido: dict, carimbo: str) -> tuple[int, bool]:
    """Cria ou atualiza o pedido, o vendedor e a lista de mercadorias. Devolve (id, criado)."""
    campos = dict(pedido["campos"])
    if pedido["vendedor"] is not None:
        vendedor = db.execute("SELECT id FROM vendedor WHERE usuario = ?", (pedido["vendedor"],)).fetchone()
        if vendedor is None:
            raise _invalido(f"Vendedor '{pedido['vendedor']}' não cadastrado.")
        campos["vendedor_id"] = vendedor["id"]
    existente = db.execute("SELECT id FROM pedido WHERE numero = ?", (pedido["numero"],)).fetchone()
    criado = existente is None
    if criado:
        colunas = ["numero", "criado_em", *campos]
        db.execute(
            f"INSERT INTO pedido ({', '.join(colunas)}) VALUES ({', '.join('?' * len(colunas))})",
            (pedido["numero"], carimbo, *campos.values()),
        )
        pedido_id = db.execute("SELECT id FROM pedido WHERE numero = ?", (pedido["numero"],)).fetchone()["id"]
    else:
        pedido_id = existente["id"]
        if campos:  # nomes de coluna vêm de CAMPOS_PEDIDO (lista fixa), nunca do cliente
            db.execute(
                f"UPDATE pedido SET {', '.join(f'{nome} = ?' for nome in campos)} WHERE id = ?",
                (*campos.values(), pedido_id),
            )
    if pedido["itens"] is not None:
        # Depois que a conferência começou, a lista fica congelada (as marcações dependem dela).
        conferido = db.execute(
            """SELECT 1 FROM conferencia c JOIN item_embarque i ON i.id = c.item_id
                WHERE i.pedido_id = ? LIMIT 1""",
            (pedido_id,),
        ).fetchone()
        if not conferido:
            db.execute("DELETE FROM pedido_mercadoria WHERE pedido_id = ?", (pedido_id,))
            db.executemany(
                "INSERT INTO pedido_mercadoria (pedido_id, ordem, descricao, unidade, quantidade) VALUES (?, ?, ?, ?, ?)",
                [(pedido_id, n, m["descricao"], m["unidade"], m["quantidade"]) for n, m in enumerate(pedido["itens"])],
            )
    return pedido_id, criado


def upsert_pedido(db: sqlite3.Connection, numero: str, payload: object, agora=None) -> dict:
    """Pedido avulso (ainda sem embarque): aparece para o vendedor como "despachado"."""
    pedido = _normalizar_pedido(payload, "Pedido", numero)
    carimbo = timeutil.iso(agora or timeutil.agora())
    with transaction(db):
        _, criado = _gravar_pedido(db, pedido, carimbo)
    return {"pedido": numero, "criado": criado}


# --------------------------------------------------------------------------- embarques
def _normalizar_embarque(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise _invalido("Envie um objeto JSON.")
    try:
        data = date.fromisoformat(str(payload.get("data", "")))
    except ValueError:
        raise _invalido("Campo 'data' inválido (use AAAA-MM-DD).") from None
    motorista = validar_id(payload.get("motorista"), "Motorista")
    pedidos_brutos = payload.get("pedidos", [])
    if not isinstance(pedidos_brutos, list) or len(pedidos_brutos) > MAX_PEDIDOS_POR_EMBARQUE:
        raise _invalido(f"'pedidos' deve ser uma lista com até {MAX_PEDIDOS_POR_EMBARQUE} itens.")

    pedidos, vistos = [], set()
    for posicao, bruto in enumerate(pedidos_brutos):
        pedido = _normalizar_pedido(bruto, f"Pedido #{posicao + 1}")
        if pedido["numero"] in vistos:
            raise _invalido(f"Pedido {pedido['numero']} repetido no embarque.")
        vistos.add(pedido["numero"])
        ordem = bruto.get("ordem", posicao)
        if isinstance(ordem, bool) or not isinstance(ordem, int):
            raise _invalido(f"Pedido {pedido['numero']}: 'ordem' deve ser inteiro.")
        pedido["ordem"] = ordem
        pedidos.append(pedido)
    return {
        "data": data.isoformat(),
        "motorista": motorista,
        "pedidos": pedidos,
        "remover_ausentes": bool(payload.get("remover_ausentes", False)),
    }


def upsert_embarque(db: sqlite3.Connection, numero: str, payload: object, agora=None) -> dict:
    validar_id(numero, "Número do embarque")
    dados = _normalizar_embarque(payload)
    agora = agora or timeutil.agora()
    carimbo = timeutil.iso(agora)
    with transaction(db):
        motorista = db.execute(
            "SELECT id FROM motorista WHERE usuario = ? AND ativo = 1", (dados["motorista"],)
        ).fetchone()
        if motorista is None:
            raise _invalido(f"Motorista '{dados['motorista']}' não cadastrado ou inativo.")

        embarque = db.execute("SELECT * FROM embarque WHERE numero = ?", (numero,)).fetchone()
        criado = embarque is None
        if criado:
            cursor = db.execute(
                """INSERT INTO embarque (numero, data, motorista_id, status, criado_em, atualizado_em)
                   VALUES (?, ?, ?, 'disponivel', ?, ?)""",
                (numero, dados["data"], motorista["id"], carimbo, carimbo),
            )
            embarque_id = cursor.lastrowid
        else:
            embarque_id = embarque["id"]
            if embarque["status"] in ("finalizado", "finalizado_parcial"):
                raise ErroRegra("Embarque já encerrado: não pode ser alterado.", 409, "embarque_fechado")
            if embarque["motorista_id"] != motorista["id"] and embarque["status"] != "disponivel":
                raise ErroRegra("Embarque já iniciado: não é possível trocar o motorista.", 409, "embarque_iniciado")
            db.execute(
                "UPDATE embarque SET data = ?, motorista_id = ? WHERE id = ?",
                (dados["data"], motorista["id"], embarque_id),
            )

        adicionados = 0
        for pedido in dados["pedidos"]:
            pedido_id, _ = _gravar_pedido(db, pedido, carimbo)
            ja_existe = db.execute(
                "SELECT 1 FROM item_embarque WHERE embarque_id = ? AND pedido_id = ?", (embarque_id, pedido_id)
            ).fetchone()
            if ja_existe:
                db.execute(
                    "UPDATE item_embarque SET ordem = ? WHERE embarque_id = ? AND pedido_id = ?",
                    (pedido["ordem"], embarque_id, pedido_id),
                )
            else:
                if db.execute(
                    "SELECT 1 FROM item_embarque WHERE pedido_id = ? AND status = 'entregue'", (pedido_id,)
                ).fetchone():
                    raise ErroRegra(f"O pedido {pedido['numero']} já foi entregue e não pode entrar em outro embarque.", 409, "pedido_entregue")
                db.execute(
                    "INSERT INTO item_embarque (embarque_id, pedido_id, ordem) VALUES (?, ?, ?)",
                    (embarque_id, pedido_id, pedido["ordem"]),
                )
                adicionados += 1

        removidos = 0
        if dados["remover_ausentes"]:
            presentes = [p["numero"] for p in dados["pedidos"]]
            marcas = ",".join("?" * len(presentes)) or "''"
            # Só remove o que ainda não foi entregue e não tem reporte nem conferência (nada se perde).
            cursor = db.execute(
                f"""DELETE FROM item_embarque
                     WHERE embarque_id = ? AND status = 'aberto'
                       AND NOT EXISTS (SELECT 1 FROM reporte r WHERE r.item_id = item_embarque.id)
                       AND NOT EXISTS (SELECT 1 FROM conferencia c WHERE c.item_id = item_embarque.id)
                       AND pedido_id NOT IN (SELECT id FROM pedido WHERE numero IN ({marcas}))""",
                (embarque_id, *presentes),
            )
            removidos = cursor.rowcount

        db.execute("UPDATE embarque SET atualizado_em = ? WHERE id = ?", (carimbo, embarque_id))
    return {
        "embarque": numero,
        "criado": criado,
        "pedidos": len(dados["pedidos"]),
        "itens_adicionados": adicionados,
        "itens_removidos": removidos,
    }


# --------------------------------------------------------------------------- documentos
def anexar_documento(db: sqlite3.Connection, cfg, numero_pedido: str, tipo: str, dados: bytes) -> dict:
    validar_id(numero_pedido, "Número do pedido")
    if tipo not in TIPOS_DOCUMENTO:
        raise ErroRegra("Tipo de documento desconhecido (use 'nf').", 404, "nao_encontrado")
    try:
        paginas = documents.validar_pdf(dados, cfg["MAX_CONTENT_LENGTH"])
    except documents.DocumentoInvalido as exc:
        raise _invalido(str(exc)) from None
    coluna = TIPOS_DOCUMENTO[tipo]
    with transaction(db):
        pedido = db.execute("SELECT id FROM pedido WHERE numero = ?", (numero_pedido,)).fetchone()
        if pedido is None:
            raise ErroRegra("Pedido não encontrado (envie o pedido ou o embarque antes dos PDFs).", 404, "nao_encontrado")
        relativo = f"documentos/{pedido['id']}/{tipo}.pdf"
        documents.salvar_atomico(Path(cfg["DATA_DIR"]) / relativo, dados)
        db.execute(f"UPDATE pedido SET {coluna} = ? WHERE id = ?", (relativo, pedido["id"]))
    return {"pedido": numero_pedido, "tipo": tipo, "paginas": paginas}


# --------------------------------------------------------------------------- resultados
def resultados(db: sqlite3.Connection, desde: str | None, limite: int = 100) -> dict:
    """Embarques alterados depois de `desde` (ordem cronológica), com itens, conferência e reportes."""
    if desde:
        try:
            desde = timeutil.iso(timeutil.parse(desde))
        except ValueError:
            raise _invalido("Parâmetro 'desde' inválido (use data/hora ISO 8601).") from None
    limite = max(1, min(int(limite), 200))
    embarques = db.execute(
        """SELECT e.*, m.usuario AS motorista_usuario
             FROM embarque e JOIN motorista m ON m.id = e.motorista_id
            WHERE (? IS NULL OR e.atualizado_em > ?)
            ORDER BY e.atualizado_em, e.id LIMIT ?""",
        (desde, desde, limite),
    ).fetchall()

    saida = []
    for e in embarques:
        itens = db.execute(
            f"""SELECT i.id, i.ordem, i.status, i.entregue_em, i.pedido_id,
                       i.recebedor_nome, i.recebedor_funcao, i.recebedor_documento, i.foto_canhoto_arquivo,
                       p.numero AS pedido, p.controle, p.razao_social, v.usuario AS vendedor,
                       {PENDENCIA_SQL} AS pendencia,
                       {TEM_PROBLEMA_SQL.format(item='i.id')} AS tem_problema
                  FROM item_embarque i
                  JOIN embarque e ON e.id = i.embarque_id
                  JOIN pedido p ON p.id = i.pedido_id
                  LEFT JOIN vendedor v ON v.id = p.vendedor_id
                 WHERE i.embarque_id = ? ORDER BY i.ordem, i.id""",
            (e["id"],),
        ).fetchall()
        itens_json = []
        for i in itens:
            reportes = db.execute(
                "SELECT tipos, texto, criado_em FROM reporte WHERE item_id = ? ORDER BY criado_em, id", (i["id"],)
            ).fetchall()
            conferencia = db.execute(
                """SELECT m.descricao, m.unidade, m.quantidade, c.resultado, c.tipos, c.detalhe
                     FROM pedido_mercadoria m
                     LEFT JOIN conferencia c ON c.mercadoria_id = m.id AND c.item_id = ?
                    WHERE m.pedido_id = ? ORDER BY m.ordem, m.id""",
                (i["id"], i["pedido_id"]),
            ).fetchall()
            entregue = i["status"] == "entregue"
            itens_json.append(
                {
                    "id": i["id"],
                    "pedido": i["pedido"],
                    "controle": i["controle"],
                    "razao_social": i["razao_social"],
                    "vendedor": i["vendedor"],
                    "ordem": i["ordem"],
                    "status": i["status"],
                    "pendencia": bool(i["pendencia"]),
                    "tem_problema": bool(i["tem_problema"]),
                    "entregue_em": i["entregue_em"],
                    "recebedor": (
                        {"nome": i["recebedor_nome"], "funcao": i["recebedor_funcao"], "documento": i["recebedor_documento"]}
                        if entregue
                        else None
                    ),
                    "arquivos": (
                        {"foto_canhoto": f"/api/v1/itens/{i['id']}/arquivos/foto-canhoto"}
                        if entregue and i["foto_canhoto_arquivo"]
                        else None
                    ),
                    "conferencia": [
                        {
                            "descricao": c["descricao"],
                            "unidade": c["unidade"],
                            "quantidade": c["quantidade"],
                            "resultado": c["resultado"],
                            "tipos": lista_de_tipos(c["tipos"]),
                            "detalhe": c["detalhe"] or "",
                        }
                        for c in conferencia
                    ],
                    "reportes": [
                        {"tipos": lista_de_tipos(r["tipos"]), "texto": r["texto"], "criado_em": r["criado_em"]}
                        for r in reportes
                    ],
                }
            )
        saida.append(
            {
                "numero": e["numero"],
                "data": e["data"],
                "motorista": e["motorista_usuario"],
                "status": e["status"],
                "iniciado_em": e["iniciado_em"],
                "finalizado_em": e["finalizado_em"],
                "atualizado_em": e["atualizado_em"],
                "link": {"status": e["link_status"], "aparelho_vinculado": e["link_aparelho_hash"] is not None},
                "itens": itens_json,
            }
        )
    proximo = saida[-1]["atualizado_em"] if saida else desde
    return {"embarques": saida, "proximo": proximo, "limite": limite}
