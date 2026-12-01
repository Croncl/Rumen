"""
Rumen — app/extractor.py  v2.2
───────────────────────────────────────────────────────────────
Motor de extração local para PDFs e Jupyter Notebooks (.ipynb).
Usado diretamente via CLI ou importado pela API FastAPI (app/main.py).

CAPACIDADES:
  ✅ Extração de texto (PyMuPDF / pdftotext)
  ✅ Fallback automático para OCR quando encoding está corrompido
  ✅ Extração de imagens/figuras embutidas no PDF (base64 → inline no HTML)
  ✅ Suporte a Jupyter Notebooks (.ipynb) — markdown, código e outputs
  ✅ Detecção de legendas próximas às figuras
  ✅ OCR em imagens com texto (pytesseract — opcional)
  ✅ Detecção de headings por tamanho de fonte
  ✅ Extração de metadados (título, autor, criador, datas)
  ✅ Extração de tabelas (pdfplumber)
  ✅ Detecção de estrutura (capítulos, seções, notas de rodapé)
  ✅ Geração de HTML dark-theme completo com figuras inline
  ✅ Geração de blocos JSON para envio gradual ao Claude / GPT
  ✅ Diagnóstico completo do arquivo

INSTALAÇÃO:
  pip install -r requirements.txt
  # Linux: sudo apt install poppler-utils tesseract-ocr tesseract-ocr-por
  # Mac:   brew install poppler tesseract

USO (CLI):
  python -m app.extractor livro.pdf
  python -m app.extractor livro.pdf --html
  python -m app.extractor notebook.ipynb --modo blocos --tokens 3000
  python -m app.extractor livro.pdf --diagnostico
"""

import sys
import os
import re
import json
import base64
import argparse
import subprocess
import tempfile
import io
from contextlib import contextmanager
from pathlib import Path
from io import BytesIO

# Configura encoding para UTF-8 no Windows (evita erro com emojis)
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')


# ══════════════════════════════════════════════════════════════
# 0. VALIDAÇÃO DE TEXTO (NOVO - CRÍTICO)
# ══════════════════════════════════════════════════════════════

def eh_texto_valido(texto: str, min_caracteres: int = 30) -> bool:
    """
    Detecta se o texto extraído é legível ou se está corrompido
    (encoding/fonte errada — típico de PDFs do Portal da Transparência).
    
    Retorna True se o texto parece legível, False se parece lixo.
    """
    if not texto:
        return False
    
    # Remove espaços em branco
    limpo = re.sub(r'\s+', '', texto)
    if len(limpo) < min_caracteres:
        return False
    
    # Conta caracteres válidos (letras, números, pontuação, acentos latinos)
    chars_validos = 0
    for c in limpo:
        code = ord(c)
        # Letras ASCII, números, pontuação comum
        if 32 <= code <= 126:
            chars_validos += 1
        # Letras acentuadas latinas (Português, Espanhol, etc.)
        elif 192 <= code <= 255 and code not in [215, 247]:
            chars_validos += 1
        # Caracteres Unicode comuns (citações, travessões, elipse, etc.)
        elif 0x2000 <= code <= 0x206F:
            chars_validos += 1
        # Símbolos monetários e outros comuns
        elif c in "€£¥¢₹₽₩₪₱₦₵₡₲₴₸₺₼₽₾₿":
            chars_validos += 1
    
    proporcao = chars_validos / len(limpo)
    
    # Se menos de 75% dos caracteres são válidos, provavelmente é lixo
    return proporcao >= 0.75


def validar_resultado_texto(resultado: dict) -> tuple:
    """
    Valida o dicionário de texto extraído.
    Retorna (eh_valido, proporcao_media, paginas_validas).
    """
    if not resultado:
        return False, 0.0, 0
    
    textos_validos = 0
    total_proporcao = 0.0
    total_paginas = 0
    
    for pag, texto in resultado.items():
        if not texto or len(texto.strip()) < 10:
            continue
        total_paginas += 1
        
        limpo = re.sub(r'\s+', '', texto)
        if len(limpo) < 10:
            continue
        
        chars_validos = sum(1 for c in limpo if (
            32 <= ord(c) <= 126 or 
            (192 <= ord(c) <= 255 and ord(c) not in [215, 247]) or
            0x2000 <= ord(c) <= 0x206F
        ))
        proporcao = chars_validos / len(limpo)
        total_proporcao += proporcao
        
        if proporcao >= 0.75:
            textos_validos += 1
    
    if total_paginas == 0:
        return False, 0.0, 0
    
    media = total_proporcao / total_paginas
    return media >= 0.75, media, textos_validos


# ══════════════════════════════════════════════════════════════
# 1. DIAGNÓSTICO
# ══════════════════════════════════════════════════════════════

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


# ══════════════════════════════════════════════════════════════
# 2. METADADOS
# ══════════════════════════════════════════════════════════════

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


# ══════════════════════════════════════════════════════════════
# 3. EXTRAÇÃO DE TEXTO
# ══════════════════════════════════════════════════════════════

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


# ══════════════════════════════════════════════════════════════
# 4. EXTRAÇÃO DE FIGURAS / IMAGENS
# ══════════════════════════════════════════════════════════════

def extrair_figuras(pdf_path: str, paginas: list = None,
                    tamanho_minimo_kb: int = 5,
                    descrever_com_ocr: bool = False) -> list:
    """
    Extrai todas as imagens embutidas no PDF.

    Cada figura retornada contém:
      pagina, indice, largura, altura, formato, tamanho_kb,
      base64 (para embed inline no HTML), legenda_proxima, ocr_texto
    """
    try:
        import fitz
    except ImportError:
        print("⚠️  PyMuPDF necessário: pip install pymupdf")
        return []

    doc = fitz.open(pdf_path)
    figuras = []
    indices = paginas if paginas else range(len(doc))

    for i in indices:
        if i >= len(doc):
            continue
        page = doc[i]
        imgs = page.get_images(full=True)
        blocos_texto = page.get_text("blocks")

        for img_idx, img_info in enumerate(imgs):
            xref = img_info[0]
            try:
                base_image = doc.extract_image(xref)
            except Exception:
                continue

            dados = base_image["image"]
            fmt   = base_image["ext"]
            w, h  = base_image["width"], base_image["height"]
            kb    = len(dados) / 1024

            # Filtra imagens minúsculas (ícones, ornamentos)
            if kb < tamanho_minimo_kb or w < 50 or h < 50:
                continue

            mime = "image/png" if fmt == "png" else "image/jpeg"
            b64  = base64.b64encode(dados).decode("utf-8")

            legenda = _detectar_legenda(blocos_texto)
            ocr_txt = _ocr_em_imagem(dados, fmt) if descrever_com_ocr else ""

            figuras.append({
                "pagina": i + 1,
                "indice": img_idx + 1,
                "largura": w,
                "altura": h,
                "formato": fmt,
                "tamanho_kb": round(kb, 1),
                "mime": mime,
                "base64": b64,
                "legenda_proxima": legenda,
                "ocr_texto": ocr_txt,
            })
            print(f"   📷 pág {i+1} | fig {img_idx+1} | {w}×{h}px | {kb:.1f}KB")

    doc.close()
    print(f"\n   Total: {len(figuras)} figura(s) extraída(s)")
    return figuras


def _detectar_legenda(blocos_texto: list) -> str:
    """
    Heurística: detecta legendas pelo padrão textual
    (Figura X, Fig. X, Gráfico X, Fonte:, etc.)
    """
    padrao = re.compile(
        r'^(fig(ura)?\.?\s*\d|imagem\s*\d|gráfico\s*\d|tabela\s*\d|'
        r'quadro\s*\d|fonte[\s:]|source[\s:]|ilustração)',
        re.IGNORECASE
    )
    for bloco in blocos_texto:
        if len(bloco) >= 5:
            texto = str(bloco[4]).strip()
            if padrao.match(texto):
                return texto[:200]
    return ""


def _ocr_em_imagem(dados_img: bytes, fmt: str) -> str:
    """Aplica OCR na imagem para extrair texto interno (gráficos, diagramas)."""
    try:
        import pytesseract
        from PIL import Image
        img = Image.open(BytesIO(dados_img))
        return pytesseract.image_to_string(img, lang="por+eng").strip()
    except Exception:
        return ""


# ══════════════════════════════════════════════════════════════
# 5. TABELAS
# ══════════════════════════════════════════════════════════════

def _tabela_para_html(dados: list) -> str:
    html = ['<table class="extracted-table">']
    for r, linha in enumerate(dados):
        tag = "th" if r == 0 else "td"
        html.append("<tr>")
        for c in linha:
            html.append(f"  <{tag}>{str(c or '').strip()}</{tag}>")
        html.append("</tr>")
    html.append("</table>")
    return "\n".join(html)


def _tabela_para_csv(dados: list) -> str:
    """Converte tabela para formato CSV com escape de aspas."""
    import csv
    import io
    
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\n')
    for linha in dados:
        # Sanitizar: converter None/vazio, escapar aspas
        row = [str(c).strip() if c else "" for c in linha]
        writer.writerow(row)
    return buf.getvalue().strip()


def extrair_tabelas(pdf_path: str, paginas: list = None, ocr_fallback: bool = False, dpi: int = 200) -> list:
    """
    Extrai tabelas com pdfplumber. Se `ocr_fallback` for True e nenhuma tabela
    para a página for encontrada, tenta rasterizar a página e extrair uma
    tabela via OCR (pytesseract) com heurística simples.
    Retorna lista com dados brutos e HTML pronto para embed.
    """
    try:
        import pdfplumber
    except ImportError:
        print("⚠️  pdfplumber necessário: pip install pdfplumber")
        return []

    tabelas = []
    with abrir_pdfplumber(pdf_path) as pdf:
        nums = paginas if paginas else range(len(pdf.pages))
        for i in nums:
            if i >= len(pdf.pages):
                continue

            found = False
            page = pdf.pages[i]
            # Prefer table objects with bbox when available
            tables_found = []
            try:
                tables_found = page.find_tables() or []
            except Exception:
                # Older pdfplumber may not have find_tables; fallback to extract_tables
                try:
                    raw = page.extract_tables()
                    for idx, tbl in enumerate(raw):
                        tables_found.append(tbl)
                except Exception:
                    tables_found = []

            for t_idx, tbl_obj in enumerate(tables_found):
                # tbl_obj may be a Table object (with .extract and .bbox) or raw list
                try:
                    if hasattr(tbl_obj, "extract"):
                        tbl = tbl_obj.extract()
                        bbox = getattr(tbl_obj, "bbox", None)
                    else:
                        tbl = tbl_obj
                        bbox = None
                except Exception:
                    continue

                tbl = [l for l in tbl if any(c for c in l if c)]
                if len(tbl) < 2:
                    continue

                pagina_h = getattr(page, "height", None)
                top = None
                if bbox and isinstance(bbox, (list, tuple)) and len(bbox) == 4:
                    # bbox is (x0, top, x1, bottom) in pdfplumber
                    top = float(bbox[1])

                tabelas.append({
                    "pagina": i + 1,
                    "indice": t_idx + 1,
                    "linhas": len(tbl),
                    "colunas": max(len(l) for l in tbl),
                    "dados": tbl,
                    "html": _tabela_para_html(tbl),
                    "fonte": "pdfplumber",
                    "bbox": bbox,
                    "top": top,
                    "page_height": pagina_h,
                })
                if tbl and tbl[0]:
                    print(f"   📊 pág {i+1} | {len(tbl)} × {len(tbl[0])}")
                else:
                    print(f"   📊 pág {i+1} | {len(tbl)} linhas")
                found = True

            # Fallback OCR: rasterizar página e tentar extrair tabela do texto
            if not found and ocr_fallback:
                imgs = rasterizar_paginas(pdf_path, paginas=[i], dpi=dpi)
                for img_path in imgs:
                    try:
                        from PIL import Image
                        import pytesseract
                        img = Image.open(img_path)
                        # PSM 6 - assume a single uniform block of text
                        txt = pytesseract.image_to_string(img, lang="por+eng", config='--psm 6')
                        rows = _parse_table_text_to_rows(txt)
                        if rows and len(rows) >= 2:
                            tabelas.append({
                                "pagina": i + 1,
                                "indice": 1,
                                "linhas": len(rows),
                                "colunas": max(len(r) for r in rows),
                                "dados": rows,
                                "html": _tabela_para_html(rows),
                                "fonte": "ocr",
                                "heuristica_conf": "low",
                                "bbox": None,
                                "top": None,
                                "page_height": None,
                            })
                            print(f"   📊 OCR pág {i+1} ✓ | {len(rows)} × {len(rows[0])}")
                            break
                    except Exception:
                        continue

    return tabelas


def _parse_table_text_to_rows(text: str) -> list:
    """Tenta converter texto (OCR) em linhas de tabela (lista de listas).
    Estratégia simples: detectar delimitador (vírgula, tab) ou split por 2+ espaços.
    """
    import re
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines:
        return []

    # Detect delimiter
    comma_count = sum(1 for l in lines[:10] if "," in l)
    tab_count = sum(1 for l in lines[:10] if "\t" in l)
    if comma_count >= max(1, len(lines[:10])//3):
        delim = ","
    elif tab_count > 0:
        delim = "\t"
    else:
        delim = None

    rows = []
    if delim:
        for l in lines:
            rows.append([c.strip() for c in l.split(delim)])
        return rows

    # Fallback: split on 2+ spaces (fixed width-like)
    for l in lines:
        parts = re.split(r"\s{2,}", l)
        if len(parts) >= 2:
            rows.append([p.strip() for p in parts])

    # If still one-column, try splitting by single space and heuristics (last resort)
    if rows and max(len(r) for r in rows) >= 2:
        return rows

    # try naive split by single space if consistent cols detected
    candidate = [l.split() for l in lines]
    maxcols = max(len(r) for r in candidate)
    if maxcols > 1:
        return candidate

    return []


# ══════════════════════════════════════════════════════════════
# 6. HEADINGS
# ══════════════════════════════════════════════════════════════

def extrair_headings(pdf_path: str) -> list:
    """Detecta títulos por tamanho de fonte relativo ao corpo."""
    try:
        import fitz
    except ImportError:
        return []

    doc = fitz.open(pdf_path)
    todos_tam = []
    for page in doc:
        for b in page.get_text("dict")["blocks"]:
            if b.get("type") != 0:
                continue
            for l in b.get("lines", []):
                for s in l.get("spans", []):
                    if s.get("size", 0) > 0:
                        todos_tam.append(s["size"])

    medio = sorted(todos_tam)[len(todos_tam)//2] if todos_tam else 11
    headings = []

    for i, page in enumerate(doc):
        for b in page.get_text("dict")["blocks"]:
            if b.get("type") != 0:
                continue
            for l in b.get("lines", []):
                for s in l.get("spans", []):
                    tam = s.get("size", 0)
                    txt = s.get("text", "").strip()
                    negrito = "Bold" in s.get("font", "")
                    if txt and (tam > medio * 1.2 or (negrito and len(txt) < 100)):
                        razao = tam / max(medio, 1)
                        nivel = 1 if razao >= 1.8 else 2 if razao >= 1.4 else 3 if razao >= 1.2 else 4
                        headings.append({
                            "pagina": i + 1,
                            "texto": txt,
                            "tamanho": round(tam, 1),
                            "negrito": negrito,
                            "nivel": nivel,
                        })
    doc.close()
    return headings


# ══════════════════════════════════════════════════════════════
# 7. RASTERIZAÇÃO & OCR DE PÁGINAS
# ══════════════════════════════════════════════════════════════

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


# ══════════════════════════════════════════════════════════════
# 8. GERAÇÃO DE HTML
# ══════════════════════════════════════════════════════════════

def gerar_html(resultado: dict, figs_extraidas: list, tabs_extraidas: list, 
               headings: list, metadados: dict, caminho_saida: str, is_ipynb: bool = False):
    """Gera HTML dark-theme completo com figuras e tabelas inline."""
    
    titulo = metadados.get("title") or Path(caminho_saida).stem
    autor = metadados.get("author") or "Desconhecido"
    
    # Agrupar figuras e tabelas por página
    figs_pag = {}
    for fig in figs_extraidas:
        figs_pag.setdefault(fig["pagina"], []).append(fig)
    
    tabs_pag = {}
    for tab in tabs_extraidas:
        tabs_pag.setdefault(tab["pagina"], []).append(tab)

    # Sidebar navigation
    nav_items = ""
    for h in headings[:50]:
        slug   = re.sub(r'[^a-z0-9]', '-', h["texto"].lower())[:40]
        indent = (h["nivel"] - 1) * 14
        nav_items += (
            f'<a href="#{slug}" class="nav-h{h["nivel"]}" '
            f'style="padding-left:{indent+10}px">{h["texto"][:55]}</a>\n'
        )
    if not nav_items:
        nav_items = '<span class="nav-empty">Índice não disponível<br>(fontes com encoding customizado)</span>'

    # Conteúdo principal
    conteudo = ""
    for pag in sorted(resultado.keys()):
        texto = resultado[pag]
        
        conteudo += f'\n<div class="page-block">\n'
        lbl = "Célula" if is_ipynb else "Pág."
        conteudo += f'<span class="page-num">{lbl} {pag}</span>\n'

        if is_ipynb:
            blocos = texto.split("```")
            for i, b in enumerate(blocos):
                if i % 2 == 1:
                    linhas = b.split('\n', 1)
                    if len(linhas) > 1 and not linhas[0].isspace() and linhas[0].strip() in ["python", "bash", "json", "js"]:
                        codigo = linhas[1]
                    else:
                        codigo = b
                    codigo = codigo.replace("<", "&lt;").replace(">", "&gt;")
                    conteudo += f'<pre><code>{codigo}</code></pre>\n'
                else:
                    pars = [p.strip() for p in b.split("\n\n") if p.strip()]
                    for par in pars:
                        conteudo += f'<p>{par.replace(chr(10), "<br>")}</p>\n'
        else:
            pars  = [p.strip() for p in texto.split("\n\n") if p.strip()]
            for par in pars:
                linhas = par.split("\n")
                if par.startswith("$$"):   # fórmula em LaTeX (formulas=true)
                    eq = par.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                    conteudo += f'<div class="eq">{eq}</div>\n'
                elif len(linhas) == 1 and par.isupper() and 3 < len(par) < 80:
                    slug = re.sub(r'[^a-z0-9]', '-', par.lower())[:40]
                    conteudo += f'<h2 id="{slug}">{par}</h2>\n'
                elif len(linhas) == 1 and 5 < len(par) < 90 and not par.endswith("."):
                    slug = re.sub(r'[^a-z0-9]', '-', par.lower())[:40]
                    conteudo += f'<h3 id="{slug}">{par}</h3>\n'
                else:
                    conteudo += f'<p>{par.replace(chr(10), " ")}</p>\n'

        # Figuras desta página
        for fig in figs_pag.get(pag, []):
            leg  = fig.get("legenda_proxima") or f"Figura {fig['indice']} — Página {pag}"
            ocr  = fig.get("ocr_texto", "")
            ocr_html = f'<p class="fig-ocr">🔍 <em>Texto na imagem:</em> {ocr}</p>' if ocr else ""
            conteudo += f"""
<figure class="fig-block">
  <img src="data:{fig['mime']};base64,{fig['base64']}"
       alt="{leg}" loading="lazy" />
  <figcaption>
    <span class="fig-label">Fig. {fig['indice']}</span> {leg}
    {ocr_html}
    <span class="fig-meta">{fig['largura']}×{fig['altura']}px · {fig['tamanho_kb']}KB · {fig['formato'].upper()}</span>
  </figcaption>
</figure>
"""

        # Tabelas desta página
        for tab in tabs_pag.get(pag, []):
            conteudo += f"""
<div class="tab-block">
  <p class="tab-label">📊 Tabela {tab['indice']} — Página {pag}
    &nbsp;·&nbsp; {tab['linhas']} linhas × {tab['colunas']} colunas
  </p>
  <div class="tab-scroll">{tab['html']}</div>
</div>
"""
        conteudo += "</div>\n"

    # KaTeX renderiza as fórmulas $$...$$ (offline, o LaTeX aparece como texto)
    katex_head = ""
    if any("$$" in (t or "") for t in resultado.values()):
        k = "https://cdnjs.cloudflare.com/ajax/libs/KaTeX/0.16.9"
        katex_head = (
            f'<link rel="stylesheet" href="{k}/katex.min.css">\n'
            f'<script defer src="{k}/katex.min.js"></script>\n'
            f'<script defer src="{k}/contrib/auto-render.min.js" onload="renderMathInElement('
            "document.body,{delimiters:[{left:'$$',right:'$$',display:true}],throwOnError:false})"
            '"></script>')

    html = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1.0"/>
<title>{titulo}</title>
<style>
*,*::before,*::after{{box-sizing:border-box;margin:0;padding:0}}
:root{{
  --bg:#1e1e2e;--bg2:#181825;--bg3:#11111b;
  --tx:#cdd6f4;--mt:#6c7086;
  --gn:#a6e3a1;--pk:#f38ba8;--yw:#f9e2af;
  --bl:#89b4fa;--mv:#cba6f7;--tl:#94e2d5;
  --br:#313244;
}}
html{{scroll-behavior:smooth}}
body{{background:var(--bg);color:var(--tx);font-family:'Georgia',serif;font-size:1.05rem;line-height:1.85}}
::-webkit-scrollbar{{width:6px}}
::-webkit-scrollbar-track{{background:var(--bg3)}}
::-webkit-scrollbar-thumb{{background:var(--br);border-radius:3px}}
.layout{{display:grid;grid-template-columns:250px 1fr;min-height:100vh}}
/* NAV */
nav{{position:sticky;top:0;height:100vh;overflow-y:auto;background:var(--bg2);
     border-right:1px solid var(--br);padding:1.4rem 1rem;display:flex;flex-direction:column;gap:.18rem}}
.brand{{font-size:.95rem;color:var(--gn);margin-bottom:1rem;padding-bottom:.8rem;
        border-bottom:1px solid var(--br);line-height:1.45}}
.brand small{{display:block;color:var(--mt);font-size:.72rem;margin-top:.25rem}}
nav a{{color:var(--mt);text-decoration:none;font-size:.8rem;padding:.32rem .55rem;
       border-radius:4px;border-left:2px solid transparent;
       transition:all .14s;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
nav a:hover{{color:var(--tx);background:#fff8;border-left-color:var(--pk)}}
.nav-h1{{color:var(--gn)!important;font-size:.85rem!important}}
.nav-h2{{color:var(--bl)!important}}
.nav-empty{{font-size:.78rem;color:var(--mt);padding:.5rem;line-height:1.6}}
/* MAIN */
main{{max-width:800px;margin:0 auto;padding:2.5rem 2.8rem 5rem}}
/* HEADER */
.doc-hdr{{background:linear-gradient(135deg,#1a1a2e,#0f3460);border:1px solid var(--br);
          border-radius:10px;padding:2rem;margin-bottom:2rem}}
.doc-hdr h1{{font-size:1.9rem;color:var(--gn);font-weight:normal;margin-bottom:.25rem}}
.doc-hdr .aut{{color:var(--mv);font-style:italic;margin-bottom:.8rem}}
.badges{{display:flex;flex-wrap:wrap;gap:.5rem;margin-top:.8rem}}
.badge{{background:#fff0d;border:1px solid var(--br);border-radius:16px;
        padding:.2rem .65rem;font-size:.75rem;color:var(--mt);font-family:monospace}}
.badge b{{color:var(--yw)}}
/* TEXTO */
h2{{font-family:'Palatino Linotype',serif;font-size:1.55rem;color:var(--gn);
    font-weight:normal;margin:2.5rem 0 .5rem;
    padding-bottom:.35rem;border-bottom:1px solid var(--br)}}
h3{{font-family:'Palatino Linotype',serif;font-size:1.1rem;color:var(--pk);
    font-weight:normal;margin:1.8rem 0 .45rem}}
p{{margin-bottom:.95rem}}
.page-block{{margin-bottom:1.2rem;position:relative}}
.page-num{{font-family:monospace;font-size:.68rem;color:var(--mt);
           border:1px solid var(--br);border-radius:10px;
           padding:.12rem .45rem;margin-bottom:.4rem;display:inline-block}}
/* FIGURAS */
.fig-block{{background:var(--bg2);border:1px solid var(--br);border-radius:10px;
            padding:1.2rem;margin:2rem 0;text-align:center}}
.fig-block img{{max-width:100%;height:auto;border-radius:6px;
                box-shadow:0 4px 24px #0006}}
figcaption{{margin-top:.75rem;font-size:.83rem;color:var(--mt);text-align:left}}
.fig-label{{background:var(--mv)20;border:1px solid var(--mv)50;color:var(--mv);
            border-radius:4px;padding:.08rem .38rem;font-size:.7rem;
            font-family:monospace;margin-right:.4rem}}
.fig-meta{{display:block;font-family:monospace;font-size:.68rem;
           color:var(--br);margin-top:.3rem}}
.fig-ocr{{font-size:.82rem;background:var(--bg3);border-radius:4px;
          padding:.45rem .65rem;margin-top:.4rem;color:var(--tx)}}
/* TABELAS */
.tab-block{{margin:2rem 0}}
.tab-label{{font-family:monospace;font-size:.74rem;color:var(--tl);margin-bottom:.5rem}}
.tab-scroll{{overflow-x:auto}}
.extracted-table{{width:100%;border-collapse:collapse;font-size:.86rem}}
.extracted-table th{{background:var(--br);color:var(--gn);padding:.55rem .75rem;
                     text-align:left;border-bottom:2px solid var(--gn)50}}
.extracted-table td{{padding:.45rem .75rem;border-bottom:1px solid var(--br);color:var(--tx)}}
.extracted-table tr:hover td{{background:#fff4}}
/* STATS */
.stats{{display:flex;flex-wrap:wrap;gap:.5rem;margin-bottom:1.8rem;
        padding:.9rem 1rem;background:var(--bg2);border:1px solid var(--br);border-radius:8px}}
@media(max-width:768px){{
  .layout{{grid-template-columns:1fr}}
  nav{{position:static;height:auto}}
  main{{padding:1.5rem 1rem}}
}}
::selection{{background:var(--mv);color:var(--bg3)}}
.eq{{margin:1rem 0;overflow-x:auto;overflow-y:hidden}}
</style>
{katex_head}
</head>
<body>
<div class="layout">
<nav>
  <div class="brand">{titulo}<small>{autor}</small></div>
  {nav_items}
</nav>
<main>
  <div class="doc-hdr">
    <h1>{titulo}</h1>
    <p class="aut">{autor}</p>
    <div class="badges">
      <span class="badge">Páginas: <b>{metadados.get('paginas_total','?')}</b></span>
      <span class="badge">Figuras: <b>{len(figs_extraidas)}</b></span>
      <span class="badge">Tabelas: <b>{len(tabs_extraidas)}</b></span>
      <span class="badge">Headings: <b>{len(headings)}</b></span>
    </div>
  </div>
  <div class="stats">
    <span class="badge">📄 {len(resultado)} {'células' if is_ipynb else 'páginas'}</span>
    <span class="badge">🖼️ {len(figs_extraidas)} figura(s)</span>
    <span class="badge">📊 {len(tabs_extraidas)} tabela(s)</span>
    <span class="badge">📑 {len(headings)} título(s)</span>
  </div>
  {conteudo}
</main>
</div>
</body>
</html>"""

    with open(caminho_saida, "w", encoding="utf-8") as f:
        f.write(html)
    mb = os.path.getsize(caminho_saida) / (1024*1024)
    print(f"✅ HTML gerado: {caminho_saida} ({mb:.1f} MB)")


# ══════════════════════════════════════════════════════════════
# 9. SALVAR RESULTADOS
# ══════════════════════════════════════════════════════════════

def salvar_txt(resultado: dict, caminho: str, tabelas: list = None):
    """Salva texto + tabelas intercaladas (tabelas no local original com marcação clara para cópia CSV)."""
    # Agrupar tabelas por página
    tabs_por_pag = {}
    if tabelas:
        for tab in tabelas:
            pag = tab["pagina"]
            tabs_por_pag.setdefault(pag, []).append(tab)
    
    with open(caminho, "w", encoding="utf-8") as f:
        for p, t in sorted(resultado.items()):
            if not t:
                continue

            # Se houver tabelas com posições (top/page_height), tentar inserir próximo
            # à posição relativa na página. Caso contrário, anexa após o texto.
            linhas = t.splitlines()
            page_lines = linhas[:]
            inserts = []
            if p in tabs_por_pag:
                for tab in sorted(tabs_por_pag[p], key=lambda x: (x.get('top') is None, x.get('top', 0))):
                    top = tab.get('top')
                    ph = tab.get('page_height')
                    if top and ph and ph > 0 and linhas:
                        ratio = max(0.0, min(1.0, top / ph))
                        insert_at = int(ratio * len(linhas))
                    else:
                        insert_at = len(linhas)
                    inserts.append((insert_at, tab))

            # Construir texto com inserções
            out_lines = []
            cur = 0
            for insert_at, tab in inserts:
                # escreve linhas até insert_at
                while cur < insert_at and cur < len(linhas):
                    out_lines.append(linhas[cur])
                    cur += 1

                # inserir bloco de tabela
                out_lines.append('-'*60)
                out_lines.append(f"[INÍCIO CSV - TABELA {tab['indice']} - {tab['linhas']} linhas × {tab['colunas']} colunas]")
                out_lines.append('-'*60)
                csv_data = _tabela_para_csv(tab['dados'])
                out_lines.extend(csv_data.splitlines())
                out_lines.append('-'*60)
                out_lines.append(f"[FIM CSV - TABELA {tab['indice']}]")
                out_lines.append('-'*60)

            # write remaining lines
            while cur < len(linhas):
                out_lines.append(linhas[cur])
                cur += 1

            # If there were no inserts but there are tables (e.g., OCR without positions), append them
            if p in tabs_por_pag and not any(tab.get('top') for tab in tabs_por_pag[p]):
                for tab in tabs_por_pag[p]:
                    out_lines.append('-'*60)
                    out_lines.append(f"[INÍCIO CSV - TABELA {tab['indice']} - {tab['linhas']} linhas × {tab['colunas']} colunas]")
                    out_lines.append('-'*60)
                    csv_data = _tabela_para_csv(tab['dados'])
                    out_lines.extend(csv_data.splitlines())
                    out_lines.append('-'*60)
                    out_lines.append(f"[FIM CSV - TABELA {tab['indice']}]")
                    out_lines.append('-'*60)

            # Escrever bloco da página
            f.write(f"\n{'='*60}\n  PÁGINA {p}\n{'='*60}\n\n")
            f.write("\n".join(out_lines))
            f.write("\n")
    
    print(f"✅ TXT: {caminho}")


def salvar_json(resultado: dict, caminho: str, tabelas: list = None, headings: list = None, metadados: dict = None):
    """Salva em JSON estruturado: conteudo, tabelas, headings, metadados."""
    payload = {
        "conteudo": {str(p): t for p, t in sorted(resultado.items()) if t},
        "tabelas": [],
        "headings": headings or [],
        "metadados": {k: str(v) for k, v in (metadados or {}).items() if v} if metadados else {},
    }

    if tabelas:
        # Normalizar e ordenar tabelas
        for tab in sorted(tabelas, key=lambda x: (x.get("pagina", 0), x.get("indice", 0))):
            t = {
                "pagina": tab.get("pagina"),
                "indice": tab.get("indice"),
                "linhas": tab.get("linhas"),
                "colunas": tab.get("colunas"),
                "dados": tab.get("dados"),
                "html": tab.get("html"),
                "fonte": tab.get("fonte"),
                "heuristica_conf": tab.get("heuristica_conf"),
                "bbox": tab.get("bbox"),
                "top": tab.get("top"),
                "page_height": tab.get("page_height"),
            }
            payload["tabelas"].append(t)

    with open(caminho, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"✅ JSON: {caminho}")


def salvar_blocos_para_claude(resultado: dict, caminho: str, tokens: int = 3000,
                              headings: list = None, overlap: int = 0, is_ipynb: bool = False):
    from app.chunking import dividir
    rotulo = "Célula" if is_ipynb else "Página"
    chunks = dividir(resultado, headings, max_tokens=tokens, overlap_tokens=overlap,
                     rotulo_pagina=lambda p: f"[{rotulo} {p}]", prosa=not is_ipynb)
    blocos = [{"bloco": c.indice, "paginas": c.paginas, "secao": c.secao,
               "tokens": c.tokens, "conteudo": c.texto} for c in chunks]
    with open(caminho, "w", encoding="utf-8") as f:
        json.dump(blocos, f, ensure_ascii=False, indent=2)
    print(f"✅ {len(blocos)} blocos: {caminho}")


def salvar_figuras_disco(figuras: list, pasta: str):
    os.makedirs(pasta, exist_ok=True)
    for fig in figuras:
        nome = f"pag{fig['pagina']:04d}_fig{fig['indice']:02d}.{fig['formato']}"
        with open(os.path.join(pasta, nome), "wb") as f:
            f.write(base64.b64decode(fig["base64"]))
    # Salva metadados sem o base64
    meta = [{k: v for k, v in fig.items() if k != "base64"} for fig in figuras]
    with open(os.path.join(pasta, "_metadados.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print(f"✅ {len(figuras)} figura(s) + metadados em: {pasta}/")


# ══════════════════════════════════════════════════════════════
# 10. UTILITÁRIOS & IPYNB
# ══════════════════════════════════════════════════════════════

def diagnosticar_ipynb(ipynb_path: str) -> dict:
    with open(ipynb_path, "r", encoding="utf-8") as f:
        nb = json.load(f)
    
    tem_imgs = any("image/png" in out.get("data", {}) 
                       for cell in nb.get("cells", []) 
                       for out in cell.get("outputs", []) 
                       if out.get("output_type") in ["display_data", "execute_result"])
                       
    return {
        "arquivo": ipynb_path,
        "paginas": len(nb.get("cells", [])),
        "texto_extraivel": True,
        "fontes_ok": True,
        "parece_scan": False,
        "tem_imagens": tem_imgs,
        "tem_tabelas": False,
        "metadados": nb.get("metadata", {}),
        "metodo_recomendado": "texto",
        "formato_recomendado": "blocos" if tem_imgs else "txt"
    }

def diagnosticar_imagem(img_path: str) -> dict:
    import os
    try:
        from PIL import Image
        import pytesseract
        img = Image.open(img_path)
        w, h = img.size
        # OCR rápido para detecção de texto
        texto_ocr = pytesseract.image_to_string(img, lang="por+eng").strip()
        tem_texto = len(texto_ocr) > 10
    except Exception:
        tem_texto = False
        w, h = 0, 0

    return {
        "arquivo": img_path,
        "paginas": 1,
        "texto_extraivel": False,
        "fontes_ok": True,
        "parece_scan": True,
        "tem_imagens": True,
        "tem_tabelas": False,
        "metadados": {
            "resolucao": f"{w}x{h}px",
            "tamanho_mb": f"{os.path.getsize(img_path) / (1024*1024):.2f} MB",
            "texto_legivel_detectado": "Sim" if tem_texto else "Não"
        },
        "metodo_recomendado": "ocr",
        "formato_recomendado": "blocos"
    }

def extrair_dados_ipynb(ipynb_path: str):
    with open(ipynb_path, 'r', encoding='utf-8') as f:
        nb = json.load(f)
        
    resultado = {}
    figuras = []
    headings = []
    
    cells = nb.get("cells", [])
    for idx, cell in enumerate(cells):
        cell_type = cell.get("cell_type")
        source = "".join(cell.get("source", []))
        texto_bloco = ""
        
        if cell_type == "markdown":
            texto_bloco += source
            for line in source.split("\n"):
                if line.lstrip().startswith("#"):
                    l_strip = line.lstrip()
                    nivel = len(l_strip) - len(l_strip.lstrip("#"))
                    texto = l_strip.lstrip("#").strip()
                    if texto:
                        headings.append({
                            "pagina": idx + 1,
                            "texto": texto,
                            "nivel": min(nivel, 4),
                            "tamanho": max(10, 24 - nivel * 2),
                            "negrito": True
                        })
        elif cell_type == "code":
            texto_bloco += f"```python\n{source}\n```"
            for out in cell.get("outputs", []):
                if out.get("output_type") == "stream":
                    text_out = "".join(out.get("text", []))
                    if len(text_out) > 1000:
                        text_out = text_out[:1000] + "\n... [TRUNCADO]"
                    texto_bloco += f"\n\n**Output:**\n```\n{text_out}\n```"
                elif out.get("output_type") in ["execute_result", "display_data"]:
                    data = out.get("data", {})
                    if "text/plain" in data:
                        text_out = "".join(data["text/plain"])
                        if len(text_out) > 1000:
                            text_out = text_out[:1000] + "\n... [TRUNCADO]"
                        texto_bloco += f"\n\n**Output:**\n```\n{text_out}\n```"
                    if "image/png" in data:
                        b64 = data["image/png"].replace("\n", "")
                        figuras.append({
                            "pagina": idx + 1,
                            "indice": len(figuras) + 1,
                            "largura": "Auto",
                            "altura": "Auto",
                            "formato": "png",
                            "tamanho_kb": round(len(b64) * 0.75 / 1024, 1),
                            "mime": "image/png",
                            "base64": b64,
                            "legenda_proxima": f"Output da célula {idx+1}",
                            "ocr_texto": ""
                        })
        if texto_bloco.strip():
            resultado[idx + 1] = texto_bloco.strip()
            
    metadados = nb.get("metadata", {})
    meta = {
        "title": metadados.get("title") or Path(ipynb_path).stem,
        "author": "Jupyter Notebook",
        "paginas_total": len(cells)
    }
    return resultado, figuras, headings, meta

def parse_paginas(texto: str) -> list:
    """
    Converte uma string de seleção de páginas em lista de índices base-0.

    Formatos aceitos: '1', '1,3,5', '1-10', '1-5,8,12-20'
    Lança ValueError se o formato for inválido.
    """
    indices = []
    for parte in texto.split(","):
        parte = parte.strip()
        if not parte:
            continue
        if "-" in parte:
            partes = parte.split("-", 1)
            a, b = partes[0].strip(), partes[1].strip()
            if not a.isdigit() or not b.isdigit():
                raise ValueError(
                    f"Intervalo inválido: '{parte}'. Use números, ex: '1-10'."
                )
            indices.extend(range(int(a) - 1, int(b)))
        else:
            if not parte.isdigit():
                raise ValueError(
                    f"Página inválida: '{parte}'. Use números, ex: '1,5,10' ou '1-20'."
                )
            indices.append(int(parte) - 1)
    return sorted(set(indices))


# ══════════════════════════════════════════════════════════════
# 11. MAIN
# ══════════════════════════════════════════════════════════════

def main():
    p = argparse.ArgumentParser(
        description="Extrai texto, figuras e tabelas de PDFs e IPYNB localmente.")
    p.add_argument("arquivo", help="Arquivo PDF ou Notebook (.ipynb)")
    p.add_argument("--output", "-o")
    p.add_argument("--modo", choices=["txt", "json", "blocos", "jsonl"], default="txt",
                   help="jsonl = documento normalizado + chunks para RAG (um por linha)")
    p.add_argument("--paginas", "-p",
                   help="Ex: '1-30' ou '1,5,10-20'")
    p.add_argument("--metodo", choices=["auto", "texto", "visual", "ocr"], default="auto")
    p.add_argument("--dpi", type=int, default=300,
                   help="DPI para rasterização/OCR (padrão: 300)")
    p.add_argument("--tokens", type=int, default=None,
                   help="Tokens máximos por bloco (padrão: 3000 em blocos, 800 em jsonl)")
    p.add_argument("--overlap", type=int, default=None,
                   help="Tokens repetidos entre blocos da mesma seção (padrão: 0 em blocos, 100 em jsonl)")
    p.add_argument("--tamanho-min-img", type=int, default=5,
                   help="Tamanho mínimo de imagem em KB (padrão: 5)")
    p.add_argument("--html", action="store_true",
                   help="Gera HTML dark-theme com figuras e tabelas inline")
    p.add_argument("--figuras", action="store_true",
                   help="Extrai figuras como arquivos de imagem")
    p.add_argument("--tabelas", action="store_true",
                   help="Extrai tabelas como JSON")
    p.add_argument("--tabelas-ocr", action="store_true",
                   help="Tentar extrair tabelas via OCR quando o método padrão falhar")
    p.add_argument("--headings", action="store_true",
                   help="Lista headings detectados por tamanho de fonte")
    p.add_argument("--ocr-figuras", action="store_true",
                   help="Aplica OCR nas figuras extraídas (requer pytesseract)")
    p.add_argument("--diagnostico", action="store_true",
                   help="Apenas exibe diagnóstico, sem extrair")
    p.add_argument("--tipo-documento", default="auto",
                   choices=["auto", "legislacao", "oficio", "material", "slides", "generico"],
                   help="Estratégia de fatiamento (só --modo jsonl): auto detecta pelo conteúdo")
    p.add_argument("--formulas", action="store_true",
                   help="Fórmulas em destaque → LaTeX com pix2tex (só --modo jsonl, PDF digital)")
    llm_grp = p.add_argument_group("LLM (Ollama) — só com --modo jsonl")
    llm_grp.add_argument("--descrever-imagens", action="store_true",
                         help="Modelo de visão descreve figuras (inclui figuras vetoriais)")
    llm_grp.add_argument("--enriquecer", action="store_true",
                         help="Resumo, palavras-chave e perguntas por chunk")
    llm_grp.add_argument("--resumo", action="store_true",
                         help="Resumo hierárquico seções → capítulos → documento (implica --enriquecer)")
    llm_grp.add_argument("--embeddings", action="store_true",
                         help="Embeddings de cada chunk (bge-m3)")
    llm_grp.add_argument("--completo", action="store_true",
                         help="Todas as etapas de LLM acima")
    llm_grp.add_argument("--indexar", action="store_true",
                         help="Indexa o resultado para busca/perguntas (python -m app.rag)")
    llm_grp.add_argument("--idioma", default="português",
                         help="Idioma das descrições/resumos (padrão: português)")
    args = p.parse_args()
    from app import config
    config.carregar_env()   # chaves de API do .env local

    if not os.path.exists(args.arquivo):
        print(f"❌ Arquivo não encontrado: {args.arquivo}")
        sys.exit(1)

    stem = Path(args.arquivo).stem
    ext = Path(args.arquivo).suffix.lower()
    is_ipynb = (ext == ".ipynb")

    print(f"\n📄 Analisando: {args.arquivo}")
    if is_ipynb:
        diag = diagnosticar_ipynb(args.arquivo)
        print(f"   Células:       {diag['paginas']}")
        print(f"   Tem imagens:   {'✅ Sim' if diag['tem_imagens'] else '—'}")
    else:
        diag = diagnosticar(args.arquivo)
        print(f"   Páginas:       {diag['paginas']}")
        print(f"   Texto OK:      {'✅' if diag['texto_extraivel'] else '❌ Não extraível'}")
        print(f"   Fontes OK:     {'✅' if diag['fontes_ok'] else '⚠️  Encoding corrompido'}")
        print(f"   Scan:          {'⚠️  Sim' if diag['parece_scan'] else '✅ Não'}")
        print(f"   Tem imagens:   {'✅ Sim' if diag['tem_imagens'] else '—'}")
        print(f"   Tem tabelas:   {'✅ Sim' if diag['tem_tabelas'] else '—'}")
        print(f"   Método sugeri: {diag['metodo_recomendado'].upper()}")
        
    if diag.get("metadados"):
        print(f"\n📋 Metadados:")
        for k, v in diag["metadados"].items():
            if v:
                print(f"   {k:20s}: {v}")

    if args.diagnostico:
        return

    paginas = parse_paginas(args.paginas) if args.paginas else None

    # ── Ingestão normalizada (RAG / integração com outras aplicações)
    if args.modo == "jsonl":
        from app import enriquecer as enr
        from app import ingest
        from app.formulas import ErroFormulas
        from app.llm import ErroLLM
        metodo_ing = args.metodo if args.metodo in ("auto", "texto", "ocr") else "auto"
        etapas = enr.Etapas(
            descrever_figuras=args.descrever_imagens or args.completo,
            enriquecer=args.enriquecer or args.completo,
            resumo=args.resumo or args.completo,
            embeddings=args.embeddings or args.completo)

        def _progresso(etapa, feito, total):
            fim = "\n" if feito >= total else ""
            print(f"\r   ⏳ {etapa:15s} {feito}/{total}", end=fim, flush=True)

        try:
            d = enr.executar(
                args.arquivo, etapas=etapas, idioma=args.idioma, progresso=_progresso,
                ingest_kwargs=dict(paginas=paginas, metodo=metodo_ing,
                                   tabelas_ocr=args.tabelas_ocr, ocr_figuras=args.ocr_figuras,
                                   tamanho_min_img=args.tamanho_min_img, dpi=args.dpi,
                                   formulas=args.formulas),
                chunk_kwargs=dict(max_tokens=args.tokens or 800,
                                  overlap_tokens=100 if args.overlap is None else args.overlap,
                                  tipo_documento=args.tipo_documento))
        except (ErroLLM, ErroFormulas) as e:
            print(f"\n❌ {e}")
            sys.exit(2)
        chunks = d.pop("chunks")
        saida = args.output or f"{stem}.jsonl"
        with open(saida, "w", encoding="utf-8") as f:
            f.write(ingest.para_jsonl(chunks))
        with open(Path(saida).with_suffix(".doc.json"), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        for aviso in d["avisos"]:
            print(f"   ⚠️  {aviso}")
        if args.indexar:
            from app.indice import Indice
            r = Indice().indexar({**d, "chunks": chunks})
            print(f"   🔎 Indexado: {r['chunks']} chunks ({r['com_embedding']} com embedding)")
        if d.get("resumo"):
            print(f"\n📝 Resumo do documento:\n{d['resumo']['documento']['resumo']}\n")
        fat = d.get("fatiamento") or {}
        if fat:
            origem = "detectado automaticamente" if fat.get("automatico") else "escolhido"
            print(f"   📑 Fatiamento: {fat['nome']} ({fat['como']}), {origem}")
            if fat.get("aviso"):
                print(f"   ⚠️  {fat['aviso']}")
        print(f"✅ {len(chunks)} chunks: {saida}  (+ {Path(saida).with_suffix('.doc.json')})")
        return

    # Extrair todos os dados
    if is_ipynb:
        resultado, figs_extraidas, headings_extraidos, metadados_extraidos = extrair_dados_ipynb(args.arquivo)
        tabs_extraidas = []
        metodo_usado = "texto"
    else:
        resultado = {}
        figs_extraidas = []
        tabs_extraidas = []
        headings_extraidos = []
        metadados_extraidos = extrair_metadados(args.arquivo)
        
        # ── Extração de texto PDF com fallback automático
        metodo = args.metodo if args.metodo != "auto" else diag["metodo_recomendado"]
        
        if metodo == "texto":
            # Usa fallback automático
            resultado, metodo_usado = extrair_texto_com_fallback(args.arquivo, paginas, dpi=args.dpi)
        elif metodo == "visual":
            pasta = f"{stem}_imagens"
            imgs = rasterizar_paginas(args.arquivo, paginas=paginas, dpi=args.dpi, pasta_saida=pasta)
            print(f"   ✅ {len(imgs)} imagens geradas em: {pasta}/")
            print("   📌 Envie as imagens ao Claude para leitura visual.")
            return
        elif metodo == "ocr":
            print(f"\n🔧 Método de extração: OCR (pytesseract)")
            resultado = extrair_texto_ocr(args.arquivo, paginas=paginas, dpi=args.dpi)
            metodo_usado = "ocr"
        else:
            resultado, metodo_usado = extrair_texto_com_fallback(args.arquivo, paginas, dpi=args.dpi)

    # ── Só headings
    if args.headings:
        print("\n🔍 Headings detectados:")
        heads = headings_extraidos if is_ipynb else extrair_headings(args.arquivo)
        for h in heads:
            indent = "  " * (h["nivel"]-1)
            lbl = "célula" if is_ipynb else "pág"
            print(f"  {lbl} {h['pagina']:4d} | h{h['nivel']} | {indent}{h['texto'][:70]}")
        return

    # ── Só figuras
    if args.figuras:
        print(f"\n🖼️  Extraindo figuras...")
        figs = figs_extraidas if is_ipynb else extrair_figuras(args.arquivo, paginas=paginas, tamanho_minimo_kb=args.tamanho_min_img, descrever_com_ocr=args.ocr_figuras)
        salvar_figuras_disco(figs, f"{stem}_figuras")
        return

    # ── Só tabelas
    if args.tabelas:
        if is_ipynb:
            print("\n⚠️ Tabelas não são suportadas em extração isolada de IPYNB.")
            return
        print(f"\n📊 Extraindo tabelas...")
        tabs = extrair_tabelas(args.arquivo, paginas=paginas, ocr_fallback=args.tabelas_ocr)
        saida = args.output or f"{stem}_tabelas.json"
        tabs_json = [{k: v for k, v in t.items() if k != "html"} for t in tabs]
        with open(saida, "w", encoding="utf-8") as f:
            json.dump(tabs_json, f, ensure_ascii=False, indent=2)
        print(f"✅ {saida}")
        return

    # ── HTML completo
    if args.html:
        print("\n🎨 Gerando HTML...")
        if not is_ipynb:
            if diag["tem_imagens"]:
                print("   Extraindo figuras para embed inline...")
                figs_extraidas = extrair_figuras(args.arquivo, paginas=paginas, tamanho_minimo_kb=args.tamanho_min_img, descrever_com_ocr=args.ocr_figuras)
            if diag["tem_tabelas"]:
                print("   Extraindo tabelas...")
                tabs_extraidas = extrair_tabelas(args.arquivo, paginas=paginas, ocr_fallback=args.tabelas_ocr)
            headings_extraidos = extrair_headings(args.arquivo)

        saida = args.output or f"{stem}.html"
        gerar_html(resultado, figs_extraidas, tabs_extraidas, headings_extraidos, metadados_extraidos, saida, is_ipynb=is_ipynb)
        return

    # ── Saída texto / json / blocos
    saida = args.output or f"{stem}.{'json' if args.modo == 'blocos' else args.modo}"
    print(f"\n💾 Salvando ({args.modo})...")
    
    if args.modo == "txt":
        # Extrair tabelas para incluir no TXT (apenas PDF)
        if not is_ipynb and diag.get("tem_tabelas"):
            print("   Extraindo tabelas para incluir no TXT...")
            tabs_extraidas = extrair_tabelas(args.arquivo, paginas=paginas, ocr_fallback=args.tabelas_ocr)
        salvar_txt(resultado, saida, tabelas=tabs_extraidas if not is_ipynb else None)
    elif args.modo == "json":
        # Extrair tabelas, headings e metadados para JSON estruturado
        if not is_ipynb:
            if diag.get("tem_tabelas"):
                print("   Extraindo tabelas...")
                tabs_extraidas = extrair_tabelas(args.arquivo, paginas=paginas, ocr_fallback=args.tabelas_ocr)
            headings_extraidos = extrair_headings(args.arquivo)
        salvar_json(resultado, saida, tabelas=tabs_extraidas if not is_ipynb else None,
                   headings=headings_extraidos if not is_ipynb else None,
                   metadados=metadados_extraidos if not is_ipynb else None)
    elif args.modo == "blocos":
        if not is_ipynb:
            headings_extraidos = extrair_headings(args.arquivo)
        salvar_blocos_para_claude(resultado, saida, args.tokens or 3000,
                                  headings=headings_extraidos, overlap=args.overlap or 0,
                                  is_ipynb=is_ipynb)

    total_chars  = sum(len(t) for t in resultado.values())
    total_tokens = total_chars // 4
    print(f"\n📊 Resultado:")
    lbl = "Células processadas" if is_ipynb else "Páginas processadas"
    print(f"   {lbl} : {len(resultado)}")
    print(f"   Método usado        : {metodo_usado if not is_ipynb else 'texto'}")
    print(f"   Caracteres totais   : {total_chars:,}")
    print(f"   Tokens estimados    : ~{total_tokens:,}")
    if total_tokens > 50_000:
        print(f"   💡 Grande demais para uma mensagem — use --modo blocos --tokens 3000")


if __name__ == "__main__":
    main()