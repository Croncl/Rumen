"""Extração de tabelas (pdfplumber, com fallback por OCR)."""

from app.extracao.pdf import abrir_pdfplumber, rasterizar_paginas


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
