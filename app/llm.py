"""
Lector — app/llm.py
───────────────────────────────────────────────────────────────
Cliente mínimo do Ollama (sem dependências extras) + cache em SQLite.

Configuração por variáveis de ambiente:
  OLLAMA_URL              http://localhost:11434
  LECTOR_MODELO_TEXTO     qwen3.5:4b            (enriquecimento por chunk)
  LECTOR_MODELO_RESUMO    qwen3.5:9b-mtp-q8_0   (resumos de seção/capítulo/documento)
  LECTOR_MODELO_VISAO     gemma4:12b            (descrição de figuras)
  LECTOR_MODELO_EMBED     bge-m3:latest         (embeddings)
  LECTOR_CACHE            ~/.cache/lector/llm.sqlite
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
MODELO_TEXTO = os.getenv("LECTOR_MODELO_TEXTO", "qwen3.5:4b")
MODELO_RESUMO = os.getenv("LECTOR_MODELO_RESUMO", "qwen3.5:9b-mtp-q8_0")
MODELO_VISAO = os.getenv("LECTOR_MODELO_VISAO", "gemma4:12b")
MODELO_EMBED = os.getenv("LECTOR_MODELO_EMBED", "bge-m3:latest")
TIMEOUT = int(os.getenv("LECTOR_LLM_TIMEOUT", "900"))


class ErroLLM(RuntimeError):
    pass


# ══════════════════════════════════════════════════════════════
# Cache (chave = hash de modelo + versão do prompt + entrada)
# ══════════════════════════════════════════════════════════════

class Cache:
    def __init__(self, caminho: Optional[str] = None):
        caminho = caminho or os.getenv(
            "LECTOR_CACHE", str(Path.home() / ".cache" / "lector" / "llm.sqlite"))
        self.caminho = caminho
        self._lock = threading.Lock()
        if caminho != ":memory:":
            Path(caminho).parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(caminho, check_same_thread=False)
        self._con.execute("CREATE TABLE IF NOT EXISTS cache (chave TEXT PRIMARY KEY, valor TEXT)")
        self._con.commit()

    @staticmethod
    def chave(*partes) -> str:
        h = hashlib.sha256()
        for p in partes:
            h.update(p if isinstance(p, bytes) else str(p).encode("utf-8"))
            h.update(b"\x00")
        return h.hexdigest()

    def get(self, chave: str):
        with self._lock:
            row = self._con.execute("SELECT valor FROM cache WHERE chave = ?", (chave,)).fetchone()
        return json.loads(row[0]) if row else None

    def set(self, chave: str, valor) -> None:
        with self._lock:
            self._con.execute("INSERT OR REPLACE INTO cache VALUES (?, ?)",
                              (chave, json.dumps(valor, ensure_ascii=False)))
            self._con.commit()


_cache: Optional[Cache] = None


def cache() -> Cache:
    global _cache
    if _cache is None:
        _cache = Cache()
    return _cache


# ══════════════════════════════════════════════════════════════
# HTTP
# ══════════════════════════════════════════════════════════════

def _post(rota: str, corpo: dict, timeout: int = TIMEOUT) -> dict:
    req = urllib.request.Request(
        f"{OLLAMA_URL}{rota}", data=json.dumps(corpo).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        detalhe = e.read().decode("utf-8", "replace")[:300]
        raise ErroLLM(f"Ollama {rota} → HTTP {e.code}: {detalhe}") from e
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise ErroLLM(f"Ollama indisponível em {OLLAMA_URL}: {e}") from e


def modelos_disponiveis() -> list:
    req = urllib.request.Request(f"{OLLAMA_URL}/api/tags")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return [m["name"] for m in json.load(r).get("models", [])]
    except Exception as e:
        raise ErroLLM(f"Ollama indisponível em {OLLAMA_URL}: {e}") from e


def verificar_modelos(*modelos: str) -> None:
    """Falha cedo (antes de horas de processamento) se faltar algum modelo."""
    disponiveis = set(modelos_disponiveis())
    faltando = [m for m in modelos if m not in disponiveis
                and f"{m}:latest" not in disponiveis]
    if faltando:
        raise ErroLLM(f"Modelos não encontrados no Ollama: {faltando}. "
                      f"Rode: ollama pull {' '.join(faltando)}")


# ══════════════════════════════════════════════════════════════
# Chamadas
# ══════════════════════════════════════════════════════════════

def chat_json(modelo: str, prompt: str, schema: dict, imagens: Optional[list] = None,
              max_tokens: int = 500, tentativas: int = 2) -> dict:
    """Chat com saída restrita a um JSON Schema (parâmetro `format` do Ollama)."""
    msg = {"role": "user", "content": prompt}
    if imagens:
        msg["images"] = imagens
    corpo = {
        "model": modelo, "stream": False, "think": False, "format": schema,
        "messages": [msg],
        "options": {"temperature": 0, "num_predict": max_tokens, "num_ctx": 8192},
    }
    ultimo = None
    for _ in range(tentativas):
        r = _post("/api/chat", corpo)
        texto = r.get("message", {}).get("content", "")
        try:
            return json.loads(texto)
        except json.JSONDecodeError as e:
            ultimo = e
            corpo["options"]["num_predict"] = max_tokens * 2  # provável truncamento
    raise ErroLLM(f"{modelo} não retornou JSON válido: {ultimo}")


def embed(modelo: str, textos: list) -> list:
    r = _post("/api/embed", {"model": modelo, "input": textos, "truncate": True})
    vetores = r.get("embeddings") or []
    if len(vetores) != len(textos):
        raise ErroLLM(f"{modelo}: {len(vetores)} embeddings para {len(textos)} textos")
    return vetores
