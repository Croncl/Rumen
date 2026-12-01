"""
Rumen — app/llm.py
───────────────────────────────────────────────────────────────
Cliente mínimo do Ollama (sem dependências extras) + cache em SQLite.

Configuração por variáveis de ambiente:
  OLLAMA_URL              http://localhost:11434
  RUMEN_MODELO_TEXTO     qwen3.5:4b            (enriquecimento por chunk)
  RUMEN_MODELO_RESUMO    qwen3.5:9b-mtp-q8_0   (resumos de seção/capítulo/documento)
  RUMEN_MODELO_VISAO     gemma4:12b            (descrição de figuras)
  RUMEN_MODELO_EMBED     bge-m3:latest         (embeddings)
  RUMEN_CACHE            ~/.cache/rumen/llm.sqlite
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
MODELO_TEXTO = os.getenv("RUMEN_MODELO_TEXTO", "qwen3.5:4b")
MODELO_RESUMO = os.getenv("RUMEN_MODELO_RESUMO", "qwen3.5:9b-mtp-q8_0")
MODELO_VISAO = os.getenv("RUMEN_MODELO_VISAO", "gemma4:12b")
MODELO_EMBED = os.getenv("RUMEN_MODELO_EMBED", "bge-m3:latest")
TIMEOUT = int(os.getenv("RUMEN_LLM_TIMEOUT", "900"))


class ErroLLM(RuntimeError):
    pass


# ══════════════════════════════════════════════════════════════
# Cache (chave = hash de modelo + versão do prompt + entrada)
# ══════════════════════════════════════════════════════════════

class Cache:
    def __init__(self, caminho: Optional[str] = None):
        caminho = caminho or os.getenv(
            "RUMEN_CACHE", str(Path.home() / ".cache" / "rumen" / "llm.sqlite"))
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


# ══════════════════════════════════════════════════════════════
# APIs externas (compatíveis com OpenAI) e fallback por tarefa
# ══════════════════════════════════════════════════════════════

TIMEOUT_EXTERNO = int(os.getenv("RUMEN_TIMEOUT_EXTERNO", "120"))

# provedor → instante até o qual fica em pausa (após HTTP 429 / cota esgotada)
_pausa: dict = {}
_pausa_lock = threading.Lock()


# ── Observação: quem respondeu cada chamada (para o progresso dos jobs) ──
_obs = threading.local()


class observar:
    """`with llm.observar(fn):` → fn(evento) a cada chamada de `gerar_json` nesta
    thread. Evento: {tarefa, provedor, modelo, posicao (0 = primeiro da ordem),
    cache, falhas: [{provedor, modelo, motivo}]}; provedor None se todos falharam."""

    def __init__(self, fn):
        self.fn = fn

    def __enter__(self):
        self.anterior = getattr(_obs, "fn", None)
        _obs.fn = self.fn
        return self

    def __exit__(self, *exc):
        _obs.fn = self.anterior


def _notificar(**evento) -> None:
    fn = getattr(_obs, "fn", None)
    if fn:
        try:
            fn(evento)
        except Exception:   # noqa: BLE001 — observar nunca pode quebrar a chamada
            pass


def _motivo(erro: Exception) -> str:
    if isinstance(erro, ErroCota):
        return "limite de uso atingido (429)"
    if isinstance(erro, ErroConta):
        return {401: "chave inválida (401)", 402: "sem crédito ou assinatura (402)",
                403: "acesso negado (403)"}[erro.codigo]
    t = str(erro)
    if "indisponível" in t:
        return "fora do ar"
    if "JSON" in t or "sem os campos" in t:
        return "resposta em formato inválido"
    m = re.search(r"HTTP (\d{3})", t)
    return f"erro HTTP {m.group(1)}" if m else t[:120]


# (provedor, modelo) → nível de response_format aceito (ver chat_json_externo)
_nivel_formato: dict = {}


class ErroConta(ErroLLM):
    """Chave inválida (401), sem crédito/assinatura (402) ou sem permissão (403)."""

    def __init__(self, msg: str, codigo: int):
        super().__init__(msg)
        self.codigo = codigo


class ErroCota(ErroLLM):
    def __init__(self, msg: str, espera: float):
        super().__init__(msg)
        self.espera = espera


def _post_openai(provedor: str, corpo: dict, timeout: int = TIMEOUT_EXTERNO) -> dict:
    from app import config
    info = config.PROVEDORES[provedor]
    chave = config.chave(provedor)
    if not chave:
        raise ErroLLM(f"{info['nome']}: chave de API não configurada ({info['env']}).")
    req = urllib.request.Request(
        f"{config.endpoint(provedor)['url']}/chat/completions", data=json.dumps(corpo).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {chave}",
                 "User-Agent": "Rumen/2.0", "X-Title": "Rumen"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        detalhe = e.read().decode("utf-8", "replace")[:300]
        if e.code == 429:
            try:
                espera = float(e.headers.get("Retry-After") or 60)
            except ValueError:
                espera = 60.0
            raise ErroCota(f"{info['nome']}: limite de uso atingido (HTTP 429). {detalhe}",
                           espera) from e
        if e.code in (401, 402, 403):
            # problema da conta (chave, crédito, permissão): não adianta insistir no job
            raise ErroConta(f"{info['nome']} → HTTP {e.code}: {detalhe}", e.code) from e
        raise ErroLLM(f"{info['nome']} → HTTP {e.code}: {detalhe}") from e
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise ErroLLM(f"{info['nome']} indisponível: {e}") from e


def _extrair_json(texto: str) -> dict:
    """Aceita o JSON puro ou cercado de texto/```json (modelos externos nem
    sempre respeitam o modo JSON)."""
    texto = (texto or "").strip()
    inicio = texto.find("{")
    if inicio < 0:
        raise json.JSONDecodeError("nenhum objeto JSON", texto, 0)
    obj, _ = json.JSONDecoder().raw_decode(texto[inicio:])
    if not isinstance(obj, dict):
        raise json.JSONDecodeError("não é um objeto", texto, inicio)
    return obj


def chat_json_externo(provedor: str, modelo: str, prompt: str, schema: dict,
                      imagens: Optional[list] = None, max_tokens: int = 500) -> dict:
    """Mesmo contrato de `chat_json`, numa API compatível com OpenAI."""
    instrucao = ("\n\nResponda somente com um objeto JSON válido, sem texto fora dele, "
                 f"seguindo este JSON Schema:\n{json.dumps(schema, ensure_ascii=False)}")
    conteudo = prompt + instrucao
    if imagens:
        from app import config
        como_texto = config.PROVEDORES[provedor].get("imagem_como_texto")
        conteudo = [{"type": "text", "text": conteudo}] + [
            {"type": "image_url",
             "image_url": url if como_texto else {"url": url}}
            for url in (f"data:image/png;base64,{b64}" for b64 in imagens)]
    corpo = {
        "model": modelo, "temperature": 0,
        "messages": [{"role": "user", "content": conteudo}],
        # modelos com raciocínio gastam tokens antes da resposta
        "max_tokens": max(2048, max_tokens * 4),
    }
    # Do mais restrito ao mais simples: schema estrito → "é JSON" → sem
    # response_format (só a instrução no prompt + validação). O nível que o
    # provedor/modelo recusou (HTTP 400/422) fica lembrado nesta execução.
    formatos = [{"type": "json_schema", "json_schema": {
                    "name": "resposta", "schema": schema, "strict": False}},
                {"type": "json_object"}, None]
    inicial = nivel = _nivel_formato.get((provedor, modelo), 0)
    while True:
        if formatos[nivel]:
            corpo["response_format"] = formatos[nivel]
        else:
            corpo.pop("response_format", None)
        try:
            r = _post_openai(provedor, corpo)
            break
        except ErroLLM as e:
            recusado = "HTTP 400" in str(e) or "HTTP 422" in str(e)
            if not recusado or nivel == len(formatos) - 1:
                raise   # 400 em todos os níveis: o problema não era o formato
            nivel += 1
    if nivel != inicial:   # só lembra o nível que de fato funcionou
        _nivel_formato[(provedor, modelo)] = nivel
    try:
        texto = r["choices"][0]["message"].get("content") or ""
    except (KeyError, IndexError, TypeError) as e:
        raise ErroLLM(f"{provedor}/{modelo}: resposta inesperada: {str(r)[:200]}") from e
    try:
        obj = _extrair_json(texto)
    except json.JSONDecodeError as e:
        raise ErroLLM(f"{provedor}/{modelo} não retornou JSON válido: {e}") from e
    faltando = [k for k in schema.get("required", []) if k not in obj]
    if faltando:
        raise ErroLLM(f"{provedor}/{modelo}: JSON sem os campos {faltando}")
    return obj


def _achatar(v) -> list:
    if isinstance(v, (list, tuple)):
        return [x for i in v for x in _achatar(i)]
    if isinstance(v, dict):
        return [x for i in v.values() for x in _achatar(i)]
    return [] if v is None else [v]


def conformar(obj: dict, schema: dict) -> dict:
    """
    Ajusta a resposta aos tipos do schema, sem confiar no modelo: listas
    aninhadas são achatadas (["a", ["b"]] → ["a", "b"]), números viram texto,
    lista onde se espera texto vira texto, e valores fora do `enum` são
    descartados (o chamador usa o padrão). Campos fora do schema são mantidos.
    """
    saida = dict(obj)
    for campo, regra in (schema.get("properties") or {}).items():
        if campo not in saida:
            continue
        v, tipo = saida[campo], regra.get("type")
        if tipo == "string":
            v = " ".join(str(x).strip() for x in _achatar(v) if str(x).strip())
            if "enum" in regra and v not in regra["enum"]:
                del saida[campo]
                continue
        elif tipo == "array":
            item = (regra.get("items") or {}).get("type")
            itens = _achatar(v)
            if item == "string":
                itens = [str(x).strip() for x in itens if str(x).strip()]
            elif item == "integer":
                itens = [int(x) for x in itens
                         if isinstance(x, (int, float)) or str(x).strip().isdigit()]
            v = itens
        elif tipo == "boolean":
            v = v if isinstance(v, bool) else str(v).strip().lower() in ("true", "1", "sim", "yes")
        saida[campo] = v
    return saida


def _id(item: dict) -> str:
    # o Ollama usa só o nome do modelo: mantém as chaves de cache antigas válidas
    return item["modelo"] if item["provedor"] == "ollama" else f"{item['provedor']}:{item['modelo']}"


def gerar_json(tarefa: str, prompt: str, schema: dict, imagens: Optional[list] = None,
               max_tokens: int = 500, cache_chave: tuple = (), cache_extra: tuple = (),
               modelo: Optional[str] = None) -> tuple:
    """
    Chama a cadeia de provedores da tarefa (app.config) até um responder.
    Devolve (resposta, "provedor:modelo"). Com `cache_chave`, o resultado é
    guardado por provedor+modelo e consultado antes de qualquer chamada.
    `modelo` força um único modelo do Ollama (compatibilidade).
    """
    from app import config
    cad = [{"provedor": "ollama", "modelo": modelo}] if modelo else config.cadeia(tarefa)
    c = cache() if cache_chave else None
    chaves = {}
    if c:
        for n, item in enumerate(cad):
            k = Cache.chave(*cache_chave, _id(item), prompt, *cache_extra)
            chaves[_id(item)] = k
            r = c.get(k)
            if r is not None:
                _notificar(tarefa=tarefa, provedor=item["provedor"], modelo=item["modelo"],
                           posicao=n, cache=True, falhas=[])
                return conformar(r, schema), _id(item)

    erros, falhas = [], []
    for n, item in enumerate(cad):
        p, ident = item["provedor"], _id(item)
        if not config.utilizavel(p):
            continue
        with _pausa_lock:
            ate = _pausa.get(p, 0)
        if ate > time.time():
            erros.append(f"{ident}: em pausa por limite de uso ({int(ate - time.time())} s)")
            falhas.append({"provedor": p, "modelo": item["modelo"],
                           "motivo": f"em pausa por limite de uso ({int(ate - time.time())} s)"})
            continue
        try:
            if p == "ollama":
                r = chat_json(item["modelo"], prompt, schema, imagens=imagens,
                              max_tokens=max_tokens)
            else:
                r = chat_json_externo(p, item["modelo"], prompt, schema, imagens=imagens,
                                      max_tokens=max_tokens)
        except (ErroCota, ErroConta) as e:
            espera = e.espera if isinstance(e, ErroCota) else 3600
            with _pausa_lock:
                _pausa[p] = time.time() + min(espera, 3600)
            erros.append(str(e))
            falhas.append({"provedor": p, "modelo": item["modelo"], "motivo": _motivo(e)})
            continue
        except ErroLLM as e:
            erros.append(str(e))
            falhas.append({"provedor": p, "modelo": item["modelo"], "motivo": _motivo(e)})
            continue
        r = conformar(r, schema)
        if c:
            c.set(chaves[ident], r)
        _notificar(tarefa=tarefa, provedor=p, modelo=item["modelo"], posicao=n,
                   cache=False, falhas=falhas)
        return r, ident
    _notificar(tarefa=tarefa, provedor=None, modelo=None, posicao=None, cache=False,
               falhas=falhas)
    if not erros:
        raise ErroLLM(f"Nenhum provedor utilizável para '{tarefa}': configure uma chave "
                      "de API ou inclua o Ollama na ordem.")
    raise ErroLLM(f"Todos os provedores falharam em '{tarefa}': " + " | ".join(erros))


def verificar_tarefas(*tarefas: str, embeddings: bool = False) -> None:
    """Falha cedo se alguma tarefa não tiver nenhum provedor utilizável.
    Modelos do Ollama são conferidos de uma vez (instalados e servidor no ar)."""
    from app import config
    cadeias = {t: config.cadeia(t) for t in tarefas}
    locais = {i["modelo"] for cad in cadeias.values() for i in cad if i["provedor"] == "ollama"}
    if embeddings:
        locais.add(MODELO_EMBED)
    erro_local = None
    if locais:
        try:
            verificar_modelos(*locais)
        except ErroLLM as e:
            erro_local = e
    if embeddings and erro_local:
        raise ErroLLM(f"Embeddings rodam no Ollama: {erro_local}")
    for t, cad in cadeias.items():
        if not any((i["provedor"] == "ollama" and not erro_local)
                   or (i["provedor"] != "ollama" and config.utilizavel(i["provedor"]))
                   for i in cad):
            motivo = f" ({erro_local})" if erro_local else ""
            raise ErroLLM(f"'{config.TAREFAS[t]}' não tem provedor utilizável{motivo}. "
                          "Confira a aba Configurações.")


def liberar(provedor: str) -> None:
    """Tira o provedor da pausa (após corrigir chave/site ou um teste bem-sucedido)."""
    with _pausa_lock:
        _pausa.pop(provedor, None)


def testar(provedor: str, modelo: str) -> dict:
    """Chamada mínima para conferir chave e modelo."""
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    prompt = 'Responda com {"ok": true}.'
    t0 = time.time()
    if provedor == "ollama":
        chat_json(modelo, prompt, schema, max_tokens=20)
    else:
        chat_json_externo(provedor, modelo, prompt, schema, max_tokens=20)
    liberar(provedor)
    return {"ok": True, "segundos": round(time.time() - t0, 2)}


# ══════════════════════════════════════════════════════════════
# Modelos instalados no Ollama, por capacidade
# ══════════════════════════════════════════════════════════════

_capacidades: dict = {}   # (nome, digest) → lista de capacidades (não muda para o mesmo digest)


def modelos_ollama() -> list:
    """[{nome, tamanho, familia, capacidades}] dos modelos instalados. As
    capacidades ("completion", "vision", "embedding"...) vêm de /api/show
    (Ollama ≥ 0.6); em versões antigas ficam None."""
    req = urllib.request.Request(f"{OLLAMA_URL}/api/tags")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            tags = json.load(r).get("models", [])
    except Exception as e:
        raise ErroLLM(f"Ollama indisponível em {OLLAMA_URL}: {e}") from e
    saida = []
    for m in tags:
        k = (m["name"], m.get("digest"))
        if k not in _capacidades:
            try:
                _capacidades[k] = _post("/api/show", {"model": m["name"]}, timeout=10).get("capabilities")
            except ErroLLM:
                _capacidades[k] = None
        det = m.get("details") or {}
        saida.append({"nome": m["name"], "tamanho": det.get("parameter_size"),
                      "familia": det.get("family"), "capacidades": _capacidades[k]})
    return sorted(saida, key=lambda x: x["nome"])


def modelos_por_tarefa(modelos: list) -> dict:
    """Quais modelos servem para cada tarefa: texto → "completion",
    figuras → "vision", embeddings → "embedding". Sem capacidades
    (Ollama antigo), o modelo entra em todas as listas."""
    def tem(m, cap):
        return m["capacidades"] is None or cap in m["capacidades"]
    texto = [m["nome"] for m in modelos if tem(m, "completion")]
    return {"texto": texto, "resumo": texto, "resposta": texto,
            "visao": [m["nome"] for m in modelos if tem(m, "vision")],
            "embedding": [m["nome"] for m in modelos if tem(m, "embedding")]}
