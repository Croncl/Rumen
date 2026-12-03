"""Jobs em segundo plano: /jobs."""

import json
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, PlainTextResponse

from app import enriquecer as enr
from app import ingest as ing
from app import jobs
from app import llm
from app.indice import Indice
from app.rotas.comum import exigir_pix2tex, ler_paginas, salvar_upload

router = APIRouter()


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


@router.post("/jobs", tags=["LLM"], status_code=202)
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
    pags = ler_paginas(paginas)
    if etapas.alguma():
        try:
            await run_in_threadpool(
                llm.verificar_tarefas,
                *[t for t, ok in (("visao", etapas.descrever_figuras), ("texto", etapas.enriquecer),
                                  ("resumo", etapas.resumo)) if ok],
                embeddings=etapas.embeddings)
        except llm.ErroLLM as e:
            raise HTTPException(status_code=503, detail=str(e))

    exigir_pix2tex(formulas)
    tmp = await salvar_upload(arquivo)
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


@router.get("/jobs", tags=["LLM"])
def listar_jobs(limite: int = 50):
    """Jobs mais recentes primeiro."""
    return {"jobs": [{k: v for k, v in s.items() if k not in ("pid", "detalhe")}
                     for s in jobs.listar(limite)]}


@router.get("/jobs/{job_id}", tags=["LLM"])
def ver_job(job_id: str):
    try:
        s = jobs.status(job_id)
    except ValueError:
        s = None
    if not s:
        raise HTTPException(status_code=404, detail="Job não encontrado.")
    return {k: v for k, v in s.items() if k != "pid"}


@router.get("/jobs/{job_id}/resultado", tags=["LLM"])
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
