"""Detecção de títulos por tamanho de fonte."""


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
