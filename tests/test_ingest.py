import json

import pytest

from app import ingest


def test_detectar_tipo(pdf_com_secoes, notebook, tmp_path):
    assert ingest.detectar_tipo(str(pdf_com_secoes)) == "pdf"
    assert ingest.detectar_tipo(str(notebook)) == "ipynb"
    # extensão errada: o conteúdo manda
    renomeado = tmp_path / "na_verdade_pdf.txt"
    renomeado.write_bytes(pdf_com_secoes.read_bytes())
    assert ingest.detectar_tipo(str(renomeado)) == "pdf"
    lixo = tmp_path / "x.bin"
    lixo.write_bytes(b"\x00\x01\x02")
    with pytest.raises(ValueError):
        ingest.detectar_tipo(str(lixo))


def test_ingerir_pdf_gera_chunks_com_secoes(pdf_com_secoes):
    doc = ingest.ingerir(str(pdf_com_secoes))
    assert doc.tipo == "pdf" and doc.total_paginas == 3
    assert len(doc.doc_id) == 16

    chunks = ingest.gerar_chunks(doc, max_tokens=300, overlap_tokens=50)
    assert all(c["tokens"] <= 300 for c in chunks)
    secoes = {tuple(c["secao"]) for c in chunks}
    assert ("1 Introducao", "1.1 Motivacao") in secoes
    assert ("2 Metodos", "2.1 Dados") in secoes
    assert ("3 Resultados",) in secoes
    assert [c["id"] for c in chunks] == [f"{doc.doc_id}-{i:04d}" for i in range(1, len(chunks) + 1)]
    assert chunks[0]["contexto"].startswith("livro")


def test_ids_estaveis_entre_execucoes(pdf_com_secoes):
    a = ingest.gerar_chunks(ingest.ingerir(str(pdf_com_secoes)))
    b = ingest.gerar_chunks(ingest.ingerir(str(pdf_com_secoes)))
    assert [(c["id"], c["texto"]) for c in a] == [(c["id"], c["texto"]) for c in b]


def test_selecao_de_paginas(pdf_com_secoes):
    doc = ingest.ingerir(str(pdf_com_secoes), paginas=[1])
    assert list(doc.paginas) == [2]
    assert all(h["pagina"] == 2 for h in doc.headings)


def test_notebook_comentario_de_codigo_nao_vira_secao(notebook):
    doc = ingest.ingerir(str(notebook))
    chunks = ingest.gerar_chunks(doc, max_tokens=500, overlap_tokens=0)
    secoes = {tuple(c["secao"]) for c in chunks}
    assert not any("comentario" in " ".join(s) for s in secoes)
    assert ("Titulo", "Parte A") in secoes


def test_serializacao(pdf_com_secoes):
    doc = ingest.ingerir(str(pdf_com_secoes))
    chunks = ingest.gerar_chunks(doc)
    d = ingest.para_dict(doc, chunks)
    assert d["schema"] == "rumen.documento/v1"
    json.dumps(d)  # precisa ser serializável
    linhas = ingest.para_jsonl(chunks).splitlines()
    assert len(linhas) == len(chunks)
    assert json.loads(linhas[0])["doc_id"] == doc.doc_id


def test_tabela_markdown():
    md = ingest._tabela_markdown([["a", "b"], ["1", None], ["x|y"]])
    assert md.splitlines()[0] == "| a | b |"
    assert "x\\|y" in md


def test_marcar_duplicatas_entre_raster_e_vetorial():
    import base64, io
    from PIL import Image, ImageDraw
    from app.ingest import _marcar_duplicatas

    def png(desenho, deslocamento=0):
        im = Image.new("L", (200, 120), 255)
        d = ImageDraw.Draw(im)
        if desenho == "barras":
            for i in range(5):
                d.rectangle([20 + i * 35, 100 - i * 18 + deslocamento, 40 + i * 35, 110], fill=0)
        else:
            d.ellipse([50, 10, 150, 110], fill=0)
        buf = io.BytesIO(); im.save(buf, "PNG")
        return base64.b64encode(buf.getvalue()).decode()

    figs = [
        {"id": "fig-p1-1", "base64": png("barras"), "origem": "raster"},
        {"id": "fig-p1-2", "base64": png("barras", 1), "origem": "vetorial"},  # quase igual
        {"id": "fig-p2-1", "base64": png("circulo")},
        {"id": "fig-p3-1", "base64": ""},  # sem imagem: ignorada
    ]
    assert _marcar_duplicatas(figs) == 1
    assert figs[1]["duplicata_de"] == "fig-p1-1"
    assert "duplicata_de" not in figs[0] and "duplicata_de" not in figs[2]
