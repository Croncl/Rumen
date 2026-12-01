"""PDFs com estrutura danificada: o PyMuPDF repara, o pdfminer (pdfplumber) não."""
import pytest
from fastapi.testclient import TestClient

from app import extractor as ext
from app import ingest
from app.main import app

TEXTO = "Documento de teste com texto suficiente para a extracao funcionar."


@pytest.fixture
def pdf_bom(tmp_path):
    fitz = pytest.importorskip("fitz")
    d = fitz.open()
    d.new_page().insert_text((50, 80), TEXTO, fontsize=11)
    caminho = tmp_path / "bom.pdf"
    d.save(caminho)
    return caminho


@pytest.fixture
def pdf_sem_trailer(pdf_bom, tmp_path):
    """xref e trailer cortados: "No /Root object!" no pdfminer; o PyMuPDF repara."""
    b = pdf_bom.read_bytes()
    caminho = tmp_path / "sem_trailer.pdf"
    caminho.write_bytes(b[:b.rfind(b"xref")])
    return caminho


@pytest.fixture
def pdf_irrecuperavel(pdf_bom, tmp_path):
    caminho = tmp_path / "irrecuperavel.pdf"
    caminho.write_bytes(pdf_bom.read_bytes().replace(b"/Root", b"/Raiz"))
    return caminho


def _post(rota, caminho, **data):
    with open(caminho, "rb") as f:
        return TestClient(app).post(rota, files={"arquivo": (caminho.name, f, "application/pdf")},
                                    data=data)


def test_pdf_reparavel_funciona_em_todas_as_saidas(pdf_sem_trailer):
    diag = ext.diagnosticar(str(pdf_sem_trailer))
    assert diag["reparado"] and diag["paginas"] == 1 and "aviso_tabelas" not in diag

    r = _post("/extract", pdf_sem_trailer, modo="txt")
    assert r.status_code == 200 and TEXTO in r.text
    assert _post("/extract", pdf_sem_trailer, modo="blocos").status_code == 200
    assert _post("/html", pdf_sem_trailer).status_code == 200
    assert _post("/diagnostico", pdf_sem_trailer).status_code == 200
    assert _post("/tabelas", pdf_sem_trailer).status_code == 200

    doc = ingest.ingerir(str(pdf_sem_trailer))
    assert TEXTO in doc.paginas[1]
    assert any("reparado" in a for a in doc.avisos)


def test_pdf_irrecuperavel_da_mensagem_clara(pdf_irrecuperavel):
    with pytest.raises(ext.ErroArquivo):
        ext.diagnosticar(str(pdf_irrecuperavel))
    for rota, data in (("/extract", {"modo": "txt"}), ("/html", {}), ("/ingest", {})):
        r = _post(rota, pdf_irrecuperavel, **data)
        assert r.status_code == 422, rota
        assert "nenhuma página" in r.json()["detail"]


def test_pdf_bom_nao_e_marcado_como_reparado(pdf_bom):
    assert ext.diagnosticar(str(pdf_bom))["reparado"] is False
