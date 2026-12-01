import pytest

from app import formulas, ingest
from app.llm import Cache


def _linha(bbox, *spans, size=10):
    return {"bbox": bbox, "spans": [{"text": t, "font": f, "size": size} for f, t in spans]}


def _pagina(*blocos):
    return {"blocks": [{"type": 0, "lines": list(b)} for b in blocos]}


PROSA = "CMR10"


def test_detecta_formula_em_destaque_com_numero():
    d = _pagina(
        # termina a 2 pt da fórmula: invade a margem do recorte
        [_linha((50, 108, 500, 118), (PROSA, "The diffusion equation is defined as follows:"))],
        [_linha((200, 120, 300, 132), ("CMMI10", "u"), ("CMMI7", "t"), (PROSA, " = div "),
                ("CMSY10", "∇"), ("CMMI10", "u")),
         _linha((470, 120, 490, 130), (PROSA, "(2.1)"))],
        [_linha((50, 140, 500, 150), (PROSA, "where the solution is smooth for every time step."))],
    )
    regs = formulas.detectar(d, 600, 800)
    assert len(regs) == 1
    r = regs[0]
    assert r.numero == "2.1"
    assert (1, 0) in r.linhas and (1, 1) in r.linhas      # fórmula + número
    assert r.bbox == (200, 120, 300, 132)                  # o número fica fora do recorte
    # a prosa colada é pintada de branco no recorte (caixa encolhida na vertical)
    assert r.mascara == [(50, 110, 500, 116)]
    # a prosa vizinha nunca entra na região
    assert (0, 0) not in r.linhas and (2, 0) not in r.linhas


def test_ignora_matematica_no_meio_do_texto_e_tabelas():
    d = _pagina(
        # símbolo matemático colado na prosa, na mesma altura → inline
        [_linha((50, 100, 120, 110), (PROSA, "where the value")),
         _linha((122, 100, 140, 110), ("CMMI10", "α"), ("CMSY10", "∈")),
         _linha((142, 100, 400, 110), (PROSA, "is a parameter chosen by hand"))],
        # célula numérica sem fonte nem símbolo matemático
        [_linha((50, 200, 90, 210), (PROSA, "0.95"))],
        # frase com poucos símbolos: é prosa
        [_linha((50, 300, 400, 310), (PROSA, "Definition 3 A pair "), ("STIXGeneral-Italic", "(r, s)"))],
    )
    assert formulas.detectar(d, 600, 800) == []


def test_numero_vai_para_a_formula_mais_proxima_em_duas_colunas():
    d = _pagina(
        [_linha((60, 200, 200, 212), ("CMMI10", "x"), (PROSA, " = "), ("CMMI10", "y+z"))],
        [_linha((330, 200, 470, 212), ("CMMI10", "a"), (PROSA, " = "), ("CMMI10", "b+c"))],
        [_linha((520, 200, 540, 210), (PROSA, "(7)"))],
    )
    esq, dir_ = formulas.detectar(d, 600, 800)
    assert esq.numero is None and dir_.numero == "7"


def test_partes_da_mesma_formula_sao_unidas():
    # "min ... s.t. D = X + S" em pedaços afastados na mesma altura + índice abaixo
    d = _pagina(
        [_linha((300, 200, 420, 212), (PROSA, "min "), ("LMMath", "∥X∥∗+λ∥S∥"))],
        [_linha((450, 200, 462, 210), ("SFRM", "s.t."))],
        [_linha((470, 200, 515, 212), ("LMMath", "D"), (PROSA, " = "), ("LMMath", "X+S"))],
        [_linha((305, 212, 330, 218), ("LMMath", "X,S"), size=7)],
    )
    regs = formulas.detectar(d, 600, 800)
    assert len(regs) == 1
    assert regs[0].bbox == (300, 200, 515, 218)


@pytest.mark.parametrize("latex,ok", [
    (r"\frac{a}{b}+x^{2}", True),
    (r"\left(\frac{u_{x}}{1+|u_{x}|^{2}}\right),", True),
    (r"\begin{array}{l}a\\b\end{array}", True),
    (r"\frac{a}{b", False),                                   # chave aberta
    (r"\begin{array}{l}a", False),                            # sem \end
    (r"\left(x", False),                                      # sem \right
    (r"\qquad\qquad\qquad\qquad\qquad\qquad", False),          # só espaço
    (r"x\cdot\cdot\cdot\cdot\cdot\cdot\cdot", False),          # laço
    (r"{a+b}{a+b}{a+b}{a+b}{a+b}", False),                    # laço de vários tokens
    ("", False),
])
def test_latex_valido(latex, ok):
    assert formulas.latex_valido(latex) is ok


@pytest.fixture
def pdf_com_formula(tmp_path):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 100), "The energy of the system is given by the expression", fontsize=10)
    page.insert_text((200, 130), "a = b + g", fontname="symb", fontsize=10)   # Symbol: α = β + γ
    page.insert_text((480, 130), "(1)", fontsize=10)
    page.insert_text((50, 160), "which holds for every configuration of the particles.", fontsize=10)
    caminho = tmp_path / "artigo.pdf"
    doc.save(caminho)
    return caminho


class _Motor:
    def __init__(self, saida):
        self.saida, self.chamadas = saida, 0

    def __call__(self, imagem):
        assert imagem.width > 20 and imagem.height > 10
        self.chamadas += 1
        return self.saida


def _usar_motor(monkeypatch, saida):
    motor = _Motor(saida)
    cache = Cache(":memory:")
    monkeypatch.setattr(formulas, "_carregar", lambda: motor)
    monkeypatch.setattr("app.llm.cache", lambda: cache)
    return motor


def test_ingerir_com_formulas_troca_texto_por_latex(monkeypatch, pdf_com_formula):
    motor = _usar_motor(monkeypatch, r"\alpha=\beta+\gamma")
    doc = ingest.ingerir(str(pdf_com_formula), formulas=True)

    assert len(doc.formulas) == 1
    eq = doc.formulas[0]
    assert eq["id"] == "eq-p1-1" and eq["numero"] == "1"
    assert eq["latex"] == r"\alpha=\beta+\gamma"
    assert eq["texto_original"]
    pars = doc.paginas[1].split("\n\n")
    assert pars[1] == r"$$\alpha=\beta+\gamma$$ (1)"          # na ordem de leitura
    assert pars[0].startswith("The energy") and pars[2].startswith("which holds")

    chunks = ingest.gerar_chunks(doc)
    assert chunks[0]["formulas"] == ["eq-p1-1"]
    assert "$$\\alpha=\\beta+\\gamma$$" in chunks[0]["texto"]
    assert ingest.para_dict(doc)["formulas"][0]["latex"] == eq["latex"]

    # segunda ingestão: resposta vem do cache
    ingest.ingerir(str(pdf_com_formula), formulas=True)
    assert motor.chamadas == 1


def test_latex_invalido_mantem_texto_original(monkeypatch, pdf_com_formula):
    motor = _usar_motor(monkeypatch, r"\frac{a}{")
    doc = ingest.ingerir(str(pdf_com_formula), formulas=True)
    assert doc.formulas[0]["latex"] is None
    assert motor.chamadas == len(formulas.Reconhecedor.PX_ALVO)   # tentou todas as escalas
    assert "$$" not in doc.paginas[1]
    assert doc.formulas[0]["texto_original"] in doc.paginas[1]
    assert "formulas" not in ingest.gerar_chunks(doc)[0]


def test_sem_formulas_nao_muda_nada(pdf_com_formula):
    doc = ingest.ingerir(str(pdf_com_formula))
    assert doc.formulas == []
    assert "$$" not in doc.paginas[1]


def test_saida_classica_com_formulas(monkeypatch, pdf_com_formula):
    from fastapi.testclient import TestClient
    from app.main import app
    _usar_motor(monkeypatch, r"\alpha<\beta")
    monkeypatch.setattr(formulas, "disponivel", lambda: True)
    c = TestClient(app)
    with open(pdf_com_formula, "rb") as f:
        r = c.post("/extract", files={"arquivo": ("a.pdf", f, "application/pdf")},
                   data={"modo": "txt", "formulas": "true"})
    assert r.status_code == 200 and r"$$\alpha<\beta$$ (1)" in r.text

    with open(pdf_com_formula, "rb") as f:
        r = c.post("/html", files={"arquivo": ("a.pdf", f, "application/pdf")},
                   data={"formulas": "true"})
    assert '<div class="eq">$$\\alpha&lt;\\beta$$ (1)</div>' in r.text   # não vira título
    assert "katex.min.js" in r.text

    with open(pdf_com_formula, "rb") as f:   # sem a opção: como antes, sem KaTeX
        r = c.post("/html", files={"arquivo": ("a.pdf", f, "application/pdf")})
    assert "$$" not in r.text and "katex" not in r.text
