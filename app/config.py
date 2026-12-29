"""Configuração do aplicativo.

Tudo que varia entre máquinas (segredos, pastas, token da API) vem de variáveis
de ambiente; os padrões servem para desenvolvimento local.
"""
from __future__ import annotations

import os
import secrets
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _bool(nome: str, padrao: bool = False) -> bool:
    valor = os.environ.get(nome)
    if valor is None:
        return padrao
    return valor.strip().lower() in {"1", "true", "sim", "yes", "on"}


def _decimal(nome: str):
    try:
        return float((os.environ.get(nome) or "").replace(",", "."))
    except ValueError:
        return None


def default_config(instance_dir: Path) -> dict:
    data_dir = os.environ.get("DELIVERY_DATA_DIR") or str(instance_dir / "data")
    return {
        # Segurança
        "SECRET_KEY": os.environ.get("DELIVERY_SECRET_KEY"),
        "API_TOKEN": os.environ.get("DELIVERY_API_TOKEN"),
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        # Em produção (HTTPS) defina DELIVERY_COOKIE_SECURE=1
        "SESSION_COOKIE_SECURE": _bool("DELIVERY_COOKIE_SECURE"),
        "PERMANENT_SESSION_LIFETIME": timedelta(hours=12),
        "LOGIN_MAX_FAILS": 5,
        "LOGIN_LOCK_SECONDS": 300,
        # Armazenamento: banco + arquivos (NF e fotos dos canhotos).
        # Trocar de servidor local para nuvem = apontar estas duas pastas/URLs.
        "DATA_DIR": data_dir,
        "DATABASE": os.environ.get("DELIVERY_DATABASE"),
        # Regras e limites
        "TIMEZONE": os.environ.get("DELIVERY_TIMEZONE", "America/Sao_Paulo"),
        # Endereço público do sistema (ex.: https://entregas.suaempresa.com.br). Entra nos links dos motoristas.
        "PUBLIC_BASE_URL": (os.environ.get("DELIVERY_PUBLIC_URL") or "").rstrip("/"),
        # Mapa e rota (Google Maps). A chave deve ser restrita ao seu domínio e ter limite de uso no Google Cloud.
        "GOOGLE_MAPS_KEY": os.environ.get("DELIVERY_GOOGLE_MAPS_KEY") or "",
        # Ponto de partida de toda rota (a empresa). Coordenadas em graus decimais, ex.: -23.5505 e -46.6333.
        "EMPRESA_NOME": os.environ.get("DELIVERY_EMPRESA_NOME", "Empresa"),
        "EMPRESA_ENDERECO": os.environ.get("DELIVERY_EMPRESA_ENDERECO", ""),
        "EMPRESA_LAT": _decimal("DELIVERY_EMPRESA_LAT"),
        "EMPRESA_LNG": _decimal("DELIVERY_EMPRESA_LNG"),
        "MAX_CONTENT_LENGTH": 25 * 1024 * 1024,
        "MAX_FOTO_BYTES": 12_000_000,   # foto do canhoto (celulares gravam de 2 a 8 MB)
        "MAX_REPORTE_CHARS": 2000,
        "MAX_DETALHE_CHARS": 500,       # detalhe de uma mercadoria com problema
    }


def load_secret_key(instance_dir: Path) -> str:
    """Chave de sessão persistida em instance/secret_key (criada na 1ª execução)."""
    instance_dir.mkdir(parents=True, exist_ok=True)
    arquivo = instance_dir / "secret_key"
    if arquivo.exists():
        return arquivo.read_text().strip()
    chave = secrets.token_hex(32)
    arquivo.write_text(chave)
    try:
        os.chmod(arquivo, 0o600)
    except OSError:
        pass
    return chave
