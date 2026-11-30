from app.chunking import segmentar
from app.limpeza import eh_lixo, juntar_linhas, limpar_caracteres


def test_limpar_caracteres():
    assert limpar_caracteres("eﬁciente e  ﬂuxo") == "eficiente e fluxo"
    assert limpar_caracteres("a\x12b\x13c​d­e") == "abcde"
    assert limpar_caracteres("Capítulo 1 .......... 12") == "Capítulo 1 … 12"
    assert limpar_caracteres("a\n\n\n\nb") == "a\n\nb"
    assert limpar_caracteres("x = 1 + . . . ") == "x = 1 + . . ."  # reticências matemáticas ficam


def test_limpar_preserva_codigo():
    codigo = "def f(x):\n\n    return x"
    assert "return x" in limpar_caracteres(codigo)


def test_juntar_linhas():
    assert juntar_linhas("o retorno é impor-\ntante para\no agente") == "o retorno é importante para o agente"
    assert juntar_linhas("Passos:\n1. coletar\n2. treinar") == "Passos:\n1. coletar\n2. treinar"
    assert juntar_linhas("auto-\nEncoder") == "auto- Encoder"  # maiúscula: não é hifenização


def test_eh_lixo():
    for lixo in ["s1\ns2", "r = 1", "⋄", "+ 0.5", "γ\n1 −γ", "33"]:
        assert eh_lixo(lixo), lixo
    for ok in ["return3 = 0.5", "Sim.", "A política ótima existe.", "x" * 50]:
        assert not eh_lixo(ok), ok


def test_segmentar_prosa_nao_descarta_titulos():
    heads = [{"pagina": 1, "texto": "2.3", "nivel": 1}]
    us = segmentar({1: "2.3\n\ns1\ns2\n\ntexto do\nparágrafo"}, heads, prosa=True)
    assert [u.texto for u in us] == ["2.3", "texto do parágrafo"]


def test_segmentar_notebook_preserva_linhas():
    us = segmentar({1: "```python\nx = 1\ny = 2\n```"}, prosa=False)
    assert us[0].texto == "```python\nx = 1\ny = 2\n```"
