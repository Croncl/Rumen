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


# ── trechos sem conteúdo (casos reais da calibração) ─────────────────
from app.limpeza import tipo_sem_conteudo

SUMARIO = """Estudo de casos … 27
Fatores que compõem o conceito do controle interno … 29
Controle interno e Auditoria Interna … 31
Controle interno no Poder Executivo Federal … 32
Avaliando os controles internos … 33
CAPÍTULO III - DA SUPERVISÃO 34
Conceito … 34
Plano de Trabalho … 39"""

REFS_ABNT = ("ATTIE, William. Auditoria: conceitos e aplicações. 3.ed. São Paulo: Atlas, 2000. p.76-80. "
             "CORREIA, Antônio Carlos. Controle Interno, Brasília, maio 2003. Disponível em: http://exemplo.br. "
             "Acesso em: 14 maio 2003. CHIAVENATO, Idalberto. Administração nos novos tempos. São Paulo: "
             "Makron, 1999. p.4-11. HESKETH, José Luiz. Comportamento Organizacional. Rio de Janeiro: Livros "
             "Técnicos e Científicos, 1981. p. 2-18. LOBOS, Júlio A. Comportamento Organizacional. São Paulo: "
             "Atlas, 1978. SILVA, Maria. Gestão pública. 2.ed. Brasília: Enap, 2010. p. 33-40.")

REFS_INICIAIS = ("51. K. Krissian, C.F. Westin, R. Kikinis, K.G. Vosburgh, Oriented speckle reducing anisotropic "
                 "diffusion. IEEE Trans. Image Process. 16(5), 1412–1424 (2007). https://doi.org/10.1109/TIP.2007.891803 "
                 "52. X. Liu, M. Tanaka, M. Okutomi, Single-image noise level estimation for blind denoising. IEEE "
                 "Trans. Image Process. 22(12), 5226–5237 (2013). https://doi.org/10.1109/TIP.2013.2283400 "
                 "53. S. Pyatykh, J. Hesser, L. Zheng, Image noise level estimation by principal component analysis. "
                 "IEEE Trans. Image Process. 22(2), 687–699 (2013). https://doi.org/10.1109/TIP.2012.2221728")

# trechos reais têm ~600 palavras; o mínimo para marcar referências é 80
REFS_ABNT = REFS_ABNT + " " + REFS_ABNT
REFS_INICIAIS = REFS_INICIAIS + " " + REFS_INICIAIS

CABECALHO_ARTIGO = ("Multimedia Tools and Applications (2025) 84:831–856 https://doi.org/10.1007/s11042-024-19076-0 "
                    "Adaptive attention mechanism for single channel speech enhancement Veeraswamy Parisae and "
                    "S Nagakishore Bhavanam Received: 6 November 2023 / Revised: 1 April 2024 / Accepted: 9 April "
                    "2024 / Published online: 2 May 2024 © The Author(s), under exclusive licence to Springer "
                    "Science+Business Media, LLC, part of Springer Nature 2024 Abstract Speech enhancement aims to "
                    "improve the quality and intelligibility of speech degraded by noise.")

NORMA = ("§ 3º O disposto no inciso IV do caput, considerando a presunção de contribuição, não se aplica ao "
         "empregado doméstico, salvo nos casos previstos na Lei nº 8.213, de 24 de julho de 1991, e no "
         "Decreto nº 3.048, de 6 de maio de 1999. XXI - Memorando-Circular nº 13 INSS/DIRBEN, de 4 de março "
         "de 2009; XXII - Memorando-Circular nº 17 INSS/DIRBEN, de 8 de abril de 2009; XXIII - Memorando "
         "Circular Conjunto nº 10 DIRBEN/DIROFL, de 7 de maio de 2009.")


def test_identifica_sumario_e_referencias():
    assert tipo_sem_conteudo(SUMARIO) == "sumário"
    assert tipo_sem_conteudo(REFS_ABNT) == "referências"
    assert tipo_sem_conteudo(REFS_INICIAIS) == "referências"


def test_nao_marca_conteudo_real():
    assert tipo_sem_conteudo(CABECALHO_ARTIGO) is None      # título + abstract
    assert tipo_sem_conteudo(NORMA) is None                 # norma com datas e listas
    prosa = ("A equação de Bellman relaciona o valor de um estado ao valor dos estados seguintes. "
             "Segundo Sutton e Barto (2018), ela é a base dos métodos de programação dinâmica. ") * 6
    assert tipo_sem_conteudo(prosa) is None
    # trecho misto: fim do capítulo + começo das referências → vai para o LLM
    misto = ("Os resultados mostram que o método proposto reduz o ruído sem perder as bordas da imagem, "
             "e que o ganho é maior em regiões de baixo contraste, onde os filtros clássicos falham. " * 3
             + REFS_INICIAIS)
    assert tipo_sem_conteudo(misto) is None
    assert tipo_sem_conteudo("") is None
