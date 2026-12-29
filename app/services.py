"""Regras de negócio do Delivery Assistant (sem depender do Flask).

Embarque:  disponivel -> em_andamento -> finalizado | finalizado_parcial
Pedido no embarque (item): aberto -> entregue
Status que o VENDEDOR enxerga (calculado, nunca digitado):
  despachado  o pedido existe no sistema e não está em nenhum embarque
  em_transito o pedido está em um embarque ainda ativo (disponível ou em andamento)
  pendente    ficou aberto em um embarque finalizado parcialmente e ainda não entrou em outro
  entregue    o motorista finalizou a entrega do pedido
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from pathlib import Path

from . import documents, timeutil
from .db import transaction

STATUS_ATIVOS = ("disponivel", "em_andamento")
STATUS_FECHADOS = ("finalizado", "finalizado_parcial")

ROTULO_STATUS = {
    "disponivel": "Disponível",
    "em_andamento": "Em andamento",
    "finalizado": "Finalizado",
    "finalizado_parcial": "Finalizado parcialmente",
}

ROTULO_STATUS_VENDEDOR = {
    "despachado": "Despachado",
    "em_transito": "Em trânsito",
    "pendente": "Pendente",
    "entregue": "Entregue",
}

# Tipos de problema de uma mercadoria na conferência (pop-up do motorista).
TIPOS_CONFERENCIA = {
    "avariada": "Mercadoria avariada",
    "falta": "Falta de mercadoria",
    "devolvido": "Devolvido",
}
# Tipos da tela "Ocorrência de entrega" (relatar problema).
TIPOS_REPORTE = {
    "avariada": "Mercadoria avariada",
    "falta": "Falta de mercadoria",
    "trocada": "Mercadoria trocada",
    "outros": "Outros",
}

# Fragmento SQL reutilizado (aliases: i = item_embarque, e = embarque do item).
PENDENCIA_SQL = """
(i.status = 'aberto' AND EXISTS (
    SELECT 1
      FROM item_embarque anterior
      JOIN embarque ea ON ea.id = anterior.embarque_id
     WHERE anterior.pedido_id = i.pedido_id
       AND anterior.embarque_id <> i.embarque_id
       AND anterior.status = 'aberto'
       AND ea.status = 'finalizado_parcial'
       AND (ea.data < e.data OR (ea.data = e.data AND ea.id < e.id))
))
"""

# Alerta no card do pedido: alguma mercadoria foi marcada com problema na conferência.
TEM_PROBLEMA_SQL = "EXISTS (SELECT 1 FROM conferencia c WHERE c.item_id = {item} AND c.resultado = 'problema')"

# Status do pedido para o vendedor (alias: p = pedido).
STATUS_VENDEDOR_SQL = """
CASE
  WHEN EXISTS (SELECT 1 FROM item_embarque i WHERE i.pedido_id = p.id AND i.status = 'entregue')
    THEN 'entregue'
  WHEN EXISTS (SELECT 1 FROM item_embarque i JOIN embarque e ON e.id = i.embarque_id
                WHERE i.pedido_id = p.id AND i.status = 'aberto' AND e.status IN ('disponivel', 'em_andamento'))
    THEN 'em_transito'
  WHEN EXISTS (SELECT 1 FROM item_embarque i JOIN embarque e ON e.id = i.embarque_id
                WHERE i.pedido_id = p.id AND i.status = 'aberto' AND e.status = 'finalizado_parcial')
    THEN 'pendente'
  ELSE 'despachado'
END
"""


class ErroRegra(Exception):
    """Violação de regra de negócio ou de validação (mensagem já em português)."""

    def __init__(self, mensagem: str, http: int = 409, codigo: str = "regra"):
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.http = http
        self.codigo = codigo


class ConfirmacaoNecessaria(Exception):
    """Finalizar com pedidos em aberto exige confirmação explícita do motorista."""

    def __init__(self, abertos: int):
        super().__init__(f"{abertos} pedido(s) em aberto")
        self.abertos = abertos


# --------------------------------------------------------------------------- utilitários
def limpar_texto(valor: object) -> str:
    """Remove caracteres de controle (mantém quebra de linha e tabulação) e espaços nas pontas."""
    return "".join(ch for ch in str(valor or "") if ch in "\n\t" or ch.isprintable()).strip()


def _tipos_validos(tipos: object, permitidos: dict[str, str], mensagem: str) -> list[str]:
    if isinstance(tipos, str):
        tipos = [tipos]
    if not isinstance(tipos, (list, tuple)):
        raise ErroRegra(mensagem, 422, "validacao")
    escolhidos: list[str] = []
    for tipo in tipos:
        if tipo not in permitidos:
            raise ErroRegra("Tipo de problema desconhecido.", 422, "validacao")
        if tipo not in escolhidos:
            escolhidos.append(tipo)
    if not escolhidos:
        raise ErroRegra(mensagem, 422, "validacao")
    return escolhidos


def lista_de_tipos(texto: str | None) -> list[str]:
    return [t for t in (texto or "").split(",") if t]


def rotulos_dos_tipos(texto: str | None, mapa: dict[str, str]) -> list[str]:
    return [mapa.get(t, t) for t in lista_de_tipos(texto)]


def _sem_acento(texto: str) -> str:
    base = unicodedata.normalize("NFKD", texto or "")
    return "".join(ch for ch in base if not unicodedata.combining(ch)).casefold()


# --------------------------------------------------------------------------- consultas (motorista)
def listar_embarques(db: sqlite3.Connection, motorista_id: int, ativos: bool) -> list[sqlite3.Row]:
    status = STATUS_ATIVOS if ativos else STATUS_FECHADOS
    marcas = ",".join("?" * len(status))
    ordem = "e.data, e.id" if ativos else "e.data DESC, e.id DESC"
    return db.execute(
        f"""SELECT e.*, COUNT(i.id) AS total,
                   COALESCE(SUM(i.status = 'entregue'), 0) AS entregues
              FROM embarque e LEFT JOIN item_embarque i ON i.embarque_id = e.id
             WHERE e.motorista_id = ? AND e.status IN ({marcas})
             GROUP BY e.id ORDER BY {ordem}""",
        (motorista_id, *status),
    ).fetchall()


def obter_embarque(db: sqlite3.Connection, embarque_id: int, motorista_id: int) -> sqlite3.Row | None:
    return db.execute(
        "SELECT * FROM embarque WHERE id = ? AND motorista_id = ?", (embarque_id, motorista_id)
    ).fetchone()


def itens_do_embarque(db: sqlite3.Connection, embarque_id: int) -> list[sqlite3.Row]:
    return db.execute(
        f"""SELECT i.id, i.ordem, i.status, i.entregue_em,
                   p.numero AS pedido_numero, p.controle, p.razao_social, p.endereco,
                   p.cidade, p.bairro, p.ponto_referencia, i.parada,
                   {PENDENCIA_SQL} AS pendencia,
                   {TEM_PROBLEMA_SQL.format(item='i.id')} AS tem_problema,
                   (SELECT COUNT(*) FROM reporte r WHERE r.item_id = i.id) AS n_reportes
              FROM item_embarque i
              JOIN pedido p ON p.id = i.pedido_id
              JOIN embarque e ON e.id = i.embarque_id
             WHERE i.embarque_id = ?
             ORDER BY (i.parada IS NULL), i.parada, i.ordem, i.id""",
        (embarque_id,),
    ).fetchall()


def obter_item(db: sqlite3.Connection, item_id: int, motorista_id: int) -> sqlite3.Row | None:
    """Item do embarque, desde que o embarque pertença ao motorista."""
    return db.execute(
        f"""SELECT i.id, i.embarque_id, i.pedido_id, i.ordem, i.status, i.entregue_em,
                   i.recebedor_nome, i.recebedor_funcao, i.recebedor_documento, i.foto_canhoto_arquivo,
                   e.numero AS embarque_numero, e.status AS embarque_status, e.data AS embarque_data,
                   p.numero AS pedido_numero, p.controle, p.cliente_codigo, p.razao_social, p.telefone,
                   p.endereco, p.cidade, p.bairro, p.ponto_referencia, p.nf_arquivo,
                   {PENDENCIA_SQL} AS pendencia,
                   {TEM_PROBLEMA_SQL.format(item='i.id')} AS tem_problema
              FROM item_embarque i
              JOIN embarque e ON e.id = i.embarque_id
              JOIN pedido p ON p.id = i.pedido_id
             WHERE i.id = ? AND e.motorista_id = ?""",
        (item_id, motorista_id),
    ).fetchone()


def reportes_do_item(db: sqlite3.Connection, item_id: int) -> list[sqlite3.Row]:
    return db.execute(
        "SELECT tipos, texto, criado_em FROM reporte WHERE item_id = ? ORDER BY criado_em, id", (item_id,)
    ).fetchall()


def mercadorias_do_item(db: sqlite3.Connection, item_id: int) -> list[dict]:
    """Mercadorias do pedido com o resultado da conferência (resultado=None: ainda sem marcar)."""
    linhas = db.execute(
        """SELECT m.id, m.ordem, m.descricao, m.unidade, m.quantidade,
                  c.resultado, c.tipos, c.detalhe
             FROM item_embarque i
             JOIN pedido_mercadoria m ON m.pedido_id = i.pedido_id
             LEFT JOIN conferencia c ON c.item_id = i.id AND c.mercadoria_id = m.id
            WHERE i.id = ?
            ORDER BY m.ordem, m.id""",
        (item_id,),
    ).fetchall()
    saida = []
    for linha in linhas:
        dado = dict(linha)
        dado["tipos"] = lista_de_tipos(dado["tipos"])
        saida.append(dado)
    return saida


def mercadorias_sem_marcar(mercadorias: list[dict]) -> int:
    return sum(1 for m in mercadorias if m["resultado"] is None)


# --------------------------------------------------------------------------- consultas (vendedor)
def listar_pedidos_vendedor(
    db: sqlite3.Connection, vendedor_id: int, busca: str = "", status: str = "", limite: int = 300
) -> list[dict]:
    """Pedidos do vendedor com o status calculado; busca por código/nome do cliente e filtro de status."""
    if status and status not in ROTULO_STATUS_VENDEDOR:
        status = ""
    linhas = db.execute(
        f"""WITH base AS (
              SELECT p.id, p.numero, p.controle, p.cliente_codigo, p.razao_social,
                     {STATUS_VENDEDOR_SQL} AS status,
                     (SELECT i.id FROM item_embarque i
                       WHERE i.pedido_id = p.id AND i.status = 'entregue'
                       ORDER BY i.entregue_em DESC, i.id DESC LIMIT 1) AS item_id
                FROM pedido p
               WHERE p.vendedor_id = ?
            )
            SELECT b.*, i.entregue_em, m.nome AS motorista_nome, e.numero AS embarque_numero,
                   {TEM_PROBLEMA_SQL.format(item='b.item_id')} AS tem_problema
              FROM base b
              LEFT JOIN item_embarque i ON i.id = b.item_id
              LEFT JOIN embarque e ON e.id = i.embarque_id
              LEFT JOIN motorista m ON m.id = e.motorista_id
             WHERE (? = '' OR b.status = ?)
             ORDER BY b.id DESC
             LIMIT 5000""",
        (vendedor_id, status, status),
    ).fetchall()
    termo = _sem_acento(limpar_texto(busca))
    saida = []
    for linha in linhas:
        if termo:
            alvo = _sem_acento(" ".join((linha["cliente_codigo"], linha["razao_social"], linha["numero"], linha["controle"])))
            if termo not in alvo:
                continue
        saida.append(dict(linha))
        if len(saida) >= limite:
            break
    return saida


def obter_resumo_vendedor(db: sqlite3.Connection, item_id: int, vendedor_id: int) -> sqlite3.Row | None:
    """Pedido entregue (item) que pertence ao vendedor: base do "Resumo do pedido"."""
    return db.execute(
        f"""SELECT i.id, i.entregue_em,
                   e.numero AS embarque_numero, m.nome AS motorista_nome,
                   p.numero AS pedido_numero, p.controle, p.cliente_codigo, p.razao_social,
                   {TEM_PROBLEMA_SQL.format(item='i.id')} AS tem_problema
              FROM item_embarque i
              JOIN embarque e ON e.id = i.embarque_id
              JOIN motorista m ON m.id = e.motorista_id
              JOIN pedido p ON p.id = i.pedido_id
             WHERE i.id = ? AND i.status = 'entregue' AND p.vendedor_id = ?""",
        (item_id, vendedor_id),
    ).fetchone()


# --------------------------------------------------------------------------- ações
def abrir_embarque(db: sqlite3.Connection, embarque_id: int, motorista_id: int, agora=None) -> str:
    """O motorista escolhe o embarque do dia: disponivel -> em_andamento. Devolve o status."""
    agora = agora or timeutil.agora()
    with transaction(db):
        e = obter_embarque(db, embarque_id, motorista_id)
        if e is None:
            raise ErroRegra("Embarque não encontrado.", 404, "nao_encontrado")
        if e["status"] == "disponivel":
            carimbo = timeutil.iso(agora)
            db.execute(
                "UPDATE embarque SET status = 'em_andamento', iniciado_em = ?, atualizado_em = ? WHERE id = ?",
                (carimbo, carimbo, embarque_id),
            )
            return "em_andamento"
        return e["status"]


def marcar_mercadoria(
    db: sqlite3.Connection,
    cfg,
    item_id: int,
    motorista_id: int,
    mercadoria_id: int,
    resultado: object,
    tipos: object = None,
    detalhe: object = "",
    agora=None,
    momento_servidor=None,
) -> dict:
    """Conferência: marca UMA mercadoria como OK ou PROBLEMA (salva direto no servidor).

    Em PROBLEMA é preciso escolher ao menos um tipo; o detalhe é opcional.
    Trocar a marcação antes de finalizar é permitido. `agora` é a hora em que o motorista
    marcou (pode ser antiga, se ele estava sem internet); `momento_servidor` é a hora da chegada.
    Uma marcação mais antiga que a já gravada é ignorada (reenvios fora de ordem).
    """
    agora = agora or timeutil.agora()
    servidor = timeutil.iso(momento_servidor or agora)
    if resultado not in ("ok", "problema"):
        raise ErroRegra("Marque a mercadoria como OK ou PROBLEMA.", 422, "validacao")
    escolhidos: list[str] = []
    texto = ""
    if resultado == "problema":
        escolhidos = _tipos_validos(tipos, TIPOS_CONFERENCIA, "Escolha o tipo do problema.")
        texto = limpar_texto(detalhe)
        if len(texto) > cfg["MAX_DETALHE_CHARS"]:
            raise ErroRegra(f"O detalhe passou de {cfg['MAX_DETALHE_CHARS']} caracteres.", 422, "validacao")
    with transaction(db):
        item = obter_item(db, item_id, motorista_id)
        if item is None:
            raise ErroRegra("Pedido não encontrado.", 404, "nao_encontrado")
        if item["embarque_status"] != "em_andamento":
            raise ErroRegra("O embarque não está em andamento.", 409, "embarque_nao_iniciado")
        if item["status"] == "entregue":
            raise ErroRegra("Este pedido já foi finalizado.", 409, "pedido_finalizado")
        pertence = db.execute(
            "SELECT 1 FROM pedido_mercadoria WHERE id = ? AND pedido_id = ?", (mercadoria_id, item["pedido_id"])
        ).fetchone()
        if pertence is None:
            raise ErroRegra("Mercadoria não encontrada neste pedido.", 404, "nao_encontrado")
        carimbo = timeutil.iso(agora)
        atual = db.execute(
            "SELECT resultado, tipos, detalhe, atualizado_em FROM conferencia WHERE item_id = ? AND mercadoria_id = ?",
            (item_id, mercadoria_id),
        ).fetchone()
        if atual is not None and atual["atualizado_em"] > carimbo:
            return {"resultado": atual["resultado"], "tipos": lista_de_tipos(atual["tipos"]), "detalhe": atual["detalhe"], "ignorado": True}
        db.execute(
            """INSERT INTO conferencia (item_id, mercadoria_id, resultado, tipos, detalhe, atualizado_em)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT (item_id, mercadoria_id) DO UPDATE
                  SET resultado = excluded.resultado, tipos = excluded.tipos,
                      detalhe = excluded.detalhe, atualizado_em = excluded.atualizado_em""",
            (item_id, mercadoria_id, resultado, ",".join(escolhidos), texto, carimbo),
        )
        db.execute("UPDATE embarque SET atualizado_em = ? WHERE id = ?", (servidor, item["embarque_id"]))
    return {"resultado": resultado, "tipos": escolhidos, "detalhe": texto}


def finalizar_pedido(
    db: sqlite3.Connection,
    cfg,
    item_id: int,
    motorista_id: int,
    foto: bytes | None,
    recebedor_nome: object = "",
    recebedor_funcao: object = "",
    recebedor_documento: object = "",
    agora=None,
    momento_servidor=None,
):
    """Botão FINALIZAR da tela do recebedor.

    Exige a conferência completa (todas as mercadorias marcadas) e a foto do canhoto
    assinado. Salva a foto, os dados do recebedor, marca o pedido como entregue e registra
    data/hora — tudo numa transação. Devolve (item, novo). Repetir o envio de um pedido
    já finalizado é inofensivo (novo=False), útil quando a resposta se perde por falta de sinal.
    """
    agora = agora or timeutil.agora()
    servidor = timeutil.iso(momento_servidor or agora)
    item = obter_item(db, item_id, motorista_id)
    if item is None:
        raise ErroRegra("Pedido não encontrado.", 404, "nao_encontrado")
    if item["status"] == "entregue":
        return item, False
    if item["embarque_status"] != "em_andamento":
        raise ErroRegra("O embarque não está em andamento.", 409, "embarque_nao_iniciado")
    if mercadorias_sem_marcar(mercadorias_do_item(db, item_id)):
        raise ErroRegra("Marque todas as mercadorias como OK ou PROBLEMA antes de finalizar.", 409, "conferencia_incompleta")

    nome = limpar_texto(recebedor_nome)
    funcao = limpar_texto(recebedor_funcao)
    documento = limpar_texto(recebedor_documento)
    for rotulo, valor, limite in (("O nome", nome, 120), ("A função", funcao, 80), ("O documento", documento, 30)):
        if len(valor) > limite:
            raise ErroRegra(f"{rotulo} do recebedor passou de {limite} caracteres.", 422, "validacao")
    try:
        jpeg = documents.validar_foto(foto, cfg["MAX_FOTO_BYTES"])
    except documents.FotoInvalida as exc:
        raise ErroRegra(str(exc), 422, "foto") from None

    data_dir = Path(cfg["DATA_DIR"])
    rel_foto = str(Path("entregas") / str(item["embarque_id"]) / str(item["id"]) / "canhoto.jpg")
    escritos: list[Path] = []
    try:
        with transaction(db):
            atual = db.execute(
                """SELECT i.status, e.status AS embarque_status
                     FROM item_embarque i JOIN embarque e ON e.id = i.embarque_id WHERE i.id = ?""",
                (item_id,),
            ).fetchone()
            if atual["status"] == "entregue":
                return obter_item(db, item_id, motorista_id), False
            if atual["embarque_status"] != "em_andamento":
                raise ErroRegra("O embarque não está em andamento.", 409, "embarque_nao_iniciado")
            if mercadorias_sem_marcar(mercadorias_do_item(db, item_id)):
                raise ErroRegra("Marque todas as mercadorias como OK ou PROBLEMA antes de finalizar.", 409, "conferencia_incompleta")
            destino = data_dir / rel_foto
            documents.salvar_atomico(destino, jpeg)
            escritos.append(destino)
            carimbo = timeutil.iso(agora)
            db.execute(
                """UPDATE item_embarque
                      SET status = 'entregue', entregue_em = ?, foto_canhoto_arquivo = ?,
                          recebedor_nome = ?, recebedor_funcao = ?, recebedor_documento = ?
                    WHERE id = ? AND status = 'aberto'""",
                (carimbo, rel_foto, nome, funcao, documento, item_id),
            )
            db.execute("UPDATE embarque SET atualizado_em = ? WHERE id = ?", (servidor, item["embarque_id"]))
    except BaseException:
        for arquivo in escritos:
            arquivo.unlink(missing_ok=True)
        raise
    return obter_item(db, item_id, motorista_id), True


def registrar_reporte(
    db: sqlite3.Connection, cfg, item_id: int, motorista_id: int, tipos: object, texto: object = "", agora=None,
    client_id: str | None = None, momento_servidor=None,
) -> bool:
    """Botão "relatar problema": marca os tipos da ocorrência, com detalhe opcional.

    Não altera o status do pedido nem a conferência. `client_id` (gerado no celular) evita
    duplicar a ocorrência se o envio for repetido; devolve False quando ela já existia.
    """
    agora = agora or timeutil.agora()
    servidor = timeutil.iso(momento_servidor or agora)
    if client_id is not None and (not isinstance(client_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", client_id)):
        raise ErroRegra("Identificador da ocorrência inválido.", 422, "validacao")
    escolhidos = _tipos_validos(tipos, TIPOS_REPORTE, "Selecione ao menos um tipo de ocorrência.")
    texto = limpar_texto(texto)
    if len(texto) > cfg["MAX_REPORTE_CHARS"]:
        raise ErroRegra(f"O texto passou de {cfg['MAX_REPORTE_CHARS']} caracteres.", 422, "validacao")
    with transaction(db):
        item = obter_item(db, item_id, motorista_id)
        if item is None:
            raise ErroRegra("Pedido não encontrado.", 404, "nao_encontrado")
        if item["embarque_status"] != "em_andamento":
            raise ErroRegra("Só é possível reportar problemas em embarques em andamento.", 409, "embarque_nao_iniciado")
        if client_id is not None and db.execute(
            "SELECT 1 FROM reporte WHERE item_id = ? AND client_id = ?", (item_id, client_id)
        ).fetchone():
            return False
        carimbo = timeutil.iso(agora)
        db.execute(
            "INSERT INTO reporte (item_id, tipos, texto, criado_em, client_id, recebido_em) VALUES (?, ?, ?, ?, ?, ?)",
            (item_id, ",".join(escolhidos), texto, carimbo, client_id, servidor),
        )
        db.execute("UPDATE embarque SET atualizado_em = ? WHERE id = ?", (servidor, item["embarque_id"]))
    return True


def finalizar_embarque(
    db: sqlite3.Connection, embarque_id: int, motorista_id: int, confirmar_parcial: bool = False, agora=None, momento_servidor=None
) -> str:
    """Botão "Finalizar embarque".

    Sem pedidos em aberto -> finalizado. Com pedidos em aberto levanta
    ConfirmacaoNecessaria; se o motorista confirmar -> finalizado_parcial.
    """
    agora = agora or timeutil.agora()
    with transaction(db):
        e = obter_embarque(db, embarque_id, motorista_id)
        if e is None:
            raise ErroRegra("Embarque não encontrado.", 404, "nao_encontrado")
        if e["status"] != "em_andamento":
            raise ErroRegra("Este embarque não está em andamento.", 409, "embarque_nao_iniciado")
        abertos = db.execute(
            "SELECT COUNT(*) FROM item_embarque WHERE embarque_id = ? AND status = 'aberto'", (embarque_id,)
        ).fetchone()[0]
        if abertos == 0:
            novo = "finalizado"
        elif confirmar_parcial:
            novo = "finalizado_parcial"
        else:
            raise ConfirmacaoNecessaria(abertos)
        carimbo = timeutil.iso(agora)
        db.execute(
            "UPDATE embarque SET status = ?, finalizado_em = ?, atualizado_em = ? WHERE id = ?",
            (novo, carimbo, timeutil.iso(momento_servidor or agora), embarque_id),
        )
    return novo
