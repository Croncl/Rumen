"""Diagnóstico de arquivos de imagem."""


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
