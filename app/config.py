"""
Rumen — app/config.py
───────────────────────────────────────────────────────────────
Provedores de LLM e a ordem de uso (fallback) de cada tarefa.

  Tarefas:   texto (enriquecer trechos), resumo, visao (descrever figuras),
             resposta (perguntas com citações)
  Provedores: ollama (local) e APIs compatíveis com OpenAI: Groq, Gemini,
             Mistral, ModelScope, OpenRouter, DeepSeek, Hugging Face

Cada tarefa tem uma cadeia [{provedor, modelo}, ...]. A chamada vai para o
primeiro provedor utilizável; se falhar (cota, fora do ar, JSON inválido), vai
para o seguinte. Provedor externo sem chave é pulado. O padrão é só o Ollama:
nenhum texto sai da máquina sem configuração explícita.

Chaves: variáveis de ambiente (GROQ_API_KEY...). A interface grava no arquivo
.env local (RUMEN_ENV_FILE; padrão: .env na raiz do projeto, permissão 600),
que é carregado ao iniciar; uma variável já definida no shell tem precedência.
A API só informa se a chave existe e de onde veio, nunca o valor.
A ordem de provedores fica em RUMEN_CONFIG (padrão: RUMEN_DATA_DIR/config.json).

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
    "mistral": {
        "nome": "Mistral", "env": "MISTRAL_API_KEY", "gratuito": "sim, com restrição",
        "url": "https://api.mistral.ai/v1",
        "painel": "https://console.mistral.ai/api-keys",
        "modelos": {"texto": "mistral-small-latest", "resumo": "mistral-medium-latest",
                    "resposta": "mistral-medium-latest", "visao": "mistral-small-latest"},
        # a Mistral recebe a imagem como texto ("image_url": "data:..."), não como objeto
        "imagem_como_texto": True,
        "nota": "Plano gratuito (Experiment) com limite baixo de requisições por segundo; "
                "confira os limites da sua conta no console.",
    },
    "modelscope": {
        "nome": "ModelScope", "env": "MODELSCOPE_API_KEY", "gratuito": "sim, com restrição",
        # O token só vale no site em que foi criado: .ai (internacional) ou .cn (China)
        "url": "https://api-inference.modelscope.ai/v1",
        "painel": "https://www.modelscope.ai/my/myaccesstoken",
        "sites": {
            "ai": {"nome": "modelscope.ai (internacional)",
                   "url": "https://api-inference.modelscope.ai/v1",
                   "painel": "https://www.modelscope.ai/my/myaccesstoken"},
            "cn": {"nome": "modelscope.cn (China)",
                   "url": "https://api-inference.modelscope.cn/v1",
                   "painel": "https://modelscope.cn/my/myaccesstoken"},
        },
        "modelos": {"texto": "Qwen/Qwen3.8-27B", "resumo": "Qwen/Qwen3.5-122B-A10B",
                    "resposta": "Qwen/Qwen3.5-122B-A10B", "visao": "Qwen/Qwen3.8-27B"},
        "nota": "Cota gratuita diária (cerca de 2.000 chamadas, 500 por modelo). O token só "
                "vale no site em que foi criado (.ai ou .cn). Os modelos mudam: use Testar.",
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
ORDEM_GRATUITA = ["groq", "gemini", "mistral", "modelscope", "openrouter", "ollama"]


class ErroConfig(ValueError):
    pass


def pasta_dados() -> Path:
    """Pasta de dados do Rumen (jobs, índice, config): RUMEN_DATA_DIR."""
    return Path(os.getenv("RUMEN_DATA_DIR", str(Path.home() / ".local" / "share" / "rumen")))


DATA_DIR = pasta_dados()


def _caminho() -> Path:
    return Path(os.getenv("RUMEN_CONFIG", str(pasta_dados() / "config.json")))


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


# ── Chaves no .env ──────────────────────────────────────────────

def caminho_env() -> Path:
    raiz = Path(__file__).resolve().parent.parent
    return Path(os.getenv("RUMEN_ENV_FILE", str(raiz / ".env")))


def _ler_env() -> dict:
    from dotenv import dotenv_values
    p = caminho_env()
    return {k: v for k, v in dotenv_values(p).items() if v} if p.exists() else {}


# variáveis que já existiam no processo antes de ler o .env (vieram do shell)
_do_shell: set = set()


def carregar_env() -> None:
    """Lê o .env para os.environ sem sobrescrever o que veio do shell."""
    with _lock:
        _do_shell.update(i["env"] for i in PROVEDORES.values()
                         if i.get("env") and os.getenv(i["env"], "").strip())
        for k, v in _ler_env().items():
            if not os.getenv(k, "").strip():
                os.environ[k] = v


def _gravar_env(variavel: str, valor: Optional[str]) -> None:
    """Insere, troca ou remove `variavel` no .env, preservando o resto do arquivo."""
    p = caminho_env()
    linhas = p.read_text("utf-8").splitlines() if p.exists() else []
    nova = [l for l in linhas
            if not l.strip().removeprefix("export ").split("=", 1)[0].strip() == variavel]
    if valor:
        if any(c in valor for c in "\n\r\"'"):
            raise ErroConfig("A chave contém caracteres inválidos.")
        nova.append(f'{variavel}="{valor}"')
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(nova) + ("\n" if nova else ""))
    os.replace(tmp, p)
    os.chmod(p, 0o600)


def site(provedor: str) -> Optional[str]:
    """Site escolhido para provedores com mais de um endpoint oficial (ModelScope)."""
    sites = PROVEDORES[provedor].get("sites")
    if not sites:
        return None
    with _lock:
        d = _ler()
    escolhido = d.get("sites", {}).get(provedor)
    return escolhido if escolhido in sites else next(iter(sites))


def endpoint(provedor: str) -> dict:
    """URL e painel efetivos. Só endereços do catálogo: a chave nunca é enviada
    para um endereço digitado pelo usuário."""
    info = PROVEDORES[provedor]
    s = site(provedor)
    return info["sites"][s] if s else {"url": info.get("url"), "painel": info.get("painel")}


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
    return os.getenv(info.get("env", ""), "").strip() or None


def origem_chave(provedor: str) -> Optional[str]:
    """"shell" (variável definida antes de iniciar), "env" (arquivo .env) ou None."""
    info = PROVEDORES[provedor]
    if info.get("local") or not chave(provedor):
        return None
    return "shell" if info["env"] in _do_shell else "env"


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


def atualizar(tarefas: Optional[dict] = None, chaves: Optional[dict] = None,
              sites: Optional[dict] = None) -> None:
    """`tarefas`: {tarefa: cadeia}. `chaves`: {provedor: "chave" | "" | None};
    vazio ou None remove a chave gravada."""
    with _lock:
        d = _ler()
        for t, cad in (tarefas or {}).items():
            if t not in TAREFAS:
                raise ErroConfig(f"Tarefa desconhecida: {t}")
            d.setdefault("tarefas", {})[t] = _validar_cadeia(t, cad)
        for p in (chaves or {}):
            if p not in PROVEDORES or PROVEDORES[p].get("local"):
                raise ErroConfig(f"Provedor sem chave: {p!r}")
            if PROVEDORES[p]["env"] in _do_shell:
                raise ErroConfig(f"{PROVEDORES[p]['env']} está definida no ambiente do servidor; "
                                 "altere-a lá (o .env não a substituiria).")
        for p, sv in (sites or {}).items():
            if sv not in (PROVEDORES.get(p, {}).get("sites") or {}):
                raise ErroConfig(f"Site inválido para {p!r}: {sv!r}")
            d.setdefault("sites", {})[p] = sv
        if tarefas or sites:
            _gravar(d)
        for p, k in (chaves or {}).items():
            k = (k or "").strip()
            var = PROVEDORES[p]["env"]
            _gravar_env(var, k or None)
            if k:
                os.environ[var] = k          # vale na hora, sem reiniciar
            else:
                os.environ.pop(var, None)


def publico() -> dict:
    """Configuração para a interface (sem as chaves)."""
    return {
        "tarefas": {t: {"nome": nome, "cadeia": cadeia(t)} for t, nome in TAREFAS.items()},
        "provedores": {
            p: {"nome": i["nome"], "local": bool(i.get("local")), "gratuito": i["gratuito"],
                "tem_chave": bool(chave(p)) if not i.get("local") else None,
                "origem_chave": origem_chave(p), "env": i.get("env"),
                "painel": endpoint(p)["painel"], "nota": i.get("nota"),
                "site": site(p),
                "sites": {k: v["nome"] for k, v in (i.get("sites") or {}).items()} or None,
                "modelos": i["modelos"] if not i.get("local")
                else {t: modelo_local_padrao(t) for t in TAREFAS}}
            for p, i in PROVEDORES.items()},
        "ordem_gratuita": {t: cadeia_gratuita(t) for t in TAREFAS},
        "caminho": str(_caminho()),
        "caminho_env": str(caminho_env()),
    }
