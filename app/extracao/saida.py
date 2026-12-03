"""Gravação dos resultados em disco: TXT, JSON, blocos e figuras."""

import base64
import json
import os

from app.extracao.tabelas import _tabela_para_csv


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
