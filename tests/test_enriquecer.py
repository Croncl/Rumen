import pytest

from app import enriquecer as enr
from app import llm


@pytest.fixture
def ollama_falso(monkeypatch):
    """Substitui o Ollama: registra chamadas e devolve respostas determinísticas."""
    chamadas = {"chat": [], "embed": 0}

    def chat_json(modelo, prompt, schema, imagens=None, **kw):
        chamadas["chat"].append((modelo, schema, bool(imagens)))
        props = schema["properties"]
        if "descricao" in props:
            return {"tipo": "diagrama", "descricao": "Diagrama de teste."}
        if "perguntas" in props:
            return {"resumo": f"Resumo {len(chamadas['chat'])}.", "palavras_chave": ["a", "b"],
                    "perguntas": ["O quê?"], "qualidade": "boa"}
        return {"resumo": "Resumo agregado.", "topicos": ["t1"]}

    def embed(modelo, textos):
        chamadas["embed"] += len(textos)
        return [[0.1, 0.2, 0.3] for _ in textos]

    monkeypatch.setattr(llm, "chat_json", chat_json)
    monkeypatch.setattr(llm, "embed", embed)
    monkeypatch.setattr(llm, "verificar_modelos", lambda *m: None)
    monkeypatch.setattr(llm, "_cache", llm.Cache(":memory:"))
    return chamadas


def test_pipeline_completo(pdf_com_secoes, ollama_falso):
    progresso = []
    d = enr.executar(str(pdf_com_secoes),
                     etapas=enr.Etapas(enriquecer=True, resumo=True, embeddings=True),
                     chunk_kwargs={"max_tokens": 300},
                     progresso=lambda e, f, t: progresso.append(e))
    chunks = d["chunks"]
    assert all(c["enriquecimento"]["resumo"] for c in chunks)
    assert all(c["embedding"] == [0.1, 0.2, 0.3] for c in chunks)
    # o texto original não é alterado pelo LLM
    assert not any("Resumo" in c["texto"] for c in chunks)
    caps = [c["titulo"] for c in d["resumo"]["capitulos"]]
    assert caps == ["1 Introducao", "2 Metodos", "3 Resultados"]
    assert d["resumo"]["documento"]["resumo"] == "Resumo agregado."
    assert d["pipeline"]["embedding"]["dimensao"] == 3
    assert {"extracao", "enriquecimento", "resumo", "embeddings"} <= set(progresso)


def test_cache_evita_chamadas_repetidas(pdf_com_secoes, ollama_falso):
    etapas = enr.Etapas(enriquecer=True, embeddings=True)
    enr.executar(str(pdf_com_secoes), etapas=etapas)
    n_chat, n_embed = len(ollama_falso["chat"]), ollama_falso["embed"]
    enr.executar(str(pdf_com_secoes), etapas=etapas)
    assert len(ollama_falso["chat"]) == n_chat
    assert ollama_falso["embed"] == n_embed


def test_resumo_implica_enriquecer():
    assert enr.Etapas(resumo=True).enriquecer


def test_disjuntor_aborta_apos_falhas(pdf_com_secoes, ollama_falso, monkeypatch):
    def falha(*a, **k):
        raise llm.ErroLLM("fora do ar")
    monkeypatch.setattr(llm, "chat_json", falha)
    with pytest.raises(llm.ErroLLM, match="falhas seguidas"):
        enr.executar(str(pdf_com_secoes), etapas=enr.Etapas(enriquecer=True),
                     chunk_kwargs={"max_tokens": 100})


def test_figuras_descritas_viram_chunks(tmp_path, ollama_falso):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 60), "Texto da pagina com um diagrama abaixo.", fontsize=11)
    for i in range(12):  # desenho vetorial com vários elementos
        page.draw_rect(fitz.Rect(60 + i * 30, 200, 91 + i * 30, 400), color=(0, 0, 1))
    caminho = tmp_path / "fig.pdf"
    doc.save(caminho)
    d = enr.executar(str(caminho), etapas=enr.Etapas(descrever_figuras=True))
    figs = [c for c in d["chunks"] if c["tipo"] == "figura"]
    assert len(figs) == 1 and "Diagrama de teste." in figs[0]["texto"]
    assert d["figuras"][0]["origem"] == "vetorial"
    assert any(img for _, _, img in ollama_falso["chat"])
