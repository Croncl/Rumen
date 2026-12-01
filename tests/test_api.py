import json

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app)


def test_ingest_json(pdf_com_secoes):
    with open(pdf_com_secoes, "rb") as f:
        r = client.post("/ingest", files={"arquivo": ("livro.pdf", f)},
                        data={"max_tokens": "300"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["schema"] == "rumen.documento/v1"
    assert d["total_chunks"] == len(d["chunks"]) > 0


def test_ingest_jsonl(pdf_com_secoes):
    with open(pdf_com_secoes, "rb") as f:
        r = client.post("/ingest", files={"arquivo": ("livro.pdf", f)},
                        data={"formato": "jsonl"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/x-ndjson")
    assert all(json.loads(l)["id"] for l in r.text.splitlines())


def test_ingest_tipo_invalido(tmp_path):
    r = client.post("/ingest", files={"arquivo": ("x.bin", b"\x00\x01")})
    assert r.status_code == 422


def test_extract_blocos_compativel(pdf_com_secoes):
    with open(pdf_com_secoes, "rb") as f:
        r = client.post("/extract", files={"arquivo": ("livro.pdf", f)},
                        data={"modo": "blocos", "tokens": "300"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["total_blocos"] == len(d["blocos"])
    b = d["blocos"][0]
    assert {"bloco", "paginas", "conteudo", "imagens", "secao"} <= set(b)
    assert b["conteudo"].startswith("[Página 1]")


def test_jobs_fluxo_completo(pdf_com_secoes, monkeypatch, tmp_path):
    import time
    from app import jobs, llm
    import app.indice
    monkeypatch.setattr(jobs, "DATA_DIR", tmp_path)
    monkeypatch.setattr(app.indice, "CAMINHO_PADRAO", str(tmp_path / "indice.sqlite"))
    monkeypatch.setattr(llm, "verificar_modelos", lambda *m: None)
    monkeypatch.setattr(llm, "embed", lambda m, t: [[1.0] for _ in t])
    monkeypatch.setattr(llm, "_cache", llm.Cache(":memory:"))
    with open(pdf_com_secoes, "rb") as f:
        r = client.post("/jobs", files={"arquivo": ("livro.pdf", f)},
                        data={"enriquecer": "false", "resumo": "false", "embeddings": "true"})
    assert r.status_code == 202, r.text
    job = r.json()["id"]
    for _ in range(100):
        s = client.get(f"/jobs/{job}").json()
        if s["estado"] in ("concluido", "erro"):
            break
        time.sleep(0.05)
    assert s["estado"] == "concluido", s
    d = client.get(f"/jobs/{job}/resultado").json()
    assert all(c["embedding"] == [1.0] for c in d["chunks"])
    assert d["indexacao"]["com_embedding"] == len(d["chunks"])
    docs = client.get("/indice/documentos").json()["documentos"]
    assert [x["doc_id"] for x in docs] == [d["doc_id"]]
    r = client.post("/buscar", json={"pergunta": "Introducao", "modo": "palavras", "k": 3})
    assert r.status_code == 200 and r.json()["resultados"]
    assert client.delete(f"/indice/documentos/{d['doc_id']}").status_code == 200
    assert client.get(f"/indice/documentos/{d['doc_id']}").status_code == 404
    listados = client.get("/jobs").json()["jobs"]
    assert [j["id"] for j in listados] == [job] and "pid" not in listados[0]
    linhas = client.get(f"/jobs/{job}/resultado?formato=jsonl").text.splitlines()
    assert len(linhas) == len(d["chunks"])


def test_job_inexistente():
    assert client.get("/jobs/naoexiste").status_code == 404
