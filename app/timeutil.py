"""Datas e horas: guardadas em UTC, exibidas no fuso configurado."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo


def agora() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    """UTC com microssegundos e largura fixa: ordena corretamente como texto."""
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def parse(valor: str | datetime) -> datetime:
    dt = valor if isinstance(valor, datetime) else datetime.fromisoformat(valor)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def instante_do_cliente(valor, agora_servidor: datetime | None = None, max_dias: int = 7) -> datetime:
    """Hora em que o motorista fez a ação (pode chegar horas depois, se estava sem internet).

    Hora inválida, no futuro (além de 5 min de tolerância do relógio do celular) ou mais antiga
    que `max_dias` não é confiável: vale a hora do servidor.
    """
    agora_servidor = agora_servidor or agora()
    if not valor or not isinstance(valor, str):
        return agora_servidor
    try:
        dt = parse(valor)
    except ValueError:
        return agora_servidor
    if dt > agora_servidor + timedelta(minutes=5) or dt < agora_servidor - timedelta(days=max_dias):
        return agora_servidor
    return min(dt, agora_servidor)


def local(valor: str | datetime, fuso: str) -> datetime:
    return parse(valor).astimezone(ZoneInfo(fuso))


def registrar_filtros(app) -> None:
    fuso = app.config["TIMEZONE"]

    @app.template_filter("data_br")
    def data_br(valor):
        """'2026-09-23' -> '23/09/26' (como no protótipo)."""
        try:
            return date.fromisoformat(str(valor)).strftime("%d/%m/%y")
        except ValueError:
            return str(valor or "")

    @app.template_filter("datahora_br")
    def datahora_br(valor):
        if not valor:
            return ""
        try:
            return local(valor, fuso).strftime("%d/%m/%Y %H:%M")
        except ValueError:
            return str(valor)
