"""Comandos de linha: `flask --app run <comando>`."""
from __future__ import annotations

import click
from flask.cli import with_appcontext

from . import db as db_mod
from . import acesso, demo, integracao
from .services import ErroRegra


@click.command("init-db")
@with_appcontext
def init_db_command():
    """Cria as tabelas (seguro executar mais de uma vez)."""
    db_mod.init_db()
    click.echo("Banco pronto.")


@click.command("create-driver")
@click.argument("usuario")
@click.argument("nome")
@click.option("--senha", prompt=True, hide_input=True, confirmation_prompt=True, help="Mínimo de 8 caracteres.")
@with_appcontext
def create_driver_command(usuario, nome, senha):
    """Cria ou atualiza um motorista (USUARIO é o login; NOME aparece nas telas)."""
    try:
        resultado = integracao.upsert_motorista(db_mod.get_db(), usuario, nome, senha)
    except ErroRegra as exc:
        raise click.ClickException(exc.mensagem) from None
    click.echo(f"Motorista {usuario}: {resultado}.")


@click.command("create-vendor")
@click.argument("usuario")
@click.argument("nome")
@click.option("--senha", prompt=True, hide_input=True, confirmation_prompt=True, help="Mínimo de 8 caracteres.")
@with_appcontext
def create_vendor_command(usuario, nome, senha):
    """Cria ou atualiza um vendedor (USUARIO é o login; NOME aparece nas telas)."""
    try:
        resultado = integracao.upsert_vendedor(db_mod.get_db(), usuario, nome, senha)
    except ErroRegra as exc:
        raise click.ClickException(exc.mensagem) from None
    click.echo(f"Vendedor {usuario}: {resultado}.")


@click.command("seed-demo")
@with_appcontext
def seed_demo_command():
    """Cria dados fictícios (motorista 'lucas', vendedores 'marcos' e 'carla', embarques 01–04)."""
    from flask import current_app

    try:
        demo.criar_dados_demo(current_app)
    except ErroRegra as exc:
        raise click.ClickException(exc.mensagem) from None
    click.echo("Dados de demonstração criados.")
    click.echo("  Motorista: lucas / lucas1234")
    click.echo("  Vendedor:  marcos / marcos1234   (e carla / carla1234)")
    base = current_app.config.get("PUBLIC_BASE_URL") or "http://127.0.0.1:5000"
    click.echo("  Links diretos do motorista (abrem o embarque sem login):")
    for numero in ("01", "02"):
        try:
            e = acesso.garantir_link(db_mod.get_db(), numero)
        except ErroRegra:
            continue
        click.echo(f"    Embarque {numero}: {base}/e/{e['link_token']}")


@click.command("link-embarque")
@click.argument("numero")
@click.option("--regenerar", is_flag=True, help="Troca o código (o link antigo deixa de funcionar).")
@click.option("--liberar-aparelho", is_flag=True, help="Solta o aparelho preso (o mesmo link serve a outro celular).")
@with_appcontext
def link_embarque_command(numero, regenerar, liberar_aparelho):
    """Mostra (ou gera) o link direto do motorista para o embarque NUMERO."""
    from flask import current_app

    conexao = db_mod.get_db()
    try:
        if liberar_aparelho:
            acesso.liberar_aparelho(conexao, numero)
        e = acesso.garantir_link(conexao, numero, regenerar=regenerar)
    except ErroRegra as exc:
        raise click.ClickException(exc.mensagem) from None
    base = current_app.config.get("PUBLIC_BASE_URL") or "http://127.0.0.1:5000"
    click.echo(f"{base}/e/{e['link_token']}")


def init_app(app) -> None:
    app.cli.add_command(link_embarque_command)
    app.cli.add_command(init_db_command)
    app.cli.add_command(create_driver_command)
    app.cli.add_command(create_vendor_command)
    app.cli.add_command(seed_demo_command)
