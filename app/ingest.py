"""
Rumen — app/ingest.py
───────────────────────────────────────────────────────────────
Porta de entrada única: qualquer arquivo suportado (PDF, .ipynb, imagem)
vira um `Documento` com um formato estável (`rumen.documento/v1`),
que pode ser:
  • fatiado em chunks para RAG / embeddings      → gerar_chunks()
  • serializado em JSON ou JSONL                  → para_dict() / para_jsonl()
  • entregue a outra aplicação (LLM, análise...)  → consumindo o JSON

CLI e API usam esta mesma função, então todas produzem o mesmo resultado.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Optional

from app import extractor as ext
from app.chunking import contar_tokens, nome_tokenizador
from app.limpeza import limpar_caracteres

SCHEMA = "rumen.documento/v1"

EXT_IMAGEM = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"}

TipoArquivo = Literal["pdf", "ipynb", "imagem"]


# ══════════════════════════════════════════════════════════════
# Modelo
# ══════════════════════════════════════════════════════════════

@dataclass
class Documento:
    doc_id: str
    nome: str
    tipo: str
    sha256: str
    metodo: str
    total_paginas: int
    paginas: dict                      # {numero: texto}
    headings: list = field(default_factory=list)
    figuras: list = field(default_factory=list)
    tabelas: list = field(default_factory=list)
    formulas: list = field(default_factory=list)
    fatiamento: dict = field(default_factory=dict)   # tipo de documento e estratégia usada
    metadados: dict = field(default_factory=dict)
    avisos: list = field(default_factory=list)
    estatisticas: dict = field(default_factory=dict)

    @property
    def titulo(self) -> str:
        return (self.metadados.get("title") or "").strip() or Path(self.nome).stem


# ══════════════════════════════════════════════════════════════
# Detecção de tipo
# ══════════════════════════════════════════════════════════════

def detectar_tipo(caminho: str, nome: Optional[str] = None) -> TipoArquivo:
    """Detecta pelo conteúdo (magic bytes) e só depois pela extensão."""
    with open(caminho, "rb") as f:
        cabeca = f.read(16)
    if cabeca.startswith(b"%PDF"):
        return "pdf"
    if (cabeca.startswith(b"\x89PNG") or cabeca.startswith(b"\xff\xd8\xff")
            or cabeca[:4] == b"RIFF" and cabeca[8:12] == b"WEBP"
            or cabeca[:4] in (b"II*\x00", b"MM\x00*") or cabeca.startswith(b"BM")):
        return "imagem"
    sufixo = Path(nome or caminho).suffix.lower()
    if sufixo == ".ipynb" or cabeca.lstrip().startswith(b"{"):
        return "ipynb"
    if sufixo in EXT_IMAGEM:
        return "imagem"
    if sufixo == ".pdf":
        return "pdf"
    raise ValueError(f"Tipo de arquivo não suportado: {nome or caminho}")


def _sha256(caminho: str) -> str:
    h = hashlib.sha256()
    with open(caminho, "rb") as f:
        for bloco in iter(lambda: f.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


# ══════════════════════════════════════════════════════════════
# Extração por tipo
# ══════════════════════════════════════════════════════════════

_RE_HIFEN = re.compile(r"(\w)-\n(\w)")


def _paragrafos_da_pagina(page, formulas=None) -> list:
    """
    Agrupa as linhas da página em parágrafos (blocos do PyMuPDF), abrindo um
    parágrafo novo quando o tamanho da fonte muda — assim um título colado
    ao bloco de texto vizinho vira um parágrafo próprio.

    Com `formulas` (um `formulas.Coletor`), as fórmulas em destaque saem dos
    parágrafos e entram como parágrafos próprios (`$$latex$$`), na posição de
    leitura.
    Retorna [(texto, y0, y1, tamanho_fonte), ...].
    """
    d = page.get_text("dict", sort=True)
    regioes, pular = [], set()
    if formulas is not None:
        from app.formulas import detectar
        regioes = detectar(d, page.rect.width, page.rect.height)
        pular = {k for r in regioes for k in r.linhas}

    paragrafos = []  # (texto, y0, y1, tam, x0, x1)
    for bi, bloco in enumerate(d["blocks"]):
        if bloco.get("type") != 0:
            continue
        atual, tam_ant, y0, y1, x0, x1 = [], None, None, None, None, None

        def _fechar():
            if atual:
                paragrafos.append(("\n".join(atual), y0, y1, tam_ant, x0, x1))

        for li, linha in enumerate(bloco.get("lines", [])):
            if (bi, li) in pular:       # linha de fórmula: corta o parágrafo aqui
                _fechar()
                atual, y0, x0, x1 = [], None, None, None
                continue
            spans = [s for s in linha.get("spans", []) if s.get("text", "").strip()]
            if not spans:
                continue
            texto = "".join(s["text"] for s in linha["spans"]).strip()
            tam = max(s.get("size", 0) for s in spans)
            if atual and tam_ant and abs(tam - tam_ant) / tam_ant > 0.15:
                _fechar()
                atual, y0, x0, x1 = [], None, None, None
            atual.append(texto)
            tam_ant = tam
            y0 = linha["bbox"][1] if y0 is None else y0
            y1 = linha["bbox"][3]
            x0 = linha["bbox"][0] if x0 is None else min(x0, linha["bbox"][0])
            x1 = linha["bbox"][2] if x1 is None else max(x1, linha["bbox"][2])
        _fechar()

    paragrafos = [(_RE_HIFEN.sub(r"\1\2", t), *resto) for t, *resto in paragrafos]
    for reg in regioes:
        bx0, by0, bx1, by1 = reg.bbox
        par = (formulas.texto(page, reg), by0, by1, reg.tam, bx0, bx1)
        # depois do último parágrafo da mesma coluna que começa acima da fórmula;
        # sem nenhum, antes do primeiro parágrafo da coluna que vem abaixo
        coluna = [i for i, p in enumerate(paragrafos) if p[4] < bx1 and p[5] > bx0]
        acima = [i for i in coluna if paragrafos[i][1] <= by0]
        abaixo = [i for i in coluna if paragrafos[i][1] > by0]
        pos = acima[-1] + 1 if acima else (abaixo[0] if abaixo else len(paragrafos))
        paragrafos.insert(pos, par)
    return [p[:4] for p in paragrafos]


_RE_DIGITOS = re.compile(r"\d+")
_RE_NUM_SECAO = re.compile(r"^#(\.#)+\.?$")  # "2.1." / "3.2" depois de _chave_margem


def _chave_margem(texto: str) -> str:
    return _RE_DIGITOS.sub("#", " ".join(texto.lower().split()))


def _texto_pdf_paragrafos(pdf_path: str, paginas: Optional[list],
                          margem: float = 0.08, formulas=None) -> tuple:
    """
    PyMuPDF com parágrafos preservados (separados por linha em branco).

    Remove cabeçalhos/rodapés: parágrafos inteiramente na faixa superior ou
    inferior da página (`margem`) que são só números (paginação), que se
    repetem — ignorando dígitos — em 2+ páginas, ou que são cabeçalhos
    corridos em fonte de corpo com número de página ("34 CHAPTER 2. BANDITS").
    Retorna ({pagina: texto}, total_removidos).
    """
    import fitz
    from collections import Counter

    por_pagina = {}
    tamanhos = []
    with fitz.open(pdf_path) as doc:
        indices = paginas if paginas else range(len(doc))
        for i in indices:
            if i >= len(doc):
                continue
            h = doc[i].rect.height
            pars = []
            brutos = _paragrafos_da_pagina(doc[i], formulas)
            if brutos:
                y_min = min(b[1] for b in brutos)
                y_max = max(b[2] for b in brutos)
            for texto, y0, y1, tam in brutos:
                # faixa fixa (margem) ou o parágrafo mais externo da página até 15%
                if y1 <= h * margem or (y0 == y_min and y1 <= h * 0.15):
                    faixa = "topo"
                elif y0 >= h * (1 - margem) or (y1 == y_max and y0 >= h * 0.85):
                    faixa = "base"
                else:
                    faixa = None
                pars.append((texto, faixa, tam))
                tamanhos.extend([tam] * (texto.count("\n") + 1))
            por_pagina[i + 1] = pars

    corpo = sorted(tamanhos)[len(tamanhos) // 2] if tamanhos else 10
    repeticoes = Counter()
    for pars in por_pagina.values():
        repeticoes.update({_chave_margem(t) for t, f, _ in pars if f})

    def _so_numero(chave: str) -> bool:
        return not chave.replace("#", "").strip(" .-–|")

    def _eh_cabecalho(texto, faixa, tam, topo_tem_numero) -> bool:
        if not faixa:
            return False
        chave = _chave_margem(texto)
        if repeticoes[chave] >= 2 or _so_numero(chave):
            return True
        # Cabeçalho corrido em fonte de corpo (títulos de capítulo são maiores).
        # Só no topo — na base, linhas que começam com número são notas de rodapé.
        if faixa != "topo" or len(chave) > 100 or tam > corpo * 1.1:
            return False
        tokens = chave.split()
        numerado = bool(_RE_NUM_SECAO.match(tokens[0])) and "\n" not in texto.strip()
        return topo_tem_numero or numerado or "#" in (tokens[0], tokens[-1])

    resultado, removidos = {}, 0
    for pag, pars in por_pagina.items():
        topo_num = any(f == "topo" and _so_numero(_chave_margem(t)) for t, f, _ in pars)
        manter = [t for t, f, tam in pars if not _eh_cabecalho(t, f, tam, topo_num)]
        removidos += len(pars) - len(manter)
        resultado[pag] = "\n\n".join(manter)
    return resultado, removidos


def texto_com_formulas(pdf_path: str, paginas: Optional[list] = None) -> dict:
    """
    Texto por página (como `extractor.extrair_texto_pymupdf`), mas montado por
    parágrafos e com as fórmulas em destaque trocadas por `$$latex$$`. Usado
    pelas saídas clássicas (/extract, /html) quando `formulas=true`.
    """
    import fitz
    from app.formulas import Coletor
    coletor = Coletor()
    resultado = {}
    with fitz.open(pdf_path) as doc:
        for i in (paginas if paginas else range(len(doc))):
            if i < len(doc):
                pars = _paragrafos_da_pagina(doc[i], coletor)
                resultado[i + 1] = "\n\n".join(t for t, *_ in pars).strip()
    return resultado


def _headings_do_sumario(pdf_path: str) -> list:
    """Usa o sumário (bookmarks) do PDF, quando existe — bem mais confiável
    que a detecção por tamanho de fonte."""
    import fitz
    with fitz.open(pdf_path) as doc:
        toc = doc.get_toc(simple=True)
    return [{"pagina": pag, "texto": titulo.strip(), "nivel": nivel, "fonte": "sumario"}
            for nivel, titulo, pag in toc if pag >= 1 and titulo.strip()]


def _hash_perceptual(png: bytes) -> int:
    """Average-hash 16×16: imagens quase iguais têm poucos bits diferentes."""
    from PIL import Image
    with Image.open(io.BytesIO(png)) as im:
        px = list(im.convert("L").resize((16, 16)).tobytes())
    media = sum(px) / len(px)
    return sum(1 << i for i, v in enumerate(px) if v > media)


def _marcar_duplicatas(figs: list, limiar: int = 10) -> int:
    """Marca com `duplicata_de` as figuras quase iguais a uma anterior (raster ou
    vetorial, em qualquer página), para que só a original seja descrita pelo LLM.
    Devolve quantas foram marcadas."""
    vistos, marcadas = [], 0
    for f in figs:
        if not f.get("base64"):
            continue
        try:
            h = _hash_perceptual(base64.b64decode(f["base64"]))
        except Exception:
            continue  # formato que o Pillow não abre: trata como única
        orig = next((fid for fh, fid in vistos if bin(h ^ fh).count("1") <= limiar), None)
        if orig:
            f["duplicata_de"] = orig
            marcadas += 1
        else:
            f.pop("duplicata_de", None)
            vistos.append((h, f["id"]))
    return marcadas


def _figuras_vetoriais(pdf_path: str, paginas: Optional[list], figs_raster: list,
                       dpi: int = 150, min_desenhos: int = 8) -> list:
    """
    Captura figuras desenhadas em vetor (diagramas, gráficos, grids, tabelas com
    linhas), que não são imagens embutidas: agrupa os desenhos da página e
    rasteriza a região. Quase-duplicatas são marcadas depois, junto com as
    figuras raster, por `_marcar_duplicatas`.
    """
    import fitz
    por_pagina: dict = {}
    for f in figs_raster:
        por_pagina[f["pagina"]] = max(por_pagina.get(f["pagina"], 0), f["indice"])

    figuras = []
    with fitz.open(pdf_path) as doc:
        indices = paginas if paginas else range(len(doc))
        for i in indices:
            if i >= len(doc):
                continue
            page = doc[i]
            W, H = page.rect.width, page.rect.height
            desenhos = page.get_drawings()
            if len(desenhos) < min_desenhos:
                continue
            rects_img = [r for img in page.get_images(full=True)
                         for r in page.get_image_rects(img[0])]
            for r in page.cluster_drawings(drawings=desenhos):
                if not (r.width >= 0.2 * W and 0.08 * H <= r.height < 0.9 * H):
                    continue  # linhas soltas, sublinhados, molduras de página
                if sum(1 for d in desenhos if r.contains(d["rect"])) < min_desenhos:
                    continue  # caixa de texto sombreada, não figura
                if any((r & ri).get_area() > 0.5 * r.get_area() for ri in rects_img):
                    continue  # já capturada como imagem embutida
                clip = (r + (-8, -8, 8, 8)) & page.rect
                png = page.get_pixmap(clip=clip, dpi=dpi).tobytes("png")
                por_pagina[i + 1] = por_pagina.get(i + 1, 0) + 1
                fig = {
                    "pagina": i + 1, "indice": por_pagina[i + 1],
                    "largura": int(clip.width * dpi / 72), "altura": int(clip.height * dpi / 72),
                    "formato": "png", "mime": "image/png", "tamanho_kb": round(len(png) / 1024, 1),
                    "base64": base64.b64encode(png).decode(), "legenda_proxima": "",
                    "ocr_texto": "", "origem": "vetorial",
                    "bbox": [round(v, 1) for v in clip],
                }
                figuras.append(fig)
    return figuras


def _ingerir_pdf(caminho, paginas, metodo, figuras, tabelas, tabelas_ocr,
                 ocr_figuras, tamanho_min_img, dpi, avisos, figuras_vetoriais=False,
                 formulas=None, estatisticas=None):
    diag = ext.diagnosticar(caminho)
    if estatisticas is not None:   # sinal para o fatiamento (slides)
        estatisticas["fracao_paisagem"] = diag.get("fracao_paisagem", 0.0)
    if diag.get("reparado"):
        avisos.append("PDF com estrutura danificada; reparado automaticamente na leitura.")
    if diag.get("aviso_tabelas"):
        avisos.append(diag["aviso_tabelas"])
    metodo_real = diag["metodo_recomendado"] if metodo == "auto" else metodo

    if metodo_real == "texto":
        texto, removidos = _texto_pdf_paragrafos(caminho, paginas, formulas=formulas)
        if removidos:
            avisos.append(f"{removidos} cabeçalho(s)/rodapé(s) removidos do texto.")
        valido, _, _ = ext.validar_resultado_texto(texto)
        if not valido:
            avisos.append("Texto do PDF parece corrompido; usando extração com fallback.")
            texto, metodo_real = ext.extrair_texto_com_fallback(caminho, paginas, dpi=dpi)
            if formulas is not None:
                formulas.itens.clear()
    elif metodo_real == "ocr":
        texto = ext.extrair_texto_ocr(caminho, paginas=paginas, dpi=dpi)
    else:
        raise ValueError(f"Método não suportado para ingestão: {metodo_real}")

    figs = []
    if figuras and diag.get("tem_imagens"):
        figs = ext.extrair_figuras(caminho, paginas=paginas, tamanho_minimo_kb=tamanho_min_img,
                                   descrever_com_ocr=ocr_figuras)
    if figuras and figuras_vetoriais:
        vet = _figuras_vetoriais(caminho, paginas, figs)
        if vet:
            avisos.append(f"{len(vet)} figura(s) vetorial(is) capturada(s).")
        figs = sorted(figs + vet, key=lambda f: (f["pagina"], f["indice"]))
    tabs = []
    if tabelas and (diag.get("tem_tabelas") or tabelas_ocr):
        tabs = ext.extrair_tabelas(caminho, paginas=paginas, ocr_fallback=tabelas_ocr)

    heads = _headings_do_sumario(caminho) or ext.extrair_headings(caminho)
    if paginas:
        sel = {p + 1 for p in paginas}
        heads = [h for h in heads if h["pagina"] in sel]
    meta = ext.extrair_metadados(caminho)
    return texto, figs, tabs, heads, meta, metodo_real, diag.get("paginas", len(texto))


def _ingerir_ipynb(caminho, paginas):
    texto, figs, heads, meta = ext.extrair_dados_ipynb(caminho)
    total = meta.get("paginas_total", len(texto))
    if paginas:
        sel = {p + 1 for p in paginas}
        texto = {k: v for k, v in texto.items() if k in sel}
        figs = [f for f in figs if f["pagina"] in sel]
        heads = [h for h in heads if h["pagina"] in sel]
    return texto, figs, [], heads, meta, "texto", total


def _ingerir_imagem(caminho, nome, avisos):
    from PIL import Image
    with Image.open(caminho) as img:
        w, h = img.size
        fmt = (img.format or "png").lower()
        try:
            import pytesseract
            texto = pytesseract.image_to_string(img, lang="por+eng").strip()
        except Exception as e:
            texto = ""
            avisos.append(f"OCR indisponível: {e}")
    dados = Path(caminho).read_bytes()
    fmt = "jpeg" if fmt == "jpg" else fmt
    fig = {
        "pagina": 1, "indice": 1, "largura": w, "altura": h, "formato": fmt,
        "tamanho_kb": round(len(dados) / 1024, 1), "mime": f"image/{fmt}",
        "base64": base64.b64encode(dados).decode(), "legenda_proxima": "", "ocr_texto": texto,
    }
    return {1: texto} if texto else {}, [fig], [], [], {"title": Path(nome).stem}, "ocr", 1


# ══════════════════════════════════════════════════════════════
# API pública
# ══════════════════════════════════════════════════════════════

def ingerir(
    caminho: str,
    nome: Optional[str] = None,
    paginas: Optional[list] = None,
    metodo: Literal["auto", "texto", "ocr"] = "auto",
    figuras: bool = True,
    tabelas: bool = True,
    tabelas_ocr: bool = False,
    ocr_figuras: bool = False,
    tamanho_min_img: int = 5,
    dpi: int = 300,
    figuras_vetoriais: bool = False,
    formulas: bool = False,
) -> Documento:
    """Lê qualquer arquivo suportado e devolve um Documento normalizado.

    `formulas=True` converte as fórmulas em destaque de PDFs digitais em LaTeX
    (pix2tex): no texto elas aparecem como `$$...$$` e a lista completa, com o
    texto original de cada uma, fica em `Documento.formulas`."""
    nome = nome or Path(caminho).name
    tipo = detectar_tipo(caminho, nome)
    sha = _sha256(caminho)
    avisos: list = []

    extras: dict = {}
    coletor = None
    if formulas and tipo == "pdf":
        from app.formulas import Coletor
        coletor = Coletor()
    elif formulas:
        avisos.append("Fórmulas em LaTeX: só para PDFs digitais.")

    if tipo == "pdf":
        r = _ingerir_pdf(caminho, paginas, metodo, figuras, tabelas, tabelas_ocr,
                         ocr_figuras, tamanho_min_img, dpi, avisos, figuras_vetoriais,
                         coletor, extras)
    elif tipo == "ipynb":
        r = _ingerir_ipynb(caminho, paginas)
    else:
        r = _ingerir_imagem(caminho, nome, avisos)
    texto, figs, tabs, heads, meta, metodo_real, total = r

    eqs = coletor.itens if coletor else []
    if coletor and metodo_real != "texto":
        avisos.append("Fórmulas em LaTeX: só para PDFs digitais (este foi extraído por OCR).")
    elif eqs:
        ok = sum(1 for f in eqs if f["latex"])
        avisos.append(f"{len(eqs)} fórmula(s) em destaque; {ok} convertida(s) em LaTeX.")

    for f in figs:
        f["id"] = f"fig-p{f['pagina']}-{f['indice']}"
    dups = _marcar_duplicatas(figs)
    if dups:
        avisos.append(f"{dups} figura(s) quase-duplicada(s); serão descritas uma vez só.")
    for t in tabs:
        t["id"] = f"tab-p{t['pagina']}-{t['indice']}"

    brutos = sum(len(t or "") for t in texto.values())
    texto = {k: limpar_caracteres(v or "") for k, v in texto.items()}

    erros = [p for p, t in texto.items() if isinstance(t, str) and t.startswith("[ERRO")]
    if erros:
        avisos.append(f"Falha de extração nas páginas: {erros[:20]}")
    if not any((t or "").strip() for t in texto.values()):
        avisos.append("Nenhum texto extraído.")

    return Documento(
        doc_id=sha[:16],
        nome=nome,
        tipo=tipo,
        sha256=sha,
        metodo=metodo_real,
        total_paginas=total or 0,
        paginas={int(k): v for k, v in texto.items()},
        headings=heads,
        figuras=figs,
        tabelas=tabs,
        formulas=eqs,
        metadados={k: str(v) for k, v in (meta or {}).items() if v not in (None, "")},
        avisos=avisos,
        estatisticas={"caracteres_extraidos": brutos,
                      "caracteres_apos_limpeza": sum(len(t) for t in texto.values()),
                      **extras},
    )


def _tabela_markdown(dados: list) -> str:
    linhas = [[("" if c is None else str(c).replace("\n", " ").replace("|", "\\|").strip())
               for c in linha] for linha in dados if linha]
    if not linhas:
        return ""
    n = max(len(l) for l in linhas)
    linhas = [l + [""] * (n - len(l)) for l in linhas]
    md = ["| " + " | ".join(linhas[0]) + " |", "|" + " --- |" * n]
    md += ["| " + " | ".join(l) + " |" for l in linhas[1:]]
    return "\n".join(md)


def _secao_da_pagina(doc: Documento, pagina: int) -> list:
    """Caminho de seção vigente no início de uma página (para tabelas)."""
    pilha = []
    for h in doc.headings:
        if h["pagina"] > pagina:
            break
        if h.get("nivel", 9) > 3:
            continue
        while pilha and pilha[-1][0] >= h["nivel"]:
            pilha.pop()
        pilha.append((h["nivel"], h["texto"].strip()))
    return [t for _, t in pilha]


def gerar_chunks(
    doc: Documento,
    max_tokens: int = 800,
    overlap_tokens: int = 100,
    incluir_tabelas: bool = True,
    rotular_paginas: bool = False,
    tipo_documento: str = "auto",
) -> list:
    """
    Divide o Documento em chunks (dicts) com metadados estáveis para RAG.
    `tipo_documento`: "auto" (detecta) ou legislacao | oficio | material |
    slides | generico — ver app/fatiamento.py. O tipo usado fica em
    `doc.fatiamento`.
    """
    from app import fatiamento
    rotulo = None
    if rotular_paginas:
        nome = "Célula" if doc.tipo == "ipynb" else "Página"
        rotulo = lambda p: f"[{nome} {p}]"  # noqa: E731

    det = fatiamento.escolher(doc, tipo_documento)
    brutos = fatiamento.fatiar(doc, det, max_tokens=max_tokens,
                               overlap_tokens=overlap_tokens, rotulo_pagina=rotulo)
    doc.fatiamento = det.para_dict()

    # Cada figura vai para o primeiro chunk que cobre sua página.
    figs_por_pag: dict = {}
    for f in doc.figuras:
        figs_por_pag.setdefault(f["pagina"], []).append(f["id"])

    # Cada fórmula convertida vai para o chunk em que o seu `$$latex$$` aparece.
    eqs = [f for f in doc.formulas if f.get("latex")]

    chunks = []
    for c in brutos:
        figs = []
        for p in c.paginas:
            figs.extend(figs_por_pag.pop(p, []))
        extra = {}
        if eqs:
            extra["formulas"] = [f["id"] for f in eqs if f["pagina"] in c.paginas
                                 and f"$${f['latex']}$$" in c.texto]
        if c.rotulos:   # artigos, itens ou slides contidos no trecho
            extra["itens"] = c.rotulos
        chunks.append(_chunk_dict(doc, len(chunks) + 1, "texto", c.texto, c.tokens,
                                  c.paginas, c.secao, figs, **extra))

    # Figuras descritas (por um modelo de visão) viram chunks pesquisáveis.
    descritas = set()
    for f in doc.figuras:
        if not f.get("descricao") or f.get("duplicata_de"):
            continue
        cab = f"Figura (página {f['pagina']})"
        if f.get("legenda_proxima"):
            cab += f" — {f['legenda_proxima']}"
        texto = f"{cab}\n{f['descricao']}"
        chunks.append(_chunk_dict(doc, len(chunks) + 1, "figura", texto, contar_tokens(texto),
                                  [f["pagina"]], _secao_da_pagina(doc, f["pagina"]), [f["id"]]))
        descritas.add(f["id"])

    # figuras sem descrição em páginas sem texto (ex.: imagem avulsa sem OCR)
    for pag in sorted(figs_por_pag):
        restantes = [i for i in figs_por_pag[pag] if i not in descritas]
        if restantes:
            chunks.append(_chunk_dict(doc, len(chunks) + 1, "figura", "", 0, [pag],
                                      _secao_da_pagina(doc, pag), restantes))

    if incluir_tabelas:
        for t in doc.tabelas:
            md = _tabela_markdown(t.get("dados") or [])
            if not md:
                continue
            chunks.append(_chunk_dict(doc, len(chunks) + 1, "tabela", md, contar_tokens(md),
                                      [t["pagina"]], _secao_da_pagina(doc, t["pagina"]), [],
                                      tabela=t["id"]))
    return chunks


def _faixa(itens) -> list:
    """["Art. 2º", "Art. 3º", "Art. 4º"] → ["Art. 2º a Art. 4º"] (para o contexto)."""
    if not itens:
        return []
    return [itens[0] if len(itens) == 1 else f"{itens[0]} a {itens[-1]}"]


def _chunk_dict(doc, indice, tipo, texto, tokens, paginas, secao, figuras, **extra) -> dict:
    d = {
        "id": f"{doc.doc_id}-{indice:04d}",
        "doc_id": doc.doc_id,
        "fonte": doc.nome,
        "indice": indice,
        "tipo": tipo,
        "texto": texto,
        "tokens": tokens,
        "paginas": paginas,
        "secao": secao,
        # string pronta para prefixar o texto antes de gerar embeddings
        "contexto": " > ".join([doc.titulo, *secao, *_faixa(extra.get("itens"))]),
        "figuras": figuras,
    }
    d.update(extra)
    return d


# ══════════════════════════════════════════════════════════════
# Serialização
# ══════════════════════════════════════════════════════════════

def _figura_publica(f: dict, incluir_base64: bool) -> dict:
    return {k: v for k, v in f.items() if incluir_base64 or k != "base64"}


def para_dict(doc: Documento, chunks: Optional[list] = None,
              incluir_base64: bool = False, incluir_paginas: bool = False) -> dict:
    d = {
        "schema": SCHEMA,
        "doc_id": doc.doc_id,
        "nome": doc.nome,
        "titulo": doc.titulo,
        "tipo": doc.tipo,
        "sha256": doc.sha256,
        "metodo": doc.metodo,
        "total_paginas": doc.total_paginas,
        "metadados": doc.metadados,
        "headings": doc.headings,
        "figuras": [_figura_publica(f, incluir_base64) for f in doc.figuras],
        "tabelas": [{k: v for k, v in t.items() if k != "html"} for t in doc.tabelas],
        "formulas": doc.formulas,
        "fatiamento": doc.fatiamento,
        "avisos": doc.avisos,
        "tokenizador": nome_tokenizador(),
        "estatisticas": dict(doc.estatisticas),
    }
    if incluir_paginas:
        d["paginas"] = {str(k): v for k, v in sorted(doc.paginas.items())}
    if chunks is not None:
        d["estatisticas"]["tokens_em_chunks"] = sum(c["tokens"] for c in chunks)
        d["total_chunks"] = len(chunks)
        d["chunks"] = chunks
    return d


def para_jsonl(chunks: list) -> str:
    """Um chunk por linha — formato de entrada comum em pipelines de RAG."""
    return "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in chunks)
