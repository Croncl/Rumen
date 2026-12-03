"""Extração de texto de PDF: PyMuPDF, pdftotext, OCR e cascata com fallback."""

import os
import re
import subprocess

from app.extracao.pdf import rasterizar_paginas
from app.extracao.validacao import validar_resultado_texto


def extrair_texto_pymupdf(pdf_path: str, paginas: list = None) -> dict:
    """Extrai texto com PyMuPDF, página a página."""
    import fitz
    doc = fitz.open(pdf_path)
    resultado = {}
    indices = paginas if paginas else range(len(doc))
    for i in indices:
        if i >= len(doc):
            continue
        resultado[i + 1] = doc[i].get_text("text").strip()
    doc.close()
    return resultado


def extrair_texto_pdftotext(pdf_path: str, paginas: list = None) -> dict:
    """Usa pdftotext (poppler) — melhor para layouts complexos."""
    resultado = {}
    if paginas:
        for i in paginas:
            cmd = ["pdftotext", "-f", str(i+1), "-l", str(i+1), "-layout", pdf_path, "-"]
            try:
                out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL)
                resultado[i+1] = out.decode("utf-8", errors="replace").strip()
            except Exception as e:
                resultado[i+1] = f"[ERRO: {e}]"
    else:
        try:
            out = subprocess.check_output(
                ["pdftotext", "-layout", pdf_path, "-"], stderr=subprocess.DEVNULL)
            for idx, txt in enumerate(out.decode("utf-8", errors="replace").split("\f")):
                resultado[idx+1] = txt.strip()
        except FileNotFoundError:
            print("⚠️  pdftotext não encontrado. Instale o poppler.")
    return resultado


def extrair_texto_ocr(pdf_path: str, paginas: list = None, dpi: int = 300) -> dict:
    """Extrai texto via OCR usando pytesseract."""
    try:
        import pytesseract
        from PIL import Image
    except ImportError:
        print("⚠️  pytesseract necessário: pip install pytesseract pillow")
        return {}

    resultado = {}
    imgs = rasterizar_paginas(pdf_path, paginas=paginas, dpi=dpi)
    
    for img_path in imgs:
        # o nome do arquivo carrega o número real da página (pagina_0012.png)
        num = int(re.search(r"pagina_(\d+)", os.path.basename(img_path)).group(1))
        try:
            with Image.open(img_path) as img:
                texto = pytesseract.image_to_string(img, lang="por+eng").strip()
            resultado[num] = texto
        except Exception as e:
            resultado[num] = f"[ERRO OCR: {e}]"
    
    return resultado


def extrair_texto_com_fallback(pdf_path: str, paginas: list = None, dpi: int = 300) -> tuple:
    """
    Extrai texto com fallback automático em cascata:
    1. Tenta PyMuPDF
    2. Se for lixo, tenta pdftotext
    3. Se ainda for lixo, faz OCR
    
    Retorna (resultado, metodo_usado).
    """
    print("\n🔍 Tentando extração com PyMuPDF...")
    resultado = extrair_texto_pymupdf(pdf_path, paginas)
    valido, proporcao, pags_ok = validar_resultado_texto(resultado)
    
    if valido:
        print(f"   ✅ PyMuPDF funcionou! ({proporcao*100:.1f}% caracteres válidos)")
        return resultado, "texto"
    
    print(f"   ⚠️  PyMuPDF retornou texto corrompido ({proporcao*100:.1f}% válido)")
    print("🔍 Tentando pdftotext (poppler)...")
    
    resultado = extrair_texto_pdftotext(pdf_path, paginas)
    valido, proporcao, pags_ok = validar_resultado_texto(resultado)
    
    if valido:
        print(f"   ✅ pdftotext funcionou! ({proporcao*100:.1f}% caracteres válidos)")
        return resultado, "pdftotext"
    
    print(f"   ⚠️  pdftotext também retornou texto corrompido ({proporcao*100:.1f}% válido)")
    print("🔍 Usando OCR (pytesseract) — isso pode demorar um pouco...")
    
    resultado = extrair_texto_ocr(pdf_path, paginas, dpi=dpi)
    valido, proporcao, pags_ok = validar_resultado_texto(resultado)
    
    if valido:
        print(f"   ✅ OCR funcionou! ({proporcao*100:.1f}% caracteres válidos)")
        return resultado, "ocr"
    
    print(f"   ⚠️  OCR também não conseguiu texto legível ({proporcao*100:.1f}% válido)")
    print("   💡 O PDF pode ser uma imagem de baixa qualidade ou ter proteção especial")
    return resultado, "ocr"
