"""
Rumen — app/enriquecer.py
───────────────────────────────────────────────────────────────
Pipeline com LLMs locais (Ollama), em etapas opcionais:

  1. descrever_figuras()   modelo de visão descreve cada figura usando o texto
                           da página como contexto → vira chunk pesquisável
  2. enriquecer_chunks()   para cada chunk: resumo, palavras-chave, perguntas
                           que ele responde e uma nota de qualidade
  3. resumir_documento()   resumo hierárquico: seções → capítulos → documento
                           (map-reduce sobre os resumos dos chunks)
  4. gerar_embeddings()    vetor (bge-m3) de "contexto + resumo + texto"

O texto original dos chunks NUNCA é reescrito: o LLM só acrescenta campos.
Tudo passa por cache (SQLite), então reprocessar é quase instantâneo.
"""

from __future__ import annotations

import base64
import io
from dataclasses import dataclass
from typing import Callable, Optional

from app import config
from app import ingest as ing
from app import llm
from app.chunking import contar_tokens
from app.limpeza import tipo_sem_conteudo

VERSAO_PROMPTS = "2026-11-30.1"
Progresso = Optional[Callable[[str, int, int], None]]


def _nada(etapa: str, feito: int, total: int) -> None:
    pass


class _Disjuntor:
    """Interrompe após N falhas seguidas (Ollama caiu, modelo sumiu...)."""

    def __init__(self, limite: int = 3):
        self.limite, self.seguidas = limite, 0
        self.modelos: set = set()   # provedor:modelo que de fato responderam

    def ok(self):
        self.seguidas = 0

    def falha(self, erro: Exception):
        self.seguidas += 1
        if self.seguidas >= self.limite:
            raise llm.ErroLLM(f"{self.limite} falhas seguidas; abortando. Última: {erro}") from erro


# ══════════════════════════════════════════════════════════════
# 1. Figuras
# ══════════════════════════════════════════════════════════════

SCHEMA_FIGURA = {
    "type": "object",
    "properties": {
        "tipo": {"type": "string",
                 "enum": ["grafico", "diagrama", "tabela", "foto", "ilustracao", "equacao", "outro"]},
        "descricao": {"type": "string"},
    },
    "required": ["tipo", "descricao"],
}

PROMPT_FIGURA = """Você descreve figuras de documentos para um sistema de busca.
Use o CONTEXTO (texto da mesma página) para identificar o que a figura representa.
Descreva apenas o que é visível e confirmado pelo contexto; não invente significado nem séries.
Informe: tipo de figura, eixos/rótulos, elementos ou séries, e a conclusão principal.
Se for uma tabela, transcreva os cabeçalhos e o que as linhas representam.
No máximo 6 frases, em {idioma}.

DOCUMENTO: {titulo}
SEÇÃO: {secao}
LEGENDA: {legenda}

CONTEXTO:
{contexto}"""


def _reduzir_imagem(b64: str, lado_max: int = 1280) -> str:
    """Imagens grandes custam muito mais no modelo de visão sem ganho real."""
    from PIL import Image
    dados = base64.b64decode(b64)
    with Image.open(io.BytesIO(dados)) as im:
        if max(im.size) <= lado_max and im.format == "PNG":
            return b64
        im = im.convert("RGB")
        im.thumbnail((lado_max, lado_max))
        buf = io.BytesIO()
        im.save(buf, format="PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode()


def descrever_figuras(doc: "ing.Documento", modelo: Optional[str] = None,
                      idioma: str = "português", progresso: Progresso = None) -> None:
    """`modelo` força um modelo do Ollama; sem ele, usa a ordem da tarefa "visao"."""
    progresso = progresso or _nada
    alvos = [f for f in doc.figuras if f.get("base64") and not f.get("duplicata_de")]
    por_id = {f["id"]: f for f in doc.figuras}
    disj = _Disjuntor()

    for n, f in enumerate(alvos, 1):
        progresso("figuras", n - 1, len(alvos))
        contexto = (doc.paginas.get(f["pagina"]) or "")[:2500] or "(página sem texto)"
        prompt = PROMPT_FIGURA.format(
            idioma=idioma, titulo=doc.titulo, legenda=f.get("legenda_proxima") or "(nenhuma)",
            secao=" > ".join(ing._secao_da_pagina(doc, f["pagina"])) or "(nenhuma)",
            contexto=contexto)
        try:
            r, usado = llm.gerar_json("visao", prompt, SCHEMA_FIGURA,
                                      imagens=[_reduzir_imagem(f["base64"])], max_tokens=400,
                                      cache_chave=("figura", VERSAO_PROMPTS),
                                      cache_extra=(f["base64"],), modelo=modelo)
            disj.ok()
        except llm.ErroLLM as e:
            disj.falha(e)
            f["descricao_erro"] = str(e)
            continue
        f["descricao"] = r.get("descricao", "").strip()
        f["tipo_figura"] = r.get("tipo", "outro")
        f["modelo_descricao"] = usado

    for f in doc.figuras:  # quase-duplicatas herdam a descrição
        orig = por_id.get(f.get("duplicata_de"))
        if orig and orig.get("descricao"):
            f["descricao"] = orig["descricao"]
            f["tipo_figura"] = orig.get("tipo_figura")
    progresso("figuras", len(alvos), len(alvos))


# ══════════════════════════════════════════════════════════════
# 2. Chunks
# ══════════════════════════════════════════════════════════════

SCHEMA_CHUNK = {
    "type": "object",
    "properties": {
        "resumo": {"type": "string"},
        "palavras_chave": {"type": "array", "items": {"type": "string"}},
        "perguntas": {"type": "array", "items": {"type": "string"}},
        "qualidade": {"type": "string", "enum": ["boa", "ruidosa", "sem_conteudo"]},
    },
    "required": ["resumo", "palavras_chave", "perguntas", "qualidade"],
}

PROMPT_CHUNK = """Analise o TRECHO abaixo, parte de um documento maior, e responda em {idioma}:
- resumo: 1 a 2 frases objetivas com a ideia central do trecho (sem "este trecho...").
- palavras_chave: 3 a 8 termos técnicos ou conceitos presentes no trecho.
- perguntas: 2 a 4 perguntas que este trecho responde diretamente.
- qualidade: "boa"; "ruidosa" se o texto estiver corrompido/fragmentado (OCR ruim,
  fórmulas quebradas); "sem_conteudo" se for só sumário, índice, referências ou lixo.
Use apenas informações do trecho.

DOCUMENTO: {titulo}
SEÇÃO: {secao}

TRECHO:
{texto}"""


def enriquecer_chunks(chunks: list, titulo: str, modelo: Optional[str] = None,
                      idioma: str = "português", progresso: Progresso = None) -> None:
    progresso = progresso or _nada
    disj = _Disjuntor()
    alvos = [c for c in chunks if c["texto"].strip()]
    for n, c in enumerate(alvos, 1):
        progresso("enriquecimento", n - 1, len(alvos))
        # sumário, índice remissivo, referências: não gasta chamada de LLM
        pulado = tipo_sem_conteudo(c["texto"]) if c.get("tipo", "texto") == "texto" else None
        if pulado:
            c["enriquecimento"] = {"resumo": "", "palavras_chave": [], "perguntas": [],
                                   "qualidade": "sem_conteudo", "modelo": "heurística",
                                   "pulado": pulado}
            llm._notificar(tarefa="texto", pulado=pulado)
            continue
        prompt = PROMPT_CHUNK.format(idioma=idioma, titulo=titulo,
                                     secao=" > ".join(c["secao"]) or "(nenhuma)", texto=c["texto"])
        try:
            r, usado = llm.gerar_json("texto", prompt, SCHEMA_CHUNK, max_tokens=400,
                                      cache_chave=("chunk", VERSAO_PROMPTS), modelo=modelo)
            disj.ok()
        except llm.ErroLLM as e:
            disj.falha(e)
            c["enriquecimento"] = {"erro": str(e)}
            continue
        c["enriquecimento"] = {
            "resumo": (r.get("resumo") or "").strip(),
            "palavras_chave": [k.strip() for k in r.get("palavras_chave", []) if k.strip()][:8],
            "perguntas": [q.strip() for q in r.get("perguntas", []) if q.strip()][:4],
            "qualidade": r.get("qualidade", "boa"),
            "modelo": usado,
        }
    progresso("enriquecimento", len(alvos), len(alvos))


# ══════════════════════════════════════════════════════════════
# 3. Resumo hierárquico
# ══════════════════════════════════════════════════════════════

SCHEMA_RESUMO = {
    "type": "object",
    "properties": {
        "resumo": {"type": "string"},
        "topicos": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["resumo", "topicos"],
}

PROMPT_RESUMO = """Você recebe resumos parciais, em ordem, de {escopo} de um documento.
Escreva em {idioma}:
- resumo: um resumo coeso de {escopo} ({tamanho}), sem repetir frases literalmente
  e sem mencionar "os resumos" ou "o trecho".
- topicos: 3 a 8 tópicos principais abordados.
Use apenas o que está nos resumos.

DOCUMENTO: {titulo}
{escopo_titulo}

RESUMOS PARCIAIS:
{itens}"""

_TAMANHOS = {"seção": "3 a 5 frases", "capítulo": "1 parágrafo de 4 a 7 frases",
             "documento": "2 parágrafos curtos"}


def _resumir(itens: list, escopo: str, nome: str, titulo: str, modelo: Optional[str],
             idioma: str, disj: _Disjuntor, orcamento: int = 5000) -> dict:
    """Map-reduce: agrupa itens dentro do orçamento de tokens, resume, repete."""
    itens = [i for i in itens if i and i.strip()]
    if not itens:
        return {"resumo": "", "topicos": []}
    if len(itens) == 1 and escopo == "seção":
        return {"resumo": itens[0], "topicos": []}

    grupos, atual, t = [], [], 0
    for i in itens:
        ti = contar_tokens(i)
        if atual and t + ti > orcamento:
            grupos.append(atual)
            atual, t = [], 0
        atual.append(i)
        t += ti
    grupos.append(atual)

    if len(grupos) > 1:  # reduz por partes e resume os parciais
        parciais = [_resumir(g, escopo, nome, titulo, modelo, idioma, disj, orcamento)["resumo"]
                    for g in grupos]
        return _resumir(parciais, escopo, nome, titulo, modelo, idioma, disj, orcamento)

    prompt = PROMPT_RESUMO.format(
        escopo={"seção": "uma seção", "capítulo": "um capítulo",
                "documento": "um documento inteiro"}[escopo],
        tamanho=_TAMANHOS[escopo], idioma=idioma, titulo=titulo,
        escopo_titulo=f"{escopo.upper()}: {nome}" if nome else "",
        itens="\n".join(f"- {i}" for i in grupos[0]))
    try:
        r, usado = llm.gerar_json("resumo", prompt, SCHEMA_RESUMO, max_tokens=700,
                                  cache_chave=("resumo", VERSAO_PROMPTS), modelo=modelo)
        disj.ok()
    except llm.ErroLLM as e:
        disj.falha(e)
        return {"resumo": "", "topicos": [], "erro": str(e)}
    disj.modelos.add(usado)
    return {"resumo": (r.get("resumo") or "").strip(),
            "topicos": [x.strip() for x in r.get("topicos", []) if x.strip()][:8]}


def _resumo_do_chunk(c: dict) -> str:
    e = c.get("enriquecimento") or {}
    if e.get("qualidade") == "sem_conteudo":
        return ""
    return e.get("resumo") or ""


def resumir_documento(titulo: str, chunks: list, modelo: Optional[str] = None,
                      idioma: str = "português", progresso: Progresso = None) -> dict:
    """
    Estrutura: capítulo = secao[0], seção = secao[1]. Chunks sem seção ficam em
    "(sem seção)". Requer chunks já enriquecidos (usa o campo `resumo`).
    """
    progresso = progresso or _nada
    disj = _Disjuntor()

    capitulos: dict = {}
    for c in chunks:
        cap = c["secao"][0] if c["secao"] else "(sem seção)"
        sec = c["secao"][1] if len(c["secao"]) > 1 else ""
        capitulos.setdefault(cap, {}).setdefault(sec, []).append(c)

    total = sum(len(s) for s in capitulos.values()) + len(capitulos) + 1
    feito = 0
    saida_caps = []
    for cap, secoes in capitulos.items():
        saida_secs = []
        for sec, cs in secoes.items():
            progresso("resumo", feito, total)
            r = _resumir([_resumo_do_chunk(c) for c in cs], "seção", sec or cap,
                         titulo, modelo, idioma, disj)
            saida_secs.append({"titulo": sec or "(abertura do capítulo)", **r,
                               "chunks": [c["id"] for c in cs]})
            feito += 1
        progresso("resumo", feito, total)
        r = _resumir([s["resumo"] for s in saida_secs], "capítulo", cap, titulo, modelo, idioma, disj)
        saida_caps.append({"titulo": cap, **r, "secoes": saida_secs})
        feito += 1

    progresso("resumo", feito, total)
    r_doc = _resumir([f"{c['titulo']}: {c['resumo']}" for c in saida_caps if c["resumo"]],
                     "documento", "", titulo, modelo, idioma, disj)
    progresso("resumo", total, total)
    return {"modelo": ", ".join(sorted(disj.modelos)) or modelo or "",
            "documento": r_doc, "capitulos": saida_caps}


# ══════════════════════════════════════════════════════════════
# 4. Embeddings
# ══════════════════════════════════════════════════════════════

def texto_para_embedding(c: dict) -> str:
    partes = [c.get("contexto", "")]
    resumo = (c.get("enriquecimento") or {}).get("resumo")
    if resumo:
        partes.append(resumo)
    partes.append(c["texto"])
    return "\n\n".join(p for p in partes if p)


def gerar_embeddings(chunks: list, modelo: str = llm.MODELO_EMBED, lote: int = 16,
                     progresso: Progresso = None) -> None:
    progresso = progresso or _nada
    cache = llm.cache()
    alvos = [c for c in chunks if c["texto"].strip()]
    pendentes = []
    for c in alvos:
        chave = llm.Cache.chave("embed", modelo, texto_para_embedding(c))
        vec = cache.get(chave)
        if vec is None:
            pendentes.append((c, chave))
        else:
            c["embedding"] = vec
    feito = len(alvos) - len(pendentes)
    for i in range(0, len(pendentes), lote):
        progresso("embeddings", feito, len(alvos))
        grupo = pendentes[i:i + lote]
        vetores = llm.embed(modelo, [texto_para_embedding(c) for c, _ in grupo])
        llm._notificar(tarefa="embedding", provedor="ollama", modelo=modelo, posicao=0,
                       cache=False, falhas=[], quantidade=len(grupo))
        for (c, chave), vec in zip(grupo, vetores):
            c["embedding"] = vec
            cache.set(chave, vec)
        feito += len(grupo)
    progresso("embeddings", len(alvos), len(alvos))


# ══════════════════════════════════════════════════════════════
# Pipeline completo
# ══════════════════════════════════════════════════════════════

@dataclass
class Etapas:
    descrever_figuras: bool = False
    enriquecer: bool = False
    resumo: bool = False
    embeddings: bool = False

    def __post_init__(self):
        if self.resumo:
            self.enriquecer = True  # o resumo hierárquico parte dos resumos dos chunks

    def alguma(self) -> bool:
        return any((self.descrever_figuras, self.enriquecer, self.resumo, self.embeddings))


def executar(caminho: str, nome: Optional[str] = None, etapas: Optional[Etapas] = None,
             ingest_kwargs: Optional[dict] = None, chunk_kwargs: Optional[dict] = None,
             idioma: str = "português", progresso: Progresso = None) -> dict:
    """Ingestão + etapas de LLM. Retorna o documento (para_dict) completo."""
    progresso = progresso or _nada
    etapas = etapas or Etapas()
    ingest_kwargs = dict(ingest_kwargs or {})
    chunk_kwargs = dict(chunk_kwargs or {})

    tarefas = [t for t, ok in (("visao", etapas.descrever_figuras), ("texto", etapas.enriquecer),
                                ("resumo", etapas.resumo)) if ok]
    if tarefas or etapas.embeddings:
        llm.verificar_tarefas(*tarefas, embeddings=etapas.embeddings)  # falha cedo
    # ordem de provedores de cada tarefa (o que respondeu fica em cada item)
    modelos = {t: [llm._id(i) for i in config.cadeia(t)] for t in tarefas}
    if etapas.embeddings:
        modelos["embedding"] = llm.MODELO_EMBED

    progresso("extracao", 0, 1)
    if etapas.descrever_figuras:
        ingest_kwargs.setdefault("figuras_vetoriais", True)
    doc = ing.ingerir(caminho, nome=nome, **ingest_kwargs)
    progresso("extracao", 1, 1)

    if etapas.descrever_figuras:
        descrever_figuras(doc, idioma=idioma, progresso=progresso)

    chunks = ing.gerar_chunks(doc, **chunk_kwargs)
    llm._notificar(fatiamento=doc.fatiamento)   # aparece no card do job

    resumo = None
    if etapas.enriquecer:
        enriquecer_chunks(chunks, doc.titulo, idioma=idioma, progresso=progresso)
    if etapas.resumo:
        resumo = resumir_documento(doc.titulo, chunks, idioma=idioma, progresso=progresso)
    if etapas.embeddings:
        gerar_embeddings(chunks, progresso=progresso)

    d = ing.para_dict(doc, chunks)
    if resumo:
        d["resumo"] = resumo
    d["pipeline"] = {"versao_prompts": VERSAO_PROMPTS, "modelos": modelos,
                     "etapas": {k: getattr(etapas, k) for k in
                                ("descrever_figuras", "enriquecer", "resumo", "embeddings")}}
    if etapas.embeddings and chunks:
        dims = next((len(c["embedding"]) for c in chunks if c.get("embedding")), 0)
        d["pipeline"]["embedding"] = {"modelo": llm.MODELO_EMBED, "dimensao": dims,
                                      "texto": "contexto + resumo + texto"}
    return d
