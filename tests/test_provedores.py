import json
import os
import stat

import pytest
from fastapi.testclient import TestClient

from app import config, llm
from app.main import app

SCHEMA = {"type": "object", "properties": {"resumo": {"type": "string"}}, "required": ["resumo"]}


@pytest.fixture
def chamadas(monkeypatch):
    """Provedores falsos: cada um responde conforme `respostas[provedor]`."""
    registro = []
    respostas = {}

    def post_openai(provedor, corpo, timeout=0):
        registro.append((provedor, corpo))
        r = respostas[provedor]
        if isinstance(r, Exception):
            raise r
        return {"choices": [{"message": {"content": r}}]}

    def chat_json(modelo, prompt, schema, imagens=None, **kw):
        registro.append(("ollama", modelo))
        r = respostas["ollama"]
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(llm, "_post_openai", post_openai)
    monkeypatch.setattr(llm, "chat_json", chat_json)
    monkeypatch.setattr(llm, "_cache", llm.Cache(":memory:"))
    monkeypatch.setattr(llm, "_pausa", {})
    return registro, respostas


def _cadeia(*provedores):
    return [{"provedor": p, "modelo": f"m-{p}"} for p in provedores]


def test_padrao_e_so_local():
    assert config.cadeia("texto") == [{"provedor": "ollama", "modelo": llm.MODELO_TEXTO}]
    assert not config.utilizavel("groq")


def test_chaves_ficam_protegidas_e_nao_vazam(monkeypatch):
    config.atualizar(chaves={"groq": "gsk-segredo-123"})
    caminho = config._caminho()
    assert stat.S_IMODE(os.stat(caminho).st_mode) == 0o600
    assert config.chave("groq") == "gsk-segredo-123"
    pub = config.publico()
    assert "gsk-segredo-123" not in json.dumps(pub)
    assert pub["provedores"]["groq"]["tem_chave"] is True
    assert pub["provedores"]["groq"]["origem_chave"] == "configuracao"
    # variável de ambiente tem precedência
    monkeypatch.setenv("GROQ_API_KEY", "do-ambiente")
    assert config.chave("groq") == "do-ambiente"
    assert config.origem_chave("groq") == "ambiente"
    # vazio remove a chave gravada
    monkeypatch.delenv("GROQ_API_KEY")
    config.atualizar(chaves={"groq": ""})
    assert config.chave("groq") is None


def test_validacao_da_configuracao():
    with pytest.raises(config.ErroConfig):
        config.atualizar(tarefas={"texto": []})
    with pytest.raises(config.ErroConfig):
        config.atualizar(tarefas={"texto": [{"provedor": "inexistente", "modelo": "x"}]})
    with pytest.raises(config.ErroConfig):
        config.atualizar(tarefas={"texto": [{"provedor": "groq", "modelo": " "}]})
    with pytest.raises(config.ErroConfig):
        config.atualizar(tarefas={"nada": _cadeia("ollama")})
    with pytest.raises(config.ErroConfig):
        config.atualizar(chaves={"ollama": "x"})


def test_fallback_pula_cota_json_invalido_e_sem_chave(chamadas):
    registro, respostas = chamadas
    config.atualizar(tarefas={"texto": _cadeia("deepseek", "groq", "gemini", "ollama")},
                     chaves={"groq": "k1", "gemini": "k2"})       # deepseek sem chave
    respostas["groq"] = llm.ErroCota("Groq: limite", espera=30)
    respostas["gemini"] = "desculpe, não consigo"
    respostas["ollama"] = {"resumo": "local"}

    r, usado = llm.gerar_json("texto", "prompt", SCHEMA)
    assert r == {"resumo": "local"} and usado == "m-ollama"
    assert [p for p, _ in registro] == ["groq", "gemini", "ollama"]

    # o Groq fica em pausa depois do 429: a próxima chamada nem tenta
    registro.clear()
    respostas["gemini"] = '```json\n{"resumo": "da nuvem"}\n```'
    r, usado = llm.gerar_json("texto", "outro prompt", SCHEMA)
    assert r == {"resumo": "da nuvem"} and usado == "gemini:m-gemini"
    assert [p for p, _ in registro] == ["gemini"]


def test_todos_falham(chamadas):
    _, respostas = chamadas
    config.atualizar(tarefas={"texto": _cadeia("groq", "ollama")}, chaves={"groq": "k"})
    respostas["groq"] = llm.ErroLLM("Groq → HTTP 500")
    respostas["ollama"] = llm.ErroLLM("Ollama indisponível")
    with pytest.raises(llm.ErroLLM, match="Todos os provedores falharam"):
        llm.gerar_json("texto", "p", SCHEMA)


def test_sem_provedor_utilizavel(chamadas):
    config.atualizar(tarefas={"texto": _cadeia("groq")})
    with pytest.raises(llm.ErroLLM, match="Nenhum provedor utilizável"):
        llm.gerar_json("texto", "p", SCHEMA)


def test_cache_por_provedor(chamadas):
    registro, respostas = chamadas
    config.atualizar(tarefas={"texto": _cadeia("groq", "ollama")}, chaves={"groq": "k"})
    respostas["groq"] = '{"resumo": "x"}'
    a = llm.gerar_json("texto", "p", SCHEMA, cache_chave=("chunk", "v1"))
    b = llm.gerar_json("texto", "p", SCHEMA, cache_chave=("chunk", "v1"))
    assert a == b and len(registro) == 1


def test_cache_do_ollama_mantem_formato_antigo(chamadas):
    registro, respostas = chamadas
    antiga = llm.Cache.chave("chunk", "v1", llm.MODELO_TEXTO, "p")
    llm.cache().set(antiga, {"resumo": "do cache antigo"})
    r, _ = llm.gerar_json("texto", "p", SCHEMA, cache_chave=("chunk", "v1"))
    assert r == {"resumo": "do cache antigo"} and registro == []


def test_requisicao_externa_com_imagem(chamadas):
    registro, respostas = chamadas
    config.atualizar(chaves={"gemini": "k"})
    respostas["gemini"] = '{"resumo": "ok"}'
    llm.chat_json_externo("gemini", "m", "descreva", SCHEMA, imagens=["QUJD"])
    corpo = registro[0][1]
    assert corpo["response_format"] == {"type": "json_object"}
    partes = corpo["messages"][0]["content"]
    assert partes[0]["type"] == "text" and "JSON Schema" in partes[0]["text"]
    assert partes[1]["image_url"]["url"] == "data:image/png;base64,QUJD"


def test_json_sem_campo_obrigatorio_e_erro(chamadas):
    _, respostas = chamadas
    config.atualizar(chaves={"groq": "k"})
    respostas["groq"] = '{"outra": 1}'
    with pytest.raises(llm.ErroLLM, match="sem os campos"):
        llm.chat_json_externo("groq", "m", "p", SCHEMA)


def test_verificar_tarefas(monkeypatch):
    def offline(*m):
        raise llm.ErroLLM("Ollama indisponível")
    monkeypatch.setattr(llm, "verificar_modelos", offline)
    with pytest.raises(llm.ErroLLM, match="não tem provedor utilizável"):
        llm.verificar_tarefas("texto")
    # com uma API externa configurada, o Ollama fora do ar não impede a tarefa...
    config.atualizar(tarefas={"texto": _cadeia("groq", "ollama")}, chaves={"groq": "k"})
    llm.verificar_tarefas("texto")
    # ...mas os embeddings dependem dele
    with pytest.raises(llm.ErroLLM, match="Embeddings"):
        llm.verificar_tarefas("texto", embeddings=True)


def test_api_config():
    c = TestClient(app)
    d = c.get("/config").json()
    assert set(d["tarefas"]) == {"texto", "resumo", "visao", "resposta"}
    assert d["ordem_gratuita"]["texto"][0]["provedor"] == "groq"
    assert d["ordem_gratuita"]["texto"][-1]["provedor"] == "ollama"

    r = c.put("/config", json={"chaves": {"openrouter": "sk-or-xyz"},
                               "tarefas": {"resposta": _cadeia("openrouter", "ollama")}})
    assert r.status_code == 200 and "sk-or-xyz" not in r.text
    assert r.json()["tarefas"]["resposta"]["cadeia"][0]["provedor"] == "openrouter"

    assert c.put("/config", json={"tarefas": {"texto": []}}).status_code == 422
    r = c.post("/config/testar", json={"provedor": "groq", "modelo": "x"}).json()
    assert r["ok"] is False and "chave" in r["erro"]
