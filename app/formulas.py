"""
Rumen — app/formulas.py
───────────────────────────────────────────────────────────────
Fórmulas em destaque (display) de PDFs digitais → LaTeX.

1. Detecção (sem modelo): numa página do PyMuPDF, linhas com fonte ou símbolo
   matemático e sem prosa ao lado são agrupadas em regiões. O número da equação
   — "(3.2)" — fica separado da região.
2. Reconhecimento: a região é rasterizada e convertida em LaTeX pelo pix2tex
   (LaTeX-OCR), com cache em SQLite. O LaTeX só é aceito se passar por
   `latex_valido`; senão, o texto original da fórmula é mantido.

Fórmulas no meio do texto (inline) não são tratadas.
"""

from __future__ import annotations

import io
import os
import re
import threading
from dataclasses import dataclass, field
from typing import Optional

VERSAO = "1"
_PAD = 3          # margem do recorte, em pontos

# Fontes usadas só (ou quase só) em matemática. Fontes romanas (CMR, LMRoman,
# STIX-Regular) ficam de fora: são também a fonte do corpo do texto.
_RE_FONTE_MAT = re.compile(
    r"CMMI|CMSY|CMEX|CMBSY|MSAM|MSBM|EUFM|EUSM|EUEX|RSFS|STIXMath|STIXGeneral|STIXSize"
    r"|STIXNonUni|STIXVariants|STIXIntegrals|LMMath|CambriaMath|Cambria\s*Math|XITSMath"
    r"|Asana|TeXGyre\w*Math|MTSY|MTEX|MTExtra|MT\s*Extra|Euclid|^Symbol|\+Symbol", re.I)

# Palavras que aparecem dentro de fórmulas e não contam como prosa.
_PALAVRAS_MAT = {
    "min", "max", "sup", "inf", "lim", "log", "exp", "sin", "cos", "tan", "det", "arg",
    "argmin", "argmax", "subject", "to", "otherwise", "if", "in", "on", "for", "all",
    "div", "grad", "curl", "st", "Pr", "tr", "erf", "ln", "lg", "se", "em",
    "tanh", "sigmoid", "softmax", "trace", "diag", "sign", "rank", "dim", "var", "cov",
    "senão", "caso", "contrário", "para", "todo", "com", "sinh", "cosh", "mod", "gcd",
}

_RE_PALAVRA = re.compile(r"[^\W\d_]{2,}")
_RE_NUMERO_EQ = re.compile(r"\(\s*([A-Z]?\d+(?:\.\d+)*[a-z]?)\s*\)")


def _eh_simbolo_mat(ch: str) -> bool:
    o = ord(ch)
    return (0x2200 <= o <= 0x22FF or 0x2A00 <= o <= 0x2AFF or 0x27C0 <= o <= 0x27EF
            or 0x2190 <= o <= 0x21FF or 0x0391 <= o <= 0x03C9 or 0x1D400 <= o <= 0x1D7FF
            or ch in "=<>±×÷√∞∂∇∑∏∫‖ℝℕℤℚℂ")


@dataclass
class _Linha:
    chave: tuple                 # (bloco, linha) no dict do PyMuPDF
    bbox: tuple
    texto: str
    tam: float
    mat: int = 0                 # caracteres matemáticos
    prosa: int = 0               # palavras de prosa
    tipo: str = "prosa"          # prosa | mat | neutra | numero


@dataclass
class Regiao:
    bbox: tuple
    linhas: list                 # chaves (bloco, linha) cobertas, incluindo o número
    texto: str                   # texto original, como o PDF o entrega
    tam: float
    numero: Optional[str] = None
    mascara: list = field(default_factory=list)   # bboxes de linhas alheias no recorte


def _classificar(chave, linha) -> Optional[_Linha]:
    spans = [s for s in linha.get("spans", []) if s.get("text", "").strip()]
    if not spans:
        return None
    texto = "".join(s["text"] for s in linha["spans"]).strip()
    mat = prosa = chars_prosa = 0
    for s in spans:
        if _RE_FONTE_MAT.search(s.get("font", "")):
            mat += sum(1 for c in s["text"] if not c.isspace())
        else:
            mat += sum(1 for c in s["text"] if _eh_simbolo_mat(c))
            palavras = [w for w in _RE_PALAVRA.findall(s["text"])
                        if w.lower() not in _PALAVRAS_MAT and w not in _PALAVRAS_MAT]
            prosa += len(palavras)
            chars_prosa += sum(map(len, palavras))
    lin = _Linha(chave, tuple(linha["bbox"]), texto, max(s.get("size", 0) for s in spans),
                 mat, prosa)
    if _RE_NUMERO_EQ.fullmatch(texto):
        lin.tipo = "numero"
    elif mat and (prosa == 0 or (prosa <= 2 and mat >= 2 * chars_prosa)):
        lin.tipo = "mat"
    elif not prosa and len(texto) <= 8:
        lin.tipo = "neutra"       # "1", "2", "," soltos de frações e índices
    return lin


def _mesma_altura(a: tuple, b: tuple) -> bool:
    sobre = min(a[3], b[3]) - max(a[1], b[1])
    return sobre > 0.5 * min(a[3] - a[1], b[3] - b[1])


def _toca(a: tuple, b: tuple, dx: float, dy: float) -> bool:
    return not (a[2] + dx < b[0] or b[2] + dx < a[0] or a[3] + dy < b[1] or b[3] + dy < a[1])


def detectar(pagina_dict: dict, largura: float, altura: float) -> list:
    """Regiões de fórmulas em destaque numa página (`page.get_text("dict")`)."""
    linhas = []
    for bi, bloco in enumerate(pagina_dict.get("blocks", [])):
        if bloco.get("type") != 0:
            continue
        for li, linha in enumerate(bloco.get("lines", [])):
            lin = _classificar((bi, li), linha)
            if lin:
                linhas.append(lin)

    prosa = [l for l in linhas if l.tipo == "prosa"]
    for l in linhas:
        # fórmula no meio do texto: há prosa colada na mesma altura
        if l.tipo in ("mat", "neutra") and any(
                _mesma_altura(l.bbox, p.bbox) and _toca(l.bbox, p.bbox, 1.5 * l.tam, 0)
                for p in prosa):
            l.tipo = "prosa"

    cands = [l for l in linhas if l.tipo in ("mat", "neutra")]
    pai = list(range(len(cands)))

    def raiz(i):
        while pai[i] != i:
            pai[i] = pai[pai[i]]
            i = pai[i]
        return i

    for i, a in enumerate(cands):
        for j in range(i + 1, len(cands)):
            b = cands[j]
            tam = max(a.tam, b.tam)
            # na mesma altura, partes da fórmula ficam mais afastadas ("u = 0    em Γ")
            dx = 4 * tam if _mesma_altura(a.bbox, b.bbox) else 0.8 * tam
            if _toca(a.bbox, b.bbox, dx, 0.35 * tam):
                pai[raiz(i)] = raiz(j)

    grupos: dict = {}
    for i, l in enumerate(cands):
        grupos.setdefault(raiz(i), []).append(l)

    numeros = [l for l in linhas if l.tipo == "numero"]
    regioes = []
    for g in grupos.values():
        if sum(l.mat for l in g) < 3 or not any(l.tipo == "mat" for l in g):
            continue
        x0 = min(l.bbox[0] for l in g); y0 = min(l.bbox[1] for l in g)
        x1 = max(l.bbox[2] for l in g); y1 = max(l.bbox[3] for l in g)
        if y1 - y0 > 0.4 * altura or x1 - x0 < 8:
            continue
        g.sort(key=lambda l: (round(l.bbox[1]), l.bbox[0]))
        tams = sorted(l.tam for l in g)
        regioes.append(Regiao((x0, y0, x1, y1), [l.chave for l in g],
                              " ".join(l.texto for l in g), tams[len(tams) // 2]))

    regioes = _juntar_regioes(regioes)
    # "(3.2)": vai para a região mais próxima à esquerda, na mesma altura (em duas
    # colunas, a fórmula da esquerda não pega o número da equação da direita)
    for n in numeros:
        alvos = [r for r in regioes if r.numero is None and r.bbox[2] <= n.bbox[0] + 2
                 and r.bbox[1] < n.bbox[3] and r.bbox[3] > n.bbox[1]]
        if alvos:
            reg = max(alvos, key=lambda r: r.bbox[2])
            reg.numero = _RE_NUMERO_EQ.fullmatch(n.texto).group(1)
            reg.linhas.append(n.chave)
    # linhas alheias que invadem o recorte (prosa colada acima/abaixo) são
    # pintadas de branco antes do OCR
    for reg in regioes:
        dentro = set(reg.linhas)
        area = _expandir(reg.bbox, _PAD)
        # a caixa da linha inclui o entrelinhamento: encolhe para não apagar
        # traços vetoriais da fórmula (barra de raiz, fração) colados à prosa
        reg.mascara = [(b[0], b[1] + 0.2 * (b[3] - b[1]), b[2], b[3] - 0.2 * (b[3] - b[1]))
                       for l in linhas if l.tipo == "prosa" and l.chave not in dentro
                       and _toca(b := l.bbox, area, 0, 0)]
    regioes.sort(key=lambda r: (r.bbox[1], r.bbox[0]))
    return regioes


def _expandir(b: tuple, d: float) -> tuple:
    return (b[0] - d, b[1] - d, b[2] + d, b[3] + d)


def _juntar_regioes(regioes: list) -> list:
    """Funde regiões encostadas (ex.: o índice "l=1" de um somatório que o
    agrupamento por linha deixou separado)."""
    mudou = True
    while mudou:
        mudou = False
        for i, a in enumerate(regioes):
            for b in regioes[i + 1:]:
                tam = max(a.tam, b.tam)
                if _toca(a.bbox, b.bbox, 0.8 * tam, 0.35 * tam):
                    a.bbox = (min(a.bbox[0], b.bbox[0]), min(a.bbox[1], b.bbox[1]),
                              max(a.bbox[2], b.bbox[2]), max(a.bbox[3], b.bbox[3]))
                    a.linhas += b.linhas
                    a.texto = f"{a.texto} {b.texto}"
                    a.numero = a.numero or b.numero
                    regioes.remove(b)
                    mudou = True
                    break
            if mudou:
                break
    return regioes


# ══════════════════════════════════════════════════════════════
# Validação
# ══════════════════════════════════════════════════════════════

_SEM_CONTEUDO = {"{", "}", "&", "\\", "\\quad", "\\qquad", "\\,", "\\;", "\\!", "\\left",
                 "\\right", "\\mathrm", "\\begin", "\\end", "\\hfill", "\\vphantom",
                 ".", ",", "~"}


def latex_valido(latex: str) -> bool:
    """Checagens baratas contra saídas degeneradas do OCR: chaves e
    \\begin/\\end balanceados, `\\left`/`\\right` pareados e sem repetição em laço."""
    s = (latex or "").strip()
    if len(s) < 2 or len(s) > 2000:
        return False
    nivel = 0
    for i, c in enumerate(s):
        if c in "{}" and i and s[i - 1] == "\\":
            continue
        nivel += (c == "{") - (c == "}")
        if nivel < 0:
            return False
    if nivel:
        return False
    if sorted(re.findall(r"\\begin\{(\w+\*?)\}", s)) != sorted(re.findall(r"\\end\{(\w+\*?)\}", s)):
        return False
    if len(re.findall(r"\\left\b", s)) != len(re.findall(r"\\right\b", s)):
        return False
    tokens = re.findall(r"\\[A-Za-z]+|\S", s)
    conteudo = [t for t in tokens if t not in _SEM_CONTEUDO]
    if len(conteudo) < 2:
        return False
    seguidos = 1
    for a, b in zip(tokens, tokens[1:]):
        seguidos = seguidos + 1 if a == b and a not in "{}" else 1
        if seguidos >= 5:             # \qquad\qquad..., \cdot\cdot...
            return False
    # laço típico de modelo seq2seq: o mesmo trecho de 4+ tokens repetido 4+ vezes
    for n in (4, 6, 8):
        vistos: dict = {}
        for i in range(len(tokens) - n + 1):
            k = tuple(tokens[i:i + n])
            vistos[k] = vistos.get(k, 0) + 1
            if vistos[k] >= 4 and len(set(k)) > 1:
                return False
    return True


# ══════════════════════════════════════════════════════════════
# Reconhecimento (pix2tex)
# ══════════════════════════════════════════════════════════════

class ErroFormulas(RuntimeError):
    pass


_modelo = None
_lock = threading.Lock()


def _carregar():
    global _modelo
    with _lock:
        if _modelo is None:
            # o albumentations (dependência do pix2tex) consulta o PyPI a cada import
            os.environ.setdefault("NO_ALBUMENTATIONS_UPDATE", "1")
            try:
                from pix2tex.cli import LatexOCR
            except ImportError as e:
                raise ErroFormulas(
                    "pix2tex não está instalado. Rode: pip install --extra-index-url "
                    "https://download.pytorch.org/whl/cpu torch pix2tex") from e
            _modelo = LatexOCR()
    return _modelo


def disponivel() -> bool:
    import importlib.util
    return importlib.util.find_spec("pix2tex") is not None


class Reconhecedor:
    """Rasteriza regiões e as converte em LaTeX (pix2tex), com cache.
    `motor` pode ser trocado nos testes por qualquer `callable(PIL.Image) -> str`."""

    # O pix2tex acerta mais quando a letra tem ~19 px de altura na imagem (é o
    # tamanho do treino). O DPI de cada região sai do tamanho da fonte; se o
    # resultado for inválido, tenta de novo com letras menores e maiores.
    PX_ALVO = (19, 16, 23)

    def __init__(self, motor=None, cache=None):
        self._motor = motor
        if cache is None:
            from app import llm
            cache = llm.cache()
        self.cache = cache
        self.total = self.aceitas = 0

    def _png(self, page, regiao: Regiao, dpi: float) -> bytes:
        import fitz
        from PIL import Image, ImageDraw
        clip = fitz.Rect(_expandir(regiao.bbox, _PAD)) & page.rect
        pix = page.get_pixmap(clip=clip, dpi=dpi)
        im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        esc = pix.width / clip.width
        desenho = ImageDraw.Draw(im)
        for b in regiao.mascara:
            desenho.rectangle([(b[0] - clip.x0) * esc, (b[1] - clip.y0) * esc,
                               (b[2] - clip.x0) * esc, (b[3] - clip.y0) * esc], fill="white")
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return buf.getvalue()

    def latex(self, page, regiao: Regiao) -> Optional[str]:
        """LaTeX da região, ou None se o OCR falhou ou gerou algo inválido."""
        from PIL import Image
        self.total += 1
        for px in self.PX_ALVO:
            dpi = min(600, max(72, round(px * 72 / max(regiao.tam, 4))))
            png = self._png(page, regiao, dpi)
            chave = self.cache.chave("pix2tex", VERSAO, png)
            r = self.cache.get(chave)
            if r is None:
                motor = self._motor or _carregar()
                with Image.open(io.BytesIO(png)) as im:
                    r = {"latex": (motor(im.convert("RGB")) or "").strip()}
                self.cache.set(chave, r)
            if latex_valido(r["latex"]):
                self.aceitas += 1
                return r["latex"]
        return None


class Coletor:
    """Usado pelo ingest: reconhece cada região, guarda o registro da fórmula
    e devolve o texto que entra no lugar dela no parágrafo."""

    def __init__(self, reconhecedor: Optional[Reconhecedor] = None):
        self.rec = reconhecedor or Reconhecedor()
        self.itens: list = []

    def texto(self, page, reg: Regiao) -> str:
        pagina = page.number + 1
        latex = self.rec.latex(page, reg)
        n = sum(1 for f in self.itens if f["pagina"] == pagina) + 1
        self.itens.append({
            "id": f"eq-p{pagina}-{n}",
            "pagina": pagina,
            "numero": reg.numero,
            "latex": latex,
            "texto_original": reg.texto,
            "bbox": [round(v, 1) for v in reg.bbox],
        })
        sufixo = f" ({reg.numero})" if reg.numero else ""
        # sem LaTeX válido, fica o texto que o PDF entrega (nada é inventado)
        return f"$${latex}$${sufixo}" if latex else reg.texto + sufixo
