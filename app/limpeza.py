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
