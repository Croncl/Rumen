"""Extração de figuras (imagens embutidas) de PDFs."""

import base64
import re
from io import BytesIO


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
