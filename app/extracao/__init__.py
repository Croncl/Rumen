"""
Rumen — app/extracao
───────────────────────────────────────────────────────────────
Motor de extração local para PDFs, Jupyter Notebooks (.ipynb) e imagens.
Usado pela API (app/main.py), pela ingestão (app/ingest.py) e pela CLI
(python -m app.extractor).

MÓDULOS:
  validacao   texto legível × encoding corrompido
  pdf         abertura com reparo, diagnóstico, metadados, rasterização
  texto       PyMuPDF / pdftotext / OCR, com fallback em cascata
  figuras     imagens embutidas (base64), legendas, OCR opcional
  tabelas     pdfplumber, com fallback por OCR
  headings    títulos por tamanho de fonte
  notebook    .ipynb (markdown, código e outputs)
  imagem      diagnóstico de imagens
  saida       gravação em TXT / JSON / blocos / figuras
  saida_html  HTML dark-theme com figuras e tabelas inline
  paginas     seleção de páginas ('1-5,8,12-20')

INSTALAÇÃO:
  pip install -r requirements.txt
  # Linux: sudo apt install poppler-utils tesseract-ocr tesseract-ocr-por
  # Mac:   brew install poppler tesseract
"""

import io
import sys

# Configura encoding para UTF-8 no Windows (evita erro com emojis nos prints)
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')

from app.extracao.validacao import eh_texto_valido, validar_resultado_texto  # noqa: E402
from app.extracao.pdf import (  # noqa: E402
    ErroArquivo, abrir_pdfplumber, diagnosticar, extrair_metadados, rasterizar_paginas)
from app.extracao.texto import (  # noqa: E402
    extrair_texto_com_fallback, extrair_texto_ocr, extrair_texto_pdftotext,
    extrair_texto_pymupdf)
from app.extracao.figuras import extrair_figuras  # noqa: E402
from app.extracao.tabelas import extrair_tabelas  # noqa: E402
from app.extracao.headings import extrair_headings  # noqa: E402
from app.extracao.notebook import diagnosticar_ipynb, extrair_dados_ipynb  # noqa: E402
from app.extracao.imagem import diagnosticar_imagem  # noqa: E402
from app.extracao.saida import (  # noqa: E402
    salvar_blocos_para_claude, salvar_figuras_disco, salvar_json, salvar_txt)
from app.extracao.saida_html import gerar_html  # noqa: E402
from app.extracao.paginas import parse_paginas  # noqa: E402

__all__ = [
    "eh_texto_valido", "validar_resultado_texto",
    "ErroArquivo", "abrir_pdfplumber", "diagnosticar", "extrair_metadados",
    "rasterizar_paginas",
    "extrair_texto_com_fallback", "extrair_texto_ocr", "extrair_texto_pdftotext",
    "extrair_texto_pymupdf",
    "extrair_figuras", "extrair_tabelas", "extrair_headings",
    "diagnosticar_ipynb", "extrair_dados_ipynb", "diagnosticar_imagem",
    "salvar_blocos_para_claude", "salvar_figuras_disco", "salvar_json", "salvar_txt",
    "gerar_html", "parse_paginas",
]
