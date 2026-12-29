"""Dados fictícios para experimentar o app (comando `flask --app run seed-demo`).

Reproduz o protótipo: motorista Lucas, embarques ativos (01 e 02) e fechados (03 e 04), e dois
vendedores (marcos e carla) com pedidos em todos os status: despachado, em trânsito, pendente e entregue.
O embarque 03 fechou parcialmente e um dos seus pedidos volta no embarque 02 como PENDÊNCIA.
Os PDFs e a foto do canhoto gerados são fictícios e marcados como "sem valor fiscal".
"""
from __future__ import annotations

import io
import math
from datetime import timedelta

from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from . import integracao, services, timeutil
from .db import get_db
from .services import ErroRegra

USUARIO = "lucas"
SENHA = "lucas1234"
VENDEDORES = {"marcos": ("Marcos", "marcos1234"), "carla": ("Carla", "carla1234")}

CLIENTES = {
    "123": ("JU97", "Yasuo Kumamoto", "R. do Bom Jesus, 120", "Tuparetama", "Centro", "Atrás do bar"),
    "124": ("JU98", "Mercearia Flor do Campo", "Av. Brasil, 455", "Tuparetama", "Centro", "Em frente à praça"),
    "125": ("KA12", "Construções Silva & Filhos", "R. das Palmeiras, 33", "Tuparetama", "Santo Antônio", "Ao lado da farmácia"),
    "231": ("JU97", "Yasuo Kumamoto", "R. do Bom Jesus, 120", "Tuparetama", "Centro", "Atrás do bar"),
    "232": ("LM45", "Casa de Tintas Aurora", "R. XV de Novembro, 88", "Tuparetama", "Centro", ""),
    "233": ("LM46", "Padaria Pão Quente", "R. da Feira, 14", "Tuparetama", "São José", "Esquina com a igreja"),
    "241": ("MN01", "Armarinho Central", "Pç. da Matriz, 5", "Tuparetama", "Centro", ""),
    "242": ("MN02", "Auto Peças Irmãos Lima", "Rod. PE-320, km 4", "Tuparetama", "Zona Rural", "Portão azul"),
    "301": ("PQ10", "Lanchonete Sabor do Sertão", "Av. Central, 700", "Tuparetama", "Centro", ""),
    "302": ("PQ11", "Mercadinho do Zé", "R. do Rosário, 19", "Tuparetama", "São José", "Perto do posto"),
    "303": ("RS20", "Escola Municipal Maria Clara", "R. da Escola, 1", "Tuparetama", "Santo Antônio", ""),
}
# Telefone de cada cliente (o mesmo número em todos os pedidos do cliente).
TELEFONES = {
    "123": "(81) 9 8665-3239", "231": "(81) 9 8665-3239", "124": "(81) 3846-1120", "125": "(87) 9 9911-2020",
    "232": "(81) 9 9123-4567", "233": "(81) 9 9234-5678", "241": "(87) 3875-1000", "242": "(81) 9 9345-6789",
    "301": "(81) 9 9456-7890", "302": "(81) 9 9567-8901", "303": "(81) 3846-2222",
}
VENDEDOR_DO_PEDIDO = {"124": "carla", "233": "carla", "303": "carla"}  # os demais são do marcos

_MERCADORIAS_PADRAO = [
    ("NAFTALINA LUSTRELA", "CX", 2),
    ("ALICATE MUNDIAL +LIXA SANDY R.741/125", "UN", 2),
    ("ABS.DELIC.NOT.C/AB.SC M.P/M.R.C/30 R4051", "UN", 24),
    ("SODA CAUSTICA LUSTRELAR 300G", "UN", 24),
    ("GARFO STRW BRANC C/50 MESA", "PC", 10),
]
MERCADORIAS = {
    "231": [("ABS.REF 4001", "UN", 3), ("SODA CAUSTIC.ORIENTAL", "UN", 4), ("CORTINA P/PIA", "UN", 5), ("GARFO STRW BRANC C/50 MESA", "PC", 10)],
}


def _mercadorias(pedido: str) -> list[dict]:
    lista = MERCADORIAS.get(pedido, _MERCADORIAS_PADRAO)
    return [{"descricao": d, "unidade": u, "quantidade": q} for d, u, q in lista]


# --------------------------------------------------------------------------- arquivos fictícios
def _pdf_nf(pedido: str, cliente: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    largura, altura = A4
    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, altura - 50, "DANFE - DOCUMENTO DE DEMONSTRACAO")
    c.setFont("Helvetica", 10)
    c.drawString(40, altura - 70, "Sem valor fiscal. Gerado pelo Delivery Assistant para testes.")
    c.rect(40, altura - 200, largura - 80, 110)
    c.drawString(50, altura - 115, f"Pedido: {pedido}")
    c.drawString(50, altura - 132, f"Destinatario: {cliente}")
    c.drawString(50, altura - 149, "Emitente: EMPRESA EXEMPLO LTDA")
    c.rect(40, altura - 520, largura - 80, 300)
    c.drawString(50, altura - 240, "ITEM   DESCRICAO                         QTD    VALOR")
    for n, (desc, qtd, valor) in enumerate([("Soda caustica 1kg", 4, 18.9), ("Cortina para pia", 5, 24.5), ("Abrasivo ref. 4001", 3, 7.2)]):
        c.drawString(50, altura - 262 - n * 18, f"{n + 1:02d}     {desc:<32}{qtd:<7}{valor:>7.2f}")
    c.showPage()
    c.save()
    return buf.getvalue()


def _foto_canhoto(semente: int) -> bytes:
    """Foto fictícia de um canhoto assinado (JPEG 900x1200)."""
    imagem = Image.new("RGB", (900, 1200), (236, 232, 222))
    desenho = ImageDraw.Draw(imagem)
    desenho.rectangle([60, 80, 840, 520], outline=(60, 60, 60), width=4)
    desenho.text((90, 110), "CANHOTO - DEMONSTRACAO (sem valor)", fill=(40, 40, 40))
    desenho.text((90, 150), f"Recebi a mercadoria no pedido {semente}", fill=(40, 40, 40))
    pontos = []
    for passo in range(0, 520, 4):
        pontos.append((140 + passo, 400 + 38 * math.sin(passo / (22 + semente % 9)) * math.cos(passo / 71) - passo * 0.03))
    desenho.line(pontos, fill=(20, 30, 120), width=5, joint="curve")
    saida = io.BytesIO()
    imagem.save(saida, format="JPEG", quality=85)
    return saida.getvalue()


# --------------------------------------------------------------------------- criação
def _dados_pedido(p: str) -> dict:
    return {
        "numero": p,
        "controle": CLIENTES[p][0],
        "cliente_codigo": f"C{int(p):04d}",
        "razao_social": CLIENTES[p][1],
        "telefone": TELEFONES.get(p, ""),
        "endereco": CLIENTES[p][2],
        "cidade": CLIENTES[p][3],
        "bairro": CLIENTES[p][4],
        "ponto_referencia": CLIENTES[p][5],
        "vendedor": VENDEDOR_DO_PEDIDO.get(p, "marcos"),
        "itens": _mercadorias(p),
    }


def _enviar_documentos(db, cfg, pedidos: list[str]) -> None:
    for p in pedidos:
        integracao.anexar_documento(db, cfg, p, "nf", _pdf_nf(p, CLIENTES[p][1]))


def _enviar_embarque(db, cfg, numero: str, data, pedidos: list[str], motorista: str) -> None:
    payload = {"data": data.isoformat(), "motorista": motorista, "pedidos": [_dados_pedido(p) for p in pedidos]}
    integracao.upsert_embarque(db, numero, payload)
    _enviar_documentos(db, cfg, pedidos)


def _enviar_despachado(db, cfg, pedido: str) -> None:
    integracao.upsert_pedido(db, pedido, _dados_pedido(pedido))
    _enviar_documentos(db, cfg, [pedido])


def _conferir_e_finalizar(db, cfg, item_id: int, motorista_id: int, quando, problemas: dict[int, tuple[list[str], str]] | None = None):
    """Marca todas as mercadorias (OK, exceto as indicadas em `problemas`) e finaliza o pedido com a foto."""
    problemas = problemas or {}
    for posicao, m in enumerate(services.mercadorias_do_item(db, item_id)):
        if posicao in problemas:
            tipos, detalhe = problemas[posicao]
            services.marcar_mercadoria(db, cfg, item_id, motorista_id, m["id"], "problema", tipos, detalhe, agora=quando)
        else:
            services.marcar_mercadoria(db, cfg, item_id, motorista_id, m["id"], "ok", agora=quando)
    services.finalizar_pedido(
        db, cfg, item_id, motorista_id, _foto_canhoto(item_id),
        "Maria de Souza", "Balconista", "123.456.789-00", agora=quando + timedelta(minutes=3),
    )


def _ids(db, numero: str) -> tuple[int, int, dict[str, int]]:
    e = db.execute("SELECT id, motorista_id FROM embarque WHERE numero = ?", (numero,)).fetchone()
    itens = {
        r["numero"]: r["id"]
        for r in db.execute(
            "SELECT i.id, p.numero FROM item_embarque i JOIN pedido p ON p.id = i.pedido_id WHERE i.embarque_id = ?",
            (e["id"],),
        )
    }
    return e["id"], e["motorista_id"], itens


def criar_dados_demo(app) -> None:
    cfg = app.config
    db = get_db()
    if db.execute("SELECT 1 FROM embarque WHERE numero IN ('01', '02', '03', '04')").fetchone():
        raise ErroRegra("Os dados de demonstração já existem neste banco.")

    agora = timeutil.agora()
    hoje = timeutil.local(agora, cfg["TIMEZONE"]).date()

    if db.execute("SELECT 1 FROM motorista WHERE usuario = ?", (USUARIO,)).fetchone() is None:
        integracao.upsert_motorista(db, USUARIO, "Lucas", SENHA)
    for usuario, (nome, senha) in VENDEDORES.items():
        if db.execute("SELECT 1 FROM vendedor WHERE usuario = ?", (usuario,)).fetchone() is None:
            integracao.upsert_vendedor(db, usuario, nome, senha)

    # Embarques fechados (histórico) -----------------------------------------------------
    d3, d4 = hoje - timedelta(days=7), hoje - timedelta(days=5)
    _enviar_embarque(db, cfg, "03", d3, ["231", "232"], USUARIO)
    _enviar_embarque(db, cfg, "04", d4, ["241", "242"], USUARIO)

    t3 = agora - timedelta(days=7)
    e3, mid, itens3 = _ids(db, "03")
    services.abrir_embarque(db, e3, mid, agora=t3)
    # 231: três mercadorias foram devolvidas (aparece o alerta de problema no pedido)
    _conferir_e_finalizar(
        db, cfg, itens3["231"], mid, t3 + timedelta(hours=2),
        {0: (["devolvido"], "Cliente informou que não pediu essas mercadorias."), 1: (["devolvido"], ""), 2: (["devolvido"], "")},
    )
    services.registrar_reporte(
        db, cfg, itens3["231"], mid, ["outros"],
        "Devolução - 3 un abs. ref 4001\n4 un soda caustica oriental\n5 un cortina p/ pia\n\nCliente informou que não pediu essas mercadorias.",
        agora=t3 + timedelta(hours=2, minutes=10),
    )
    # 232 fica sem entrega -> embarque fecha parcialmente
    services.finalizar_embarque(db, e3, mid, confirmar_parcial=True, agora=t3 + timedelta(hours=8))

    t4 = agora - timedelta(days=5)
    e4, mid, itens4 = _ids(db, "04")
    services.abrir_embarque(db, e4, mid, agora=t4)
    for n, ped in enumerate(("241", "242")):
        _conferir_e_finalizar(db, cfg, itens4[ped], mid, t4 + timedelta(hours=1 + n))
    services.finalizar_embarque(db, e4, mid, agora=t4 + timedelta(hours=6))

    # Embarques ativos (o pedido 232 volta no 02 como pendência) --------------------------
    _enviar_embarque(db, cfg, "01", hoje, ["123", "124", "125"], USUARIO)
    _enviar_embarque(db, cfg, "02", hoje + timedelta(days=1), ["232", "233"], USUARIO)

    # Pedidos ainda sem embarque: aparecem para o vendedor como "despachado" -------------
    for ped in ("301", "302", "303"):
        _enviar_despachado(db, cfg, ped)
