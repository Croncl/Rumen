"""POST /ingest: documento normalizado + chunks para RAG."""

from typing import Literal, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, PlainTextResponse

from app import ingest as ing
from app.rotas.comum import exigir_pix2tex, ler_paginas, salvar_upload

router = APIRouter()


@router.post("/ingest", tags=["Ingestão"])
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
    exigir_pix2tex(formulas)
    tmp = await salvar_upload(arquivo)
    try:
        pags = ler_paginas(paginas)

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
