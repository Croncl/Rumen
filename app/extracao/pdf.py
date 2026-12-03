"""Abertura, diagnóstico, metadados e rasterização de PDFs."""

import os
import re
import tempfile
from contextlib import contextmanager

from app.extracao.validacao import eh_texto_valido


class ErroArquivo(ValueError):
    """Arquivo que não dá para ler (PDF danificado demais, por exemplo)."""


@contextmanager
def abrir_pdfplumber(pdf_path: str):
    """
    pdfplumber.open com reparo: PDFs com xref/trailer danificado ("No /Root
    object") que o pdfminer rejeita costumam ser reparados pelo PyMuPDF. Nesse
    caso, abre uma cópia regravada pelo PyMuPDF (o original não é alterado).
    """
    import pdfplumber
    try:
        pdf = pdfplumber.open(pdf_path)
        pdf.pages  # força a leitura da estrutura
    except Exception:  # noqa: BLE001 — qualquer falha do pdfminer: tenta reparar
        import fitz
        fd, copia = tempfile.mkstemp(suffix=".pdf")
        os.close(fd)
        try:
            with fitz.open(pdf_path) as doc:
                if not len(doc):
                    raise ErroArquivo("PDF danificado: nenhuma página legível.")
                doc.save(copia, garbage=3, deflate=True)
            pdf = pdfplumber.open(copia)
            try:
                yield pdf
            finally:
                pdf.close()
        finally:
            os.unlink(copia)
        return
    try:
        yield pdf
    finally:
        pdf.close()


def diagnosticar(pdf_path: str) -> dict:
    """Inspeciona o PDF e retorna relatório completo."""
    info = {
        "arquivo": pdf_path,
        "paginas": 0,
        "texto_extraivel": False,
        "fontes_ok": True,
        "parece_scan": False,
        "tem_imagens": False,
        "tem_tabelas": False,
        "metadados": {},
        "metodo_recomendado": "texto",
    }

    try:
        import fitz
        try:
            doc = fitz.open(pdf_path)
        except Exception as e:  # noqa: BLE001
            raise ErroArquivo(f"Não foi possível abrir o PDF: {e}") from e
        if not len(doc):
            raise ErroArquivo("PDF danificado ou vazio: nenhuma página legível.")
        info["reparado"] = bool(doc.is_repaired)
        info["paginas"] = len(doc)
        # páginas em paisagem: um dos sinais de apresentação (slides)
        info["fracao_paisagem"] = round(
            sum(1 for p in doc if p.rect.width > p.rect.height) / len(doc), 3)
        info["metadados"] = {k: v for k, v in doc.metadata.items() if v}

        amostras = []
        for i in range(min(5, len(doc))):
            texto = doc[i].get_text().strip()
            amostras.append(texto)
            if doc[i].get_images(full=True):
                info["tem_imagens"] = True

        texto_total = " ".join(amostras)
        
        # Remove espaços para contar apenas caracteres reais
        texto_limpo = re.sub(r'\s+', '', texto_total)
        total = max(len(texto_limpo), 1)
        
        # Valida se o texto é legível
        texto_eh_valido = eh_texto_valido(texto_total, min_caracteres=20)

        if total < 20:
            # Realmente não tem texto nenhum (scan puro sem OCR)
            info["parece_scan"] = True
            info["metodo_recomendado"] = "ocr"
        elif not texto_eh_valido:
            # Tem texto, mas está corrompido (encoding/fonte errada)
            info["fontes_ok"] = False
            info["texto_extraivel"] = False
            info["metodo_recomendado"] = "ocr"  # Força OCR
            print("   ⚠️  DETECTADO: Texto com encoding corrompido (fontes customizadas)")
            print("   💡 Usando OCR para extração confiável")
        else:
            # Texto legível
            info["texto_extraivel"] = True
            info["metodo_recomendado"] = "texto"
            
        info["formato_recomendado"] = "blocos" if info["tem_imagens"] else "txt"

        doc.close()
    except ImportError:
        print("⚠️  PyMuPDF não instalado: pip install pymupdf")

    try:
        with abrir_pdfplumber(pdf_path) as pdf:
            for page in pdf.pages[:5]:
                if page.extract_tables():
                    info["tem_tabelas"] = True
                    break
    except ImportError:
        pass
    except Exception as e:  # noqa: BLE001 — sem detecção de tabelas, o resto segue
        info["aviso_tabelas"] = f"Tabelas não verificadas: {e}"

    return info


def extrair_metadados(pdf_path: str) -> dict:
    """Retorna metadados completos do PDF."""
    try:
        import fitz
        doc = fitz.open(pdf_path)
        meta = dict(doc.metadata)
        meta["paginas_total"] = len(doc)
        doc.close()
        return meta
    except Exception as e:
        return {"erro": str(e)}


def rasterizar_paginas(pdf_path: str, paginas: list = None, dpi: int = 150, pasta_saida: str = None) -> list:
    """Rasteriza páginas do PDF como imagens PNG."""
    try:
        import fitz
    except ImportError:
        print("⚠️  PyMuPDF necessário: pip install pymupdf")
        return []

    doc = fitz.open(pdf_path)
    indices = paginas if paginas else range(len(doc))
    
    if pasta_saida:
        os.makedirs(pasta_saida, exist_ok=True)
    else:
        pasta_saida = tempfile.mkdtemp()
    
    imgs_path = []
    zoom = dpi / 72
    mat = fitz.Matrix(zoom, zoom)
    
    for i in indices:
        if i >= len(doc):
            continue
        page = doc[i]
        pix = page.get_pixmap(matrix=mat)
        img_path = os.path.join(pasta_saida, f"pagina_{i+1:04d}.png")
        pix.save(img_path)
        imgs_path.append(img_path)
    
    doc.close()
    return imgs_path
