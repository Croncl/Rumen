"""Jupyter Notebooks (.ipynb): diagnóstico e extração."""

import json
from pathlib import Path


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
