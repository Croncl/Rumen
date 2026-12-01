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


def test_chaves_vao_para_o_env_e_nao_vazam(monkeypatch):
    env = config.caminho_env()
    env.write_text("# meu .env\nOUTRA_COISA=1\nGROQ_API_KEY=antiga\n")
    config.atualizar(chaves={"groq": "gsk-segredo-123"})

    # gravada no .env (só o dono lê), preservando o resto do arquivo
    assert stat.S_IMODE(os.stat(env).st_mode) == 0o600
    texto = env.read_text()
    assert "# meu .env" in texto and "OUTRA_COISA=1" in texto
    assert texto.count("GROQ_API_KEY") == 1 and 'GROQ_API_KEY="gsk-segredo-123"' in texto
    assert not config._caminho().exists()          # nada de chave no config.json
    # vale na hora, sem reiniciar
    assert config.chave("groq") == "gsk-segredo-123"

    # a API só diz que existe e de onde veio
    pub = config.publico()
    assert "gsk-segredo-123" not in json.dumps(pub)
    assert pub["provedores"]["groq"]["tem_chave"] is True
    assert pub["provedores"]["groq"]["origem_chave"] == "env"

    # vazio remove do .env e do processo
    config.atualizar(chaves={"groq": ""})
    assert "GROQ_API_KEY" not in env.read_text() and config.chave("groq") is None
    assert "OUTRA_COISA=1" in env.read_text()

    with pytest.raises(config.ErroConfig, match="inválidos"):
        config.atualizar(chaves={"groq": 'abc"\nX=1'})


def test_env_e_carregado_sem_sobrescrever_o_shell(monkeypatch):
    config.caminho_env().write_text('GEMINI_API_KEY="do-arquivo"\nGROQ_API_KEY="do-arquivo"\n')
    monkeypatch.setenv("GROQ_API_KEY", "do-shell")
    config.carregar_env()
    assert config.chave("gemini") == "do-arquivo" and config.origem_chave("gemini") == "env"
    assert config.chave("groq") == "do-shell" and config.origem_chave("groq") == "shell"
    # a do shell não pode ser trocada pela interface (o .env não a substituiria)
    with pytest.raises(config.ErroConfig, match="ambiente do servidor"):
        config.atualizar(chaves={"groq": "nova"})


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
    assert corpo["response_format"]["type"] == "json_schema"
    assert corpo["response_format"]["json_schema"]["schema"] == SCHEMA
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


def test_modelos_do_ollama_por_tarefa(monkeypatch):
    modelos = [
        {"nome": "bge-m3:latest", "tamanho": "567M", "familia": "bert", "capacidades": ["embedding"]},
        {"nome": "phi3:mini", "tamanho": "3.8B", "familia": "phi3", "capacidades": ["completion"]},
        {"nome": "gemma4:12b", "tamanho": "12B", "familia": "gemma4",
         "capacidades": ["completion", "vision", "tools"]},
    ]
    t = llm.modelos_por_tarefa(modelos)
    assert t["texto"] == t["resumo"] == t["resposta"] == ["phi3:mini", "gemma4:12b"]
    assert t["visao"] == ["gemma4:12b"]
    assert t["embedding"] == ["bge-m3:latest"]
    # Ollama antigo (sem capacidades): o modelo entra em todas as listas
    antigo = [{"nome": "x", "tamanho": None, "familia": None, "capacidades": None}]
    assert all(v == ["x"] for v in llm.modelos_por_tarefa(antigo).values())

    monkeypatch.setattr(llm, "modelos_ollama", lambda: modelos)
    r = TestClient(app).get("/llm/modelos").json()
    assert r["online"] and r["por_tarefa"]["visao"] == ["gemma4:12b"]

    def offline():
        raise llm.ErroLLM("Ollama indisponível")
    monkeypatch.setattr(llm, "modelos_ollama", offline)
    r = TestClient(app).get("/llm/modelos")
    assert r.status_code == 503 and r.json()["online"] is False


def test_cors_fechado_por_padrao():
    r = TestClient(app).options("/config", headers={
        "Origin": "https://site-qualquer.example", "Access-Control-Request-Method": "PUT"})
    assert "access-control-allow-origin" not in r.headers


def test_recua_para_json_object_quando_o_schema_e_recusado(chamadas, monkeypatch):
    monkeypatch.setattr(llm, "_nivel_formato", {})
    enviados = []

    def post_openai(provedor, corpo, timeout=0):
        enviados.append(corpo["response_format"]["type"])
        if corpo["response_format"]["type"] == "json_schema":
            raise llm.ErroLLM("OpenRouter → HTTP 400: response_format not supported")
        return {"choices": [{"message": {"content": '{"resumo": "ok"}'}}]}

    monkeypatch.setattr(llm, "_post_openai", post_openai)
    config.atualizar(chaves={"openrouter": "k"})
    assert llm.chat_json_externo("openrouter", "m", "p", SCHEMA) == {"resumo": "ok"}
    assert llm.chat_json_externo("openrouter", "m", "p", SCHEMA) == {"resumo": "ok"}
    # a recusa fica lembrada: a segunda chamada já vai direto em json_object
    assert enviados == ["json_schema", "json_object", "json_object"]


def test_conformar_respostas_fora_do_formato():
    from app.enriquecer import SCHEMA_CHUNK
    from app.rag import SCHEMA_RESPOSTA
    # o caso real (Groq, gpt-oss): "perguntas" como lista de listas
    r = llm.conformar({"resumo": ["Parte 1.", "Parte 2."], "palavras_chave": ["a", ["b", 3]],
                       "perguntas": [["O que é X?"], ["Como Y?", " "]],
                       "qualidade": "excelente", "extra": 1}, SCHEMA_CHUNK)
    assert r == {"resumo": "Parte 1. Parte 2.", "palavras_chave": ["a", "b", "3"],
                 "perguntas": ["O que é X?", "Como Y?"], "extra": 1}   # enum inválido: descartado
    r = llm.conformar({"resposta": "x", "citacoes": ["1", 2, [3], "dois"], "suficiente": "true"},
                      SCHEMA_RESPOSTA)
    assert r["citacoes"] == [1, 2, 3] and r["suficiente"] is True


def test_enriquecimento_sobrevive_a_resposta_torta(chamadas):
    from app import enriquecer as enr
    registro, respostas = chamadas
    config.atualizar(tarefas={"texto": _cadeia("groq")}, chaves={"groq": "k"})
    respostas["groq"] = json.dumps({"resumo": "R", "palavras_chave": [["k1"], "k2"],
                                    "perguntas": [["P1?"], ["P2?"]], "qualidade": ["boa"]})
    chunks = [{"texto": "algum texto", "secao": ["S"]}]
    enr.enriquecer_chunks(chunks, "Doc")
    e = chunks[0]["enriquecimento"]
    assert e["perguntas"] == ["P1?", "P2?"] and e["palavras_chave"] == ["k1", "k2"]
    assert e["qualidade"] == "boa" and e["modelo"] == "groq:m-groq"


def test_progresso_mostra_onde_a_ia_esta_rodando(chamadas):
    from app.jobs import UsoIA
    _, respostas = chamadas
    config.atualizar(tarefas={"texto": _cadeia("groq", "ollama")}, chaves={"groq": "k"})
    respostas["groq"] = '{"resumo": "remoto"}'
    respostas["ollama"] = {"resumo": "local"}
    ia = UsoIA()
    with llm.observar(ia.registrar):
        llm.gerar_json("texto", "p1", SCHEMA, cache_chave=("t",))
        r = ia.resumo()
        assert r["atual"]["provedor"] == "groq" and not r["atual"]["local"]
        assert not r["atual"]["fallback"] and r["fallbacks"] == []

        respostas["groq"] = llm.ErroCota("Groq: limite", espera=30)
        llm.gerar_json("texto", "p2", SCHEMA)
        r = ia.resumo()
        assert r["atual"] == {**r["atual"], "provedor": "ollama", "local": True, "fallback": True}
        assert r["fallbacks"][-1]["falhas"] == [
            {"provedor": "groq", "modelo": "m-groq", "motivo": "limite de uso atingido (429)"}]
        assert r["fallbacks"][-1]["provedor"] == "ollama"

        llm.gerar_json("texto", "p1", SCHEMA, cache_chave=("t",))      # do cache
    uso = {u["provedor"]: u for u in ia.resumo()["uso"]}
    assert uso["groq"]["chamadas"] == 1 and uso["groq"]["cache"] == 1
    assert uso["ollama"]["chamadas"] == 1 and uso["ollama"]["local"]
    # fora do `with`, nada é registrado
    llm.gerar_json("texto", "p3", SCHEMA)
    assert sum(u["chamadas"] for u in ia.resumo()["uso"]) == 2


def test_mistral_recebe_imagem_como_texto(chamadas):
    registro, respostas = chamadas
    config.atualizar(chaves={"mistral": "k"})
    respostas["mistral"] = '{"resumo": "ok"}'
    llm.chat_json_externo("mistral", "mistral-small-latest", "descreva", SCHEMA, imagens=["QUJD"])
    parte = registro[0][1]["messages"][0]["content"][1]
    assert parte == {"type": "image_url", "image_url": "data:image/png;base64,QUJD"}
    assert config.PROVEDORES["mistral"]["url"] == "https://api.mistral.ai/v1"
    assert [i["provedor"] for i in config.cadeia_gratuita("visao")] == \
        ["gemini", "mistral", "modelscope", "ollama"]


def test_recua_ate_sem_response_format(chamadas, monkeypatch):
    """Provedor que recusa qualquer response_format (ex.: alguns modelos do ModelScope)."""
    monkeypatch.setattr(llm, "_nivel_formato", {})
    enviados = []

    def post_openai(provedor, corpo, timeout=0):
        rf = corpo.get("response_format")
        enviados.append(rf["type"] if rf else None)
        if rf:
            raise llm.ErroLLM("ModelScope → HTTP 400: response_format is not supported")
        return {"choices": [{"message": {"content": 'Aqui está: {"resumo": "ok"}'}}]}

    monkeypatch.setattr(llm, "_post_openai", post_openai)
    config.atualizar(chaves={"modelscope": "k"})
    assert llm.chat_json_externo("modelscope", "Qwen/X", "p", SCHEMA) == {"resumo": "ok"}
    assert llm.chat_json_externo("modelscope", "Qwen/X", "p", SCHEMA) == {"resumo": "ok"}
    assert enviados == ["json_schema", "json_object", None, None]


def test_erro_que_nao_e_de_formato_nao_rebaixa(chamadas, monkeypatch):
    monkeypatch.setattr(llm, "_nivel_formato", {})

    def post_openai(provedor, corpo, timeout=0):
        raise llm.ErroLLM("ModelScope → HTTP 401: token inválido")

    monkeypatch.setattr(llm, "_post_openai", post_openai)
    config.atualizar(chaves={"modelscope": "k"})
    with pytest.raises(llm.ErroLLM, match="401"):
        llm.chat_json_externo("modelscope", "Qwen/X", "p", SCHEMA)
    assert llm._nivel_formato == {}


def test_modelscope_usa_o_site_da_conta():
    assert config.endpoint("modelscope")["url"] == "https://api-inference.modelscope.ai/v1"
    config.atualizar(sites={"modelscope": "cn"})
    assert config.endpoint("modelscope")["url"] == "https://api-inference.modelscope.cn/v1"
    assert config.publico()["provedores"]["modelscope"]["site"] == "cn"
    assert config.publico()["provedores"]["modelscope"]["painel"].startswith("https://modelscope.cn")
    # só os endereços oficiais: nada de mandar a chave para um endereço qualquer
    for invalido in ("https://evil.example/v1", "br"):
        with pytest.raises(config.ErroConfig):
            config.atualizar(sites={"modelscope": invalido})
    with pytest.raises(config.ErroConfig):
        config.atualizar(sites={"groq": "ai"})
    assert config.endpoint("groq")["url"] == "https://api.groq.com/openai/v1"


def test_erro_de_conta_pausa_o_provedor_ate_corrigir(chamadas, monkeypatch):
    from app.jobs import UsoIA
    registro, respostas = chamadas
    config.atualizar(tarefas={"texto": _cadeia("mistral", "ollama")}, chaves={"mistral": "k"})
    respostas["mistral"] = llm.ErroConta("Mistral → HTTP 402: You need a subscription", 402)
    respostas["ollama"] = {"resumo": "local"}
    ia = UsoIA()
    with llm.observar(ia.registrar):
        llm.gerar_json("texto", "p1", SCHEMA)
        llm.gerar_json("texto", "p2", SCHEMA)
    # a Mistral foi tentada uma vez só; depois ficou em pausa
    assert [p for p, *_ in registro] == ["mistral", "ollama", "ollama"]
    assert ia.resumo()["fallbacks"][0]["falhas"][0]["motivo"] == "sem crédito ou assinatura (402)"
    assert "em pausa" in ia.resumo()["fallbacks"][-1]["falhas"][0]["motivo"]
    # chave nova pela API: sai da pausa
    TestClient(app).put("/config", json={"chaves": {"mistral": "nova"}})
    assert "mistral" not in llm._pausa


def test_400_que_nao_e_de_formato_nao_fica_registrado(chamadas, monkeypatch):
    """Ex.: ModelScope "Model id ... has no provider supported" (HTTP 400 em qualquer formato)."""
    monkeypatch.setattr(llm, "_nivel_formato", {})

    def post_openai(provedor, corpo, timeout=0):
        raise llm.ErroLLM("ModelScope → HTTP 400: Model id : X , has no provider supported")

    monkeypatch.setattr(llm, "_post_openai", post_openai)
    config.atualizar(chaves={"modelscope": "k"})
    with pytest.raises(llm.ErroLLM, match="no provider"):
        llm.chat_json_externo("modelscope", "X", "p", SCHEMA)
    assert llm._nivel_formato == {}


def test_enriquecimento_pula_trechos_sem_conteudo(chamadas):
    from app import enriquecer as enr
    from app.jobs import UsoIA
    from tests.test_limpeza import REFS_ABNT
    registro, respostas = chamadas
    respostas["ollama"] = {"resumo": "R", "palavras_chave": [], "perguntas": [], "qualidade": "boa"}
    chunks = [{"texto": "Texto normal do capítulo.", "secao": ["S"], "tipo": "texto"},
              {"texto": REFS_ABNT, "secao": ["Referências"], "tipo": "texto"}]
    ia = UsoIA()
    with llm.observar(ia.registrar):
        enr.enriquecer_chunks(chunks, "Doc")
    assert len(registro) == 1                                   # só o trecho normal foi ao LLM
    assert chunks[1]["enriquecimento"]["qualidade"] == "sem_conteudo"
    assert chunks[1]["enriquecimento"]["pulado"] == "referências"
    assert ia.resumo()["pulados"] == {"referências": 1}
