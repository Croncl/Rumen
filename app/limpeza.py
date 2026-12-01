"""
Rumen — app/limpeza.py
───────────────────────────────────────────────────────────────
Limpeza determinística de texto extraído (sem LLM): barata, reprodutível
e sem risco de "inventar" conteúdo.

  limpar_caracteres()  → ligaduras, caracteres de controle/invisíveis,
                         espaços especiais, pontilhados de sumário
  juntar_linhas()      → desfaz quebras de linha do layout dentro de um parágrafo
  eh_lixo()            → fragmentos sem conteúdo (rótulos de figura, símbolos soltos)

`limpar_caracteres` é seguro para qualquer texto (inclusive código).
`juntar_linhas` e `eh_lixo` só fazem sentido para prosa (PDF / OCR).
"""

from __future__ import annotations

import re
import unicodedata

_LIGADURAS = str.maketrans({
    "ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st",
})
_ESPACOS_ESPECIAIS = re.compile(r"[  -   　]")
_INVISIVEIS = re.compile(r"[­​-‍⁠﻿]")  # soft hyphen, zero-width, BOM
_CONTROLE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f�]")   # mantém \t e \n
_PONTILHADO = re.compile(r"(?:\s*[.·…]\s*){4,}")                 # "Capítulo 1 ........ 12"
_ESPACOS = re.compile(r"[ \t]+")
_LINHAS_VAZIAS = re.compile(r"\n{3,}")


def limpar_caracteres(texto: str) -> str:
    if not texto:
        return texto
    texto = unicodedata.normalize("NFC", texto).translate(_LIGADURAS)
    texto = _INVISIVEIS.sub("", texto)
    texto = _ESPACOS_ESPECIAIS.sub(" ", texto)
    texto = _CONTROLE.sub("", texto)
    texto = _PONTILHADO.sub(" … ", texto)
    texto = _ESPACOS.sub(" ", texto)
    texto = "\n".join(l.strip() for l in texto.split("\n"))
    return _LINHAS_VAZIAS.sub("\n\n", texto).strip()


_RE_HIFEN_FIM = re.compile(r"(\w)-$")
_RE_ITEM = re.compile(r"^(?:[-•*▪◦●]|\d+[.)]|[a-z][.)])\s")


def juntar_linhas(paragrafo: str) -> str:
    """
    Une as linhas de um parágrafo quebradas pelo layout do PDF.
    Preserva quebras antes de itens de lista ("- ", "1. ", "a) ").
    """
    linhas = [l.strip() for l in paragrafo.split("\n") if l.strip()]
    if len(linhas) <= 1:
        return linhas[0] if linhas else ""
    saida = linhas[0]
    for linha in linhas[1:]:
        if _RE_ITEM.match(linha):
            saida += "\n" + linha
        elif _RE_HIFEN_FIM.search(saida) and linha[:1].islower():
            saida = saida[:-1] + linha          # "impor-" + "tant" → "important"
        else:
            saida += " " + linha
    return saida


_RE_PALAVRA = re.compile(r"[^\W\d_]{3,}")


def eh_lixo(paragrafo: str) -> bool:
    """
    Fragmento curto sem nenhuma palavra real (3+ letras): rótulos de eixos
    e diagramas ("s1 s2", "r = 1", "⋄"), números soltos, símbolos.
    Equações com nomes ("return = 0.5") e frases curtas são mantidas.
    """
    t = paragrafo.strip()
    if not t:
        return True
    if t.startswith("$$"):          # fórmula reconhecida em LaTeX (app/formulas.py)
        return False
    if len(t) > 40:
        return False
    return not _RE_PALAVRA.search(t)


# ══════════════════════════════════════════════════════════════
# Trechos sem conteúdo (sumário, índice remissivo, referências)
# ══════════════════════════════════════════════════════════════
# Usado para não gastar uma chamada de LLM com eles. Conservador de propósito:
# trecho marcado fica fora da busca, então só marca quando quase todo o trecho
# é do mesmo tipo (trechos mistos — fim de capítulo + início das referências —
# continuam indo para o LLM).

# "Plano de Trabalho … 39", "1.2 Background … 15", "CAPÍTULO III - DA SUPERVISÃO 34"
_RE_LINHA_SUMARIO = re.compile(
    r"(?:…|\.{2,})\s*\d{1,4}\s*$"
    r"|^(?:cap[ií]tulo|chapter|parte|part|se[cç][aã]o|section|anexo|ap[eê]ndice|appendix)\b.{0,100}\s\d{1,4}\s*$"
    r"|^(?:\d+(?:\.\d+)*\.?|[IVXLC]+\s*[-–.])\s+\S.{0,100}?\s\d{1,4}\s*$", re.I)
# índice remissivo: "Auditoria, 12, 45-47" / "Bellman equation 23, 41"
_RE_LINHA_INDICE = re.compile(r"^[^\d\n]{2,70}?[,\s]\s*\d{1,4}(?:\s*[-–]\s*\d{1,4})?(?:\s*,\s*\d{1,4}(?:\s*[-–]\s*\d{1,4})?)*\s*$")
_MARCAS_BIBLIO = [re.compile(p) for p in (
    r"\b[A-ZÀ-Ý][A-ZÀ-Ý'-]{2,},\s+[A-ZÀ-Ý]",                  # ATTIE, William (ABNT)
    r"\b[A-Z][a-zà-ÿ'-]+,\s+(?:[A-Z]\.\s?){1,3}(?:,|;|&|and\b|e\b)",  # Smith, J. R.,
    r"\bet al\b", r"\bIn:", r"\bpp?\.\s?\d", r"\b[vn]\.\s?\d", r"\bvol\.\s?\d",
    r"\bdoi\b|doi\.org|https?://", r"Dispon[ií]vel em|Acesso em|Retrieved from",
    r"\bISBN\b|\bISSN\b", r"\b\d+\.?\s?ed\.", r"Proceedings|Journal|Conference|Trans\.|IEEE|Springer|Elsevier|arXiv",
    r"\(\s?(?:19|20)\d{2}[a-z]?\s?\)", r"\[\d{1,3}\]\s+[A-ZÀ-Ý]",
)]


# início de entrada bibliográfica: o que separa uma lista de referências de um
# cabeçalho de artigo (que também tem DOI, revista e ano)
_ENTRADAS_BIBLIO = [_MARCAS_BIBLIO[0], _MARCAS_BIBLIO[1], _MARCAS_BIBLIO[-1],
                    re.compile(r"(?:^|\s)\d{1,3}\.\s+[A-ZÀ-Ý][a-zà-ÿ'-]+,?\s+(?:[A-Z]\.|[A-Z][a-z]+,)"),
                    re.compile(r"\b[A-Z][a-zà-ÿ'-]+\s+(?:[A-Z]{1,3}|[A-Z]\.(?:\s?[A-Z]\.)*),?\s.{0,80}?\((?:19|20)\d{2}[a-z]?\)"),
                    # inicial antes do sobrenome: "V.V. Abramova," / "M. Kim, T. Kristjansson,"
                    re.compile(r"\b(?:[A-Z]\.-?\s?){1,3}[A-Z][a-zà-ÿ'-]+(?:,|\s+(?:and|e|&)\s)")]


def _janela_eh_referencia(texto: str) -> bool:
    return sum(len(r.findall(texto)) for r in _MARCAS_BIBLIO) >= 3


def tipo_sem_conteudo(texto: str) -> "str | None":
    """
    "sumário", "índice remissivo" ou "referências" quando o trecho inteiro é
    desse tipo; None caso contrário (na dúvida, None).
    """
    linhas = [l.strip() for l in texto.splitlines() if l.strip()]
    if not linhas:
        return None

    # sumário / índice: linha a linha (essas listas mantêm uma entrada por linha)
    if len(linhas) >= 6 and sum(map(len, linhas)) / len(linhas) < 110:
        sumario = sum(1 for l in linhas if _RE_LINHA_SUMARIO.search(l))
        indice = sum(1 for l in linhas if _RE_LINHA_INDICE.match(l))
        if sumario >= 0.75 * len(linhas):
            return "sumário"
        if indice >= 0.75 * len(linhas):
            return "índice remissivo"

    # referências: em janelas de ~50 palavras (às vezes vêm coladas num parágrafo
    # só); todas as janelas precisam parecer bibliografia
    palavras = texto.split()
    if len(palavras) < 80:
        return None
    if sum(len(r.findall(texto)) for r in _ENTRADAS_BIBLIO) < max(4, len(palavras) // 40):
        return None
    passo = 50
    janelas = [" ".join(palavras[i:i + passo]) for i in range(0, len(palavras), passo)]
    if len(janelas[-1].split()) < 20 and len(janelas) > 1:   # sobra curta: junta à anterior
        sobra = janelas.pop()
        janelas[-1] += " " + sobra
    if all(_janela_eh_referencia(j) for j in janelas):
        return "referências"
    return None
