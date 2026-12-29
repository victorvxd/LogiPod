"""Painel de controle / conector: ponte entre o sistema da empresa (DBF + PDF) e o app.

Roda no servidor da empresa. Duas direções:

  enviar      lê os DBF e os PDFs (NF) e envia embarques, pedidos (com vendedor, telefone e
              mercadorias), pedidos ainda sem embarque ("despachados") e documentos ao app.
  resultados  busca no app o que foi feito (entregas, conferência das mercadorias, dados do
              recebedor, foto do canhoto assinado, reportes, status) e grava em arquivos na
              pasta de saída — sem escrever nada nos DBF da empresa.

Uso:
  python conector.py --config config.json ping
  python conector.py --config config.json motorista lucas "Lucas" --senha "uma-senha-forte"
  python conector.py --config config.json vendedor marcos "Marcos" --senha "uma-senha-forte"
  python conector.py --config config.json enviar
  python conector.py --config config.json resultados
  python conector.py --config config.json sincronizar --a-cada 60      (enviar + resultados em laço)

O token da API vem da variável de ambiente DELIVERY_API_TOKEN (ou "token" no config).
Os nomes de tabelas/campos do DBF ficam em "tabelas" no config: ajuste ao layout real.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dbf import DbfErro, ler_dbf  # noqa: E402

log = logging.getLogger("conector")
_ID_SEGURO = re.compile(r"[A-Za-z0-9._-]{1,40}")
TIMEOUT = (5, 60)


class ErroConector(Exception):
    pass


# --------------------------------------------------------------------------- configuração
def carregar_config(caminho: str) -> dict:
    arquivo = Path(caminho)
    try:
        cfg = json.loads(arquivo.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ErroConector(f"Config não encontrada: {arquivo}. Copie config.exemplo.json e ajuste.") from None
    except json.JSONDecodeError as exc:
        raise ErroConector(f"Config inválida ({arquivo}): {exc}") from None
    base = arquivo.resolve().parent
    cfg.setdefault("encoding", "cp850")
    cfg.setdefault("dias_para_tras", 1)
    cfg.setdefault("pdf_nf", "{pedido}_nf.pdf")
    for chave in ("saida_dir", "estado_arquivo"):
        cfg[chave] = str((base / cfg.get(chave, chave)).resolve())
    cfg["token"] = os.environ.get("DELIVERY_API_TOKEN") or cfg.get("token") or ""
    if not cfg["token"]:
        raise ErroConector("Defina DELIVERY_API_TOKEN (o mesmo token configurado no servidor do app).")
    url = (cfg.get("servidor_url") or "").rstrip("/")
    if not url:
        raise ErroConector("Config sem 'servidor_url'.")
    host = urlparse(url).hostname or ""
    if url.startswith("http://") and host not in ("localhost", "127.0.0.1", "::1"):
        log.warning("O servidor está em HTTP puro: o token e os dados trafegam sem criptografia. Use HTTPS.")
    cfg["servidor_url"] = url
    return cfg


class Estado:
    """Memória do que já foi enviado/recebido (arquivo JSON, gravado de forma atômica)."""

    def __init__(self, caminho: str):
        self.caminho = Path(caminho)
        self.dados = {"embarques": {}, "pdfs": {}, "proximo": None}
        if self.caminho.exists():
            try:
                self.dados.update(json.loads(self.caminho.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                log.warning("Estado ilegível; começando do zero (reenvios são seguros).")

    def salvar(self) -> None:
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        temporario = self.caminho.with_suffix(".tmp")
        temporario.write_text(json.dumps(self.dados, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temporario, self.caminho)


# --------------------------------------------------------------------------- HTTP
class Cliente:
    def __init__(self, cfg: dict):
        self.base = cfg["servidor_url"]
        self.sessao = requests.Session()
        self.sessao.headers["Authorization"] = f"Bearer {cfg['token']}"
        retry = Retry(total=3, backoff_factor=1.5, status_forcelist=(502, 503, 504), allowed_methods=None)
        self.sessao.mount("http://", HTTPAdapter(max_retries=retry))
        self.sessao.mount("https://", HTTPAdapter(max_retries=retry))

    def pedir(self, metodo: str, caminho: str, **kw):
        try:
            return self.sessao.request(metodo, self.base + caminho, timeout=TIMEOUT, **kw)
        except requests.RequestException as exc:
            raise ErroConector(f"Falha de comunicação com o servidor: {exc.__class__.__name__}") from None


def _erro_api(resposta: requests.Response) -> str:
    try:
        return resposta.json().get("erro") or resposta.text[:200]
    except ValueError:
        return resposta.text[:200]


# --------------------------------------------------------------------------- leitura dos DBF
def _texto(valor) -> str:
    if valor is None:
        return ""
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    return str(valor).strip()


def _data(valor) -> str:
    if isinstance(valor, datetime):
        return valor.date().isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    texto = _texto(valor)
    for formato in ("%Y-%m-%d", "%Y%m%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(texto, formato).date().isoformat()
        except ValueError:
            continue
    return ""


def _ler_tabela(cfg: dict, nome: str) -> list[dict]:
    tabela = cfg["tabelas"][nome]
    caminho = Path(cfg["dbf_dir"]) / tabela["arquivo"]
    campos = tabela["campos"]
    linhas = []
    for reg in ler_dbf(caminho, cfg["encoding"]):
        faltando = [dbf for dbf in campos.values() if dbf.upper() not in reg]
        if faltando:
            raise ErroConector(f"{tabela['arquivo']}: campo(s) {', '.join(faltando)} não existem. Ajuste 'tabelas.{nome}.campos'.")
        linhas.append({logico: reg[dbf.upper()] for logico, dbf in campos.items()})
    return linhas


CAMPOS_TEXTO_PEDIDO = ("controle", "cliente_codigo", "razao_social", "telefone", "endereco", "cidade", "bairro", "ponto_referencia")


def _numero(valor) -> float:
    try:
        return float(valor)
    except (TypeError, ValueError):
        return 0.0


def _mercadorias_por_pedido(cfg: dict) -> dict[str, list[dict]]:
    """Tabela opcional de mercadorias do pedido (config: tabelas.mercadorias)."""
    if "mercadorias" not in cfg["tabelas"]:
        return {}
    saida: dict[str, list[dict]] = {}
    for linha in _ler_tabela(cfg, "mercadorias"):
        saida.setdefault(_texto(linha["pedido"]), []).append({
            "descricao": _texto(linha["descricao"]),
            "unidade": _texto(linha.get("unidade")),
            "quantidade": _numero(linha.get("quantidade")),
        })
    return saida


def _dados_pedido(dados: dict, numero: str, mercadorias: dict[str, list[dict]]) -> dict:
    pedido = {"numero": numero, **{k: _texto(dados[k]) for k in CAMPOS_TEXTO_PEDIDO if k in dados}}
    if _texto(dados.get("vendedor")):
        pedido["vendedor"] = _texto(dados["vendedor"]).lower()
    if numero in mercadorias:
        pedido["itens"] = mercadorias[numero]
    return pedido


def montar_embarques(cfg: dict, hoje: date | None = None) -> list[dict]:
    hoje = hoje or date.today()
    limite = (hoje - timedelta(days=int(cfg["dias_para_tras"]))).isoformat()
    pedidos = {_texto(p["numero"]): p for p in _ler_tabela(cfg, "pedidos")}
    mercadorias = _mercadorias_por_pedido(cfg)
    itens: dict[str, list[str]] = {}
    for item in _ler_tabela(cfg, "itens"):
        itens.setdefault(_texto(item["embarque"]), []).append(_texto(item["pedido"]))

    saida = []
    for emb in _ler_tabela(cfg, "embarques"):
        numero, data = _texto(emb["numero"]), _data(emb["data"])
        if not numero or not data or data < limite:
            continue
        motorista = _texto(emb["motorista"]).lower()
        lista = []
        for ordem, num_pedido in enumerate(itens.get(numero, [])):
            dados = pedidos.get(num_pedido)
            if dados is None:
                log.warning("Embarque %s: pedido %s não encontrado na tabela de pedidos; ignorado.", numero, num_pedido)
                continue
            lista.append({**_dados_pedido(dados, num_pedido, mercadorias), "ordem": ordem})
        saida.append({"numero": numero, "payload": {"data": data, "motorista": motorista, "pedidos": lista, "remover_ausentes": True}})
    return saida


def montar_despachados(cfg: dict, hoje: date | None = None) -> list[dict]:
    """Pedidos que ainda não estão em nenhum embarque (status "despachado" para o vendedor).

    Só são enviados se a tabela de pedidos tiver o campo lógico "data" (data do pedido) e ela for
    recente (dias_para_tras), para não mandar o histórico inteiro da empresa.
    """
    campos = cfg["tabelas"]["pedidos"]["campos"]
    if "data" not in campos:
        return []
    hoje = hoje or date.today()
    limite = (hoje - timedelta(days=int(cfg["dias_para_tras"]))).isoformat()
    em_embarque = {_texto(i["pedido"]) for i in _ler_tabela(cfg, "itens")}
    mercadorias = _mercadorias_por_pedido(cfg)
    saida = []
    for dados in _ler_tabela(cfg, "pedidos"):
        numero = _texto(dados["numero"])
        data = _data(dados["data"])
        if not numero or numero in em_embarque or not data or data < limite:
            continue
        saida.append({"numero": numero, "payload": {k: v for k, v in _dados_pedido(dados, numero, mercadorias).items() if k != "numero"}})
    return saida


# --------------------------------------------------------------------------- ações
def cmd_ping(cfg: dict, _args) -> int:
    r = Cliente(cfg).pedir("GET", "/api/v1/ping")
    if r.status_code == 200:
        print("Servidor respondeu: OK.")
        return 0
    print(f"Servidor respondeu {r.status_code}: {_erro_api(r)}")
    return 1


def _cadastrar(cfg: dict, args, rota: str, rotulo: str) -> int:
    corpo = {"nome": args.nome}
    if args.senha:
        corpo["senha"] = args.senha
    r = Cliente(cfg).pedir("PUT", f"/api/v1/{rota}/{args.usuario}", json=corpo)
    if r.status_code in (200, 201):
        print(f"{rotulo} {args.usuario}: {r.json().get('resultado')}.")
        return 0
    print(f"Erro {r.status_code}: {_erro_api(r)}")
    return 1


def cmd_motorista(cfg: dict, args) -> int:
    return _cadastrar(cfg, args, "motoristas", "Motorista")


def cmd_vendedor(cfg: dict, args) -> int:
    return _cadastrar(cfg, args, "vendedores", "Vendedor")


def _arquivo_pdf(cfg: dict, modelo: str, pedido: str) -> Path | None:
    if not _ID_SEGURO.fullmatch(pedido):
        return None
    caminho = Path(cfg["pdf_dir"]) / modelo.format(pedido=pedido)
    return caminho if caminho.is_file() else None


def cmd_enviar(cfg: dict, _args) -> int:
    estado, cliente = Estado(cfg["estado_arquivo"]), Cliente(cfg)
    problemas = 0
    for avulso in montar_despachados(cfg):
        numero, payload = avulso["numero"], avulso["payload"]
        if not _ID_SEGURO.fullmatch(numero):
            log.warning("Pedido %r ignorado: número com caracteres não permitidos.", numero)
            problemas += 1
            continue
        chave = f"pedido:{numero}"
        assinatura = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        if estado.dados["embarques"].get(chave) == assinatura:
            continue
        r = cliente.pedir("PUT", f"/api/v1/pedidos/{numero}", json=payload)
        if r.status_code in (200, 201):
            estado.dados["embarques"][chave] = assinatura
            log.info("Pedido %s enviado (despachado).", numero)
        else:
            log.error("Pedido %s recusado (%s): %s", numero, r.status_code, _erro_api(r))
            problemas += 1
        estado.salvar()
    for emb in montar_embarques(cfg):
        numero, payload = emb["numero"], emb["payload"]
        if not _ID_SEGURO.fullmatch(numero):
            log.warning("Embarque %r ignorado: número com caracteres não permitidos.", numero)
            problemas += 1
            continue
        assinatura = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        if estado.dados["embarques"].get(numero) != assinatura:
            r = cliente.pedir("PUT", f"/api/v1/embarques/{numero}", json=payload)
            if r.status_code in (200, 201):
                estado.dados["embarques"][numero] = assinatura
                log.info("Embarque %s enviado (%d pedidos).", numero, len(payload["pedidos"]))
            elif r.status_code == 409:
                estado.dados["embarques"][numero] = assinatura  # já iniciado/encerrado no app: não insistir
                log.info("Embarque %s não alterado: %s", numero, _erro_api(r))
                continue
            else:
                log.error("Embarque %s recusado (%s): %s", numero, r.status_code, _erro_api(r))
                problemas += 1
                continue
        for pedido in payload["pedidos"]:
            for tipo, modelo in (("nf", cfg["pdf_nf"]),):
                arquivo = _arquivo_pdf(cfg, modelo, pedido["numero"])
                if arquivo is None:
                    continue
                st = arquivo.stat()
                marca = f"{st.st_mtime_ns}-{st.st_size}"
                chave = f"{pedido['numero']}:{tipo}"
                if estado.dados["pdfs"].get(chave) == marca:
                    continue
                r = cliente.pedir("PUT", f"/api/v1/pedidos/{pedido['numero']}/documentos/{tipo}",
                                  data=arquivo.read_bytes(), headers={"Content-Type": "application/pdf"})
                if r.status_code == 200:
                    estado.dados["pdfs"][chave] = marca
                    log.info("PDF %s do pedido %s enviado.", tipo, pedido["numero"])
                else:
                    log.error("PDF %s do pedido %s recusado (%s): %s", tipo, pedido["numero"], r.status_code, _erro_api(r))
                    problemas += 1
        estado.salvar()
    estado.salvar()
    return 1 if problemas else 0


def _baixar(cliente: Cliente, caminho: str, destino: Path) -> bool:
    if destino.exists():
        return True
    r = cliente.pedir("GET", caminho)
    if r.status_code != 200:
        log.error("Não foi possível baixar %s (%s).", caminho, r.status_code)
        return False
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporario = destino.with_suffix(destino.suffix + ".tmp")
    temporario.write_bytes(r.content)
    os.replace(temporario, destino)
    return True


def cmd_resultados(cfg: dict, _args) -> int:
    estado, cliente = Estado(cfg["estado_arquivo"]), Cliente(cfg)
    saida, problemas = Path(cfg["saida_dir"]), 0
    while True:
        params = {"limite": 100}
        if estado.dados.get("proximo"):
            params["desde"] = estado.dados["proximo"]
        r = cliente.pedir("GET", "/api/v1/resultados", params=params)
        if r.status_code != 200:
            raise ErroConector(f"Servidor respondeu {r.status_code}: {_erro_api(r)}")
        pagina = r.json()
        if not pagina["embarques"]:
            break
        for emb in pagina["embarques"]:
            pasta = saida / f"embarque_{emb['numero']}"
            completo = True
            for item in emb["itens"]:
                arquivos = item.get("arquivos")
                if item["status"] == "entregue" and arquivos:
                    base = f"pedido_{item['pedido']}"
                    completo &= _baixar(cliente, arquivos["foto_canhoto"], pasta / f"{base}_foto_canhoto.jpg")
            if not completo:
                problemas += 1
                log.error("Embarque %s: faltaram arquivos; será tentado de novo.", emb["numero"])
                break  # não avança o ponteiro: a próxima rodada repete a partir daqui
            pasta.mkdir(parents=True, exist_ok=True)
            (pasta / "resultado.json").write_text(json.dumps(emb, ensure_ascii=False, indent=1), encoding="utf-8")
            estado.dados["proximo"] = emb["atualizado_em"]
            estado.salvar()
            log.info("Embarque %s (%s): %d itens gravados.", emb["numero"], emb["status"], len(emb["itens"]))
        else:
            if len(pagina["embarques"]) < pagina["limite"]:
                break
            continue
        break
    return 1 if problemas else 0


def cmd_sincronizar(cfg: dict, args) -> int:
    while True:
        for acao in (cmd_enviar, cmd_resultados):
            try:
                acao(cfg, args)
            except (ErroConector, DbfErro) as exc:
                log.error("%s", exc)
            except Exception:  # um erro inesperado não derruba o laço
                log.exception("Erro inesperado em %s", acao.__name__)
        if not args.a_cada:
            return 0
        time.sleep(args.a_cada)


# --------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config.json")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="comando", required=True)
    sub.add_parser("ping")
    m = sub.add_parser("motorista")
    m.add_argument("usuario")
    m.add_argument("nome")
    m.add_argument("--senha")
    v = sub.add_parser("vendedor")
    v.add_argument("usuario")
    v.add_argument("nome")
    v.add_argument("--senha")
    sub.add_parser("enviar")
    sub.add_parser("resultados")
    s = sub.add_parser("sincronizar")
    s.add_argument("--a-cada", type=int, default=0, metavar="SEGUNDOS", help="repete a cada N segundos (0 = uma vez)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        cfg = carregar_config(args.config)
        return {"ping": cmd_ping, "motorista": cmd_motorista, "vendedor": cmd_vendedor, "enviar": cmd_enviar,
                "resultados": cmd_resultados, "sincronizar": cmd_sincronizar}[args.comando](cfg, args)
    except (ErroConector, DbfErro) as exc:
        log.error("%s", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
