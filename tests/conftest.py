import json
import os
import tempfile

import pytest

# Definido antes de importar o app: o carregamento do .env na inicialização da API
# nunca lê o .env real (com as chaves de API) durante os testes.
os.environ["RUMEN_ENV_FILE"] = os.path.join(tempfile.mkdtemp(prefix="rumen-teste-"), ".env")


@pytest.fixture(autouse=True)
def config_isolada(tmp_path, monkeypatch):
    """Nenhum teste lê ou grava a configuração real (chaves de API, ordem de provedores)."""
    monkeypatch.setenv("RUMEN_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("RUMEN_ENV_FILE", str(tmp_path / ".env"))
    from app import config
    monkeypatch.setattr(config, "_do_shell", set())
    for var in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "DEEPSEEK_API_KEY", "HF_TOKEN", "MISTRAL_API_KEY", "MODELSCOPE_API_KEY"):
        monkeypatch.delenv(var, raising=False)


def _paragrafo(n: int, palavras: int = 60) -> str:
    return " ".join(f"palavra{n}_{i}" for i in range(palavras)) + "."


@pytest.fixture
def pdf_com_secoes(tmp_path):
    """PDF de 3 páginas com headings (fonte grande) e vários parágrafos."""
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    estrutura = [
        ("1 Introducao", ["1.1 Motivacao", "1.2 Objetivos"]),
        ("2 Metodos", ["2.1 Dados"]),
        ("3 Resultados", []),
    ]
    n = 0
    for cap, subs in estrutura:
        page = doc.new_page()
        y = 60
        page.insert_text((50, y), cap, fontsize=24)
        y += 40
        for sub in [None, *subs]:
            if sub:
                page.insert_text((50, y), sub, fontsize=16)
                y += 28
            for _ in range(2):
                n += 1
                page.insert_textbox(fitz.Rect(50, y, 550, y + 90), _paragrafo(n), fontsize=9)
                y += 100
    caminho = tmp_path / "livro.pdf"
    doc.save(caminho)
    return caminho


@pytest.fixture
def notebook(tmp_path):
    nb = {
        "cells": [
            {"cell_type": "markdown", "source": ["# Titulo\n", "Texto introdutorio. " * 40]},
            {"cell_type": "code", "source": ["# comentario, nao heading\n", "x = 1"], "outputs": []},
            {"cell_type": "markdown", "source": ["## Parte A\n", "Mais texto."]},
        ],
        "metadata": {},
    }
    caminho = tmp_path / "nb.ipynb"
    caminho.write_text(json.dumps(nb), encoding="utf-8")
    return caminho
