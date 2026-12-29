"""Leitor mínimo de arquivos .DBF (dBase III/IV, FoxPro/Clipper), somente leitura.

Sem dependências externas. Suporta os tipos mais comuns:
  C texto, N/F numérico, D data, L lógico, I inteiro (FoxPro), T data-hora (FoxPro).
Campos memo (M, G, B) são ignorados (valor None): não fazem parte do que o conector precisa.
Registros marcados como excluídos ('*') são pulados.
"""
from __future__ import annotations

import struct
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterator


class DbfErro(Exception):
    pass


def _campos(cab: bytes, f) -> list[tuple[str, str, int, int]]:
    campos = []
    while True:
        bloco = f.read(32)
        if len(bloco) < 32 or bloco[0] == 0x0D:
            break
        nome = bloco[:11].split(b"\x00", 1)[0].decode("ascii", "replace").strip()
        tipo = chr(bloco[11])
        tamanho = bloco[16]
        decimais = bloco[17]
        campos.append((nome, tipo, tamanho, decimais))
    if not campos:
        raise DbfErro("Arquivo DBF sem campos.")
    return campos


def _converter(tipo: str, bruto: bytes, decimais: int, encoding: str):
    if tipo == "C":
        return bruto.decode(encoding, "replace").rstrip(" \x00")
    if tipo in ("N", "F"):
        texto = bruto.decode("ascii", "ignore").strip()
        if not texto or texto.strip("*") == "":
            return None
        try:
            valor = Decimal(texto.replace(",", "."))
        except InvalidOperation:
            return None
        if decimais == 0 and valor == valor.to_integral_value():
            return int(valor)
        return float(valor)
    if tipo == "D":
        texto = bruto.decode("ascii", "ignore").strip()
        if len(texto) != 8 or not texto.isdigit() or texto == "00000000":
            return None
        try:
            return date(int(texto[:4]), int(texto[4:6]), int(texto[6:]))
        except ValueError:
            return None
    if tipo == "L":
        texto = bruto.decode("ascii", "ignore").strip().upper()
        if texto in ("T", "Y", "S"):
            return True
        if texto in ("F", "N"):
            return False
        return None
    if tipo == "I" and len(bruto) == 4:
        return struct.unpack("<i", bruto)[0]
    if tipo == "T" and len(bruto) == 8:
        dia, ms = struct.unpack("<ii", bruto)
        if dia == 0:
            return None
        return datetime(1, 1, 1) + timedelta(days=dia - 1721426, milliseconds=ms)
    return None


def ler_dbf(caminho: str | Path, encoding: str = "cp850") -> Iterator[dict]:
    """Gera um dicionário por registro (chaves = nomes dos campos em MAIÚSCULAS)."""
    caminho = Path(caminho)
    try:
        f = open(caminho, "rb")
    except OSError as exc:
        raise DbfErro(f"Não foi possível abrir {caminho}: {exc.strerror or exc}") from None
    with f:
        cab = f.read(32)
        if len(cab) < 32:
            raise DbfErro(f"{caminho.name}: arquivo muito pequeno para ser um DBF.")
        total = struct.unpack("<I", cab[4:8])[0]
        tam_cabecalho, tam_registro = struct.unpack("<HH", cab[8:12])
        if tam_registro < 2 or tam_cabecalho < 33:
            raise DbfErro(f"{caminho.name}: cabeçalho DBF inválido.")
        campos = _campos(cab, f)
        f.seek(tam_cabecalho)
        for _ in range(total):
            registro = f.read(tam_registro)
            if len(registro) < tam_registro:
                break
            if registro[0:1] == b"\x1a":  # marca de fim de arquivo
                break
            if registro[0:1] == b"*":  # excluído
                continue
            posicao = 1
            linha = {}
            for nome, tipo, tamanho, decimais in campos:
                bruto = registro[posicao:posicao + tamanho]
                posicao += tamanho
                linha[nome.upper()] = _converter(tipo, bruto, decimais, encoding)
            yield linha
