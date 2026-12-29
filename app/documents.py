"""Arquivos do app: caminhos seguros, validação de PDFs (NF enviada pela empresa)
e da foto do canhoto assinado enviada pelo motorista."""
from __future__ import annotations

import io
import os
import secrets
import threading
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageOps

# O pdfium não é thread-safe: serializa o uso (o servidor de desenvolvimento é threaded).
_PDFIUM_LOCK = threading.Lock()
_FORMATOS_FOTO = {"JPEG", "PNG", "WEBP"}


class FotoInvalida(ValueError):
    pass


class DocumentoInvalido(ValueError):
    pass


# --------------------------------------------------------------------------- arquivos
def resolver(data_dir: Path, relativo: str | None) -> Path | None:
    """Caminho absoluto de um arquivo guardado, garantindo que fica dentro de data_dir."""
    if not relativo:
        return None
    base = Path(data_dir).resolve()
    alvo = (base / relativo).resolve()
    if not alvo.is_relative_to(base) or not alvo.is_file():
        return None
    return alvo


def salvar_atomico(destino: Path, dados: bytes) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporario = destino.with_name(f"{destino.name}.tmp-{secrets.token_hex(4)}")
    try:
        with open(temporario, "wb") as f:
            f.write(dados)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporario, destino)
    finally:
        temporario.unlink(missing_ok=True)


# --------------------------------------------------------------------------- PDFs
def validar_pdf(dados: bytes, max_bytes: int) -> int:
    """Confere cabeçalho, tamanho e se o PDF abre; devolve o número de páginas."""
    if not dados.startswith(b"%PDF-"):
        raise DocumentoInvalido("O arquivo não é um PDF.")
    if len(dados) > max_bytes:
        raise DocumentoInvalido("O PDF é grande demais.")
    try:
        with _PDFIUM_LOCK:
            pdf = pdfium.PdfDocument(dados)
            try:
                paginas = len(pdf)
            finally:
                pdf.close()
    except Exception:
        raise DocumentoInvalido("Não foi possível abrir o PDF (arquivo corrompido?).") from None
    if paginas < 1:
        raise DocumentoInvalido("O PDF não tem páginas.")
    return paginas


# --------------------------------------------------------------------------- foto do canhoto
def validar_foto(dados: bytes | None, max_bytes: int) -> bytes:
    """Confere a foto do canhoto assinado e devolve um JPEG normalizado.

    Aceita JPG, PNG ou WEBP; corrige a rotação do celular (EXIF), reduz para no máximo
    2000 px no maior lado e descarta metadados (como a localização da foto).
    """
    if not dados:
        raise FotoInvalida("Anexe a foto do canhoto assinado para finalizar.")
    if len(dados) > max_bytes:
        raise FotoInvalida(f"A foto é grande demais (máximo de {max_bytes // 1_000_000} MB).")
    try:
        with Image.open(io.BytesIO(dados)) as im:
            if im.format not in _FORMATOS_FOTO:
                raise FotoInvalida("Formato de imagem não aceito. Envie uma foto em JPG, PNG ou WEBP.")
            largura, altura = im.size
            if largura < 200 or altura < 200:
                raise FotoInvalida("A foto é pequena demais para ler o canhoto. Tire outra, mais de perto.")
            if largura * altura > 60_000_000:
                raise FotoInvalida("A foto tem resolução alta demais. Reduza o tamanho e envie de novo.")
            im = ImageOps.exif_transpose(im)
            rgb = im.convert("RGB")
    except FotoInvalida:
        raise
    except Exception:  # arquivo corrompido, truncado, bomba de descompressão etc.
        raise FotoInvalida("Não foi possível ler essa foto. Tire outra e envie de novo.") from None
    rgb.thumbnail((2000, 2000))
    saida = io.BytesIO()
    rgb.save(saida, format="JPEG", quality=85, optimize=True)
    return saida.getvalue()
