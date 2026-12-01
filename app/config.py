"""
Rumen — app/config.py
───────────────────────────────────────────────────────────────
Provedores de LLM e a ordem de uso (fallback) de cada tarefa.

  Tarefas:   texto (enriquecer trechos), resumo, visao (descrever figuras),
             resposta (perguntas com citações)
  Provedores: ollama (local) e APIs compatíveis com OpenAI: Groq, Gemini,
             OpenRouter, DeepSeek, Hugging Face

Cada tarefa tem uma cadeia [{provedor, modelo}, ...]. A chamada vai para o
primeiro provedor utilizável; se falhar (cota, fora do ar, JSON inválido), vai
para o seguinte. Provedor externo sem chave é pulado. O padrão é só o Ollama:
nenhum texto sai da máquina sem configuração explícita.

Chaves: variável de ambiente (GROQ_API_KEY...) ou gravadas pela interface em
RUMEN_CONFIG (padrão: RUMEN_DATA_DIR/config.json, permissão 600). A variável
de ambiente tem precedência. As chaves nunca são devolvidas pela API.

Embeddings ficam sempre no Ollama: trocar o modelo exigiria reindexar a
biblioteca, e a maioria das APIs gratuitas não oferece embeddings.
"""

from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Optional

TAREFAS = {
    "texto": "Enriquecer trechos",
    "resumo": "Resumo hierárquico",
    "visao": "Descrever figuras",
    "resposta": "Perguntas com citações",
}

# Modelos e cotas gratuitas mudam com frequência: os padrões abaixo são só um
# ponto de partida e podem ser trocados na interface.
PROVEDORES = {
    "ollama": {
        "nome": "Ollama (local)", "local": True, "gratuito": "local",
        "modelos": {},  # vêm de llm.MODELO_* (variáveis de ambiente)
    },
    "groq": {
        "nome": "Groq", "env": "GROQ_API_KEY", "gratuito": "sim",
        "url": "https://api.groq.com/openai/v1",
        "painel": "https://console.groq.com/keys",
        "modelos": {"texto": "openai/gpt-oss-120b", "resumo": "openai/gpt-oss-120b",
                    "resposta": "openai/gpt-oss-120b"},
        "nota": "Cota grátis: ~30 req/min, 1.000 req/dia; o limite de tokens/min costuma acabar antes.",
    },
    "gemini": {
        "nome": "Google Gemini", "env": "GEMINI_API_KEY", "gratuito": "sim",
        "url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "painel": "https://aistudio.google.com/apikey",
        "modelos": {"texto": "gemini-3.5-flash-lite", "resumo": "gemini-3.5-flash-lite",
                    "resposta": "gemini-3.5-flash-lite", "visao": "gemini-3.5-flash-lite"},
        "nota": "Cota grátis: ~15 req/min, 500 req/dia no flash-lite (não garantida pelo Google).",
    },
    "openrouter": {
        "nome": "OpenRouter", "env": "OPENROUTER_API_KEY", "gratuito": "sim, com restrição",
        "url": "https://openrouter.ai/api/v1",
        "painel": "https://openrouter.ai/keys",
        "modelos": {"texto": "openrouter/free", "resumo": "openrouter/free",
                    "resposta": "openrouter/free"},
        "nota": "Cota grátis: 20 req/min, 50 req/dia; tentativas com falha também contam.",
    },
    "deepseek": {
        "nome": "DeepSeek", "env": "DEEPSEEK_API_KEY", "gratuito": "não",
        "url": "https://api.deepseek.com/v1",
        "painel": "https://platform.deepseek.com/api_keys",
        "modelos": {"texto": "deepseek-flash", "resumo": "deepseek-flash",
                    "resposta": "deepseek-flash"},
        "nota": "Pago: contas novas não recebem crédito.",
    },
    "huggingface": {
        "nome": "Hugging Face", "env": "HF_TOKEN", "gratuito": "não",
        "url": "https://router.huggingface.co/v1",
        "painel": "https://huggingface.co/settings/tokens",
        "modelos": {"texto": "openai/gpt-oss-120b", "resumo": "openai/gpt-oss-120b",
                    "resposta": "openai/gpt-oss-120b"},
        "nota": "Inference Providers exige créditos (conta PRO inclui US$ 2/mês).",
    },
}

# Ordem sugerida para usar só cotas gratuitas, com o Ollama como última opção.
ORDEM_GRATUITA = ["groq", "gemini", "openrouter", "ollama"]


class ErroConfig(ValueError):
    pass


def _caminho() -> Path:
    padrao = Path(os.getenv("RUMEN_DATA_DIR", str(Path.home() / ".local" / "share" / "rumen")))
    return Path(os.getenv("RUMEN_CONFIG", str(padrao / "config.json")))


_lock = threading.Lock()


def _ler() -> dict:
    p = _caminho()
    try:
        return json.loads(p.read_text("utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as e:
        raise ErroConfig(f"Configuração ilegível em {p}: {e}") from e


def _gravar(d: dict) -> None:
    p = _caminho()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    # o arquivo pode conter chaves de API: só o dono lê
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def modelo_local_padrao(tarefa: str) -> str:
    from app import llm
    return {"texto": llm.MODELO_TEXTO, "resumo": llm.MODELO_RESUMO,
            "visao": llm.MODELO_VISAO,
            "resposta": os.getenv("RUMEN_MODELO_RESPOSTA", llm.MODELO_RESUMO)}[tarefa]


def cadeia_padrao(tarefa: str) -> list:
    return [{"provedor": "ollama", "modelo": modelo_local_padrao(tarefa)}]


def cadeia_gratuita(tarefa: str) -> list:
    cad = []
    for p in ORDEM_GRATUITA:
        modelo = modelo_local_padrao(tarefa) if p == "ollama" else PROVEDORES[p]["modelos"].get(tarefa)
        if modelo:
            cad.append({"provedor": p, "modelo": modelo})
    return cad


def cadeia(tarefa: str) -> list:
    """Ordem de provedores configurada para a tarefa."""
    if tarefa not in TAREFAS:
        raise ErroConfig(f"Tarefa desconhecida: {tarefa}")
    with _lock:
        d = _ler()
    return copy.deepcopy(d.get("tarefas", {}).get(tarefa) or cadeia_padrao(tarefa))


def chave(provedor: str) -> Optional[str]:
    info = PROVEDORES.get(provedor) or {}
    if info.get("local"):
        return None
    env = os.getenv(info.get("env", ""), "").strip()
    if env:
        return env
    with _lock:
        d = _ler()
    return (d.get("chaves", {}).get(provedor) or "").strip() or None


def origem_chave(provedor: str) -> Optional[str]:
    info = PROVEDORES[provedor]
    if info.get("local"):
        return None
    if os.getenv(info["env"], "").strip():
        return "ambiente"
    with _lock:
        d = _ler()
    return "configuracao" if (d.get("chaves", {}).get(provedor) or "").strip() else None


def utilizavel(provedor: str) -> bool:
    info = PROVEDORES.get(provedor)
    return bool(info) and (info.get("local") or bool(chave(provedor)))


def _validar_cadeia(tarefa: str, cad) -> list:
    if not isinstance(cad, list) or not cad:
        raise ErroConfig(f"{tarefa}: a lista de provedores não pode ficar vazia.")
    saida = []
    for item in cad:
        p = (item or {}).get("provedor")
        m = str((item or {}).get("modelo") or "").strip()
        if p not in PROVEDORES:
            raise ErroConfig(f"{tarefa}: provedor desconhecido: {p!r}")
        if not m:
            raise ErroConfig(f"{tarefa}: informe o modelo de {PROVEDORES[p]['nome']}.")
        saida.append({"provedor": p, "modelo": m})
    return saida


def atualizar(tarefas: Optional[dict] = None, chaves: Optional[dict] = None) -> None:
    """`tarefas`: {tarefa: cadeia}. `chaves`: {provedor: "chave" | "" | None};
    vazio ou None remove a chave gravada."""
    with _lock:
        d = _ler()
        for t, cad in (tarefas or {}).items():
            if t not in TAREFAS:
                raise ErroConfig(f"Tarefa desconhecida: {t}")
            d.setdefault("tarefas", {})[t] = _validar_cadeia(t, cad)
        for p, k in (chaves or {}).items():
            if p not in PROVEDORES or PROVEDORES[p].get("local"):
                raise ErroConfig(f"Provedor sem chave: {p!r}")
            k = (k or "").strip()
            if k:
                d.setdefault("chaves", {})[p] = k
            else:
                d.get("chaves", {}).pop(p, None)
        _gravar(d)


def publico() -> dict:
    """Configuração para a interface (sem as chaves)."""
    return {
        "tarefas": {t: {"nome": nome, "cadeia": cadeia(t)} for t, nome in TAREFAS.items()},
        "provedores": {
            p: {"nome": i["nome"], "local": bool(i.get("local")), "gratuito": i["gratuito"],
                "tem_chave": bool(chave(p)) if not i.get("local") else None,
                "origem_chave": origem_chave(p), "env": i.get("env"),
                "painel": i.get("painel"), "nota": i.get("nota"),
                "modelos": i["modelos"] if not i.get("local")
                else {t: modelo_local_padrao(t) for t in TAREFAS}}
            for p, i in PROVEDORES.items()},
        "ordem_gratuita": {t: cadeia_gratuita(t) for t in TAREFAS},
        "caminho": str(_caminho()),
    }
