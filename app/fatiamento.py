"""
Rumen — app/fatiamento.py
───────────────────────────────────────────────────────────────
Fatiamento adaptativo: escolhe a estratégia de chunking pelo tipo de documento.

  legislacao  leis, INs, decretos, portarias  → por artigo, com a hierarquia
              Livro › Título › Capítulo › Seção; artigos curtos agrupados
  oficio      ofícios, notas, memorandos, pareceres → curto: 1 ou 2 trechos
              inteiros; longo: por item numerado, com o assunto no contexto
  slides      apresentações → um trecho por slide (slides muito curtos são
              juntados), com o título do slide como seção
  material    livros, apostilas, manuais → por seção/capítulo (comportamento atual)
  generico    nada reconhecido → comportamento atual

Seguro por construção:
  • a detecção só escolhe uma estratégia especial com sinal forte; na dúvida,
    fica o comportamento atual (material/genérico);
  • documentos mistos são tratados por região: na legislação, só os trechos
    em artigos são fatiados por artigo, o resto (preâmbulo, anexos, um manual
    inteiro depois da resolução) segue o critério normal;
  • o limite de tokens vale sempre; nenhum artigo/item/slide é cortado ao meio
    se couber num trecho.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Optional

from app.chunking import Unidade, contar_tokens, dividir, limite_unidade, montar
from app.limpeza import eh_lixo, juntar_linhas, limpar_caracteres

TIPOS = {
    "legislacao": "Legislação",
    "oficio": "Ofício/nota",
    "material": "Material de estudo",
    "slides": "Slides",
    "generico": "Genérico",
}
COMO = {
    "legislacao": "por artigo",
    "oficio": "por item numerado",
    "material": "por seção e capítulo",
    "slides": "um trecho por slide",
    "generico": "por seção, ou por tamanho",
}

# ── Padrões ────────────────────────────────────────────────────────
# Início de artigo, sempre no começo da linha e seguido de texto em maiúscula:
# "Art. 5º O segurado", "Art. 10. A partir", "Art. 1º-A. Fica". Remissões
# ("nos termos do art. 12", "Art. 12 da Lei…") não casam.
RE_ARTIGO = re.compile(
    r"^Art\.\s*(\d{1,4})\s*(?:[ºo°](?=[\s.-])|\.)?(-[A-Z])?\.?\s+(?=[A-ZÀ-Ý\"“'(])")
# Hierarquia: "LIVRO I", "TÍTULO II", "CAPÍTULO III", "Seção IV", "Subseção Única"
RE_HIERARQUIA = re.compile(
    r"^(LIVRO|T[ÍI]TULO|CAP[ÍI]TULO|SE[ÇC][ÃA]O|Se[çc][ãa]o|SUBSE[ÇC][ÃA]O|Subse[çc][ãa]o)"
    r"\s+([IVXLCDM]+|[ÚU]NIC[AO]|[ÚU]nic[ao]|\d+)\b\.?\s*[-–—]?\s*(.*)$")
_NIVEL = {"livro": 1, "titulo": 2, "capitulo": 3, "secao": 4, "subsecao": 5}
# Título de anexo: em maiúsculas e sozinho na linha ("ANEXO", "ANEXO II", "ANEXO ÚNICO");
# "anexo ao requerimento…" no meio do texto não conta
RE_ANEXO = re.compile(r"^ANEXOS?(?:\s+(?:[IVXLCDM]+|\d+|[ÚU]NICO))?\s*[-–—:]?\s*$")
# Continuação de um artigo: §, parágrafo único, inciso, alínea, item, citação
# (inclui listas "1. …" e notas "(Redação dada pela …)")
RE_CONTINUACAO = re.compile(
    r"^(?:§\s*\d|Par[áa]grafo\s+[úu]nico|[IVXLCDM]{1,10}\s*(?:[-–—]|$)|[-–—]\s|[a-z]\)|\d{1,2}[).]\s|[\"“'(])")
# parágrafos "estranhos" tolerados dentro de um artigo (célula de tabela, quebra
# de página) se logo depois o artigo continuar; mais que isso fecha o artigo
_TOLERANCIA = 2

RE_CABECALHO_OFICIO = re.compile(
    r"^\s*(?:Of[ií]cio(?:-Circular)?(?:\s+Conjunto)?|Memorando(?:-Circular)?(?:\s+Conjunto)?|"
    r"Nota\s+T[ée]cnica|Nota\s+Informativa|Nota|Parecer|Despacho|Informa[çc][ãa]o)\b"
    r"[^\n]{0,40}?\bn[ºo°.]", re.I | re.M)
RE_ASSUNTO = re.compile(r"^\s*(?:Assunto|Ref\.?|Refer[êe]ncia)\s*:\s*(.+)$", re.I | re.M)
# Item numerado de ofício: "3.", "2.1.", "18.7.1 Texto" (até 2 dígitos: "2019." não é item)
RE_ITEM = re.compile(r"^([1-9]\d?)((?:\.\d{1,2})*)\.?(?=\s|$)")


@dataclass
class Deteccao:
    tipo: str
    automatico: bool = True
    confianca: str = "alta"        # alta | media (só informativo)
    sinais: dict = field(default_factory=dict)
    aviso: str = ""

    def para_dict(self) -> dict:
        return {"tipo": self.tipo, "nome": TIPOS[self.tipo], "como": COMO[self.tipo],
                "automatico": self.automatico, "confianca": self.confianca,
                "sinais": self.sinais, **({"aviso": self.aviso} if self.aviso else {})}


# ══════════════════════════════════════════════════════════════
# Detecção
# ══════════════════════════════════════════════════════════════

def _linhas(paginas: dict):
    for pag in sorted(paginas):
        for par in (paginas[pag] or "").split("\n\n"):
            for linha in par.splitlines():
                if linha.strip():
                    yield pag, linha.strip()


def _artigos(paginas: dict) -> list:
    return [int(m.group(1)) for _, l in _linhas(paginas) if (m := RE_ARTIGO.match(l))]


def _sequencia(nums: list) -> float:
    """Fração de pares consecutivos em que o número do artigo sobe 0 ou 1
    (artigos "1º-A" repetem o número)."""
    if len(nums) < 2:
        return 0.0
    return sum(1 for a, b in zip(nums, nums[1:]) if 0 <= b - a <= 1) / (len(nums) - 1)


def detectar(doc) -> Deteccao:
    """Tipo do documento a partir do texto extraído (só PDFs; o resto é genérico)."""
    if doc.tipo != "pdf":
        return Deteccao("generico", sinais={"motivo": f"arquivo {doc.tipo}"})
    paginas = doc.paginas
    n_pag = max(1, len(paginas))
    palavras = sum(len((t or "").split()) for t in paginas.values()) / n_pag
    paisagem = doc.estatisticas.get("fracao_paisagem", 0.0)
    nums = _artigos(paginas)
    seq = _sequencia(nums)
    inicio = "\n\n".join((paginas.get(p) or "") for p in sorted(paginas)[:2])
    oficio = bool(RE_CABECALHO_OFICIO.search(inicio))
    assunto = bool(RE_ASSUNTO.search(inicio))
    itens = sum(1 for _, l in _linhas(paginas) if RE_ITEM.match(l))
    sinais = {"paginas": n_pag, "palavras_por_pagina": round(palavras),
              "fracao_paisagem": round(paisagem, 2), "artigos": len(nums),
              "sequencia_artigos": round(seq, 2), "cabecalho_oficio": oficio,
              "assunto": assunto, "itens_numerados": itens,
              "headings": len(doc.headings)}

    if n_pag >= 3 and paisagem >= 0.8 and palavras <= 150:
        return Deteccao("slides", sinais=sinais)
    # artigos de verdade aparecem em sequência (1º, 2º, 3º…); remissões soltas não
    if len(nums) >= 3 and seq >= 0.7:
        conf = "alta" if len(nums) >= 10 else "media"
        return Deteccao("legislacao", confianca=conf, sinais=sinais)
    if oficio and n_pag <= 40 and (assunto or itens >= 3):
        return Deteccao("oficio", sinais=sinais)
    if len(doc.headings) >= 3:
        return Deteccao("material", sinais=sinais)
    return Deteccao("generico", sinais=sinais)


def escolher(doc, tipo: str = "auto") -> Deteccao:
    """`tipo="auto"` detecta; um tipo explícito força a estratégia."""
    if tipo in (None, "", "auto"):
        return detectar(doc)
    if tipo not in TIPOS:
        raise ValueError(f"Tipo de documento inválido: {tipo!r} (use auto ou {', '.join(TIPOS)})")
    d = detectar(doc)
    return Deteccao(tipo, automatico=False, sinais={**d.sinais, "detectado": d.tipo})


# ══════════════════════════════════════════════════════════════
# Estratégias
# ══════════════════════════════════════════════════════════════

def _paragrafos(paginas: dict, quebrar_em) -> list:
    """[(pagina, texto)] dos parágrafos, abrindo parágrafo novo em toda linha que
    `quebrar_em` reconhece — o PyMuPDF às vezes junta dois artigos/itens num
    bloco só, e isso tem de ser desfeito ANTES de juntar as linhas."""
    saida = []
    for pag in sorted(paginas):
        texto = limpar_caracteres(paginas[pag] or "")
        for par in re.split(r"\n\s*\n", texto):
            atual = []
            for linha in par.splitlines():
                if atual and quebrar_em(linha.strip()):
                    saida.append((pag, "\n".join(atual)))
                    atual = []
                atual.append(linha)
            if atual and "".join(atual).strip():
                saida.append((pag, "\n".join(atual)))
    return saida


def _quebrar_com_cabecalho(partes: list, rotulo: str, cabecalho: str, limite: int,
                           secao: tuple, inicio: bool) -> list:
    """Agrupa as partes (parágrafos) de um artigo/item em unidades que caibam no
    limite; da segunda em diante, repete o cabeçalho ("Art. 5º (continuação) —
    caput…") para o trecho não ficar sem o contexto."""
    unidades, atual, pags = [], [], set()

    def _fechar():
        if not atual:
            return
        texto = "\n".join(atual)
        if unidades:
            texto = f"{cabecalho}\n{texto}"
        unidades.append(Unidade(texto=texto, pagina=min(pags), secao=secao,
                                tokens=contar_tokens(texto), rotulo=rotulo,
                                inicio_secao=inicio and not unidades,
                                paginas=tuple(sorted(pags))))

    margem = contar_tokens(cabecalho) + 2
    for pag, texto in partes:
        if atual and contar_tokens("\n".join(atual + [texto])) + margem > limite:
            _fechar()
            atual, pags = [], set()
        atual.append(texto)
        pags.add(pag)
    _fechar()
    return unidades


def _resumo_caput(texto: str, max_tokens: int = 40) -> str:
    """Começo do caput, para repetir nas continuações de um artigo longo."""
    caput = texto.split("\n")[0]
    if contar_tokens(caput) <= max_tokens:
        return caput
    palavras = caput.split()
    while palavras and contar_tokens(" ".join(palavras) + " …") > max_tokens:
        palavras = palavras[:-max(1, len(palavras) // 8)]
    return " ".join(palavras) + " …"


def _hierarquia(linha_titulo: str, resto: list):
    m = RE_HIERARQUIA.match(linha_titulo)
    if not m:
        return None
    chave = (m.group(1).lower().replace("í", "i").replace("ç", "c").replace("ã", "a"))
    nivel = _NIVEL.get(chave)
    if not nivel:
        return None
    nome = " ".join([m.group(3).strip(), *[r.strip() for r in resto]]).strip(" -–—")
    rotulo = f"{m.group(1).capitalize() if m.group(1).isupper() else m.group(1)} {m.group(2)}"
    return nivel, (f"{rotulo} – {nome}" if nome else rotulo)


_RE_ARTIGO_COLADO = re.compile(
    r"(?<=[.;:])\s*(?=Art\.\s*(\d{1,4})\s*(?:[ºo°]|\.)?\s*(?:-[A-Z]\.?\s*)?[A-ZÀ-Ý\"“(])")


def _separar_artigos_colados(paginas: dict) -> dict:
    """O PDF às vezes cola o artigo seguinte no fim da linha anterior
    ("…apuração.Art. 49. O relatório…"). Quebra a linha ali, mas só quando o
    número continua a sequência (remissões e citações não continuam)."""
    ultimo, saida = 0, {}
    for pag in sorted(paginas):
        linhas = []
        for linha in (paginas[pag] or "").split("\n"):
            m = RE_ARTIGO.match(linha.strip())
            if m:
                ultimo = int(m.group(1))
            while True:
                col = next((c for c in _RE_ARTIGO_COLADO.finditer(linha)
                            if c.start() > 0 and int(c.group(1)) == ultimo + 1), None)
                if not col:
                    break
                linhas.append(linha[:col.start()])
                linha = linha[col.start():].lstrip()
                ultimo += 1
            linhas.append(linha)
        saida[pag] = "\n".join(linhas)
    return saida


def fatiar_legislacao(paginas: dict, max_tokens: int, overlap_tokens: int,
                      rotulo_pagina=None) -> list:
    """Por artigo, por região: artigos (com §, incisos e alíneas) viram unidades
    inteiras; o que não é artigo (preâmbulo, anexo, texto de manual) segue o
    critério normal de parágrafos."""
    limite = limite_unidade(max_tokens, rotulo_pagina)
    paginas = _separar_artigos_colados(paginas)
    pars = _paragrafos(paginas, lambda l: bool(RE_ARTIGO.match(l) or RE_HIERARQUIA.match(l)
                                               or RE_ANEXO.match(l)))
    pilha: list = []          # [(nivel, nome)]
    unidades: list = []
    artigo: Optional[dict] = None
    mudou_secao = False
    em_anexo = False
    ultimo_art = 0
    pendentes: list = []      # parágrafos estranhos em espera dentro de um artigo

    def secao_atual():
        return tuple(n for _, n in pilha)

    def normal(pag, texto):
        nonlocal mudou_secao
        par = juntar_linhas(texto)
        if eh_lixo(par):
            return
        unidades.append(Unidade(texto=par, pagina=pag, secao=secao_atual(),
                                tokens=contar_tokens(par), inicio_secao=mudou_secao))
        mudou_secao = False

    def fechar_artigo():
        espera = list(pendentes)
        pendentes.clear()
        _fechar()
        for pag, texto in espera:     # não voltaram ao artigo: critério normal
            normal(pag, texto)

    def _fechar():
        nonlocal artigo
        if not artigo:
            return
        partes = [(p, juntar_linhas(t)) for p, t in artigo["partes"]]
        texto_total = "\n".join(t for _, t in partes)
        cab = f"{_resumo_caput(partes[0][1])} (continuação)"
        if contar_tokens(texto_total) <= limite:
            pags = tuple(sorted({p for p, _ in partes}))
            unidades.append(Unidade(texto=texto_total, pagina=pags[0], secao=artigo["secao"],
                                    tokens=contar_tokens(texto_total), rotulo=artigo["rotulo"],
                                    inicio_secao=artigo["inicio"], paginas=pags))
        else:
            unidades.extend(_quebrar_com_cabecalho(partes, artigo["rotulo"], cab, limite,
                                                   artigo["secao"], artigo["inicio"]))
        artigo = None

    for pag, texto in pars:
        linhas = [l.strip() for l in texto.splitlines() if l.strip()]
        if not linhas:
            continue
        primeira = linhas[0]
        h = _hierarquia(primeira, linhas[1:3]) if len(primeira) < 80 else None
        if h and not em_anexo:
            fechar_artigo()
            nivel, nome = h
            while pilha and pilha[-1][0] >= nivel:
                pilha.pop()
            pilha.append((nivel, nome))
            mudou_secao = True
            continue
        if RE_ANEXO.match(primeira):
            fechar_artigo()
            em_anexo = True
            pilha = [(1, " ".join(linhas[:2])[:120])]
            mudou_secao = True
            continue
        m = RE_ARTIGO.match(primeira)
        if m and em_anexo and int(m.group(1)) == ultimo_art + 1:
            em_anexo = False        # a sequência de artigos continua: não era anexo
        if m and not em_anexo:
            fechar_artigo()
            ultimo_art = int(m.group(1))
            rotulo = f"Art. {m.group(1)}{'º' if int(m.group(1)) < 10 else ''}{m.group(2) or ''}"
            artigo = {"rotulo": rotulo, "partes": [(pag, texto)], "secao": secao_atual(),
                      "inicio": mudou_secao}
            mudou_secao = False
            continue
        if artigo and (RE_CONTINUACAO.match(primeira) or primeira[:1].islower()
                       or (not pendentes
                           and not re.search(r"[.;:!?]\s*$", artigo["partes"][-1][1]))):
            artigo["partes"].extend(pendentes)   # o artigo continuou: os estranhos eram dele
            pendentes.clear()
            artigo["partes"].append((pag, texto))
            continue
        if artigo and len(pendentes) < _TOLERANCIA:
            pendentes.append((pag, texto))
            continue
        # fora de artigo: critério normal (região mista)
        fechar_artigo()
        normal(pag, texto)
    fechar_artigo()
    # artigos já são fronteiras naturais: sem overlap entre eles
    return montar(unidades, max_tokens=max_tokens, overlap_tokens=0,
                  rotulo_pagina=rotulo_pagina)


def assunto_oficio(paginas: dict) -> str:
    inicio = "\n\n".join((paginas.get(p) or "") for p in sorted(paginas)[:2])
    m = RE_ASSUNTO.search(inicio)
    if m:
        # o assunto costuma ocupar várias linhas: vai até o fim do parágrafo
        # ou até o próximo campo/item ("Referência:", "1. …")
        linhas = [m.group(1)]
        for linha in inicio[m.end():].split("\n")[1:]:
            if not linha.strip() or re.match(r"^\s*(?:[A-ZÀ-Ý][\wÀ-ÿ. ]{1,20}:|\d{1,2}\.)", linha):
                break
            linhas.append(linha)
        assunto = re.sub(r"\s+", " ", " ".join(linhas)).strip()
        return assunto if len(assunto) <= 200 else assunto[:197].rsplit(" ", 1)[0] + "…"
    m = RE_CABECALHO_OFICIO.search(inicio)
    if m:
        linha = inicio[m.start():].split("\n", 1)[0]
        return re.sub(r"\s+", " ", linha).strip()[:160]
    return ""


def fatiar_oficio(paginas: dict, max_tokens: int, overlap_tokens: int,
                  rotulo_pagina=None) -> list:
    """Curto: 1 ou 2 trechos inteiros. Longo: por item numerado ("1.", "2.1."…),
    com o assunto como seção (vai para o contexto de cada trecho)."""
    limite = limite_unidade(max_tokens, rotulo_pagina)
    assunto = assunto_oficio(paginas)
    secao = (f"Assunto: {assunto}",) if assunto else ()
    pars = _paragrafos(paginas, lambda l: bool(RE_ITEM.match(l)))

    grupos: list = []          # [(rotulo, [(pag, texto)])]
    ultimo = 0
    for pag, texto in pars:
        m = RE_ITEM.match(texto.strip())
        # item de 1º nível só na sequência (1., 2., 3.…): "17." de uma lista interna
        # ou de uma remissão fica dentro do item atual
        if m and not m.group(2) and 1 <= int(m.group(1)) - ultimo <= 2:
            ultimo = int(m.group(1))
            grupos.append((f"Item {m.group(1)}", [(pag, texto)]))
        elif grupos:
            grupos[-1][1].append((pag, texto))
        else:
            grupos.append(("", [(pag, texto)]))                     # cabeçalho/preâmbulo

    unidades = []
    for rotulo, partes in grupos:
        partes = [(p, juntar_linhas(t)) for p, t in partes if not eh_lixo(juntar_linhas(t))]
        if not partes:
            continue
        texto = "\n".join(t for _, t in partes)
        pags = tuple(sorted({p for p, _ in partes}))
        if contar_tokens(texto) <= limite:
            unidades.append(Unidade(texto=texto, pagina=pags[0], secao=secao,
                                    tokens=contar_tokens(texto), rotulo=rotulo, paginas=pags))
        else:
            cab = f"{rotulo or 'Trecho'} (continuação)" + (f" — {assunto}" if assunto else "")
            unidades.extend(_quebrar_com_cabecalho(partes, rotulo, cab, limite, secao, False))
    return montar(unidades, max_tokens=max_tokens, overlap_tokens=0,
                  rotulo_pagina=rotulo_pagina)


def _letras_espacadas(t: str) -> bool:
    toks = t.split()
    return len(toks) >= 4 and sum(len(x) == 1 for x in toks) / len(toks) > 0.6


def titulo_slide(texto: str) -> str:
    """Primeiro parágrafo curto que não seja rótulo com letras espaçadas ("C A S O 0 1")."""
    for par in re.split(r"\n\s*\n", texto):
        par = " ".join(par.split())
        if (par and len(par) <= 120 and not _letras_espacadas(par)
                and len(re.findall(r"[^\W\d_]", par)) >= 3):     # "01" não é título
            return par
    return ""


def fatiar_slides(paginas: dict, max_tokens: int, overlap_tokens: int,
                  rotulo_pagina=None) -> list:
    """Um trecho por slide; slides muito curtos são juntados aos vizinhos."""
    unidades = []
    for pag in sorted(paginas):
        bruto = limpar_caracteres(paginas[pag] or "")
        pars = [juntar_linhas(p) for p in re.split(r"\n\s*\n", bruto)]
        pars = [p for p in pars if p.strip() and not eh_lixo(p)]
        if not pars:
            continue
        texto = "\n".join(pars)
        titulo = titulo_slide(bruto) or f"Slide {pag}"
        unidades.append(Unidade(texto=texto, pagina=pag, secao=(titulo,),
                                tokens=contar_tokens(texto), inicio_secao=True,
                                rotulo=f"Slide {pag}"))
    # min_tokens: slide com menos que isso é juntado ao seguinte
    return montar(unidades, max_tokens=max_tokens, overlap_tokens=0,
                  min_tokens=max(60, max_tokens // 8), rotulo_pagina=rotulo_pagina)


def fatiar(doc, deteccao: Deteccao, max_tokens: int, overlap_tokens: int,
           rotulo_pagina: Optional[Callable[[int], str]] = None) -> list:
    """Chunks (app.chunking.Chunk) pela estratégia do tipo detectado/escolhido.
    Se a estratégia especial não achar a estrutura esperada, cai no padrão."""
    t = deteccao.tipo
    if t == "legislacao":
        if _artigos(doc.paginas):
            return fatiar_legislacao(doc.paginas, max_tokens, overlap_tokens, rotulo_pagina)
        deteccao.aviso = "Nenhum artigo (\"Art. 1º\") encontrado; usado o fatiamento padrão."
    elif t == "oficio":
        return fatiar_oficio(doc.paginas, max_tokens, overlap_tokens, rotulo_pagina)
    elif t == "slides":
        return fatiar_slides(doc.paginas, max_tokens, overlap_tokens, rotulo_pagina)
    return dividir(doc.paginas, doc.headings, max_tokens=max_tokens,
                   overlap_tokens=overlap_tokens, rotulo_pagina=rotulo_pagina,
                   prosa=doc.tipo != "ipynb")
