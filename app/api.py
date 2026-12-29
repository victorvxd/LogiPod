"""API HTTP para o painel de controle (programa intermediário no servidor da empresa).

Autenticação: cabeçalho `Authorization: Bearer <DELIVERY_API_TOKEN>`.
Sem token configurado, a API fica desligada (503) — nunca aberta por esquecimento.
"""
from __future__ import annotations

import hmac

from flask import Blueprint, current_app, jsonify, request, send_file

from . import acesso, documents, integracao, rastreio, rota
from .db import get_db
from .services import ErroRegra

bp = Blueprint("api", __name__, url_prefix="/api/v1")


@bp.before_request
def _exigir_token():
    esperado = current_app.config.get("API_TOKEN")
    if not esperado:
        return jsonify(erro="API desativada: defina DELIVERY_API_TOKEN no servidor."), 503
    cabecalho = request.headers.get("Authorization", "")
    enviado = cabecalho[7:] if cabecalho[:7].lower() == "bearer " else ""
    if not hmac.compare_digest(enviado.encode(), esperado.encode()):
        resposta = jsonify(erro="Token inválido ou ausente.")
        resposta.headers["WWW-Authenticate"] = "Bearer"
        return resposta, 401
    return None


@bp.errorhandler(ErroRegra)
def _erro_regra(exc: ErroRegra):
    return jsonify(erro=exc.mensagem, codigo=exc.codigo), exc.http


@bp.get("/ping")
def ping():
    return jsonify(ok=True)


def _corpo_usuario(usuario: str, funcao):
    corpo = request.get_json(silent=True)
    if not isinstance(corpo, dict):
        raise ErroRegra("Envie um objeto JSON.", 422, "validacao")
    ativo = corpo.get("ativo")
    if ativo is not None and not isinstance(ativo, bool):
        raise ErroRegra("'ativo' deve ser verdadeiro ou falso.", 422, "validacao")
    senha = corpo.get("senha")
    if senha is not None and not isinstance(senha, str):
        raise ErroRegra("'senha' deve ser texto.", 422, "validacao")
    resultado = funcao(get_db(), usuario, corpo.get("nome"), senha, ativo)
    return jsonify(usuario=usuario, resultado=resultado), (201 if resultado == "criado" else 200)


@bp.put("/motoristas/<usuario>")
def motorista(usuario: str):
    return _corpo_usuario(usuario, integracao.upsert_motorista)


@bp.put("/vendedores/<usuario>")
def vendedor(usuario: str):
    return _corpo_usuario(usuario, integracao.upsert_vendedor)


@bp.put("/pedidos/<numero>")
def pedido(numero: str):
    resumo = integracao.upsert_pedido(get_db(), numero, request.get_json(silent=True))
    return jsonify(resumo), (201 if resumo["criado"] else 200)


def _link_json(e) -> dict:
    """Situação do link do embarque; o endereço só vem se o link existir e estiver ativo."""
    resposta = acesso.estado(e)
    if e["link_token"] is not None and e["link_status"] == "ativo":
        base = current_app.config.get("PUBLIC_BASE_URL") or request.host_url.rstrip("/")
        resposta["url"] = f"{base}/e/{e['link_token']}"
    return resposta


@bp.put("/embarques/<numero>")
def embarque(numero: str):
    resumo = integracao.upsert_embarque(get_db(), numero, request.get_json(silent=True))
    if resumo["criado"]:  # embarque novo já nasce com o link pronto para o gestor enviar
        e = acesso.garantir_link(get_db(), numero)
    else:
        e = get_db().execute("SELECT * FROM embarque WHERE numero = ?", (numero,)).fetchone()
    resumo["link"] = _link_json(e)  # situação atual do link (e o endereço, se ativo)
    return jsonify(resumo), (201 if resumo["criado"] else 200)


# --- link direto do motorista (acesso sem login) ---------------------------------------------
@bp.get("/embarques/<numero>/link")
def link_situacao(numero: str):
    e, _ = acesso.obter_estado(get_db(), numero)
    return jsonify(link=_link_json(e))


@bp.post("/embarques/<numero>/link")
def link_gerar(numero: str):
    """Gera o link (ou devolve o que já existe). Com {"regenerar": true} troca o código:
    o link antigo deixa de funcionar e o aparelho é solto."""
    corpo = request.get_json(silent=True) or {}
    e = acesso.garantir_link(get_db(), numero, regenerar=bool(corpo.get("regenerar")))
    return jsonify(link=_link_json(e)), 200


@bp.delete("/embarques/<numero>/link")
def link_cancelar(numero: str):
    return jsonify(link=_link_json(acesso.cancelar_link(get_db(), numero)))


@bp.post("/embarques/<numero>/link/reativar")
def link_reativar(numero: str):
    return jsonify(link=_link_json(acesso.reativar_link(get_db(), numero)))


@bp.post("/embarques/<numero>/link/liberar-aparelho")
def link_liberar_aparelho(numero: str):
    """O mesmo link volta a poder ser aberto em outro celular."""
    return jsonify(link=_link_json(acesso.liberar_aparelho(get_db(), numero)))


@bp.put("/pedidos/<numero>/documentos/<tipo>")
def documento(numero: str, tipo: str):
    return jsonify(integracao.anexar_documento(get_db(), current_app.config, numero, tipo, request.get_data()))


@bp.get("/resultados")
def resultados():
    try:
        limite = int(request.args.get("limite", 100))
    except ValueError:
        raise ErroRegra("'limite' deve ser inteiro.", 422, "validacao") from None
    return jsonify(integracao.resultados(get_db(), request.args.get("desde"), limite))


@bp.get("/embarques/<numero>/rota")
def rota_situacao(numero: str):
    """Rota do embarque: quem definiu (gestor/motorista), paradas numeradas, trajeto desenhado."""
    e = get_db().execute("SELECT * FROM embarque WHERE numero = ?", (numero,)).fetchone()
    if e is None:
        raise ErroRegra("Embarque não encontrado.", 404, "nao_encontrado")
    return jsonify(rota.obter(get_db(), current_app.config, e))


@bp.put("/embarques/<numero>/rota")
def rota_definir(numero: str):
    """O gestor define a ordem das paradas: {"pedidos": ["123", "125", "124"]}. O motorista não consegue alterar."""
    corpo = request.get_json(silent=True)
    pedidos = corpo.get("pedidos") if isinstance(corpo, dict) else None
    return jsonify(rota.definir_ordem_gestor(get_db(), numero, pedidos))


@bp.delete("/embarques/<numero>/rota")
def rota_remover(numero: str):
    return jsonify(rota.limpar_rota(get_db(), numero))


def _inteiro(nome: str, padrao=None):
    bruto = request.args.get(nome)
    if bruto in (None, ""):
        return padrao
    try:
        return int(bruto)
    except ValueError:
        raise ErroRegra(f"'{nome}' deve ser inteiro.", 422, "validacao") from None


@bp.get("/ocorrencias")
def ocorrencias():
    """Ocorrências do motorista, quase em tempo real: o painel repete a chamada passando o `cursor` recebido.

    Sem `apos` devolve só o cursor atual. `aguardar=20` segura a resposta até 20 s esperando algo novo.
    """
    try:
        espera = float(request.args.get("aguardar", 0))
    except ValueError:
        raise ErroRegra("'aguardar' deve ser número.", 422, "validacao") from None
    return jsonify(rastreio.ocorrencias(get_db(), _inteiro("apos"), _inteiro("limite", 100), espera))


@bp.get("/posicoes/ao-vivo")
def posicoes_ao_vivo():
    """Última posição de cada embarque em andamento (chave 'tempo real' do painel)."""
    return jsonify(motoristas=rastreio.ao_vivo(get_db()))


@bp.get("/embarques/<numero>/trajeto")
def trajeto(numero: str):
    """Rota feita pelo motorista (chave 'mostrar rota feita pelo motorista'). `apos` = último id recebido."""
    return jsonify(rastreio.trajeto(get_db(), numero, _inteiro("apos", 0), _inteiro("limite", 1000)))


@bp.get("/itens/<int:item_id>/arquivos/<tipo>")
def arquivo_do_item(item_id: int, tipo: str):
    if tipo != "foto-canhoto":
        raise ErroRegra("Tipo de arquivo desconhecido.", 404, "nao_encontrado")
    linha = get_db().execute(
        "SELECT foto_canhoto_arquivo AS arquivo FROM item_embarque WHERE id = ?", (item_id,)
    ).fetchone()
    caminho = documents.resolver(current_app.config["DATA_DIR"], linha["arquivo"]) if linha else None
    if caminho is None:
        raise ErroRegra("Arquivo não encontrado.", 404, "nao_encontrado")
    return send_file(caminho, mimetype="image/jpeg", download_name=f"item{item_id}_foto_canhoto.jpg")
