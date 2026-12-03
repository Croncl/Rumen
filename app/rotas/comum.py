"""Funções compartilhadas pelas rotas: upload, páginas, tipo de arquivo, pix2tex."""

import os
import tempfile
from pathlib import Path
from typing import Optional

from fastapi import HTTPException, UploadFile

from app import extracao as ext

MAX_UPLOAD_MB = int(os.getenv("RUMEN_MAX_UPLOAD_MB", "200"))


def eh_ipynb(filename: str) -> bool:
    return Path(filename).suffix.lower() == ".ipynb"

def eh_imagem(filename: str) -> bool:
    return Path(filename).suffix.lower() in [".png", ".jpg", ".jpeg", ".webp"]


async def salvar_upload(upload: UploadFile) -> Path:
    """Salva o upload em arquivo temporário (em pedaços, com limite de tamanho)."""
    suffix = Path(upload.filename or "").suffix
    limite = MAX_UPLOAD_MB * 1024 * 1024
    total = 0
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        caminho = Path(tmp.name)
        while bloco := await upload.read(1 << 20):
            total += len(bloco)
            if total > limite:
                tmp.close()
                caminho.unlink(missing_ok=True)
                raise HTTPException(status_code=413,
                                    detail=f"Arquivo maior que {MAX_UPLOAD_MB} MB.")
            tmp.write(bloco)
    return caminho


def ler_paginas(paginas_str: Optional[str]) -> Optional[list]:
    if not paginas_str or paginas_str.strip().lower() == "string":
        return None
    try:
        return ext.parse_paginas(paginas_str)
    except ValueError as e:
        raise HTTPException(
            status_code=422,
            detail=f"Parâmetro 'paginas' inválido: {e}. "
                   "Exemplos válidos: '1-10', '1,5,10', '1-5,8,12-20'.",
        )


def exigir_pix2tex(formulas: bool) -> None:
    from app import formulas as fm
    if formulas and not fm.disponivel():
        raise HTTPException(status_code=503, detail="pix2tex não está instalado no servidor "
                            "(necessário para formulas=true).")


def pix2tex_disponivel() -> bool:
    """Fórmulas → LaTeX rodam em Python (pix2tex), fora do Ollama."""
    from app import formulas as fm
    return fm.disponivel()
