import json

import pytest

pytest.importorskip("sqlite_vec")

from app import llm, rag  # noqa: E402
from app.indice import ErroIndice, Indice  # noqa: E402

VOCAB = ["bellman", "valor", "politica", "recompensa", "grade"]


def _vetor(texto):
    t = texto.lower()
    return [float(t.count(p)) + 0.01 for p in VOCAB]


def _doc(doc_id="d1", titulo="Livro", textos=None):
    textos = textos or {
        1: "A equação de Bellman relaciona o valor de um estado aos vizinhos.",
        2: "Uma política define a ação em cada estado da grade.",
        3: "Sumário: capítulo 1, capítulo 2.",
    }
    chunks = []
    for i, (n, t) in enumerate(textos.items(), 1):
        chunks.append({
            "id": f"{doc_id}-{i:04d}", "doc_id": doc_id, "indice": i, "tipo": "texto", "texto": t,
            "tokens": 10, "paginas": [n], "secao": ["Cap"], "contexto": f"{titulo} > Cap",
            "figuras": [], "embedding": _vetor(t),
            "enriquecimento": {"resumo": "", "palavras_chave": [], "perguntas": [],
                               "qualidade": "sem_conteudo" if "Sumário" in t else "boa"},
        })
    return {"schema": "rumen.documento/v1", "doc_id": doc_id, "nome": f"{doc_id}.pdf",
            "titulo": titulo, "tipo": "pdf", "sha256": "x", "total_paginas": 3,
            "metadados": {}, "chunks": chunks,
            "pipeline": {"embedding": {"modelo": "falso", "dimensao": len(VOCAB)}}}


@pytest.fixture
def indice(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "embed", lambda modelo, textos: [_vetor(t) for t in textos])
    idx = Indice(str(tmp_path / "idx.sqlite"))
    yield idx
    idx.fechar()


def test_indexar_e_buscar(indice):
    r = indice.indexar(_doc())
    assert r == {"doc_id": "d1", "chunks": 3, "com_embedding": 3}
    res = indice.buscar("o que diz a equação de Bellman?", k=2)
    assert res[0]["id"] == "d1-0001"
    assert set(res[0]["busca"]) == {"semantico", "palavras"}


def test_modos_de_busca(indice):
    indice.indexar(_doc())
    assert indice.buscar("politica grade", k=1, modo="semantico")[0]["id"] == "d1-0002"
    assert indice.buscar("política", k=1, modo="palavras")[0]["id"] == "d1-0002"  # sem acento ok


def test_sem_conteudo_fica_fora(indice):
    indice.indexar(_doc())
    ids = [c["id"] for c in indice.buscar("sumário capítulo", k=5)]
    assert "d1-0003" not in ids


def test_reindexar_substitui_e_remover(indice):
    indice.indexar(_doc())
    indice.indexar(_doc())
    assert indice.documentos()[0]["total_chunks"] == 3
    assert len(indice.buscar("bellman", k=10, modo="palavras")) == 1
    assert indice.remover("d1")
    assert indice.documentos() == []
    assert indice.buscar("bellman", k=10) == []


def test_filtro_por_documento(indice):
    indice.indexar(_doc("d1"))
    indice.indexar(_doc("d2", "Outro"))
    assert {c["doc_id"] for c in indice.buscar("bellman", k=10, doc_ids=["d2"])} == {"d2"}


def test_dimensao_incompativel(indice):
    indice.indexar(_doc())
    d = _doc("d2")
    for c in d["chunks"]:
        c["embedding"] = [0.1, 0.2]
    with pytest.raises(ErroIndice, match="dims"):
        indice.indexar(d)


def test_perguntar_monta_citacoes(indice, monkeypatch):
    indice.indexar(_doc())
    visto = {}

    def chat_json(modelo, prompt, schema, **kw):
        visto["prompt"] = prompt
        return {"resposta": "Ela relaciona valores [1].", "citacoes": [1, 99], "suficiente": True}

    monkeypatch.setattr(llm, "chat_json", chat_json)
    r = rag.perguntar("equação de Bellman", k=2, indice=indice)
    assert "[1] Livro > Cap (p. 1)" in visto["prompt"]
    assert r["suficiente"] and [f["n"] for f in r["fontes"] if f["citada"]] == [1]


def test_carregar_documento_da_cli(tmp_path):
    d = _doc()
    chunks = d.pop("chunks")
    (tmp_path / "x.doc.json").write_text(json.dumps(d), "utf-8")
    (tmp_path / "x.jsonl").write_text("".join(json.dumps(c) + "\n" for c in chunks), "utf-8")
    assert len(rag.carregar_documento(str(tmp_path / "x.doc.json"))["chunks"]) == 3
