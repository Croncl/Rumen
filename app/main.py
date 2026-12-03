"""
Rumen — API Web (app/main.py)
────────────────────────────────────────────────
Expõe todas as capacidades do Rumen via HTTP. Este arquivo só monta o app;
as rotas ficam em app/rotas/, agrupadas por área.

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

import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import config
from app import extracao as ext
from app.rotas import configuracoes, extracao, ingestao, jobs, rag, sistema

STATIC_DIR = Path(__file__).parent / "static"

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


for _rotas in (sistema, extracao, ingestao, configuracoes, jobs, rag):
    app.include_router(_rotas.router)
