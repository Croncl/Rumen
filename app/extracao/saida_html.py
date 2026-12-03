"""Geração do HTML dark-theme com figuras e tabelas inline."""

import os
import re
from pathlib import Path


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
