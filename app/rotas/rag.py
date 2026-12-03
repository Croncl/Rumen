"""RAG: /indice/..., /buscar e /perguntar."""

from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app import jobs
from app import llm
from app import rag
from app.indice import ErroIndice, Indice
from app.rotas.jobs import ver_job

router = APIRouter()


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


@router.get("/indice/documentos", tags=["RAG"])
def indice_documentos():
    """Documentos indexados."""
    return _com_indice(lambda idx: {"documentos": idx.documentos()})


@router.get("/indice/documentos/{doc_id}", tags=["RAG"])
def indice_documento(doc_id: str):
    """Metadados e resumo hierárquico de um documento indexado."""
    d = _com_indice(lambda idx: idx.documento(doc_id))
    if not d:
        raise HTTPException(status_code=404, detail="Documento não indexado.")
    return d


@router.delete("/indice/documentos/{doc_id}", tags=["RAG"])
def indice_remover(doc_id: str):
    if not _com_indice(lambda idx: idx.remover(doc_id)):
        raise HTTPException(status_code=404, detail="Documento não indexado.")
    return {"removido": doc_id}


@router.post("/indice/jobs/{job_id}", tags=["RAG"])
def indice_de_job(job_id: str):
    """Indexa o resultado de um job já concluído (ex.: criado com indexar=false)."""
    s = ver_job(job_id)
    if s.get("estado") != "concluido":
        raise HTTPException(status_code=409, detail=f"Job em estado '{s.get('estado')}'.")
    d = rag.carregar_documento(str(jobs.caminho_resultado(job_id)))
    return _com_indice(lambda idx: idx.indexar(d))


@router.post("/buscar", tags=["RAG"])
async def buscar(consulta: ConsultaBusca):
    """Busca híbrida: embeddings (bge-m3) + palavras (BM25), fundidas por RRF."""
    def _f(idx):
        return {"resultados": idx.buscar(consulta.pergunta, k=consulta.k,
                                         doc_ids=consulta.doc_ids, modo=consulta.modo)}
    return await run_in_threadpool(_com_indice, _f)


@router.post("/perguntar", tags=["RAG"])
async def perguntar(consulta: ConsultaPergunta):
    """Responde com base nos documentos indexados, citando as fontes [n]."""
    def _f(idx):
        return rag.perguntar(consulta.pergunta, k=consulta.k, doc_ids=consulta.doc_ids,
                             idioma=consulta.idioma, indice=idx)
    return await run_in_threadpool(_com_indice, _f)
