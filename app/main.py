"""
Rumen — API Web (app/main.py)
────────────────────────────────────────────────
Expõe todas as capacidades do Rumen via HTTP.

Endpoints:
  POST /ingest        → documento normalizado + chunks para RAG (json / jsonl)
  POST /jobs          → ingestão + LLM em segundo plano (figuras, resumo, embeddings)
  GET  /jobs/{id}     → progresso do job; /jobs/{id}/resultado → resultado
  GET  /llm/status    → Ollama e modelos configurados
  POST /buscar        → busca híbrida (semântica + palavras) no índice
  POST /perguntar     → resposta do LLM com citações das fontes (RAG)
  /indice/...         → documentos indexados (listar, ver, remover, indexar job)
  POST /extract       → txt / json / blocos
  POST /html          → HTML dark-theme completo
  POST /diagnostico   → relatório do arquivo
  POST /headings      → lista de headings
  POST /figuras       → zip com imagens extraídas
  POST /tabelas       → JSON de tabelas (PDF only)
  GET  /health        → status da API
  GET  /docs          → Swagger UI (automático)

Uso:
  uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
"""

import io
import os
import json
import zipfile
import tempfile
import base64
from pathlib import Path
from typing import Optional, Literal

from fastapi import FastAPI, File, UploadFile, Form, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse, PlainTextResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.concurrency import run_in_threadpool

# ── Importa toda a lógica do extrator ─────────────────────────
from app import extractor as ext
from app import ingest as ing
from app import jobs
from app import llm
from app import enriquecer as enr
from app import rag
from app import config
from app.indice import ErroIndice, Indice
from pydantic import BaseModel, Field
from app.chunking import dividir

STATIC_DIR = Path(__file__).parent / "static"
MAX_UPLOAD_MB = int(os.getenv("RUMEN_MAX_UPLOAD_MB", "200"))

# ──────────────────────────────────────────────────────────────

app = FastAPI(
    title="Rumen",
    description=(
        "**Rumen** — engole documentos e os digere em etapas para LLMs e RAG.\n\n"
        "Extrai texto, figuras, tabelas e headings de arquivos **PDF** e "
        "**Jupyter Notebooks** (.ipynb). Gera saídas em TXT, JSON, blocos "
        "para LLMs (Claude, GPT) ou HTML dark-theme completo, sem depender de nenhuma nuvem."
    ),
    version="2.0.0",
    contact={"name": "Rumen", "url": "https://github.com/"},
    license_info={"name": "MIT"},
)

# A interface é servida pela própria API (mesma origem): CORS fica fechado, para
# que outros sites abertos no navegador não usem a API local (e as chaves).
# Para liberar origens específicas: RUMEN_CORS="http://host1,http://host2".
_origens = [o.strip() for o in os.getenv("RUMEN_CORS", "").split(",") if o.strip()]
if _origens:
    app.add_middleware(CORSMiddleware, allow_origins=_origens,
                       allow_methods=["*"], allow_headers=["*"])

config.carregar_env()   # chaves de API do .env local


@app.exception_handler(ext.ErroArquivo)
async def _arquivo_ilegivel(request, exc: ext.ErroArquivo):
    """Arquivo danificado: mensagem clara (422) em vez de erro 500."""
    return JSONResponse({"detail": str(exc)}, status_code=422)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

@app.get("/", tags=["UI"], response_class=HTMLResponse)
async def serve_ui():
    return FileResponse(STATIC_DIR / "index.html")


# ══════════════════════════════════════════════════════════════
# Helpers
# ══════════════════════════════════════════════════════════════

def _detect_ipynb(filename: str) -> bool:
    return Path(filename).suffix.lower() == ".ipynb"

def _detect_image(filename: str) -> bool:
    return Path(filename).suffix.lower() in [".png", ".jpg", ".jpeg", ".webp"]


async def _save_upload(upload: UploadFile) -> Path:
    """Salva o upload em arquivo temporário (em pedaços, com limite de tamanho)."""
    suffix = Path(upload.filename or "").suffix
    limite = MAX_UPLOAD_MB * 1024 * 1024
    total = 0
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        caminho = Path(tmp.name)
        while bloco := await upload.read(1 << 20):
            total += len(bloco)
            if total > limite:
                tmp.close()
                caminho.unlink(missing_ok=True)
                raise HTTPException(status_code=413,
                                    detail=f"Arquivo maior que {MAX_UPLOAD_MB} MB.")
            tmp.write(bloco)
    return caminho


def _parse_paginas(paginas_str: Optional[str]) -> Optional[list]:
    if not paginas_str or paginas_str.strip().lower() == "string":
        return None
    try:
        return ext.parse_paginas(paginas_str)
    except ValueError as e:
        raise HTTPException(
            status_code=422,
            detail=f"Parâmetro 'paginas' inválido: {e}. "
                   "Exemplos válidos: '1-10', '1,5,10', '1-5,8,12-20'.",
        )


# ══════════════════════════════════════════════════════════════
# GET /health
# ══════════════════════════════════════════════════════════════

@app.get("/health", tags=["Sistema"])
def health():
    """Verifica se a API Rumen está funcionando."""
    return {"status": "ok", "projeto": "Rumen", "version": "2.0.0"}


# ══════════════════════════════════════════════════════════════
# POST /diagnostico
# ══════════════════════════════════════════════════════════════

@app.post("/diagnostico", tags=["Análise"])
async def diagnostico(
    arquivo: UploadFile = File(..., description="Arquivo PDF ou .ipynb"),
):
    """
    Retorna um relatório completo sobre o arquivo enviado:
    número de páginas/células, presença de imagens, tabelas,
    método recomendado de extração e metadados.
    """
    tmp = await _save_upload(arquivo)
    try:
        is_ipynb = _detect_ipynb(arquivo.filename)
        is_image = _detect_image(arquivo.filename)
        if is_image:
            diag = ext.diagnosticar_imagem(str(tmp))
            diag["tipo"] = "imagem"
        elif is_ipynb:
            diag = ext.diagnosticar_ipynb(str(tmp))
            diag["tipo"] = "ipynb"
        else:
            diag = ext.diagnosticar(str(tmp))
            diag["tipo"] = "pdf"

        # Serializa metadados (podem conter objetos não-JSON)
        diag["metadados"] = {
            k: str(v) for k, v in diag.get("metadados", {}).items() if v
        }
        return JSONResponse(diag)
    finally:
        tmp.unlink(missing_ok=True)


# ══════════════════════════════════════════════════════════════
# POST /ingest
# ══════════════════════════════════════════════════════════════

def _exigir_pix2tex(formulas: bool) -> None:
    from app import formulas as fm
    if formulas and not fm.disponivel():
        raise HTTPException(status_code=503, detail="pix2tex não está instalado no servidor "
                            "(necessário para formulas=true).")


@app.post("/ingest", tags=["Ingestão"])
async def ingest(
    arquivo: UploadFile = File(..., description="Arquivo PDF, .ipynb ou imagem"),
    formato: Literal["json", "jsonl"] = Form("json"),
    paginas: Optional[str] = Form(None, description="Ex: '1-30' ou '1,5,10-20'"),
    metodo: Literal["auto", "texto", "ocr"] = Form("auto"),
    max_tokens: int = Form(800, ge=50, le=32000, description="Tokens máximos por chunk"),
    overlap: int = Form(100, ge=0, description="Tokens repetidos entre chunks da mesma seção"),
    tabelas: bool = Form(True, description="Inclui tabelas como chunks em Markdown"),
    tabelas_ocr: bool = Form(False),
    ocr_figuras: bool = Form(False),
    imagens_base64: bool = Form(False, description="Inclui o base64 das figuras no JSON"),
    incluir_paginas: bool = Form(False, description="Inclui o texto bruto por página"),
    formulas: bool = Form(False, description="Fórmulas em destaque → LaTeX (pix2tex; só PDF digital)"),
    tipo_documento: Literal["auto", "legislacao", "oficio", "material", "slides", "generico"] = Form(
        "auto", description="Estratégia de fatiamento: auto (detecta) ou o tipo do documento"),
):
    """
    Porta de entrada para outras aplicações (RAG, agentes, análises).

    Devolve um documento no formato estável `rumen.documento/v1`:
    metadados, headings, figuras, tabelas e **chunks** com `id`, `paginas`,
    `secao` e `contexto`, prontos para gerar embeddings.

    - **json** → documento completo com `chunks`
    - **jsonl** → um chunk por linha (`application/x-ndjson`)
    """
    _exigir_pix2tex(formulas)
    tmp = await _save_upload(arquivo)
    try:
        pags = _parse_paginas(paginas)

        def _processar():
            doc = ing.ingerir(str(tmp), nome=arquivo.filename, paginas=pags, metodo=metodo,
                              tabelas=tabelas, tabelas_ocr=tabelas_ocr, ocr_figuras=ocr_figuras,
                              formulas=formulas)
            return doc, ing.gerar_chunks(doc, max_tokens=max_tokens, overlap_tokens=overlap,
                                         incluir_tabelas=tabelas, tipo_documento=tipo_documento)

        try:
            doc, chunks = await run_in_threadpool(_processar)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))

        if formato == "jsonl":
            return PlainTextResponse(ing.para_jsonl(chunks), media_type="application/x-ndjson")
        return JSONResponse(ing.para_dict(doc, chunks, incluir_base64=imagens_base64,
                                          incluir_paginas=incluir_paginas))
    finally:
        tmp.unlink(missing_ok=True)


# ══════════════════════════════════════════════════════════════
# LLM: /llm/status e /jobs
# ══════════════════════════════════════════════════════════════

@app.get("/llm/status", tags=["LLM"])
def llm_status():
    """Ollama, provedores de cada tarefa (na ordem de uso) e pix2tex."""
    try:
        disponiveis = set(llm.modelos_disponiveis())
        online, erro = True, None
    except llm.ErroLLM as e:
        disponiveis, online, erro = set(), False, str(e)

    def _ok(item):
        if item["provedor"] == "ollama":
            m = item["modelo"]
            return m in disponiveis or f"{m}:latest" in disponiveis
        return config.utilizavel(item["provedor"])

    tarefas = {t: [{**i, "utilizavel": _ok(i)} for i in config.cadeia(t)] for t in config.TAREFAS}
    emb = {"provedor": "ollama", "modelo": llm.MODELO_EMBED}
    tarefas["embedding"] = [{**emb, "utilizavel": _ok(emb)}]
    return {"ollama": {"url": llm.OLLAMA_URL, "online": online, "erro": erro},
            "tarefas": tarefas, "pix2tex": _pix2tex()}


@app.get("/llm/modelos", tags=["LLM"])
def llm_modelos():
    """Modelos instalados no Ollama e quais servem para cada tarefa (pela capacidade)."""
    try:
        modelos = llm.modelos_ollama()
    except llm.ErroLLM as e:
        return JSONResponse({"online": False, "erro": str(e), "modelos": [], "por_tarefa": {}},
                            status_code=503)
    return {"online": True, "modelos": modelos, "por_tarefa": llm.modelos_por_tarefa(modelos)}


# ══════════════════════════════════════════════════════════════
# Configurações: provedores, chaves e ordem de uso
# ══════════════════════════════════════════════════════════════

class Item(BaseModel):
    provedor: str
    modelo: str


class NovaConfig(BaseModel):
    tarefas: Optional[dict[str, list[Item]]] = None
    chaves: Optional[dict[str, Optional[str]]] = Field(
        None, description="{provedor: chave}; vazio remove a chave gravada")
    sites: Optional[dict[str, str]] = Field(
        None, description='Site de provedores com mais de um endpoint, ex.: {"modelscope": "ai"}')


@app.get("/config", tags=["Configurações"])
def ver_config():
    """Provedores, ordem de uso por tarefa e quais chaves existem (nunca as chaves)."""
    return config.publico()


@app.put("/config", tags=["Configurações"])
def salvar_config(nova: NovaConfig):
    try:
        config.atualizar(
            tarefas={t: [i.model_dump() for i in cad] for t, cad in (nova.tarefas or {}).items()},
            chaves=nova.chaves, sites=nova.sites)
    except config.ErroConfig as e:
        raise HTTPException(status_code=422, detail=str(e))
    for p in {*(nova.chaves or {}), *(nova.sites or {})}:
        llm.liberar(p)   # chave ou site novo: sai da pausa por erro de conta
    return config.publico()


@app.post("/config/testar", tags=["Configurações"])
async def testar_provedor(item: Item):
    """Faz uma chamada mínima ao provedor para conferir chave e modelo."""
    if item.provedor not in config.PROVEDORES:
        raise HTTPException(status_code=422, detail=f"Provedor desconhecido: {item.provedor}")
    try:
        return await run_in_threadpool(llm.testar, item.provedor, item.modelo)
    except llm.ErroLLM as e:
        return {"ok": False, "erro": str(e)}


def _pix2tex() -> bool:
    """Fórmulas → LaTeX rodam em Python (pix2tex), fora do Ollama."""
    from app import formulas as fm
    return fm.disponivel()


def _executar_e_indexar(caminho, nome, progresso=None, **kwargs):
    d = enr.executar(caminho, nome, progresso=progresso, **kwargs)
    if progresso:
        progresso("indexacao", 0, 1)
    idx = Indice()
    try:
        d["indexacao"] = idx.indexar(d)
    finally:
        idx.fechar()
    if progresso:
        progresso("indexacao", 1, 1)
    return d


@app.post("/jobs", tags=["LLM"], status_code=202)
async def criar_job(
    arquivo: UploadFile = File(..., description="Arquivo PDF, .ipynb ou imagem"),
    paginas: Optional[str] = Form(None),
    metodo: Literal["auto", "texto", "ocr"] = Form("auto"),
    max_tokens: int = Form(800, ge=50, le=32000),
    overlap: int = Form(100, ge=0),
    tabelas: bool = Form(True),
    descrever_figuras: bool = Form(False, description="Modelo de visão descreve as figuras"),
    enriquecer: bool = Form(True, description="Resumo, palavras-chave e perguntas por chunk"),
    resumo: bool = Form(True, description="Resumo hierárquico (seções → capítulos → documento)"),
    embeddings: bool = Form(True, description="Embeddings (bge-m3) de cada chunk"),
    idioma: str = Form("português", description="Idioma das descrições e resumos"),
    indexar: bool = Form(True, description="Indexa o resultado para /buscar e /perguntar"),
    formulas: bool = Form(False, description="Fórmulas em destaque → LaTeX (pix2tex; só PDF digital)"),
    tipo_documento: Literal["auto", "legislacao", "oficio", "material", "slides", "generico"] = Form(
        "auto", description="Estratégia de fatiamento: auto (detecta) ou o tipo do documento"),
):
    """
    Inicia o processamento completo em segundo plano e devolve o `id` do job.
    Acompanhe em `GET /jobs/{id}` e baixe em `GET /jobs/{id}/resultado`.
    """
    etapas = enr.Etapas(descrever_figuras=descrever_figuras, enriquecer=enriquecer,
                        resumo=resumo, embeddings=embeddings)
    pags = _parse_paginas(paginas)
    if etapas.alguma():
        try:
            await run_in_threadpool(
                llm.verificar_tarefas,
                *[t for t, ok in (("visao", etapas.descrever_figuras), ("texto", etapas.enriquecer),
                                  ("resumo", etapas.resumo)) if ok],
                embeddings=etapas.embeddings)
        except llm.ErroLLM as e:
            raise HTTPException(status_code=503, detail=str(e))

    _exigir_pix2tex(formulas)
    tmp = await _save_upload(arquivo)
    try:
        ing.detectar_tipo(str(tmp), arquivo.filename)
    except ValueError as e:
        tmp.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=str(e))

    funcao = _executar_e_indexar if indexar else enr.executar
    job_id = jobs.criar(
        tmp, arquivo.filename or "arquivo", funcao, etapas=etapas, idioma=idioma,
        ingest_kwargs={"paginas": pags, "metodo": metodo, "tabelas": tabelas,
                       "formulas": formulas},
        chunk_kwargs={"max_tokens": max_tokens, "overlap_tokens": overlap,
                      "incluir_tabelas": tabelas, "tipo_documento": tipo_documento})
    return {"id": job_id, "status": f"/jobs/{job_id}", "resultado": f"/jobs/{job_id}/resultado"}


@app.get("/jobs", tags=["LLM"])
def listar_jobs(limite: int = 50):
    """Jobs mais recentes primeiro."""
    return {"jobs": [{k: v for k, v in s.items() if k not in ("pid", "detalhe")}
                     for s in jobs.listar(limite)]}


@app.get("/jobs/{job_id}", tags=["LLM"])
def ver_job(job_id: str):
    try:
        s = jobs.status(job_id)
    except ValueError:
        s = None
    if not s:
        raise HTTPException(status_code=404, detail="Job não encontrado.")
    return {k: v for k, v in s.items() if k != "pid"}


@app.get("/jobs/{job_id}/resultado", tags=["LLM"])
def resultado_job(job_id: str, formato: Literal["json", "jsonl"] = "json"):
    """Documento completo (json) ou um chunk por linha (jsonl), com enriquecimento e embedding."""
    s = ver_job(job_id)
    if s.get("estado") != "concluido":
        raise HTTPException(status_code=409, detail=f"Job em estado '{s.get('estado')}'.")
    caminho = jobs.caminho_resultado(job_id)
    if formato == "json":
        return FileResponse(caminho, media_type="application/json",
                            filename=f"{Path(s['arquivo']).stem}.rumen.json")
    d = json.loads(caminho.read_text("utf-8"))
    return PlainTextResponse(ing.para_jsonl(d.get("chunks", [])), media_type="application/x-ndjson")


# ══════════════════════════════════════════════════════════════
# RAG: índice, /buscar e /perguntar
# ══════════════════════════════════════════════════════════════

class ConsultaBusca(BaseModel):
    pergunta: str = Field(..., min_length=2)
    k: int = Field(8, ge=1, le=50)
    doc_ids: Optional[list[str]] = None
    modo: Literal["hibrido", "semantico", "palavras"] = "hibrido"


class ConsultaPergunta(BaseModel):
    pergunta: str = Field(..., min_length=2)
    k: int = Field(6, ge=1, le=20)
    doc_ids: Optional[list[str]] = None
    idioma: str = "português"


def _com_indice(funcao):
    idx = Indice()
    try:
        return funcao(idx)
    except (ErroIndice, llm.ErroLLM) as e:
        raise HTTPException(status_code=503, detail=str(e))
    finally:
        idx.fechar()


@app.get("/indice/documentos", tags=["RAG"])
def indice_documentos():
    """Documentos indexados."""
    return _com_indice(lambda idx: {"documentos": idx.documentos()})


@app.get("/indice/documentos/{doc_id}", tags=["RAG"])
def indice_documento(doc_id: str):
    """Metadados e resumo hierárquico de um documento indexado."""
    d = _com_indice(lambda idx: idx.documento(doc_id))
    if not d:
        raise HTTPException(status_code=404, detail="Documento não indexado.")
    return d


@app.delete("/indice/documentos/{doc_id}", tags=["RAG"])
def indice_remover(doc_id: str):
    if not _com_indice(lambda idx: idx.remover(doc_id)):
        raise HTTPException(status_code=404, detail="Documento não indexado.")
    return {"removido": doc_id}


@app.post("/indice/jobs/{job_id}", tags=["RAG"])
def indice_de_job(job_id: str):
    """Indexa o resultado de um job já concluído (ex.: criado com indexar=false)."""
    s = ver_job(job_id)
    if s.get("estado") != "concluido":
        raise HTTPException(status_code=409, detail=f"Job em estado '{s.get('estado')}'.")
    d = rag.carregar_documento(str(jobs.caminho_resultado(job_id)))
    return _com_indice(lambda idx: idx.indexar(d))


@app.post("/buscar", tags=["RAG"])
async def buscar(consulta: ConsultaBusca):
    """Busca híbrida: embeddings (bge-m3) + palavras (BM25), fundidas por RRF."""
    def _f(idx):
        return {"resultados": idx.buscar(consulta.pergunta, k=consulta.k,
                                         doc_ids=consulta.doc_ids, modo=consulta.modo)}
    return await run_in_threadpool(_com_indice, _f)


@app.post("/perguntar", tags=["RAG"])
async def perguntar(consulta: ConsultaPergunta):
    """Responde com base nos documentos indexados, citando as fontes [n]."""
    def _f(idx):
        return rag.perguntar(consulta.pergunta, k=consulta.k, doc_ids=consulta.doc_ids,
                             idioma=consulta.idioma, indice=idx)
    return await run_in_threadpool(_com_indice, _f)


# ══════════════════════════════════════════════════════════════
# POST /extract
# ══════════════════════════════════════════════════════════════

@app.post("/extract", tags=["Extração"])
async def extract(
    arquivo: UploadFile = File(..., description="Arquivo PDF, .ipynb ou Imagem"),
    modo: Literal["txt", "json", "blocos"] = Form("blocos"),
    paginas: Optional[str] = Form(None, description="Ex: '1-30' ou '1,5,10-20'"),
    metodo: Literal["auto", "texto", "visual", "ocr"] = Form("auto"),
    tokens: int = Form(3000, ge=50, description="Tokens por bloco (modo blocos)"),
    overlap: int = Form(0, ge=0, description="Tokens repetidos entre blocos da mesma seção"),
    formulas: bool = Form(False, description="Fórmulas em destaque → LaTeX (pix2tex; só PDF digital)"),
):
    """
    Extrai o conteúdo do arquivo.

    - **txt** → texto plano por página/célula
    - **json** → `{"1": "...", "2": "..."}` mapeando página → conteúdo
    - **blocos** → array de blocos prontos para enviar ao Claude, cada um
      com no máximo `tokens` tokens estimados
    """
    _exigir_pix2tex(formulas)
    tmp = await _save_upload(arquivo)
    try:
        is_ipynb = _detect_ipynb(arquivo.filename)
        is_image = _detect_image(arquivo.filename)
        pags = _parse_paginas(paginas)

        if is_image:
            with open(str(tmp), "rb") as f:
                dados = f.read()
            b64 = base64.b64encode(dados).decode("utf-8")
            fmt = Path(arquivo.filename).suffix.lower().replace(".", "")
            mime = f"image/{fmt}"
            if fmt == "jpg": mime = "image/jpeg"
            
            # Retorna direto para imagens isoladas
            if modo == "blocos" or modo == "json":
                return JSONResponse({
                    "arquivo": arquivo.filename,
                    "tipo": "imagem",
                    "total_blocos": 1,
                    "tokens_por_bloco": tokens,
                    "blocos": [{
                        "bloco": 1,
                        "paginas": [1],
                        "conteudo": "Imagem fornecida isoladamente.",
                        "imagens": [{"mime": mime, "base64": b64}]
                    }]
                })
            else:
                # O usuário enviou uma imagem isolada mas quer .TXT. Fazer OCR.
                try:
                    from PIL import Image
                    import pytesseract
                    img = Image.open(str(tmp))
                    texto = pytesseract.image_to_string(img, lang="por+eng").strip()
                    if not texto:
                        texto = "[Nenhum texto legível encontrado na imagem]"
                except Exception as e:
                    texto = f"[Erro ao processar OCR da imagem: {e}]"
                return PlainTextResponse(f"=== IMAGEM: {arquivo.filename} ===\n\n{texto}")

        figs, heads = [], []
        if is_ipynb:
            resultado, figs, heads, _ = ext.extrair_dados_ipynb(str(tmp))
        else:
            diag = ext.diagnosticar(str(tmp))
            metodo_real = metodo if metodo != "auto" else diag["metodo_recomendado"]
            if metodo_real == "texto":
                resultado = (await run_in_threadpool(ing.texto_com_formulas, str(tmp), pags)
                             if formulas else ext.extrair_texto_pymupdf(str(tmp), pags))
            elif metodo_real == "ocr":
                resultado = ext.extrair_texto_ocr(str(tmp), paginas=pags)
            else:
                raise HTTPException(
                    status_code=422,
                    detail="Método 'visual' não é suportado via API. Use /html para visualização.",
                )
            if diag.get("tem_imagens"):
                figs = ext.extrair_figuras(str(tmp), paginas=pags)

        if modo == "txt":
            linhas = []
            for p, t in sorted(resultado.items()):
                if t:
                    linhas.append(f"\n{'='*60}\n  {'CÉLULA' if is_ipynb else 'PÁGINA'} {p}\n{'='*60}\n\n{t}")
            return PlainTextResponse("\n".join(linhas))

        elif modo == "json":
            payload = {str(p): t for p, t in sorted(resultado.items()) if t}
            return JSONResponse(payload)

        else:  # blocos
            figs_por_pag = {}
            for f in figs:
                figs_por_pag.setdefault(f["pagina"], []).append({
                    "mime": f.get("mime", "image/jpeg"),
                    "base64": f["base64"]
                })

            if not is_ipynb:
                heads = ext.extrair_headings(str(tmp))
            rotulo = "Célula" if is_ipynb else "Página"
            chunks = dividir(resultado, heads, max_tokens=tokens, overlap_tokens=overlap,
                             rotulo_pagina=lambda p: f"[{rotulo} {p}]",
                             prosa=not is_ipynb)

            blocos, usadas = [], set()
            for c in chunks:
                imgs = []
                for p in c.paginas:
                    if p not in usadas:
                        imgs.extend(figs_por_pag.get(p, []))
                        usadas.add(p)
                blocos.append({
                    "bloco": c.indice,
                    "paginas": c.paginas,
                    "secao": c.secao,
                    "tokens": c.tokens,
                    "conteudo": c.texto,
                    "imagens": imgs,
                })
            return JSONResponse({
                "arquivo": arquivo.filename,
                "tipo": "ipynb" if is_ipynb else "pdf",
                "total_blocos": len(blocos),
                "tokens_por_bloco": tokens,
                "blocos": blocos,
            })
    finally:
        tmp.unlink(missing_ok=True)


# ══════════════════════════════════════════════════════════════
# POST /html
# ══════════════════════════════════════════════════════════════

@app.post("/html", tags=["Extração"], response_class=HTMLResponse)
async def gerar_html(
    arquivo: UploadFile = File(..., description="Arquivo PDF ou .ipynb"),
    paginas: Optional[str] = Form(None),
    metodo: Literal["auto", "texto", "ocr"] = Form("auto"),
    tamanho_min_img: int = Form(5),
    ocr_figuras: bool = Form(False),
    tabelas_ocr: bool = Form(False),
    formulas: bool = Form(False, description="Fórmulas em destaque → LaTeX (pix2tex; só PDF digital)"),
):
    """
    Retorna um HTML dark-theme completo e auto-contido
    com figuras inline (base64), tabelas e sidebar navegável.
    """
    _exigir_pix2tex(formulas)
    tmp = await _save_upload(arquivo)
    out = Path(tempfile.mktemp(suffix=".html"))
    try:
        is_ipynb = _detect_ipynb(arquivo.filename)
        pags = _parse_paginas(paginas)

        if is_ipynb:
            resultado, figs, heads, meta = ext.extrair_dados_ipynb(str(tmp))
            tabs = []
        else:
            diag = ext.diagnosticar(str(tmp))
            metodo_real = metodo if metodo != "auto" else diag["metodo_recomendado"]
            if metodo_real == "texto":
                resultado = (await run_in_threadpool(ing.texto_com_formulas, str(tmp), pags)
                             if formulas else ext.extrair_texto_pymupdf(str(tmp), pags))
            else:
                resultado = ext.extrair_texto_ocr(str(tmp), paginas=pags)

            figs = ext.extrair_figuras(str(tmp), paginas=pags,
                                       tamanho_minimo_kb=tamanho_min_img,
                                       descrever_com_ocr=ocr_figuras) if diag["tem_imagens"] else []
            tabs = ext.extrair_tabelas(str(tmp), paginas=pags, ocr_fallback=tabelas_ocr) if diag["tem_tabelas"] else []
            heads = ext.extrair_headings(str(tmp))
            meta = ext.extrair_metadados(str(tmp))

        ext.gerar_html(resultado, figs, tabs, heads, meta, str(out), is_ipynb=is_ipynb)

        return HTMLResponse(out.read_text(encoding="utf-8"))
    finally:
        tmp.unlink(missing_ok=True)
        out.unlink(missing_ok=True)


# ══════════════════════════════════════════════════════════════
# POST /headings
# ══════════════════════════════════════════════════════════════

@app.post("/headings", tags=["Análise"])
async def headings(
    arquivo: UploadFile = File(..., description="Arquivo PDF ou .ipynb"),
):
    """Lista todos os headings/títulos detectados no arquivo."""
    tmp = await _save_upload(arquivo)
    try:
        is_ipynb = _detect_ipynb(arquivo.filename)
        if is_ipynb:
            _, _, heads, _ = ext.extrair_dados_ipynb(str(tmp))
        else:
            heads = ext.extrair_headings(str(tmp))
        return JSONResponse({"arquivo": arquivo.filename, "headings": heads})
    finally:
        tmp.unlink(missing_ok=True)


# ══════════════════════════════════════════════════════════════
# POST /figuras
# ══════════════════════════════════════════════════════════════

@app.post("/figuras", tags=["Extração"])
async def figuras(
    arquivo: UploadFile = File(..., description="Arquivo PDF ou .ipynb"),
    paginas: Optional[str] = Form(None),
    tamanho_min_img: int = Form(5),
    formato: Literal["zip", "json"] = Form("zip"),
):
    """
    Extrai figuras do arquivo.

    - **zip** → arquivo ZIP com todas as imagens
    - **json** → metadados + base64 de cada figura
    """
    tmp = await _save_upload(arquivo)
    try:
        is_ipynb = _detect_ipynb(arquivo.filename)
        pags = _parse_paginas(paginas)

        if is_ipynb:
            _, figs, _, _ = ext.extrair_dados_ipynb(str(tmp))
        else:
            figs = ext.extrair_figuras(str(tmp), paginas=pags,
                                       tamanho_minimo_kb=tamanho_min_img)

        if not figs:
            return JSONResponse({"mensagem": "Nenhuma figura encontrada.", "total": 0})

        if formato == "json":
            return JSONResponse({"total": len(figs), "figuras": [
                {k: v for k, v in f.items() if k != "base64"} for f in figs
            ]})

        # Retorna ZIP com as imagens
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for fig in figs:
                nome = f"pag{fig['pagina']:04d}_fig{fig['indice']:02d}.{fig['formato']}"
                zf.writestr(nome, base64.b64decode(fig["base64"]))
            meta_clean = [{k: v for k, v in f.items() if k != "base64"} for f in figs]
            zf.writestr("_metadados.json", json.dumps(meta_clean, ensure_ascii=False, indent=2))
        buf.seek(0)
        stem = Path(arquivo.filename).stem
        return StreamingResponse(
            buf,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{stem}_figuras.zip"'},
        )
    finally:
        tmp.unlink(missing_ok=True)


# ══════════════════════════════════════════════════════════════
# POST /tabelas
# ══════════════════════════════════════════════════════════════

@app.post("/tabelas", tags=["Extração"])
async def tabelas(
    arquivo: UploadFile = File(..., description="Arquivo PDF (ipynb não suportado)"),
    paginas: Optional[str] = Form(None),
    tabelas_ocr: bool = Form(False),
):
    """Extrai tabelas do PDF (não disponível para notebooks)."""
    tmp = await _save_upload(arquivo)
    try:
        if _detect_ipynb(arquivo.filename):
            raise HTTPException(status_code=422, detail="Extração de tabelas não suportada para .ipynb")
        pags = _parse_paginas(paginas)
        tabs = ext.extrair_tabelas(str(tmp), paginas=pags, ocr_fallback=tabelas_ocr)
        tabs_clean = [{k: v for k, v in t.items() if k != "html"} for t in tabs]
        return JSONResponse({"total": len(tabs_clean), "tabelas": tabs_clean})
    finally:
        tmp.unlink(missing_ok=True)
