"""
Rumen — app/chunking.py
───────────────────────────────────────────────────────────────
Divide um documento em blocos ("chunks") prontos para LLMs e RAG.

Regras:
  1. Nunca ultrapassa `max_tokens` (parágrafos grandes são quebrados
     por frase e, em último caso, por tamanho).
  2. Uma nova seção (heading) inicia um novo bloco, a menos que o bloco
     atual ainda seja pequeno demais (< `min_tokens`, padrão 10% do máximo)
     — evita blocos com só um título.
  3. Quando um bloco é fechado por tamanho (no meio de uma seção), os
     últimos parágrafos são repetidos no início do próximo (`overlap_tokens`).
  4. Cada bloco carrega metadados estáveis: id, páginas, seção, figuras.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Callable, Iterable, Optional

from app.limpeza import eh_lixo, juntar_linhas, limpar_caracteres


# ══════════════════════════════════════════════════════════════
# Contagem de tokens
# ══════════════════════════════════════════════════════════════

@lru_cache(maxsize=1)
def _encoder():
    """Usa tiktoken se instalado; senão, cai para a heurística chars/4."""
    try:
        import tiktoken
        return tiktoken.get_encoding("cl100k_base")
    except Exception:
        return None


def nome_tokenizador() -> str:
    return "tiktoken/cl100k_base" if _encoder() is not None else "aprox/chars÷4"


def contar_tokens(texto: str) -> int:
    enc = _encoder()
    if enc is not None:
        return len(enc.encode(texto, disallowed_special=()))
    return max(1, (len(texto) + 3) // 4) if texto else 0


# ══════════════════════════════════════════════════════════════
# Estruturas
# ══════════════════════════════════════════════════════════════

@dataclass
class Unidade:
    """Um parágrafo (ou pedaço de parágrafo) com sua posição no documento."""
    texto: str
    pagina: int
    secao: tuple = ()
    tokens: int = 0
    inicio_secao: bool = False
    rotulo: str = ""            # "Art. 5º", "Item 3", "Slide 4" (estratégias de app/fatiamento.py)
    paginas: tuple = ()         # quando a unidade atravessa páginas (artigo longo)


@dataclass
class Chunk:
    indice: int
    texto: str
    paginas: list
    secao: list
    tokens: int
    tipo: str = "texto"
    figuras: list = field(default_factory=list)
    extra: dict = field(default_factory=dict)
    rotulos: list = field(default_factory=list)   # rótulos das unidades, sem repetição


# ══════════════════════════════════════════════════════════════
# Segmentação em parágrafos e seções
# ══════════════════════════════════════════════════════════════

_RE_PARAGRAFO = re.compile(r"\n\s*\n")
_RE_FRASE = re.compile(r"(?<=[.!?;:])\s+(?=[A-ZÀ-Ý0-9\"'(\[])")
_RE_ESPACOS = re.compile(r"\s+")
_SEP = 1  # tokens reservados para cada separador "\n\n" entre parágrafos


_RE_NUMERACAO = re.compile(
    r"^(?:(?:chapter|cap[íi]tulo|cap\.|section|se[çc][ãa]o|part|parte|appendix|ap[êe]ndice)"
    r"\s+[\dIVXLC]+\.?|\d+(?:\.\d+)*\.?|[A-Z]\.(?:\d+(?:\.\d+)*)?)\s+",
    re.IGNORECASE)


def _normalizar(t: str) -> str:
    return _RE_ESPACOS.sub(" ", t.lstrip("#").strip()).lower()


def _sem_numeracao(t: str) -> str:
    """'3.2 goals and rewards' → 'goals and rewards'."""
    return _RE_NUMERACAO.sub("", t, count=1)


def _indice_headings(headings: Iterable[dict], nivel_max: int) -> dict:
    """{pagina: [(texto_normalizado, nivel, titulo, do_sumario), ...]} — só níveis <= nivel_max."""
    idx: dict = {}
    for h in headings or []:
        if h.get("nivel", 9) > nivel_max:
            continue
        txt = _normalizar(h.get("texto", ""))
        if len(txt) < 2:
            continue
        idx.setdefault(h["pagina"], []).append(
            (txt, h["nivel"], h["texto"].strip(), h.get("fonte") == "sumario"))
    return idx


def _casa(linha: str, titulo: str) -> bool:
    """A linha é o título, começa com ele, ou é um prefixo longo dele
    (título quebrado/hifenizado: 'why are returns impor-' ~ '... important?')."""
    if linha == titulo:
        return True
    if len(titulo) >= 4 and linha.startswith(titulo) and len(linha) - len(titulo) <= 80:
        return True
    linha = linha.rstrip("-")
    return len(linha) >= max(10, 0.6 * len(titulo)) and titulo.startswith(linha)


def _match_heading(paragrafo: str, candidatos: list) -> Optional[tuple]:
    """Retorna (titulo, nivel) se o parágrafo começa com um heading da página."""
    linhas = paragrafo.strip().split("\n")
    primeira = linhas[0]
    # títulos às vezes quebram em 2 linhas ("Chapter 3" / "Finite MDPs")
    tentativas = [primeira] + ([" ".join(linhas[:2])] if len(linhas) > 1 else [])
    melhor = None
    for tentativa in tentativas:
        norm = _normalizar(tentativa)
        if not norm or len(norm) > 160:
            continue
        variantes = {norm, _sem_numeracao(norm)}
        for cand in candidatos:
            txt = cand[0]
            alvos = {txt, _sem_numeracao(txt)}
            ok = any(_casa(v, a) for v in variantes for a in alvos if a and v)
            if ok and (melhor is None or len(txt) > len(melhor[0])):
                melhor = cand
    if melhor:
        # do sumário: usa o título "limpo"; senão, o texto como aparece na página
        return (melhor[2] if melhor[3] else primeira.lstrip("#").strip()), melhor[1], melhor
    return None


def segmentar(paginas: dict, headings: list = None, nivel_max_heading: int = 3,
              prosa: bool = False) -> list:
    """
    Converte {pagina: texto} em lista de Unidades com o caminho de seção.

    prosa=True (PDF/OCR): une linhas quebradas pelo layout e descarta
    fragmentos sem conteúdo. Use False para notebooks (código).
    """
    idx = _indice_headings(headings, nivel_max_heading)
    pilha: list = []  # [(nivel, titulo)]
    unidades = []

    for pag in sorted(paginas):
        texto = limpar_caracteres(paginas[pag] or "")
        if not texto.strip():
            continue
        candidatos = idx.get(pag, [])
        pars = [p.strip() for p in _RE_PARAGRAFO.split(texto) if p.strip()]
        matches = [_match_heading(p, candidatos) if candidatos else None for p in pars]

        # Entradas do sumário que não aparecem literalmente na página (título
        # partido, OCR, hifenização...) abrem a seção no início da página.
        achados = {id(m[2]) for m in matches if m}
        pendentes = [c for c in candidatos if c[3] and id(c) not in achados]
        forcar_no_inicio = bool(pendentes)
        for _, nivel, titulo, _ in pendentes:
            while pilha and pilha[-1][0] >= nivel:
                pilha.pop()
            pilha.append((nivel, titulo))

        for i, (par, novo) in enumerate(zip(pars, matches)):
            if novo:
                titulo, nivel, _ = novo
                while pilha and pilha[-1][0] >= nivel:
                    pilha.pop()
                pilha.append((nivel, titulo))
            elif prosa and eh_lixo(par):
                continue
            if prosa:
                par = juntar_linhas(par)
            unidades.append(Unidade(
                texto=par,
                pagina=pag,
                secao=tuple(t for _, t in pilha),
                tokens=contar_tokens(par),
                inicio_secao=bool(novo) or (i == 0 and forcar_no_inicio),
            ))
    return unidades


def _quebrar(u: Unidade, max_tokens: int) -> list:
    """Quebra uma unidade maior que max_tokens em frases (e, se preciso, por tamanho)."""
    if u.tokens <= max_tokens:
        return [u]
    pedacos, atual = [], ""
    frases = _RE_FRASE.split(u.texto)
    for frase in frases:
        candidato = f"{atual} {frase}".strip() if atual else frase
        if contar_tokens(candidato) <= max_tokens:
            atual = candidato
            continue
        if atual:
            pedacos.append(atual)
        # frase sozinha ainda grande demais → corte duro por caracteres
        while contar_tokens(frase) > max_tokens:
            corte = max(1, len(frase) * max_tokens // contar_tokens(frase))
            # a densidade de tokens varia ao longo do texto: encolhe até caber
            while corte > 1 and contar_tokens(frase[:corte]) > max_tokens:
                corte = int(corte * 0.9)
            espaco = frase.rfind(" ", 0, corte)
            corte = espaco if espaco > corte // 2 else corte
            pedacos.append(frase[:corte].strip())
            frase = frase[corte:].strip()
        atual = frase
    if atual:
        pedacos.append(atual)
    return [
        Unidade(texto=p, pagina=u.pagina, secao=u.secao, tokens=contar_tokens(p),
                inicio_secao=u.inicio_secao and i == 0, rotulo=u.rotulo, paginas=u.paginas)
        for i, p in enumerate(pedacos)
    ]


# ══════════════════════════════════════════════════════════════
# Montagem dos blocos
# ══════════════════════════════════════════════════════════════

def dividir(
    paginas: dict,
    headings: list = None,
    max_tokens: int = 1000,
    overlap_tokens: int = 100,
    min_tokens: Optional[int] = None,
    rotulo_pagina: Optional[Callable[[int], str]] = None,
    prosa: bool = False,
) -> list:
    """
    Divide {pagina: texto} em Chunks respeitando seções e limite de tokens.

    rotulo_pagina: se fornecido, insere um marcador (ex.: "[Página 3]") quando
    a página muda dentro de um bloco — útil para leitura humana/LLM, não para RAG.
    """
    unidades = segmentar(paginas, headings, prosa=prosa)
    return montar(unidades, max_tokens=max_tokens, overlap_tokens=overlap_tokens,
                  min_tokens=min_tokens, rotulo_pagina=rotulo_pagina)


def limite_unidade(max_tokens: int, rotulo_pagina: Optional[Callable[[int], str]] = None) -> int:
    """Maior unidade que cabe num bloco (descontando separador e rótulo de página)."""
    rot = contar_tokens(rotulo_pagina(99999)) + 1 if rotulo_pagina else 0
    return max(20, max_tokens - _SEP - rot)


def montar(
    unidades: list,
    max_tokens: int = 1000,
    overlap_tokens: int = 100,
    min_tokens: Optional[int] = None,
    rotulo_pagina: Optional[Callable[[int], str]] = None,
) -> list:
    """
    Junta unidades em Chunks: nunca passa de `max_tokens`, abre bloco novo em
    `inicio_secao` (se o atual já tem `min_tokens`) e repete o fim do bloco
    anterior quando corta no meio de uma seção (`overlap_tokens`).
    Unidades maiores que o limite são quebradas por frase.
    """
    if max_tokens < 50:
        raise ValueError("max_tokens deve ser >= 50")
    overlap_tokens = max(0, min(overlap_tokens, max_tokens // 2))
    if min_tokens is None:
        min_tokens = max(30, max_tokens // 10)

    # custo de cada junção "\n\n" e de um eventual rótulo de página
    _rotulo_tokens = contar_tokens(rotulo_pagina(99999)) + 1 if rotulo_pagina else 0
    limite = limite_unidade(max_tokens, rotulo_pagina)
    unidades = [p for u in unidades for p in _quebrar(u, limite)]

    chunks: list = []
    atual: list = []
    total = 0

    def _montar_texto(us: list) -> str:
        partes, pag_ant = [], None
        for u in us:
            if rotulo_pagina and u.pagina != pag_ant:
                partes.append(rotulo_pagina(u.pagina))
            partes.append(u.texto)
            pag_ant = u.pagina
        return "\n\n".join(partes)

    def _fechar():
        if not atual:
            return
        texto = _montar_texto(atual)
        rotulos = []
        for u in atual:
            if u.rotulo and u.rotulo not in rotulos:
                rotulos.append(u.rotulo)
        chunks.append(Chunk(
            indice=len(chunks) + 1,
            texto=texto,
            paginas=sorted({p for u in atual for p in (u.paginas or (u.pagina,))}),
            secao=list(atual[0].secao) if atual[0].secao else list(atual[-1].secao),
            tokens=contar_tokens(texto),
            rotulos=rotulos,
        ))

    for u in unidades:
        if atual and u.inicio_secao and total >= min_tokens:
            _fechar()
            atual, total = [], 0
        elif atual and total + u.tokens + _SEP > max_tokens:
            _fechar()
            # overlap: repete as últimas unidades da mesma seção
            cauda, t = [], 0
            for prev in reversed(atual):
                if prev.secao != u.secao or t + prev.tokens + _SEP > overlap_tokens:
                    break
                cauda.insert(0, prev)
                t += prev.tokens + _SEP
            if t + u.tokens + _SEP > max_tokens:
                cauda, t = [], 0
            atual, total = cauda, t
        atual.append(u)
        total += u.tokens + _SEP + (_rotulo_tokens if rotulo_pagina else 0)

    _fechar()
    return chunks
