"""Testes do painel de controle: leitor de DBF e conector (de ponta a ponta contra um servidor real)."""
from __future__ import annotations

import json
import logging
import sys
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path

from werkzeug.serving import make_server

PAINEL = Path(__file__).resolve().parent.parent / "painel"
sys.path.insert(0, str(PAINEL))

import conector  # noqa: E402
from dbf import DbfErro, ler_dbf  # noqa: E402

from app import demo  # noqa: E402
from .helpers import TOKEN, BaseTest, escrever_dbf  # noqa: E402


class DbfTests(BaseTest):
    def test_le_tipos_acentos_e_pula_excluidos(self):
        arq = self.tmp / "t.dbf"
        campos = [("NOME", "C", 20, 0), ("QTD", "N", 6, 0), ("PRECO", "N", 8, 2), ("DATA", "D", 8, 0), ("ATIVO", "L", 1, 0)]
        escrever_dbf(arq, campos, [
            ["JOSÉ DA CONCEIÇÃO", 12, 3.5, date(2026, 10, 11), True],
            ["APAGADO", 1, 1.0, None, False],
            ["MARIA", None, None, None, None],
        ], excluir={1})
        linhas = list(ler_dbf(arq))
        self.assertEqual(len(linhas), 2)
        self.assertEqual(linhas[0], {"NOME": "JOSÉ DA CONCEIÇÃO", "QTD": 12, "PRECO": 3.5, "DATA": date(2026, 10, 11), "ATIVO": True})
        self.assertEqual(linhas[1], {"NOME": "MARIA", "QTD": None, "PRECO": None, "DATA": None, "ATIVO": None})

    def test_arquivo_invalido(self):
        ruim = self.tmp / "x.dbf"
        ruim.write_bytes(b"nao eh dbf")
        with self.assertRaises(DbfErro):
            list(ler_dbf(ruim))
        with self.assertRaises(DbfErro):
            list(ler_dbf(self.tmp / "inexistente.dbf"))

    def test_arquivo_truncado_nao_quebra(self):
        arq = self.tmp / "t.dbf"
        escrever_dbf(arq, [("A", "C", 5, 0)], [["um"], ["dois"], ["tres"]])
        arq.write_bytes(arq.read_bytes()[:-3])  # tira o marcador de fim e corta o último registro ao meio
        self.assertEqual([r["A"] for r in ler_dbf(arq)], ["um", "dois"])


class ConectorTests(BaseTest):
    """Servidor Flask de verdade numa thread + conector real (HTTP local)."""

    def setUp(self):
        super().setUp()
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.servidor = make_server("127.0.0.1", 0, self.app, threaded=True)
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()
        self.addCleanup(self.servidor.shutdown)
        self.config = self._montar_empresa()

    def _montar_empresa(self) -> Path:
        emp = self.tmp / "empresa"
        dados, pdfs = emp / "dados", emp / "pdf"
        dados.mkdir(parents=True)
        pdfs.mkdir()
        hoje = date.today()
        escrever_dbf(dados / "EMBARQUE.DBF", [("NUMERO", "N", 5, 0), ("DATA", "D", 8, 0), ("MOTORISTA", "C", 15, 0)],
                     [[1, hoje, "LUCAS"], [2, hoje - timedelta(days=30), "LUCAS"]])
        escrever_dbf(dados / "EMBITENS.DBF", [("EMBARQUE", "N", 5, 0), ("PEDIDO", "N", 8, 0)],
                     [[1, 123], [1, 124], [2, 999]])
        escrever_dbf(dados / "PEDIDOS.DBF",
                     [("NUMERO", "N", 8, 0), ("CONTROLE", "C", 6, 0), ("CODCLI", "C", 8, 0), ("RAZAO", "C", 40, 0),
                      ("FONE", "C", 20, 0), ("ENDERECO", "C", 40, 0), ("CIDADE", "C", 20, 0), ("BAIRRO", "C", 20, 0),
                      ("PTREF", "C", 30, 0), ("VENDEDOR", "C", 15, 0), ("DATA", "D", 8, 0)],
                     [[123, "JU97", "JU97", "Padaria São João", "(81) 9 8665-3239", "R. do Bom Jesus", "Tuparetama", "Centro", "Atrás do bar", "MARCOS", hoje],
                      [124, "JU98", "JU98", "Mercearia", "", "Av. Brasil", "Tuparetama", "Centro", "", "MARCOS", hoje],
                      [200, "NV01", "NV01", "Cliente Despachado", "", "R. Nova", "Tuparetama", "Centro", "", "MARCOS", hoje],
                      [999, "OLD", "OLD", "Antigo", "", "x", "x", "x", "", "MARCOS", hoje - timedelta(days=30)]])
        escrever_dbf(dados / "PEDITENS.DBF",
                     [("PEDIDO", "N", 8, 0), ("DESCRICAO", "C", 40, 0), ("UN", "C", 4, 0), ("QTDE", "N", 8, 2)],
                     [[123, "NAFTALINA", "CX", 2], [123, "ALICATE", "UN", 1.5], [124, "SODA", "UN", 24], [200, "GARFO", "PC", 10]])
        for p in ("123", "124"):
            (pdfs / f"{p}_nf.pdf").write_bytes(demo._pdf_nf(p, "Cliente"))
        cfg = json.loads((PAINEL / "config.exemplo.json").read_text())
        cfg.update(servidor_url=f"http://127.0.0.1:{self.servidor.server_port}", dbf_dir=str(dados), pdf_dir=str(pdfs),
                   saida_dir=str(emp / "saida"), estado_arquivo=str(emp / "estado.json"))
        caminho = emp / "config.json"
        caminho.write_text(json.dumps(cfg))
        return caminho

    def rodar(self, *args) -> int:
        import os
        os.environ["DELIVERY_API_TOKEN"] = TOKEN
        self.addCleanup(os.environ.pop, "DELIVERY_API_TOKEN", None)
        return conector.main(["--config", str(self.config), *args])

    def test_fluxo_completo_empresa_app_empresa(self):
        self.assertEqual(self.rodar("ping"), 0)
        self.assertEqual(self.rodar("motorista", "lucas", "Lucas", "--senha", "lucas-senha-1234"), 0)
        self.assertEqual(self.rodar("vendedor", "marcos", "Marcos", "--senha", "marcos-senha-1234"), 0)
        self.assertEqual(self.rodar("enviar"), 0)

        # só o embarque recente foi enviado, com os dois pedidos e seus PDFs; o 200 chegou como "despachado"
        with self.ctx() as db:
            self.assertEqual([r["numero"] for r in db.execute("SELECT numero FROM embarque")], ["1"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pedido WHERE nf_arquivo IS NOT NULL").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pedido WHERE numero = '999'").fetchone()[0], 0)
            pedido = db.execute("SELECT p.*, v.usuario AS vend FROM pedido p LEFT JOIN vendedor v ON v.id = p.vendedor_id WHERE p.numero = '123'").fetchone()
            self.assertEqual((pedido["razao_social"], pedido["ponto_referencia"]), ("Padaria São João", "Atrás do bar"))
            self.assertEqual((pedido["telefone"], pedido["cliente_codigo"], pedido["vend"]), ("(81) 9 8665-3239", "JU97", "marcos"))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pedido_mercadoria m JOIN pedido p ON p.id = m.pedido_id WHERE p.numero = '123'").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM item_embarque i JOIN pedido p ON p.id = i.pedido_id WHERE p.numero = '200'").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pedido WHERE numero = '200'").fetchone()[0], 1)

        # reenviar não muda nada (estado local evita tráfego; o servidor também é idempotente)
        self.assertEqual(self.rodar("enviar"), 0)

        # o motorista usa o app
        self.login()
        eid, _, itens = self.ids("1")
        self.post(f"/embarques/{eid}/abrir")
        self.entregar(itens["123"], problema_em=0, recebedor_nome="Ana")
        self.post(f"/itens/{itens['124']}/reporte", tipos=["outros"], texto="Cliente ausente")
        self.post(f"/embarques/{eid}/finalizar", confirmar="1")

        # o conector traz os resultados para a empresa
        self.assertEqual(self.rodar("resultados"), 0)
        saida = self.tmp / "empresa" / "saida" / "embarque_1"
        resultado = json.loads((saida / "resultado.json").read_text())
        self.assertEqual(resultado["status"], "finalizado_parcial")
        por_pedido = {i["pedido"]: i for i in resultado["itens"]}
        self.assertEqual(por_pedido["123"]["status"], "entregue")
        self.assertEqual(por_pedido["123"]["recebedor"]["nome"], "Ana")
        self.assertEqual(por_pedido["123"]["conferencia"][0]["resultado"], "problema")
        self.assertEqual(por_pedido["124"]["reportes"][0]["texto"], "Cliente ausente")
        self.assertTrue((saida / "pedido_123_foto_canhoto.jpg").read_bytes().startswith(b"\xff\xd8"))
        self.assertFalse((saida / "pedido_124_foto_canhoto.jpg").exists())

        # nada novo: segunda rodada não refaz nada
        antes = (saida / "resultado.json").stat().st_mtime_ns
        self.assertEqual(self.rodar("resultados"), 0)
        self.assertEqual((saida / "resultado.json").stat().st_mtime_ns, antes)

    def test_token_errado_e_config_ruim(self):
        import os
        os.environ["DELIVERY_API_TOKEN"] = "errado"
        self.addCleanup(os.environ.pop, "DELIVERY_API_TOKEN", None)
        self.assertEqual(conector.main(["--config", str(self.config), "ping"]), 1)
        self.assertEqual(conector.main(["--config", str(self.tmp / "nao-existe.json"), "ping"]), 2)

    def test_campo_inexistente_no_dbf_da_erro_claro(self):
        cfg = json.loads(self.config.read_text())
        cfg["tabelas"]["pedidos"]["campos"]["razao_social"] = "NAOEXISTE"
        self.config.write_text(json.dumps(cfg))
        import os
        os.environ["DELIVERY_API_TOKEN"] = TOKEN
        self.addCleanup(os.environ.pop, "DELIVERY_API_TOKEN", None)
        self.assertEqual(conector.main(["--config", str(self.config), "enviar"]), 2)


if __name__ == "__main__":
    unittest.main()
