"""Utilitários compartilhados pelos testes."""
from __future__ import annotations

import io
import re
import shutil
import struct
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

from PIL import Image, ImageDraw

from app import auth, create_app, demo, integracao
from app.db import get_db

TOKEN = "token-de-teste-123"


def foto_jpeg(tamanho=(640, 480), formato="JPEG") -> bytes:
    """Uma 'foto do canhoto' de mentira (imagem com ruído simples, para não ser lisa)."""
    imagem = Image.new("RGB", tamanho, (240, 240, 235))
    desenho = ImageDraw.Draw(imagem)
    for i in range(0, tamanho[0], 20):
        desenho.line([(i, 0), (tamanho[0] - i, tamanho[1])], fill=(30, 30, 90), width=2)
    saida = io.BytesIO()
    imagem.save(saida, format=formato)
    return saida.getvalue()


def csrf_do_formulario(html: str) -> str:
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


class BaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="delivery-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.app = create_app({"TESTING": True, "DATA_DIR": str(self.tmp / "data"), "API_TOKEN": TOKEN, "SECRET_KEY": "teste"})
        auth.limpar_todas_as_falhas()
        self.client = self.app.test_client()

    @contextmanager
    def ctx(self):
        with self.app.app_context():
            yield get_db()

    # -- dados
    def criar_motoristas(self, *usuarios):
        with self.ctx() as db:
            for u in usuarios:
                integracao.upsert_motorista(db, u, u.capitalize(), f"{u}-senha-1234")

    def criar_vendedores(self, *usuarios):
        with self.ctx() as db:
            for u in usuarios:
                integracao.upsert_vendedor(db, u, u.capitalize(), f"{u}-senha-1234")

    def criar_embarque(self, numero="01", data=None, pedidos=("123", "124"), motorista="lucas", documentos=True, vendedor=None):
        data = data or date.today()
        with self.ctx() as db:
            payload = {
                "data": data.isoformat(),
                "motorista": motorista,
                "pedidos": [self.dados_pedido(p, vendedor) for p in pedidos],
            }
            integracao.upsert_embarque(db, numero, payload)
            if documentos:
                for p in pedidos:
                    integracao.anexar_documento(db, self.app.config, p, "nf", demo._pdf_nf(p, f"Cliente {p}"))

    @staticmethod
    def dados_pedido(numero, vendedor=None):
        dados = {
            "numero": numero, "controle": f"C{numero}", "cliente_codigo": f"K{numero}", "razao_social": f"Cliente {numero}",
            "telefone": "(81) 9 8665-3239", "endereco": f"Rua {numero}", "cidade": "Tupa", "bairro": "Centro",
            "ponto_referencia": "perto",
            "itens": [
                {"descricao": f"Mercadoria A{numero}", "unidade": "UN", "quantidade": 2},
                {"descricao": f"Mercadoria B{numero}", "unidade": "CX", "quantidade": 1.5},
            ],
        }
        if vendedor:
            dados["vendedor"] = vendedor
        return dados

    def mercadorias(self, item_id):
        with self.ctx() as db:
            return [r["id"] for r in db.execute(
                "SELECT m.id FROM pedido_mercadoria m JOIN item_embarque i ON i.pedido_id = m.pedido_id WHERE i.id = ? ORDER BY m.ordem, m.id", (item_id,))]

    def conferir_tudo(self, item_id, client=None, problema_em=None):
        """Marca todas as mercadorias OK (e, se `problema_em` for um índice, essa como PROBLEMA)."""
        for n, mid in enumerate(self.mercadorias(item_id)):
            if n == problema_em:
                corpo = {"resultado": "problema", "tipos": ["avariada"], "detalhe": "caixa amassada"}
            else:
                corpo = {"resultado": "ok"}
            r = self.post_json(f"/itens/{item_id}/conferir/{mid}", corpo, client=client)
            assert r.status_code == 200, r.get_data(as_text=True)

    def finalizar_item(self, item_id, foto=None, client=None, **campos):
        c = client or self.client
        dados = {"csrf_token": self.csrf(c), **campos}
        if foto is not False:
            dados["foto"] = (io.BytesIO(foto_jpeg() if foto is None else foto), "canhoto.jpg")
        return c.post(f"/itens/{item_id}/finalizar", data=dados, content_type="multipart/form-data")

    def entregar(self, item_id, client=None, problema_em=None, **campos):
        """Fluxo completo: conferir tudo + finalizar com a foto."""
        self.conferir_tudo(item_id, client, problema_em)
        return self.finalizar_item(item_id, client=client, **campos)

    def ids(self, numero):
        with self.ctx() as db:
            e = db.execute("SELECT id, motorista_id FROM embarque WHERE numero = ?", (numero,)).fetchone()
            itens = {r["numero"]: r["id"] for r in db.execute(
                "SELECT i.id, p.numero FROM item_embarque i JOIN pedido p ON p.id = i.pedido_id WHERE i.embarque_id = ?", (e["id"],))}
            return e["id"], e["motorista_id"], itens

    def linha(self, sql, *params):
        with self.ctx() as db:
            return db.execute(sql, params).fetchone()

    # -- navegação
    def login(self, usuario="lucas", senha=None, client=None):
        c = client or self.client
        pagina = c.get("/login")
        token = csrf_do_formulario(pagina.get_data(as_text=True))
        return c.post("/login", data={"usuario": usuario, "senha": senha or f"{usuario}-senha-1234", "csrf_token": token})

    def csrf(self, client=None):
        with (client or self.client).session_transaction() as s:
            return s["csrf"]

    def post(self, url, client=None, **data):
        c = client or self.client
        data["csrf_token"] = self.csrf(c)
        return c.post(url, data=data)

    def post_json(self, url, corpo, client=None):
        c = client or self.client
        return c.post(url, json=corpo, headers={"X-CSRF-Token": self.csrf(c), "Accept": "application/json"})

    def api(self, metodo, url, token=TOKEN, **kw):
        headers = kw.pop("headers", {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return getattr(self.client, metodo)(url, headers=headers, **kw)


def escrever_dbf(caminho: Path, campos: list[tuple[str, str, int, int]], registros: list[list], excluir: set[int] = frozenset(), encoding="cp850"):
    """Gera um .dbf (dBase III) simples para testar o leitor."""
    tam_cab = 32 + 32 * len(campos) + 1
    tam_reg = 1 + sum(c[2] for c in campos)
    corpo = struct.pack("<BBBBIHH20x", 3, 126, 10, 11, len(registros), tam_cab, tam_reg)
    for nome, tipo, tam, dec in campos:
        corpo += struct.pack("<11sc4xBB14x", nome.encode("ascii"), tipo.encode("ascii"), tam, dec)
    corpo += b"\x0d"
    for n, reg in enumerate(registros):
        linha = b"*" if n in excluir else b" "
        for (nome, tipo, tam, dec), valor in zip(campos, reg):
            if tipo == "C":
                linha += str(valor).encode(encoding).ljust(tam)[:tam]
            elif tipo == "N":
                texto = "" if valor is None else (f"{valor:.{dec}f}" if dec else str(valor))
                linha += texto.rjust(tam).encode("ascii")
            elif tipo == "D":
                linha += (valor.strftime("%Y%m%d") if valor else "").ljust(8).encode("ascii")
            elif tipo == "L":
                linha += (b"T" if valor else b"F" if valor is not None else b"?")
        corpo += linha
    corpo += b"\x1a"
    caminho.write_bytes(corpo)
