from app.chunking import contar_tokens, dividir, segmentar


def _txt(n, palavras=50):
    return " ".join(f"p{n}w{i}" for i in range(palavras)) + "."


def test_nunca_ultrapassa_max_tokens():
    paginas = {1: "\n\n".join(_txt(i, 80) for i in range(30)), 2: _txt(99, 2000)}
    chunks = dividir(paginas, max_tokens=200, overlap_tokens=40)
    assert chunks
    assert all(c.tokens <= 200 for c in chunks)


def test_paragrafo_gigante_sem_pontuacao_e_quebrado():
    chunks = dividir({1: "x" * 20000}, max_tokens=100, overlap_tokens=0)
    assert len(chunks) > 1
    assert all(c.tokens <= 100 for c in chunks)


def test_nova_secao_inicia_novo_chunk():
    paginas = {1: f"Capitulo A\n\n{_txt(1, 200)}\n\nCapitulo B\n\n{_txt(2, 200)}"}
    heads = [{"pagina": 1, "texto": "Capitulo A", "nivel": 1},
             {"pagina": 1, "texto": "Capitulo B", "nivel": 1}]
    chunks = dividir(paginas, heads, max_tokens=2000, overlap_tokens=0)
    assert [c.secao for c in chunks] == [["Capitulo A"], ["Capitulo B"]]
    assert chunks[1].texto.startswith("Capitulo B")


def test_secoes_aninhadas():
    paginas = {1: "Cap 1\n\nSec 1.1\n\ntexto\n\nCap 2\n\ntexto"}
    heads = [{"pagina": 1, "texto": "Cap 1", "nivel": 1},
             {"pagina": 1, "texto": "Sec 1.1", "nivel": 2},
             {"pagina": 1, "texto": "Cap 2", "nivel": 1}]
    secoes = [u.secao for u in segmentar(paginas, heads)]
    assert secoes[2] == ("Cap 1", "Sec 1.1")
    assert secoes[3] == ("Cap 2",)


def test_overlap_repete_final_do_chunk_anterior():
    pars = [_txt(i, 40) for i in range(20)]
    t = contar_tokens(pars[0])  # independe do tokenizador (tiktoken ou chars/4)
    chunks = dividir({1: "\n\n".join(pars)}, max_tokens=4 * t, overlap_tokens=t + 5)
    assert len(chunks) > 1
    ultimo_par = chunks[0].texto.split("\n\n")[-1]
    assert chunks[1].texto.startswith(ultimo_par)


def test_sem_overlap():
    pars = [_txt(i, 40) for i in range(20)]
    chunks = dividir({1: "\n\n".join(pars)}, max_tokens=300, overlap_tokens=0)
    juntos = "\n\n".join(c.texto for c in chunks)
    assert juntos == "\n\n".join(pars)


def test_paginas_vazias_ignoradas():
    assert dividir({1: "", 2: "   ", 3: None}) == []


def test_contar_tokens_basico():
    assert contar_tokens("") == 0
    assert contar_tokens("abcd" * 10) > 0


def test_heading_com_numeracao_casa_com_sumario():
    from app.chunking import _sem_numeracao
    assert _sem_numeracao("3.2. goals and rewards") == "goals and rewards"
    assert _sem_numeracao("chapter 3 finite mdps") == "finite mdps"
    assert _sem_numeracao("a introducao") == "a introducao"
    heads = [{"pagina": 1, "texto": "Goals and Rewards", "nivel": 2, "fonte": "sumario"}]
    us = segmentar({1: "3.2 Goals and Rewards\n\ntexto"}, heads)
    assert us[1].secao == ("Goals and Rewards",)


def test_entrada_do_sumario_nao_encontrada_abre_secao_no_inicio_da_pagina():
    heads = [{"pagina": 2, "texto": "Capitulo Dois", "nivel": 1, "fonte": "sumario"}]
    us = segmentar({1: "antes", 2: "Capi-\ntulo Dois quebrado\n\ndepois"}, heads)
    assert us[0].secao == ()
    assert us[1].secao == ("Capitulo Dois",) and us[1].inicio_secao
