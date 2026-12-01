"""
Rumen — app/jobs.py
───────────────────────────────────────────────────────────────
Tarefas em segundo plano para processamentos longos (LLM, OCR de livros).

O estado fica em arquivos (RUMEN_DATA_DIR/jobs/<id>/), então funciona com
vários workers do uvicorn e sobrevive a reinícios (jobs em andamento num
reinício ficam marcados como "interrompido").
Um único executor por processo: o gargalo é o Ollama, paralelizar não ajuda.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

DATA_DIR = Path(os.getenv("RUMEN_DATA_DIR", str(Path.home() / ".local" / "share" / "rumen")))
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rumen-job")
_lock = threading.Lock()
_PID = os.getpid()


def _dir(job_id: str) -> Path:
    if not job_id.replace("-", "").isalnum():
        raise ValueError("id inválido")
    return DATA_DIR / "jobs" / job_id


def _gravar(job_id: str, **campos) -> dict:
    with _lock:
        caminho = _dir(job_id) / "status.json"
        atual = json.loads(caminho.read_text("utf-8")) if caminho.exists() else {}
        atual.update(campos, atualizado_em=time.time())
        tmp = caminho.with_suffix(".tmp")
        tmp.write_text(json.dumps(atual, ensure_ascii=False), "utf-8")
        tmp.replace(caminho)
        return atual


def status(job_id: str) -> Optional[dict]:
    caminho = _dir(job_id) / "status.json"
    if not caminho.exists():
        return None
    s = json.loads(caminho.read_text("utf-8"))
    # job "em andamento" de um processo que já morreu
    if s.get("estado") in ("na_fila", "executando") and s.get("pid") != _PID:
        try:
            os.kill(s["pid"], 0)
        except (OSError, KeyError):
            s = _gravar(job_id, estado="interrompido", erro="Processo reiniciado durante o job.")
    return s


def listar(limite: int = 50) -> list:
    """Jobs mais recentes primeiro."""
    raiz = DATA_DIR / "jobs"
    if not raiz.is_dir():
        return []
    todos = []
    for pasta in raiz.iterdir():
        try:
            s = status(pasta.name)
        except (ValueError, json.JSONDecodeError):
            continue
        if s:
            todos.append(s)
    todos.sort(key=lambda s: s.get("criado_em", 0), reverse=True)
    return todos[:limite]


def caminho_resultado(job_id: str) -> Path:
    return _dir(job_id) / "resultado.json"


class UsoIA:
    """Junta os eventos de `llm.observar`: onde a IA está rodando agora, quantas
    chamadas cada provedor atendeu e os últimos fallbacks (com o motivo)."""

    def __init__(self):
        self._lock = threading.Lock()
        self.atual = None
        self.uso: dict = {}         # "provedor:modelo" → {provedor, modelo, local, chamadas, cache}
        self.fallbacks: list = []   # últimos eventos em que o primeiro da ordem não respondeu
        self.pulados: dict = {}     # trechos sem conteúdo que nem foram ao LLM, por tipo
        self.fatiamento: dict = {}  # tipo de documento e estratégia de fatiamento

    def registrar(self, ev: dict) -> None:
        with self._lock:
            if ev.get("fatiamento"):
                self.fatiamento = ev["fatiamento"]
                return
            if ev.get("pulado"):
                self.pulados[ev["pulado"]] = self.pulados.get(ev["pulado"], 0) + 1
                return
            p, m = ev.get("provedor"), ev.get("modelo")
            if p:
                k = f"{p}:{m}"
                u = self.uso.setdefault(k, {"provedor": p, "modelo": m, "local": p == "ollama",
                                            "chamadas": 0, "cache": 0})
                u["cache" if ev.get("cache") else "chamadas"] += ev.get("quantidade", 1)
                if not ev.get("cache"):
                    self.atual = {"tarefa": ev.get("tarefa"), "provedor": p, "modelo": m,
                                  "local": p == "ollama", "fallback": bool(ev.get("posicao")),
                                  "em": time.time()}
            if ev.get("falhas"):
                self.fallbacks.append({"em": time.time(), "tarefa": ev.get("tarefa"),
                                       "falhas": ev["falhas"], "provedor": p, "modelo": m})
                del self.fallbacks[:-5]

    def resumo(self) -> dict:
        with self._lock:
            return {"atual": self.atual, "uso": list(self.uso.values()),
                    "fallbacks": list(self.fallbacks), "pulados": dict(self.pulados),
                    "fatiamento": dict(self.fatiamento)}


def criar(arquivo_tmp: Path, nome: str, funcao: Callable, **kwargs) -> str:
    """
    Move o arquivo para a pasta do job e agenda `funcao(caminho, nome, progresso=..., **kwargs)`,
    que deve retornar um dict serializável.
    """
    job_id = uuid.uuid4().hex[:12]
    pasta = _dir(job_id)
    pasta.mkdir(parents=True, exist_ok=True)
    entrada = pasta / ("entrada" + Path(nome).suffix)
    shutil.move(str(arquivo_tmp), entrada)
    _gravar(job_id, id=job_id, arquivo=nome, estado="na_fila", pid=_PID,
            criado_em=time.time(), etapa=None, feito=0, total=0, etapas_concluidas=[])

    ia = UsoIA()

    def _progresso(etapa: str, feito: int, total: int):
        s = status(job_id) or {}
        concluidas = s.get("etapas_concluidas", [])
        if s.get("etapa") and s.get("etapa") != etapa and s["etapa"] not in concluidas:
            concluidas.append(s["etapa"])
        _gravar(job_id, etapa=etapa, feito=feito, total=total, etapas_concluidas=concluidas,
                ia=ia.resumo())

    def _rodar():
        from app import llm
        _gravar(job_id, estado="executando", iniciado_em=time.time())
        try:
            with llm.observar(ia.registrar):
                resultado = funcao(str(entrada), nome, progresso=_progresso, **kwargs)
            caminho_resultado(job_id).write_text(json.dumps(resultado, ensure_ascii=False), "utf-8")
            _gravar(job_id, estado="concluido", concluido_em=time.time(), ia=ia.resumo())
        except Exception as e:  # noqa: BLE001 — o erro vai para o status do job
            _gravar(job_id, estado="erro", erro=f"{type(e).__name__}: {e}",
                    detalhe=traceback.format_exc(limit=5), ia=ia.resumo())
        finally:
            entrada.unlink(missing_ok=True)

    _executor.submit(_rodar)
    return job_id
