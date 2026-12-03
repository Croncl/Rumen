"""Provedores de LLM: /llm/status, /llm/modelos e /config."""

from typing import Optional

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import config
from app import llm
from app.rotas.comum import pix2tex_disponivel

router = APIRouter()


@router.get("/llm/status", tags=["LLM"])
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
            "tarefas": tarefas, "pix2tex": pix2tex_disponivel()}


@router.get("/llm/modelos", tags=["LLM"])
def llm_modelos():
    """Modelos instalados no Ollama e quais servem para cada tarefa (pela capacidade)."""
    try:
        modelos = llm.modelos_ollama()
    except llm.ErroLLM as e:
        return JSONResponse({"online": False, "erro": str(e), "modelos": [], "por_tarefa": {}},
                            status_code=503)
    return {"online": True, "modelos": modelos, "por_tarefa": llm.modelos_por_tarefa(modelos)}


class Item(BaseModel):
    provedor: str
    modelo: str


class NovaConfig(BaseModel):
    tarefas: Optional[dict[str, list[Item]]] = None
    chaves: Optional[dict[str, Optional[str]]] = Field(
        None, description="{provedor: chave}; vazio remove a chave gravada")
    sites: Optional[dict[str, str]] = Field(
        None, description='Site de provedores com mais de um endpoint, ex.: {"modelscope": "ai"}')


@router.get("/config", tags=["Configurações"])
def ver_config():
    """Provedores, ordem de uso por tarefa e quais chaves existem (nunca as chaves)."""
    return config.publico()


@router.put("/config", tags=["Configurações"])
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


@router.post("/config/testar", tags=["Configurações"])
async def testar_provedor(item: Item):
    """Faz uma chamada mínima ao provedor para conferir chave e modelo."""
    if item.provedor not in config.PROVEDORES:
        raise HTTPException(status_code=422, detail=f"Provedor desconhecido: {item.provedor}")
    try:
        return await run_in_threadpool(llm.testar, item.provedor, item.modelo)
    except llm.ErroLLM as e:
        return {"ok": False, "erro": str(e)}
