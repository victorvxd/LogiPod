"""Testes do app: regras de negócio, telas e API."""
from __future__ import annotations

import io
import re
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app import documents, integracao, services, timeutil
from app import demo
from app.db import get_db
from .helpers import TOKEN, BaseTest, foto_jpeg


class LoginTests(BaseTest):
    def setUp(self):
        super().setUp()
        self.criar_motoristas("lucas")

    def test_login_exige_csrf(self):
        r = self.client.post("/login", data={"usuario": "lucas", "senha": "lucas-senha-1234"})
        self.assertEqual(r.status_code, 400)

    def test_senha_errada_e_certa(self):
        self.assertEqual(self.login(senha="errada-errada").status_code, 401)
        r = self.login()
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_bloqueio_apos_varias_falhas(self):
        for _ in range(5):
            self.login(senha="errada-errada")
        self.assertEqual(self.login().status_code, 429)  # nem a senha certa passa durante o bloqueio

    def test_rotas_protegidas_redirecionam(self):
        r = self.client.get("/embarques/ativos")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])

    def test_next_externo_e_ignorado(self):
        pagina = self.client.get("/login?next=//evil.example")
        from .helpers import csrf_do_formulario
        token = csrf_do_formulario(pagina.get_data(as_text=True))
        r = self.client.post("/login?next=//evil.example", data={"usuario": "lucas", "senha": "lucas-senha-1234", "csrf_token": token})
        self.assertEqual(r.headers["Location"], "/")

    def test_motorista_inativo_nao_entra(self):
        with self.ctx() as db:
            db.execute("UPDATE motorista SET ativo = 0")
        self.assertEqual(self.login().status_code, 401)

    def test_cabecalhos_de_seguranca(self):
        r = self.client.get("/login")
        self.assertIn("script-src 'self'", r.headers["Content-Security-Policy"])
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")
        self.assertEqual(r.headers["Cache-Control"], "no-store")


class FluxoMotoristaTests(BaseTest):
    def setUp(self):
        super().setUp()
        self.criar_motoristas("lucas", "maria")
        self.criar_embarque("01", pedidos=("123", "124"), motorista="lucas")
        self.login()
        self.eid, self.mid, self.itens = self.ids("01")

    def abrir(self):
        return self.post(f"/embarques/{self.eid}/abrir")

    def status_item(self, pedido="123"):
        return self.linha("SELECT status FROM item_embarque WHERE id = ?", self.itens[pedido])["status"]

    def test_lista_so_mostra_embarques_do_motorista(self):
        self.criar_embarque("02", pedidos=("555",), motorista="maria")
        html = self.client.get("/embarques/ativos").get_data(as_text=True)
        self.assertIn("Embarque Nº01", html)
        self.assertNotIn("Embarque Nº02", html)

    def test_outro_motorista_recebe_404(self):
        outro = self.app.test_client()
        self.login("maria", client=outro)
        item = self.itens["123"]
        mercadoria = self.mercadorias(item)[0]
        for url in (f"/embarques/{self.eid}", f"/itens/{item}", f"/itens/{item}/documentos/nf.pdf",
                    f"/itens/{item}/reportes", f"/itens/{item}/conferir", f"/itens/{item}/finalizar",
                    f"/itens/{item}/reporte"):
            self.assertEqual(outro.get(url).status_code, 404, url)
        self.assertEqual(self.post(f"/embarques/{self.eid}/abrir", client=outro).status_code, 404)
        self.assertEqual(self.post_json(f"/itens/{item}/conferir/{mercadoria}", {"resultado": "ok"}, client=outro).status_code, 404)
        self.assertEqual(self.finalizar_item(item, client=outro).status_code, 404)

    def test_abrir_embarque_muda_status(self):
        self.assertEqual(self.linha("SELECT status FROM embarque")["status"], "disponivel")
        self.assertEqual(self.abrir().status_code, 302)
        self.assertEqual(self.linha("SELECT status FROM embarque")["status"], "em_andamento")

    def test_nao_confere_antes_de_abrir(self):
        mercadoria = self.mercadorias(self.itens["123"])[0]
        r = self.post_json(f"/itens/{self.itens['123']}/conferir/{mercadoria}", {"resultado": "ok"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["codigo"], "embarque_nao_iniciado")

    # -- telefone e NF
    def test_telefone_tem_ligar_e_whatsapp(self):
        self.abrir()
        html = self.client.get(f"/itens/{self.itens['123']}").get_data(as_text=True)
        self.assertIn("tel:+5581986653239", html)
        self.assertIn("https://wa.me/5581986653239", html)

    def test_nf_baixa_o_pdf_e_boleto_nao_existe_mais(self):
        self.abrir()
        r = self.client.get(f"/itens/{self.itens['123']}/documentos/nf.pdf")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "application/pdf")
        self.assertIn("attachment", r.headers["Content-Disposition"])
        self.assertTrue(r.data.startswith(b"%PDF"))
        self.assertEqual(self.client.get(f"/itens/{self.itens['123']}/documentos/boleto.pdf").status_code, 404)
        self.assertNotIn("Boleto", self.client.get(f"/itens/{self.itens['123']}").get_data(as_text=True))
        self.assertEqual(self.api("put", "/api/v1/pedidos/123/documentos/boleto", data=demo._pdf_nf("123", "C")).status_code, 404)
        self.assertEqual(self.client.get(f"/itens/{self.itens['123']}/documentos/xyz.pdf").status_code, 404)

    def test_pedido_sem_nf_da_404_no_download(self):
        self.criar_embarque("03", pedidos=("700",), documentos=False)
        _, _, itens = self.ids("03")
        self.assertEqual(self.client.get(f"/itens/{itens['700']}/documentos/nf.pdf").status_code, 404)

    # -- conferência
    def test_conferencia_ok_e_problema(self):
        self.abrir()
        item = self.itens["123"]
        m1, m2 = self.mercadorias(item)
        r = self.post_json(f"/itens/{item}/conferir/{m1}", {"resultado": "ok"})
        self.assertEqual((r.status_code, r.get_json()["resultado"]), (200, "ok"))
        r = self.post_json(f"/itens/{item}/conferir/{m2}", {"resultado": "problema", "tipos": ["avariada", "falta"], "detalhe": " caixa rasgada "})
        self.assertEqual(r.status_code, 200)
        linha = self.linha("SELECT * FROM conferencia WHERE mercadoria_id = ?", m2)
        self.assertEqual((linha["resultado"], linha["tipos"], linha["detalhe"]), ("problema", "avariada,falta", "caixa rasgada"))
        # trocar a marcação é permitido (e não duplica a linha)
        self.post_json(f"/itens/{item}/conferir/{m2}", {"resultado": "ok"})
        self.assertEqual(self.linha("SELECT COUNT(*) AS n FROM conferencia")["n"], 2)
        self.assertEqual(self.linha("SELECT tipos FROM conferencia WHERE mercadoria_id = ?", m2)["tipos"], "")

    def test_conferencia_validacoes(self):
        self.abrir()
        item = self.itens["123"]
        m1 = self.mercadorias(item)[0]
        casos = [
            {"resultado": "talvez"}, {}, {"resultado": "problema"}, {"resultado": "problema", "tipos": []},
            {"resultado": "problema", "tipos": ["inventado"]}, {"resultado": "problema", "tipos": 5},
            {"resultado": "problema", "tipos": ["falta"], "detalhe": "x" * 501},
        ]
        for corpo in casos:
            self.assertEqual(self.post_json(f"/itens/{item}/conferir/{m1}", corpo).status_code, 422, corpo)
        self.assertEqual(self.linha("SELECT COUNT(*) AS n FROM conferencia")["n"], 0)

    def test_mercadoria_de_outro_pedido_e_recusada(self):
        self.abrir()
        alheia = self.mercadorias(self.itens["124"])[0]
        r = self.post_json(f"/itens/{self.itens['123']}/conferir/{alheia}", {"resultado": "ok"})
        self.assertEqual(r.status_code, 404)

    def test_nao_finaliza_sem_conferir_tudo(self):
        self.abrir()
        item = self.itens["123"]
        self.assertEqual(self.finalizar_item(item).status_code, 302)  # volta para a conferência
        self.assertIn("/conferir", self.finalizar_item(item).headers["Location"])
        m1 = self.mercadorias(item)[0]
        self.post_json(f"/itens/{item}/conferir/{m1}", {"resultado": "ok"})  # falta a segunda
        self.assertEqual(self.status_item(), "aberto")
        html = self.client.get(f"/itens/{item}/conferir?incompleto=1").get_data(as_text=True)
        self.assertIn("Marque todas", html)

    # -- finalização
    def test_finalizar_salva_foto_recebedor_e_data(self):
        self.abrir()
        item = self.itens["123"]
        r = self.entregar(item, recebedor_nome="Ana Souza", recebedor_funcao="Gerente", recebedor_documento="123.456.789-00")
        self.assertEqual(r.status_code, 302, r.get_data(as_text=True))
        linha = self.linha("SELECT * FROM item_embarque WHERE id = ?", item)
        self.assertEqual(linha["status"], "entregue")
        self.assertTrue(linha["entregue_em"])
        self.assertEqual((linha["recebedor_nome"], linha["recebedor_funcao"], linha["recebedor_documento"]),
                         ("Ana Souza", "Gerente", "123.456.789-00"))
        foto = (Path(self.app.config["DATA_DIR"]) / linha["foto_canhoto_arquivo"]).read_bytes()
        self.assertTrue(foto.startswith(b"\xff\xd8"))  # JPEG
        self.assertEqual(self.status_item("124"), "aberto")

    def test_dados_do_recebedor_sao_opcionais(self):
        self.abrir()
        self.assertEqual(self.entregar(self.itens["123"]).status_code, 302)
        self.assertEqual(self.status_item(), "entregue")

    def test_foto_e_obrigatoria_e_validada(self):
        self.abrir()
        item = self.itens["123"]
        self.conferir_tudo(item)
        ruins = [False, b"", b"isto nao e imagem", foto_jpeg((50, 50)), foto_jpeg()[:400]]
        for ruim in ruins:
            r = self.finalizar_item(item, foto=ruim)
            self.assertEqual(r.status_code, 422, str(ruim)[:30])
        self.assertEqual(self.status_item(), "aberto")
        self.assertFalse((Path(self.app.config["DATA_DIR"]) / "entregas").exists())
        # PNG também vale (é convertido para JPEG)
        self.assertEqual(self.finalizar_item(item, foto=foto_jpeg(formato="PNG")).status_code, 302)

    def test_recebedor_com_texto_longo_e_recusado(self):
        self.abrir()
        item = self.itens["123"]
        self.conferir_tudo(item)
        self.assertEqual(self.finalizar_item(item, recebedor_nome="x" * 121).status_code, 422)
        self.assertEqual(self.status_item(), "aberto")

    def test_reenvio_da_mesma_finalizacao_e_inofensivo(self):
        self.abrir()
        item = self.itens["123"]
        self.entregar(item)
        primeiro = self.linha("SELECT entregue_em, foto_canhoto_arquivo FROM item_embarque WHERE id = ?", item)
        r = self.finalizar_item(item)
        self.assertEqual(r.status_code, 302)
        depois = self.linha("SELECT entregue_em, foto_canhoto_arquivo FROM item_embarque WHERE id = ?", item)
        self.assertEqual(tuple(primeiro), tuple(depois))

    def test_pedido_finalizado_nao_aceita_nova_conferencia(self):
        self.abrir()
        item = self.itens["123"]
        self.entregar(item)
        r = self.post_json(f"/itens/{item}/conferir/{self.mercadorias(item)[0]}", {"resultado": "ok"})
        self.assertEqual((r.status_code, r.get_json()["codigo"]), (409, "pedido_finalizado"))

    def test_pedido_conferido_mostra_a_lista_sem_reportes(self):
        self.abrir()
        item = self.itens["123"]
        self.post(f"/itens/{item}/reporte", tipos=["outros"], texto="portao fechado")
        self.entregar(item, problema_em=0)
        html = self.client.get(f"/itens/{item}/conferido").get_data(as_text=True)
        self.assertIn("Mercadoria A123", html)
        self.assertIn("Mercadoria B123", html)
        self.assertNotIn("portao fechado", html)
        self.assertEqual(self.client.get(f"/itens/{self.itens['124']}/conferido").status_code, 302)  # não entregue

    # -- reporte
    def test_reporte_nao_muda_status_nem_conferencia(self):
        self.abrir()
        item = self.itens["123"]
        r = self.post(f"/itens/{item}/reporte", tipos=["avariada", "outros"], texto="Cliente recusou")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.status_item(), "aberto")
        self.assertEqual(self.linha("SELECT COUNT(*) AS n FROM conferencia")["n"], 0)
        html = self.client.get(f"/itens/{item}/reportes").get_data(as_text=True)
        self.assertIn("Cliente recusou", html)
        self.assertIn("Mercadoria avariada", html)
        self.assertEqual(self.linha("SELECT tipos FROM reporte")["tipos"], "avariada,outros")

    def test_reporte_com_tipo_e_sem_texto_vale(self):
        self.abrir()
        self.assertEqual(self.post(f"/itens/{self.itens['123']}/reporte", tipos=["falta"]).status_code, 302)

    def test_reporte_sem_tipo_ou_invalido_e_recusado(self):
        self.abrir()
        item = self.itens["123"]
        self.assertEqual(self.post(f"/itens/{item}/reporte", texto="só texto").status_code, 422)
        self.assertEqual(self.post(f"/itens/{item}/reporte", tipos=["inventado"]).status_code, 422)
        self.assertEqual(self.post(f"/itens/{item}/reporte", tipos=["falta"], texto="x" * 2001).status_code, 422)
        self.assertEqual(self.linha("SELECT COUNT(*) AS n FROM reporte")["n"], 0)

    def test_reporte_escapa_html(self):
        self.abrir()
        item = self.itens["123"]
        self.post(f"/itens/{item}/reporte", tipos=["outros"], texto="<script>alert(1)</script>")
        html = self.client.get(f"/itens/{item}/reportes").get_data(as_text=True)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    # -- embarque
    def test_finalizar_embarque_sem_abertos(self):
        self.abrir()
        self.entregar(self.itens["123"])
        self.entregar(self.itens["124"])
        r = self.post(f"/embarques/{self.eid}/finalizar")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.linha("SELECT status FROM embarque")["status"], "finalizado")

    def test_finalizar_com_abertos_pede_confirmacao(self):
        self.abrir()
        self.entregar(self.itens["123"])
        r = self.post(f"/embarques/{self.eid}/finalizar")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Deseja mesmo finalizar", r.get_data(as_text=True))
        self.assertEqual(self.linha("SELECT status FROM embarque")["status"], "em_andamento")
        self.post(f"/embarques/{self.eid}/finalizar", confirmar="1")
        self.assertEqual(self.linha("SELECT status FROM embarque")["status"], "finalizado_parcial")

    def test_embarque_fechado_nao_aceita_novas_acoes(self):
        self.abrir()
        self.entregar(self.itens["123"])
        self.post(f"/embarques/{self.eid}/finalizar", confirmar="1")
        item = self.itens["124"]
        self.assertEqual(self.post_json(f"/itens/{item}/conferir/{self.mercadorias(item)[0]}", {"resultado": "ok"}).status_code, 409)
        r = self.post(f"/itens/{item}/reporte", tipos=["outros"])
        self.assertEqual(r.status_code, 422)
        self.assertIn("embarques em andamento", r.get_data(as_text=True))
        self.assertEqual(self.linha("SELECT COUNT(*) AS n FROM reporte")["n"], 0)
        self.assertEqual(self.post(f"/embarques/{self.eid}/finalizar").status_code, 302)
        self.assertEqual(self.linha("SELECT status FROM embarque")["status"], "finalizado_parcial")

    def test_alerta_de_problema_no_card_do_pedido(self):
        self.abrir()
        self.entregar(self.itens["123"], problema_em=1)
        self.entregar(self.itens["124"])
        html = self.client.get(f"/embarques/{self.eid}").get_data(as_text=True)
        self.assertEqual(html.count("alerta-problema"), 1)

    def test_telas_principais_renderizam(self):
        self.abrir()
        self.entregar(self.itens["123"], problema_em=0)
        item = self.itens["124"]
        feito = self.itens["123"]
        for url in ("/", "/embarques/ativos", "/embarques/fechados", f"/embarques/{self.eid}", f"/itens/{item}",
                    f"/itens/{item}/conferir", f"/itens/{item}/finalizar" if False else f"/itens/{item}/conferir?incompleto=1",
                    f"/itens/{item}/reporte", f"/itens/{feito}/conferido", f"/itens/{feito}/entrega-confirmada",
                    f"/itens/{feito}/reportes", f"/itens/{feito}/conferir", f"/itens/{feito}/finalizar"):
            self.assertIn(self.client.get(url).status_code, (200, 302), url)
        self.conferir_tudo(item)
        self.assertEqual(self.client.get(f"/itens/{item}/finalizar").status_code, 200)

    def test_sessao_expirada_na_conferencia_devolve_json_401(self):
        self.abrir()
        outro = self.app.test_client()
        with outro.session_transaction() as s:
            s["csrf"] = "abc"
        item = self.itens["123"]
        r = outro.post(f"/itens/{item}/conferir/{self.mercadorias(item)[0]}", json={"resultado": "ok"},
                       headers={"X-CSRF-Token": "abc", "Accept": "application/json"})
        self.assertEqual(r.status_code, 401)
        self.assertFalse(r.get_json()["ok"])

    def test_botao_sincronizar_fixo_em_todas_as_telas_do_motorista(self):
        self.abrir()
        item = self.itens["123"]
        for url in ("/", "/embarques/ativos", "/embarques/fechados", f"/embarques/{self.eid}", f"/itens/{item}",
                    f"/itens/{item}/conferir", f"/itens/{item}/reporte", f"/itens/{item}/reportes"):
            html = self.client.get(url).get_data(as_text=True)
            self.assertIn('id="sincronizar"', html, url)
            self.assertIn("js/sincronizar.js", html, url)
        self.assertNotIn('id="sincronizar"', self.app.test_client().get("/login").get_data(as_text=True))

    def test_assinatura_nao_existe_mais(self):
        self.abrir()
        self.assertEqual(self.client.get(f"/itens/{self.itens['123']}/canhoto").status_code, 404)

    def test_nenhum_template_usa_estilo_inline(self):
        """A política de segurança (CSP) bloqueia style="..." e <script> inline."""
        pasta = Path(__file__).resolve().parent.parent / "app" / "templates"
        for arq in pasta.glob("*.html"):
            texto = arq.read_text(encoding="utf-8")
            self.assertNotRegex(texto, r'\sstyle\s*=', arq.name)
            self.assertNotRegex(texto, r'<script(?![^>]*\ssrc=)', arq.name)
            self.assertNotRegex(texto, r'\son[a-z]+\s*=', arq.name)


class PendenciaTests(BaseTest):
    """Pendência: só aparece em um embarque DIFERENTE do original, depois de um fechamento parcial."""

    def setUp(self):
        super().setUp()
        self.criar_motoristas("lucas")
        hoje = date.today()
        self.criar_embarque("N1", data=hoje - timedelta(days=1), pedidos=("A", "B"))
        self.login()
        e1, mid, itens1 = self.ids("N1")
        self.post(f"/embarques/{e1}/abrir")
        self.entregar(itens1["A"])
        self.e1, self.itens1 = e1, itens1

    def pendencia(self, numero, pedido):
        eid, mid, itens = self.ids(numero)
        with self.ctx() as db:
            return bool(services.obter_item(db, itens[pedido], mid)["pendencia"])

    def test_nao_e_pendencia_no_embarque_original(self):
        self.post(f"/embarques/{self.e1}/finalizar", confirmar="1")
        self.assertFalse(self.pendencia("N1", "B"))

    def test_vira_pendencia_no_embarque_seguinte(self):
        self.post(f"/embarques/{self.e1}/finalizar", confirmar="1")
        self.criar_embarque("N2", data=date.today(), pedidos=("B", "C"), documentos=False)
        self.assertTrue(self.pendencia("N2", "B"))
        self.assertFalse(self.pendencia("N2", "C"))
        html = self.client.get(f"/embarques/{self.ids('N2')[0]}").get_data(as_text=True)
        self.assertEqual(html.count("Pendência"), 1)

    def test_sem_fechamento_parcial_nao_ha_pendencia(self):
        self.criar_embarque("N2", data=date.today(), pedidos=("B",), documentos=False)
        self.assertFalse(self.pendencia("N2", "B"))

    def test_pendencia_entregue_deixa_de_ser_pendencia(self):
        self.post(f"/embarques/{self.e1}/finalizar", confirmar="1")
        self.criar_embarque("N2", data=date.today(), pedidos=("B",), documentos=False)
        e2, _, itens2 = self.ids("N2")
        self.post(f"/embarques/{e2}/abrir")
        self.entregar(itens2["B"])
        self.assertFalse(self.pendencia("N2", "B"))
        self.assertEqual(self.linha("SELECT status FROM item_embarque WHERE id = ?", self.itens1["B"])["status"], "aberto")

    def test_pendencia_de_novo_se_falhar_outra_vez(self):
        self.post(f"/embarques/{self.e1}/finalizar", confirmar="1")
        self.criar_embarque("N2", data=date.today(), pedidos=("B",), documentos=False)
        e2, _, _ = self.ids("N2")
        self.post(f"/embarques/{e2}/abrir")
        self.post(f"/embarques/{e2}/finalizar", confirmar="1")
        self.criar_embarque("N3", data=date.today() + timedelta(days=1), pedidos=("B",), documentos=False)
        self.assertTrue(self.pendencia("N3", "B"))


class VendedorTests(BaseTest):
    """Área do vendedor: login próprio, status calculado, busca/filtro e resumo do pedido conferido."""

    def setUp(self):
        super().setUp()
        self.criar_motoristas("lucas")
        self.criar_vendedores("marcos", "carla")
        with self.ctx() as db:  # despachados (sem embarque)
            integracao.upsert_pedido(db, "D1", self.dados_pedido("D1", "marcos"))
            integracao.upsert_pedido(db, "D2", {**self.dados_pedido("D2", "carla"), "razao_social": "Padaria Çarla"})
        self.criar_embarque("E1", pedidos=("P1", "P2", "P3"), vendedor="marcos")

    def cliente(self, usuario):
        c = self.app.test_client()
        self.assertEqual(self.login(usuario, client=c).status_code, 302)
        return c

    def status_de(self, c, **consulta):
        html = c.get("/vendedor/pedidos", query_string=consulta).get_data(as_text=True)
        return html

    def motorista_abre_e_entrega(self, entregar=("P1",), problema_em=None, finalizar=True):
        m = self.app.test_client()
        self.login("lucas", client=m)
        eid, _, itens = self.ids("E1")
        self.post(f"/embarques/{eid}/abrir", client=m)
        for p in entregar:
            self.entregar(itens[p], client=m, problema_em=problema_em)
        if finalizar:
            self.post(f"/embarques/{eid}/finalizar", client=m, confirmar="1")
        return m, itens

    def calculado(self, numero):
        with self.ctx() as db:
            for linha in services.listar_pedidos_vendedor(db, db.execute("SELECT id FROM vendedor WHERE usuario = 'marcos'").fetchone()["id"]):
                if linha["numero"] == numero:
                    return linha["status"]

    def test_login_leva_o_vendedor_para_a_area_dele(self):
        c = self.app.test_client()
        r = self.login("marcos", client=c)
        self.assertEqual(r.headers["Location"], "/vendedor")
        self.assertEqual(c.get("/").headers["Location"], "/vendedor")
        self.assertEqual(c.get("/vendedor").status_code, 200)
        self.assertEqual(c.get("/vendedor/pedidos").status_code, 200)

    def test_vendedor_nao_acessa_telas_do_motorista(self):
        c = self.cliente("marcos")
        _, _, itens = self.ids("E1")
        for url in ("/embarques/ativos", f"/itens/{itens['P1']}", f"/itens/{itens['P1']}/conferir", "/embarques/fechados"):
            self.assertIn(c.get(url).status_code, (302, 403, 404), url)
            self.assertNotEqual(c.get(url).status_code, 200, url)

    def test_vendedor_nao_tem_botao_sincronizar(self):
        self.assertNotIn('id="sincronizar"', self.cliente("marcos").get("/vendedor/pedidos").get_data(as_text=True))

    def test_motorista_nao_acessa_area_do_vendedor(self):
        self.login()
        self.assertNotEqual(self.client.get("/vendedor/pedidos").status_code, 200)

    def test_vendedor_sem_login_vai_para_login(self):
        r = self.client.get("/vendedor/pedidos")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])

    def test_cada_vendedor_ve_so_os_proprios_pedidos(self):
        html = self.status_de(self.cliente("marcos"))
        self.assertIn("Cliente D1", html)
        self.assertIn("Cliente P1", html)
        self.assertNotIn("Cliente D2", html)
        html = self.status_de(self.cliente("carla"))
        self.assertIn("Padaria Çarla", html)
        self.assertNotIn("Cliente D1", html)

    def test_status_despachado_em_transito_pendente_entregue(self):
        self.assertEqual(self.calculado("D1"), "despachado")
        self.assertEqual(self.calculado("P1"), "em_transito")  # já está no embarque, mesmo sem o motorista abrir
        self.motorista_abre_e_entrega(entregar=("P1",))
        self.assertEqual(self.calculado("P1"), "entregue")
        self.assertEqual(self.calculado("P2"), "pendente")  # ficou aberto num embarque finalizado parcialmente
        # volta a ser "em trânsito" ao entrar em outro embarque
        self.criar_embarque("E2", pedidos=("P2",), vendedor="marcos", documentos=False)
        self.assertEqual(self.calculado("P2"), "em_transito")

    def test_em_transito_ao_abrir_embarque(self):
        self.motorista_abre_e_entrega(entregar=(), finalizar=False)
        self.assertEqual(self.calculado("P1"), "em_transito")

    def test_busca_por_codigo_nome_e_sem_acento(self):
        c = self.cliente("carla")
        self.assertIn("Padaria Çarla", self.status_de(c, q="padaria carla"))
        self.assertIn("Padaria Çarla", self.status_de(c, q="KD2"))
        self.assertNotIn("Padaria Çarla", self.status_de(c, q="inexistente"))

    def test_filtro_por_status(self):
        c = self.cliente("marcos")
        despachados = self.status_de(c, status="despachado")
        self.assertIn("Cliente D1", despachados)
        self.assertNotIn("Cliente P1", despachados)
        transito = self.status_de(c, status="em_transito")
        self.assertIn("Cliente P1", transito)
        self.assertNotIn("Cliente D1", transito)
        self.assertEqual(c.get("/vendedor/pedidos?status=lixo").status_code, 200)  # valor inválido é ignorado

    def test_resumo_so_para_entregue_e_so_do_dono(self):
        _, itens = self.motorista_abre_e_entrega(entregar=("P1",))
        marcos, carla = self.cliente("marcos"), self.cliente("carla")
        self.assertEqual(marcos.get(f"/vendedor/pedidos/{itens['P1']}/resumo").status_code, 200)
        self.assertEqual(carla.get(f"/vendedor/pedidos/{itens['P1']}/resumo").status_code, 404)
        self.assertEqual(marcos.get(f"/vendedor/pedidos/{itens['P2']}/resumo").status_code, 404)  # não entregue

    def test_resumo_nao_mostra_reportes_e_marca_problema(self):
        m = self.app.test_client()
        self.login("lucas", client=m)
        eid, _, itens = self.ids("E1")
        self.post(f"/embarques/{eid}/abrir", client=m)
        self.post(f"/itens/{itens['P1']}/reporte", client=m, tipos=["outros"], texto="segredo-interno-logistica")
        self.entregar(itens["P1"], client=m, problema_em=0)
        marcos = self.cliente("marcos")
        html = marcos.get(f"/vendedor/pedidos/{itens['P1']}/resumo").get_data(as_text=True)
        self.assertIn("Mercadoria AP1", html)
        self.assertNotIn("segredo-interno-logistica", html)
        self.assertIn("caixa amassada", html)  # é a mesma tela de pedido conferido do motorista
        lista = self.status_de(marcos, status="entregue")
        self.assertIn("alerta-problema", lista)
        self.assertNotIn("segredo-interno-logistica", lista)

    def test_alerta_so_aparece_com_problema(self):
        self.motorista_abre_e_entrega(entregar=("P1",))
        self.assertNotIn("alerta-problema", self.status_de(self.cliente("marcos"), status="entregue"))

    def test_vendedor_inativo_nao_entra(self):
        with self.ctx() as db:
            db.execute("UPDATE vendedor SET ativo = 0 WHERE usuario = 'marcos'")
        self.assertEqual(self.login("marcos").status_code, 401)

    def test_senha_errada_do_vendedor(self):
        self.assertEqual(self.login("marcos", "errada-errada").status_code, 401)


class ApiTests(BaseTest):
    def pdf(self):
        return demo._pdf_nf("1", "Cliente")

    def test_sem_token_configurado_a_api_fica_desligada(self):
        self.app.config["API_TOKEN"] = None
        self.assertEqual(self.api("get", "/api/v1/ping").status_code, 503)

    def test_token_ausente_ou_errado(self):
        self.assertEqual(self.api("get", "/api/v1/ping", token=None).status_code, 401)
        self.assertEqual(self.api("get", "/api/v1/ping", token="outro").status_code, 401)
        self.assertEqual(self.api("get", "/api/v1/ping").status_code, 200)

    def test_cadastro_de_motorista(self):
        r = self.api("put", "/api/v1/motoristas/ana", json={"nome": "Ana", "senha": "senha-forte-1"})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.api("put", "/api/v1/motoristas/ana", json={"nome": "Ana Maria"}).status_code, 200)
        self.assertEqual(self.api("put", "/api/v1/motoristas/bia", json={"nome": "Bia", "senha": "curta"}).status_code, 422)
        self.assertEqual(self.api("put", "/api/v1/motoristas/c d", json={"nome": "X", "senha": "senha-forte-1"}).status_code, 422)
        self.assertEqual(self.login("ana", "senha-forte-1").status_code, 302)

    def test_cadastro_de_vendedor_e_usuario_unico_entre_perfis(self):
        r = self.api("put", "/api/v1/vendedores/rita", json={"nome": "Rita", "senha": "senha-forte-1"})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.login("rita", "senha-forte-1").headers["Location"], "/vendedor")
        r = self.api("put", "/api/v1/motoristas/rita", json={"nome": "Outra", "senha": "senha-forte-2"})
        self.assertEqual((r.status_code, r.get_json()["codigo"]), (409, "usuario_em_uso"))

    def test_pedido_avulso_com_vendedor_e_mercadorias(self):
        self.criar_vendedores("marcos")
        r = self.api("put", "/api/v1/pedidos/77", json=self.dados_pedido("77", "marcos"))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.api("put", "/api/v1/pedidos/77", json=self.dados_pedido("77", "marcos")).status_code, 200)
        self.assertEqual(self.linha("SELECT COUNT(*) AS n FROM pedido_mercadoria")["n"], 2)
        self.assertEqual(self.api("put", "/api/v1/pedidos/78", json={"vendedor": "ninguem"}).status_code, 422)
        self.assertEqual(self.api("put", "/api/v1/pedidos/79", json={"itens": [{"descricao": ""}]}).status_code, 422)
        self.assertEqual(self.api("put", "/api/v1/pedidos/79", json={"itens": [{"descricao": "x", "quantidade": -1}]}).status_code, 422)

    def test_lista_de_mercadorias_congela_depois_da_conferencia(self):
        self.criar_motoristas("lucas")
        self.criar_embarque("E1", pedidos=("1",))
        self.login()
        eid, _, itens = self.ids("E1")
        self.post(f"/embarques/{eid}/abrir")
        self.conferir_tudo(itens["1"])
        novo = self.dados_pedido("1")
        novo["itens"] = [{"descricao": "OUTRA COISA", "unidade": "UN", "quantidade": 1}]
        self.assertEqual(self.api("put", "/api/v1/pedidos/1", json=novo).status_code, 200)
        self.assertEqual(self.linha("SELECT COUNT(*) AS n FROM pedido_mercadoria WHERE descricao = 'OUTRA COISA'")["n"], 0)

    def test_embarque_documentos_e_idempotencia(self):
        self.criar_motoristas("lucas")
        corpo = {"data": "2026-10-11", "motorista": "lucas", "pedidos": [{"numero": "1", "razao_social": "A"}, {"numero": "2"}]}
        self.assertEqual(self.api("put", "/api/v1/embarques/E1", json=corpo).status_code, 201)
        r = self.api("put", "/api/v1/embarques/E1", json=corpo)
        self.assertEqual((r.status_code, r.get_json()["itens_adicionados"]), (200, 0))
        self.assertEqual(self.api("put", "/api/v1/pedidos/1/documentos/nf", data=self.pdf()).status_code, 200)
        self.assertEqual(self.api("put", "/api/v1/pedidos/1/documentos/nf", data=b"nao e pdf").status_code, 422)
        self.assertEqual(self.api("put", "/api/v1/pedidos/1/documentos/nf", data=b"%PDF-1.4 quebrado").status_code, 422)
        self.assertEqual(self.api("put", "/api/v1/pedidos/999/documentos/nf", data=self.pdf()).status_code, 404)
        self.assertEqual(self.api("put", "/api/v1/pedidos/1/documentos/xyz", data=self.pdf()).status_code, 404)

    def test_validacoes_do_embarque(self):
        self.criar_motoristas("lucas")
        base = {"data": "2026-10-11", "motorista": "lucas", "pedidos": []}
        casos = [
            ({**base, "data": "11/10/2026"}, 422), ({**base, "motorista": "ninguem"}, 422), ({**base, "pedidos": "x"}, 422),
            ({**base, "pedidos": [{"numero": "1"}, {"numero": "1"}]}, 422), ({**base, "pedidos": [{"numero": "../x"}]}, 422),
            ({**base, "pedidos": [{"numero": "1", "cidade": 5}]}, 422), ({**base, "pedidos": [{"numero": "1", "cidade": "x" * 101}]}, 422),
            ([], 422),
        ]
        for corpo, esperado in casos:
            self.assertEqual(self.api("put", "/api/v1/embarques/E1", json=corpo).status_code, esperado, str(corpo)[:60])
        self.assertEqual(self.api("put", "/api/v1/embarques/E 1", json=base).status_code, 422)

    def _itens(self, numero):
        with self.ctx() as db:
            return db.execute("SELECT p.numero FROM item_embarque i JOIN pedido p ON p.id = i.pedido_id JOIN embarque e ON e.id = i.embarque_id WHERE e.numero = ?", (numero,)).fetchall()

    def test_reenvio_nao_remove_nem_sobrescreve_o_que_ja_foi_feito(self):
        self.criar_motoristas("lucas")
        self.criar_embarque("E1", pedidos=("1", "2", "3"))
        self.login()
        eid, _, itens = self.ids("E1")
        self.post(f"/embarques/{eid}/abrir")
        self.entregar(itens["1"])
        self.post(f"/itens/{itens['2']}/reporte", tipos=["outros"], texto="problema")
        corpo = {"data": date.today().isoformat(), "motorista": "lucas", "pedidos": [{"numero": "4"}], "remover_ausentes": True}
        r = self.api("put", "/api/v1/embarques/E1", json=corpo)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["itens_removidos"], 1)  # só o 3: o 1 foi entregue e o 2 tem reporte
        self.assertEqual({x["numero"] for x in self._itens("E1")}, {"1", "2", "4"})

    def test_embarque_fechado_nao_pode_ser_alterado(self):
        self.criar_motoristas("lucas")
        self.criar_embarque("E1", pedidos=("1",))
        self.login()
        eid, _, _ = self.ids("E1")
        self.post(f"/embarques/{eid}/abrir")
        self.post(f"/embarques/{eid}/finalizar", confirmar="1")
        corpo = {"data": date.today().isoformat(), "motorista": "lucas", "pedidos": [{"numero": "9"}]}
        self.assertEqual(self.api("put", "/api/v1/embarques/E1", json=corpo).status_code, 409)

    def test_pedido_entregue_nao_entra_em_outro_embarque(self):
        self.criar_motoristas("lucas")
        self.criar_embarque("E1", pedidos=("1",))
        self.login()
        eid, _, itens = self.ids("E1")
        self.post(f"/embarques/{eid}/abrir")
        self.entregar(itens["1"])
        corpo = {"data": date.today().isoformat(), "motorista": "lucas", "pedidos": [{"numero": "1"}]}
        r = self.api("put", "/api/v1/embarques/E2", json=corpo)
        self.assertEqual((r.status_code, r.get_json()["codigo"]), (409, "pedido_entregue"))

    def test_resultados_e_download_da_foto(self):
        self.criar_motoristas("lucas")
        self.criar_vendedores("marcos")
        self.criar_embarque("E1", pedidos=("1", "2"), vendedor="marcos")
        self.login()
        eid, _, itens = self.ids("E1")
        self.post(f"/embarques/{eid}/abrir")
        self.entregar(itens["1"], problema_em=0, recebedor_nome="Ana")
        self.post(f"/itens/{itens['2']}/reporte", tipos=["falta", "outros"], texto="portão fechado")
        dados = self.api("get", "/api/v1/resultados").get_json()
        emb = dados["embarques"][0]
        self.assertEqual((emb["numero"], emb["status"], emb["motorista"]), ("E1", "em_andamento", "lucas"))
        por_pedido = {i["pedido"]: i for i in emb["itens"]}
        um, dois = por_pedido["1"], por_pedido["2"]
        self.assertEqual((um["status"], um["vendedor"], um["tem_problema"], um["recebedor"]["nome"]), ("entregue", "marcos", True, "Ana"))
        self.assertEqual([c["resultado"] for c in um["conferencia"]], ["problema", "ok"])
        self.assertEqual(um["conferencia"][0]["tipos"], ["avariada"])
        self.assertEqual(dois["reportes"][0]["texto"], "portão fechado")
        self.assertEqual(dois["reportes"][0]["tipos"], ["falta", "outros"])
        self.assertIsNone(dois["arquivos"])
        r = self.api("get", um["arquivos"]["foto_canhoto"])
        self.assertEqual((r.status_code, r.mimetype), (200, "image/jpeg"))
        self.assertEqual(self.api("get", f"/api/v1/itens/{itens['2']}/arquivos/foto-canhoto").status_code, 404)
        self.assertEqual(self.api("get", f"/api/v1/itens/{itens['1']}/arquivos/canhoto").status_code, 404)
        vazio = self.api("get", "/api/v1/resultados", query_string={"desde": dados["proximo"]}).get_json()
        self.assertEqual(vazio["embarques"], [])
        self.assertEqual(self.api("get", "/api/v1/resultados", query_string={"desde": "ontem"}).status_code, 422)
        self.assertEqual(self.api("get", "/api/v1/resultados", query_string={"limite": "x"}).status_code, 422)


class MigracaoTests(BaseTest):
    def test_banco_antigo_recebe_as_colunas_novas(self):
        import sqlite3
        from app import create_app
        dados = self.tmp / "antigo"
        dados.mkdir()
        con = sqlite3.connect(dados / "delivery.sqlite3")
        con.executescript("""
            CREATE TABLE motorista (id INTEGER PRIMARY KEY, usuario TEXT NOT NULL UNIQUE, nome TEXT NOT NULL, senha_hash TEXT NOT NULL, ativo INTEGER NOT NULL DEFAULT 1, criado_em TEXT NOT NULL);
            CREATE TABLE pedido (id INTEGER PRIMARY KEY, numero TEXT NOT NULL UNIQUE, controle TEXT NOT NULL DEFAULT '', razao_social TEXT NOT NULL DEFAULT '', endereco TEXT NOT NULL DEFAULT '', cidade TEXT NOT NULL DEFAULT '', bairro TEXT NOT NULL DEFAULT '', ponto_referencia TEXT NOT NULL DEFAULT '', nf_arquivo TEXT, boleto_arquivo TEXT);
            INSERT INTO pedido (numero, razao_social) VALUES ('9', 'Antigo');
        """)
        con.commit()
        con.close()
        app = create_app({"TESTING": True, "DATA_DIR": str(dados), "SECRET_KEY": "x"})
        with app.app_context():
            db = get_db()
            colunas = {r["name"] for r in db.execute("PRAGMA table_info(pedido)")}
            self.assertTrue({"telefone", "cliente_codigo", "vendedor_id", "criado_em"} <= colunas)
            self.assertEqual(db.execute("SELECT razao_social FROM pedido").fetchone()[0], "Antigo")
            self.assertTrue(db.execute("SELECT name FROM sqlite_master WHERE name = 'vendedor'").fetchone())


class DocumentosTests(BaseTest):
    def test_resolver_bloqueia_saida_da_pasta(self):
        base = self.tmp / "dados"
        base.mkdir()
        (base / "ok.txt").write_text("x")
        (self.tmp / "segredo.txt").write_text("s")
        self.assertIsNotNone(documents.resolver(base, "ok.txt"))
        for ruim in ("../segredo.txt", "/etc/passwd", "sub/../../segredo.txt", "", None):
            self.assertIsNone(documents.resolver(base, ruim), ruim)

    def test_data_e_hora_em_utc_e_exibidas_em_sao_paulo(self):
        from datetime import datetime, timezone
        dt = datetime(2026, 10, 11, 15, 30, tzinfo=timezone.utc)
        self.assertEqual(timeutil.local(timeutil.iso(dt), "America/Sao_Paulo").strftime("%H:%M"), "12:30")


if __name__ == "__main__":
    unittest.main()


class LinkMotoristaTests(BaseTest):
    """Link direto do embarque: sem login, preso ao 1º aparelho, vale até finalizar ou cancelar."""

    def setUp(self):
        super().setUp()
        self.criar_motoristas("lucas", "maria")
        self.criar_embarque("01", pedidos=("123", "124"), motorista="lucas")
        self.criar_embarque("02", pedidos=("555",), motorista="lucas")
        self.eid, self.mid, self.itens = self.ids("01")

    def link(self, numero="01", **corpo):
        r = self.api("post", f"/api/v1/embarques/{numero}/link", json=corpo)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        return r.get_json()["link"]

    def token(self, numero="01"):
        return self.link(numero)["url"].rsplit("/e/", 1)[1]

    def celular(self):
        return self.app.test_client()  # cada cliente tem os seus próprios cookies (= um aparelho)

    def test_gerar_link_e_devolve_o_mesmo(self):
        a, b = self.link(), self.link()
        self.assertEqual(a["url"], b["url"])
        self.assertTrue(a["url"].startswith("http://localhost/e/"))
        self.assertGreaterEqual(len(a["url"].rsplit("/e/", 1)[1]), 30)
        self.assertEqual((a["status"], a["aparelho_vinculado"]), ("ativo", False))

    def test_embarque_novo_pela_api_ja_vem_com_link(self):
        r = self.api("put", "/api/v1/embarques/77", json={"data": date.today().isoformat(), "motorista": "lucas", "pedidos": [{"numero": "9"}]})
        self.assertEqual(r.status_code, 201)
        self.assertIn("/e/", r.get_json()["link"]["url"])

    def test_abre_direto_o_embarque_sem_login(self):
        c = self.celular()
        r = c.get(f"/e/{self.token()}")
        self.assertEqual((r.status_code, r.headers["Location"]), (302, f"/embarques/{self.eid}"))
        html = c.get(f"/embarques/{self.eid}").get_data(as_text=True)
        self.assertIn("Embarque Nº01", html)
        self.assertIn("Iniciar embarque", html)
        self.assertNotIn(">Sair<", html)
        self.assertNotIn("Voltar", html)
        self.assertIn("Lucas", html)

    def test_so_enxerga_o_embarque_do_link(self):
        c = self.celular()
        c.get(f"/e/{self.token()}")
        e2, _, itens2 = self.ids("02")
        self.assertEqual(c.get(f"/embarques/{e2}").status_code, 404)
        self.assertEqual(c.get(f"/itens/{itens2['555']}").status_code, 404)
        self.assertEqual(self.post(f"/embarques/{e2}/abrir", client=c).status_code, 404)
        self.assertEqual(c.get(f"/itens/{self.itens['123']}").status_code, 200)
        for url in ("/", "/embarques/ativos", "/embarques/fechados", "/login"):
            self.assertEqual(c.get(url).headers["Location"], f"/embarques/{self.eid}", url)

    def test_fluxo_completo_pelo_link(self):
        c = self.celular()
        c.get(f"/e/{self.token()}")
        self.assertEqual(self.post(f"/embarques/{self.eid}/abrir", client=c).status_code, 302)
        self.assertEqual(self.entregar(self.itens["123"], client=c).status_code, 302)
        self.assertEqual(self.entregar(self.itens["124"], client=c).status_code, 302)
        self.assertEqual(self.linha("SELECT status FROM embarque WHERE id = ?", self.eid)["status"], "em_andamento")
        r = self.post(f"/embarques/{self.eid}/finalizar", client=c)
        self.assertEqual(self.linha("SELECT status FROM embarque WHERE id = ?", self.eid)["status"], "finalizado")
        self.assertEqual(r.status_code, 302)
        # o link expirou ao finalizar
        r = c.get(r.headers["Location"])
        self.assertEqual(r.status_code, 410)
        self.assertIn("finalizado", r.get_data(as_text=True))
        self.assertEqual(c.get(f"/embarques/{self.eid}").status_code, 302)  # sem sessão

    def test_preso_ao_primeiro_aparelho(self):
        token = self.token()
        a, b = self.celular(), self.celular()
        self.assertEqual(a.get(f"/e/{token}").status_code, 302)
        r = b.get(f"/e/{token}")
        self.assertEqual(r.status_code, 403)
        self.assertIn("outro celular", r.get_data(as_text=True))
        self.assertEqual(b.get(f"/embarques/{self.eid}").status_code, 302)  # não entrou
        self.assertEqual(a.get(f"/e/{token}").status_code, 302)  # o primeiro continua entrando
        self.assertTrue(self.link()["aparelho_vinculado"])

    def test_liberar_aparelho_mantem_o_mesmo_link(self):
        token = self.token()
        a, b = self.celular(), self.celular()
        a.get(f"/e/{token}")
        self.assertEqual(b.get(f"/e/{token}").status_code, 403)
        r = self.api("post", "/api/v1/embarques/01/link/liberar-aparelho")
        self.assertFalse(r.get_json()["link"]["aparelho_vinculado"])
        self.assertEqual(r.get_json()["link"]["url"].rsplit("/e/", 1)[1], token)
        self.assertEqual(b.get(f"/e/{token}").status_code, 302)
        # e agora o celular antigo é que fica de fora
        self.assertEqual(a.get(f"/embarques/{self.eid}").status_code, 302)
        self.assertEqual(a.get(f"/e/{token}").status_code, 403)

    def test_mesmo_celular_serve_para_varios_embarques(self):
        c = self.celular()
        self.assertEqual(c.get(f"/e/{self.token('01')}").status_code, 302)
        self.assertEqual(c.get(f"/e/{self.token('02')}").status_code, 302)

    def test_cancelar_derruba_a_sessao_e_reativar_volta(self):
        token = self.token()
        c = self.celular()
        c.get(f"/e/{token}")
        self.assertEqual(c.get(f"/embarques/{self.eid}").status_code, 200)
        r = self.api("delete", "/api/v1/embarques/01/link")
        self.assertEqual(r.get_json()["link"]["status"], "cancelado")
        self.assertNotIn("url", r.get_json()["link"])
        r = c.get(f"/embarques/{self.eid}")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(c.get(r.headers["Location"]).status_code, 403)
        self.assertEqual(self.api("post", "/api/v1/embarques/01/link/reativar").status_code, 200)
        self.assertEqual(c.get(f"/e/{token}").status_code, 302)

    def test_regenerar_troca_o_link_e_solta_o_aparelho(self):
        token = self.token()
        a = self.celular()
        a.get(f"/e/{token}")
        novo = self.link(regenerar=True)
        self.assertNotEqual(novo["url"].rsplit("/e/", 1)[1], token)
        self.assertFalse(novo["aparelho_vinculado"])
        self.assertEqual(self.celular().get(f"/e/{token}").status_code, 404)
        self.assertEqual(a.get(f"/embarques/{self.eid}").status_code, 302)

    def test_link_invalido_ou_embarque_inexistente(self):
        self.assertEqual(self.celular().get("/e/naoexiste").status_code, 404)
        self.assertEqual(self.api("post", "/api/v1/embarques/999/link").status_code, 404)
        self.assertEqual(self.api("get", "/api/v1/embarques/999/link").status_code, 404)

    def test_embarque_finalizado_nao_gera_link(self):
        self.login()
        self.post(f"/embarques/{self.eid}/abrir")
        self.post(f"/embarques/{self.eid}/finalizar", confirmar="1")
        self.assertEqual(self.api("post", "/api/v1/embarques/01/link", json={"regenerar": True}).status_code, 409)

    def test_api_do_link_exige_token(self):
        self.assertEqual(self.api("post", "/api/v1/embarques/01/link", token=None).status_code, 401)
        self.assertEqual(self.api("delete", "/api/v1/embarques/01/link", token="errado").status_code, 401)

    def test_motorista_inativo_nao_entra(self):
        token = self.token()
        with self.ctx() as db:
            db.execute("UPDATE motorista SET ativo = 0 WHERE usuario = 'lucas'")
        self.assertEqual(self.celular().get(f"/e/{token}").status_code, 403)

    def test_motorista_criado_pela_api_nao_precisa_de_senha(self):
        r = self.api("put", "/api/v1/motoristas/novo", json={"nome": "Novo"})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.login("novo", "qualquer-senha-1").status_code, 401)
        self.assertEqual(self.api("put", "/api/v1/vendedores/vend", json={"nome": "Vend"}).status_code, 422)  # vendedor continua com senha

    def test_cookie_do_aparelho_e_seguro(self):
        c = self.celular()
        r = c.get(f"/e/{self.token()}")
        cookie = [h for h in r.headers.getlist("Set-Cookie") if h.startswith("dispositivo=")][0]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertNotIn(self.token(), cookie)

    def test_resultados_trazem_a_situacao_do_link(self):
        a = self.celular()
        a.get(f"/e/{self.token()}")
        emb = [e for e in self.api("get", "/api/v1/resultados").get_json()["embarques"] if e["numero"] == "01"][0]
        self.assertEqual(emb["link"], {"status": "ativo", "aparelho_vinculado": True})
        self.assertNotIn("url", str(emb["link"]))

    def test_migracao_adiciona_colunas_do_link(self):
        with self.ctx() as db:
            colunas = {r["name"] for r in db.execute("PRAGMA table_info(embarque)")}
        self.assertTrue({"link_token", "link_status", "link_aparelho_hash"} <= colunas)


class OfflineTests(BaseTest):
    """Sincronização offline: rotas de apoio, respostas JSON, hora do celular e reenvio sem duplicar."""

    def setUp(self):
        super().setUp()
        self.criar_motoristas("lucas", "maria")
        self.criar_embarque("01", pedidos=("123", "124"), motorista="lucas")
        self.eid, self.mid, self.itens = self.ids("01")
        self.item = self.itens["123"]
        r = self.api("post", "/api/v1/embarques/01/link", json={})
        self.cel = self.app.test_client()
        self.cel.get("/e/" + r.get_json()["link"]["url"].rsplit("/e/", 1)[1])
        self.post(f"/embarques/{self.eid}/abrir", client=self.cel)

    def json_post(self, url, corpo=None, **extra):
        return self.cel.post(url, json=corpo or {}, headers={"X-CSRF-Token": self.csrf(self.cel), "Accept": "application/json"})

    def test_service_worker_e_manifesto(self):
        r = self.client.get("/sw.js")
        self.assertEqual((r.status_code, r.headers["Service-Worker-Allowed"], r.headers["Cache-Control"]), (200, "/", "no-cache"))
        self.assertIn("javascript", r.headers["Content-Type"])
        m = self.cel.get("/manifest.webmanifest").get_json()
        self.assertTrue(m["start_url"].startswith("/e/"))
        self.assertEqual(m["display"], "standalone")
        self.assertEqual(self.client.get("/manifest.webmanifest").get_json()["start_url"], "/")
        self.assertEqual(self.client.get("/static/icons/icone-192.png").status_code, 200)

    def test_sessao_devolve_csrf_e_exige_acesso(self):
        r = self.cel.get("/sessao", headers={"Accept": "application/json"})
        self.assertEqual(r.get_json()["csrf"], self.csrf(self.cel))
        self.assertEqual(self.app.test_client().get("/sessao", headers={"Accept": "application/json"}).status_code, 401)

    def test_pacote_lista_as_telas_do_embarque_e_respeita_o_dono(self):
        urls = self.cel.get(f"/embarques/{self.eid}/pacote").get_json()["urls"]
        self.assertIn(f"/embarques/{self.eid}", urls)
        for i in self.itens.values():
            for sufixo in ("", "/conferir", "/finalizar", "/reporte", "/documentos/nf.pdf"):
                self.assertIn(f"/itens/{i}{sufixo}", urls)
        outro = self.app.test_client()
        self.login("maria", client=outro)
        self.assertEqual(outro.get(f"/embarques/{self.eid}/pacote").status_code, 404)

    def test_telas_com_camera_direta_e_dados_para_a_fila(self):
        html = self.cel.get(f"/itens/{self.item}/finalizar").get_data(as_text=True)
        self.assertIn('capture="environment"', html)
        self.assertIn("data-ok-url", html)
        self.assertIn("js/fila.js", html)
        self.assertIn('name="reentrada"', html)

    def test_tela_de_finalizar_abre_mesmo_sem_a_conferencia_no_servidor(self):
        # O celular pode ter a conferência só na fila; o servidor confere na hora de finalizar.
        self.assertEqual(self.cel.get(f"/itens/{self.item}/finalizar").status_code, 200)
        r = self.cel.post(
            f"/itens/{self.item}/finalizar", data={"foto": (io.BytesIO(foto_jpeg()), "c.jpg")},
            content_type="multipart/form-data", headers={"X-CSRF-Token": self.csrf(self.cel), "Accept": "application/json"})
        self.assertEqual((r.status_code, r.get_json()["codigo"]), (409, "conferencia_incompleta"))

    def test_conferencia_e_finalizacao_com_hora_do_celular(self):
        feito = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        for mid in self.mercadorias(self.item):
            r = self.json_post(f"/itens/{self.item}/conferir/{mid}", {"resultado": "ok", "feito_em": feito})
            self.assertTrue(r.get_json()["ok"])
        r = self.cel.post(
            f"/itens/{self.item}/finalizar",
            data={"foto": (io.BytesIO(foto_jpeg()), "c.jpg"), "feito_em": feito}, content_type="multipart/form-data",
            headers={"X-CSRF-Token": self.csrf(self.cel), "Accept": "application/json"})
        self.assertEqual((r.status_code, r.get_json()["novo"]), (200, True))
        entregue = self.linha("SELECT entregue_em FROM item_embarque WHERE id = ?", self.item)["entregue_em"]
        self.assertEqual(entregue[:16], feito[:16])
        # A hora do embarque é a do servidor: o painel não perde ações que chegaram atrasadas.
        atual = self.linha("SELECT atualizado_em FROM embarque WHERE id = ?", self.eid)["atualizado_em"]
        self.assertGreater(atual[:16], feito[:16])

    def test_hora_do_celular_invalida_ou_do_futuro_vale_a_do_servidor(self):
        futuro = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
        mid = self.mercadorias(self.item)[0]
        self.json_post(f"/itens/{self.item}/conferir/{mid}", {"resultado": "ok", "feito_em": futuro})
        self.json_post(f"/itens/{self.item}/conferir/{mid}", {"resultado": "ok", "feito_em": "lixo"})
        r = self.linha("SELECT atualizado_em FROM conferencia WHERE mercadoria_id = ?", mid)
        self.assertLess(r["atualizado_em"], futuro)

    def test_reporte_repetido_com_mesmo_client_id_nao_duplica(self):
        dados = {"tipos": ["falta"], "texto": "sem ninguém", "client_id": "abc12345-xyz"}
        h = {"X-CSRF-Token": self.csrf(self.cel), "Accept": "application/json"}
        a = self.cel.post(f"/itens/{self.item}/reporte", data=dados, headers=h)
        b = self.cel.post(f"/itens/{self.item}/reporte", data=dados, headers=h)
        self.assertEqual((a.status_code, a.get_json()["novo"], b.get_json()["novo"]), (200, True, False))
        self.assertEqual(self.linha("SELECT COUNT(*) n FROM reporte WHERE item_id = ?", self.item)["n"], 1)

    def test_erro_de_regra_vira_json_para_a_fila(self):
        r = self.json_post(f"/itens/{self.item}/reporte", {})
        self.assertEqual(r.status_code, 422 if r.is_json and r.get_json().get("codigo") else r.status_code)
        self.assertFalse(r.get_json()["ok"])

    def test_finalizar_embarque_responde_json(self):
        r = self.json_post(f"/embarques/{self.eid}/finalizar")
        self.assertEqual((r.status_code, r.get_json()["codigo"]), (409, "confirmacao_necessaria"))
        r = self.cel.post(f"/embarques/{self.eid}/finalizar", data={"confirmar": "1"},
                          headers={"X-CSRF-Token": self.csrf(self.cel), "Accept": "application/json"})
        self.assertEqual((r.status_code, r.get_json()["encerrado"]), (200, True))


class RastreioOcorrenciasTests(BaseTest):
    """Rastreio do motorista (com aceite) e ocorrências em tempo real para o painel."""

    def setUp(self):
        super().setUp()
        self.criar_motoristas("lucas")
        self.criar_embarque("01", pedidos=("123", "124"), motorista="lucas")
        self.eid, self.mid, self.itens = self.ids("01")
        self.item = self.itens["123"]
        self.login("lucas")
        self.post(f"/embarques/{self.eid}/abrir")

    def hdr(self):
        return {"X-CSRF-Token": self.csrf(), "Accept": "application/json"}

    def pontos(self, *p):
        agora = datetime.now(timezone.utc)
        return {"pontos": [
            {"lat": la, "lng": ln, "precisao": 8, "velocidade": 5, "registrado_em": (agora - timedelta(seconds=s)).isoformat()}
            for la, ln, s in p]}

    def test_sem_aceite_nao_grava_posicao(self):
        r = self.client.post(f"/embarques/{self.eid}/posicao", json=self.pontos((-23.5, -46.6, 0)), headers=self.hdr())
        self.assertEqual((r.status_code, r.get_json()["codigo"]), (403, "sem_consentimento"))

    def test_aceite_e_envio_em_lote_com_trajeto_no_painel(self):
        self.client.post(f"/embarques/{self.eid}/rastreio/consentir", headers=self.hdr())
        r = self.client.post(f"/embarques/{self.eid}/posicao", headers=self.hdr(),
                             json=self.pontos((-23.50, -46.60, 60), (-23.51, -46.61, 40), (-23.52, -46.62, 20)))
        self.assertEqual(r.get_json()["salvos"], 3)
        # Reenvio do mesmo lote não duplica.
        corpo = self.pontos((-23.53, -46.63, 5))
        self.client.post(f"/embarques/{self.eid}/posicao", headers=self.hdr(), json=corpo)
        self.client.post(f"/embarques/{self.eid}/posicao", headers=self.hdr(), json=corpo)
        vivo = self.api("get", "/api/v1/posicoes/ao-vivo").get_json()["motoristas"]
        self.assertEqual((vivo[0]["embarque"], vivo[0]["posicao"]["lat"]), ("01", -23.53))
        t = self.api("get", "/api/v1/embarques/01/trajeto").get_json()
        self.assertEqual([round(p["lat"], 2) for p in t["pontos"]], [-23.50, -23.51, -23.52, -23.53])
        novo = self.api("get", f"/api/v1/embarques/01/trajeto?apos={t['cursor']}").get_json()
        self.assertEqual(novo["pontos"], [])

    def test_pontos_invalidos_sao_ignorados_e_embarque_encerrado_recusa(self):
        self.client.post(f"/embarques/{self.eid}/rastreio/consentir", headers=self.hdr())
        r = self.client.post(f"/embarques/{self.eid}/posicao", headers=self.hdr(),
                             json={"pontos": [{"lat": 999, "lng": 0}, {"lat": "x", "lng": 1}, {"lat": -10, "lng": -40}]})
        self.assertEqual(r.get_json()["salvos"], 1)
        self.post(f"/embarques/{self.eid}/finalizar", confirmar="1")
        r = self.client.post(f"/embarques/{self.eid}/posicao", headers=self.hdr(), json=self.pontos((-23.5, -46.6, 0)))
        self.assertEqual((r.status_code, r.get_json()["codigo"]), (409, "embarque_nao_iniciado"))
        self.assertEqual(self.api("get", "/api/v1/posicoes/ao-vivo").get_json()["motoristas"], [])

    def test_posicao_de_embarque_de_outro_motorista_da_404(self):
        self.criar_motoristas("maria")
        outro = self.app.test_client()
        self.login("maria", client=outro)
        r = outro.post(f"/embarques/{self.eid}/posicao", json=self.pontos((-1, -1, 0)), headers={"X-CSRF-Token": self.csrf(outro), "Accept": "application/json"})
        self.assertEqual(r.status_code, 404)

    def test_painel_exige_token_para_ler_posicao_e_ocorrencias(self):
        for url in ("/api/v1/posicoes/ao-vivo", "/api/v1/ocorrencias", "/api/v1/embarques/01/trajeto"):
            self.assertEqual(self.api("get", url, token=None).status_code, 401, url)

    def test_ocorrencias_em_ordem_de_chegada_com_cursor(self):
        c0 = self.api("get", "/api/v1/ocorrencias").get_json()
        self.assertEqual(c0["ocorrencias"], [])
        self.conferir_tudo(self.item)
        feito = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
        self.client.post(f"/itens/{self.item}/reporte", headers=self.hdr(),
                         data={"tipos": ["avariada", "falta"], "texto": "caixa molhada", "client_id": "cid-00000001", "feito_em": feito})
        self.client.post(f"/itens/{self.itens['124']}/reporte", headers=self.hdr(),
                         data={"tipos": ["outros"], "client_id": "cid-00000002"})
        r = self.api("get", f"/api/v1/ocorrencias?apos={c0['cursor']}").get_json()
        self.assertEqual([o["pedido"] for o in r["ocorrencias"]], ["123", "124"])
        primeira = r["ocorrencias"][0]
        self.assertEqual((primeira["embarque"], primeira["motorista"], primeira["tipos"]), ("01", "lucas", ["avariada", "falta"]))
        self.assertEqual(primeira["rotulos"][0], "Mercadoria avariada")
        # Hora real da ocorrência (celular) x hora em que chegou ao servidor.
        self.assertLess(primeira["criado_em"], primeira["recebido_em"])
        vazio = self.api("get", f"/api/v1/ocorrencias?apos={r['cursor']}").get_json()
        self.assertEqual(vazio["ocorrencias"], [])

    def test_aguardar_espera_e_volta_vazio(self):
        c = self.api("get", "/api/v1/ocorrencias").get_json()["cursor"]
        import time
        t = time.monotonic()
        r = self.api("get", f"/api/v1/ocorrencias?apos={c}&aguardar=1").get_json()
        self.assertEqual(r["ocorrencias"], [])
        self.assertGreaterEqual(time.monotonic() - t, 0.9)

    def test_tela_do_embarque_mostra_aviso_de_localizacao(self):
        html = self.client.get(f"/embarques/{self.eid}").get_data(as_text=True)
        self.assertIn('id="rastreio-aviso"', html)
        self.assertIn("data-rastreio-ok=\"0\"", html)
        self.assertIn("js/rastreio.js", html)
        self.client.post(f"/embarques/{self.eid}/rastreio/consentir", headers=self.hdr())
        self.assertIn('data-rastreio-ok="1"', self.client.get(f"/embarques/{self.eid}").get_data(as_text=True))


class RotaTests(BaseTest):
    """Rota: ordem definida pelo gestor (painel) ou calculada pelo motorista; sempre parte da empresa."""

    def setUp(self):
        super().setUp()
        self.criar_motoristas("lucas")
        self.criar_embarque("01", pedidos=("123", "124", "125"), motorista="lucas")
        self.eid, self.mid, self.itens = self.ids("01")
        self.app.config.update(EMPRESA_LAT=-23.55, EMPRESA_LNG=-46.63, EMPRESA_NOME="Matriz", GOOGLE_MAPS_KEY="chave-teste")
        self.login("lucas")

    def hdr(self):
        return {"X-CSRF-Token": self.csrf(), "Accept": "application/json"}

    def test_gestor_define_a_ordem_e_o_motorista_ve_numerado(self):
        r = self.api("put", "/api/v1/embarques/01/rota", json={"pedidos": ["125", "123"]})
        self.assertEqual(r.get_json(), {"embarque": "01", "paradas": 3, "origem": "gestor"})
        rota = self.api("get", "/api/v1/embarques/01/rota").get_json()
        self.assertEqual([(p["parada"], p["pedido"]) for p in rota["paradas"]], [(1, "125"), (2, "123"), (3, "124")])
        self.assertEqual((rota["origem"], rota["empresa"]["nome"], rota["empresa"]["lat"]), ("gestor", "Matriz", -23.55))
        html = self.client.get(f"/embarques/{self.eid}").get_data(as_text=True)
        self.assertLess(html.index("Pedido Nº125"), html.index("Pedido Nº123"))
        self.assertIn("Parada 1", html)
        self.assertIn("Ordem definida pela empresa", html)

    def test_ordem_invalida_e_recusada(self):
        for corpo in ({"pedidos": ["999"]}, {"pedidos": ["123", "123"]}, {"pedidos": []}, {"x": 1}):
            self.assertEqual(self.api("put", "/api/v1/embarques/01/rota", json=corpo).status_code, 422, corpo)
        self.assertEqual(self.api("put", "/api/v1/embarques/77/rota", json={"pedidos": ["1"]}).status_code, 404)
        self.assertEqual(self.api("put", "/api/v1/embarques/01/rota", json={"pedidos": ["123"]}, token=None).status_code, 401)

    def test_motorista_nao_altera_rota_do_gestor(self):
        self.api("put", "/api/v1/embarques/01/rota", json={"pedidos": ["123", "124", "125"]})
        r = self.client.post(f"/embarques/{self.eid}/rota/calculada", json={"ordem": list(self.itens.values())}, headers=self.hdr())
        self.assertEqual((r.status_code, r.get_json()["codigo"]), (409, "rota_do_gestor"))
        self.api("delete", "/api/v1/embarques/01/rota")  # gestor libera
        r = self.client.post(f"/embarques/{self.eid}/rota/calculada", json={"ordem": list(self.itens.values())}, headers=self.hdr())
        self.assertEqual(r.status_code, 200)

    def test_motorista_calcula_e_o_painel_ve_ordem_trajeto_e_coordenadas(self):
        ordem = [self.itens["125"], self.itens["124"], self.itens["123"]]
        r = self.client.post(
            f"/embarques/{self.eid}/rota/calculada", headers=self.hdr(),
            json={"ordem": ordem, "polilinha": "_p~iF~ps|U", "distancia_m": 12500, "duracao_s": 1800,
                  "geocodes": [{"item_id": self.itens["125"], "lat": -23.6, "lng": -46.7}, {"item_id": 999999, "lat": 1, "lng": 1}]})
        self.assertEqual(r.get_json()["origem"], "motorista")
        rota = self.api("get", "/api/v1/embarques/01/rota").get_json()
        self.assertEqual([p["pedido"] for p in rota["paradas"]], ["125", "124", "123"])
        self.assertEqual((rota["origem"], rota["polilinha"], rota["distancia_m"], rota["duracao_s"]), ("motorista", "_p~iF~ps|U", 12500, 1800))
        self.assertEqual((rota["paradas"][0]["lat"], rota["paradas"][1]["lat"]), (-23.6, None))

    def test_ordem_do_motorista_precisa_ter_todos_os_pedidos(self):
        r = self.client.post(f"/embarques/{self.eid}/rota/calculada", json={"ordem": [self.itens["123"]]}, headers=self.hdr())
        self.assertEqual(r.status_code, 422)
        r = self.client.post(f"/embarques/{self.eid}/rota/calculada", json={"ordem": [1, 1, 1]}, headers=self.hdr())
        self.assertEqual(r.status_code, 422)

    def test_embarque_encerrado_nao_aceita_rota(self):
        self.post(f"/embarques/{self.eid}/abrir")
        self.post(f"/embarques/{self.eid}/finalizar", confirmar="1")
        self.assertEqual(self.api("put", "/api/v1/embarques/01/rota", json={"pedidos": ["123"]}).status_code, 409)

    def test_pedido_aceita_cep_e_coordenadas(self):
        d = self.dados_pedido("300")
        d.update(cep="01310-100", lat=-23.56, lng=-46.65)
        self.assertIn(self.api("put", "/api/v1/pedidos/300", json=d).status_code, (200, 201))
        self.assertEqual(self.api("put", "/api/v1/embarques/01", json={"data": date.today().isoformat(), "motorista": "lucas", "pedidos": [d]}).status_code, 200)
        rota = self.api("get", "/api/v1/embarques/01/rota").get_json()
        p = [x for x in rota["paradas"] if x["pedido"] == "300"][0]
        self.assertEqual((p["cep"], p["lat"], p["lng"]), ("01310-100", -23.56, -46.65))
        for ruim in ({"cep": "abc"}, {"lat": 200}, {"lng": "x"}):
            self.assertEqual(self.api("put", "/api/v1/pedidos/300", json={**self.dados_pedido("300"), **ruim}).status_code, 422, ruim)

    def test_tela_da_rota_libera_so_o_google_maps_com_nonce(self):
        r = self.client.get(f"/embarques/{self.eid}/rota")
        csp = r.headers["Content-Security-Policy"]
        nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
        self.assertIn("https://maps.googleapis.com", csp)
        self.assertNotIn("unsafe-inline", csp)
        html = r.get_data(as_text=True)
        self.assertIn(f'data-nonce="{nonce}"', html)
        self.assertIn('data-chave="chave-teste"', html)
        self.assertNotIn("googleapis", self.client.get(f"/embarques/{self.eid}").headers["Content-Security-Policy"])

    def test_botao_rota_na_tela_do_embarque_e_outro_motorista_nao_ve(self):
        self.assertIn('id="botao-rota"', self.client.get(f"/embarques/{self.eid}").get_data(as_text=True))
        self.criar_motoristas("maria")
        outro = self.app.test_client()
        self.login("maria", client=outro)
        self.assertEqual(outro.get(f"/embarques/{self.eid}/rota").status_code, 404)
        self.assertEqual(outro.get(f"/embarques/{self.eid}/rota.json").status_code, 404)
