"""Fatiamento adaptativo: cada armadilha encontrada na calibração com documentos reais."""
import pytest

from app import fatiamento as F
from app import ingest
from app.chunking import dividir


def _doc(paginas, tipo="pdf", headings=None, paisagem=0.0):
    return ingest.Documento(doc_id="d" * 16, nome="doc.pdf", tipo=tipo, sha256="0" * 64, metodo="texto",
                            total_paginas=len(paginas), paginas=paginas, headings=headings or [],
                            estatisticas={"fracao_paisagem": paisagem})


def _incisos(n, inicio=1):
    romanos = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII", "XIII", "XIV",
               "XV", "XVI", "XVII", "XVIII", "XIX", "XX", "XXI", "XXII", "XXIII", "XXIV", "XXV"]
    return "\n\n".join(f"{romanos[i]} - hipótese número {i + 1} prevista para o caso concreto, "
                       f"com a documentação correspondente;" for i in range(inicio - 1, n))


NORMA = {
    1: "INSTRUÇÃO NORMATIVA Nº 1, DE 2 DE JANEIRO DE 2026\n\nO PRESIDENTE resolve:\n\n"
       "Art. 1º Esta Instrução disciplina os procedimentos de inscrição.\n\n"
       "TÍTULO I\nDOS SEGURADOS\n\nCAPÍTULO I\nDA FILIAÇÃO\n\n"
       "Art. 2º Filiação é o vínculo entre a Previdência e quem contribui.\n\n"
       "§ 1º Filiado é aquele que se relaciona com a Previdência,\nnos termos do art. 12 desta Instrução.\n\n"
       "§ 2º Não gera filiação o exercício de atividade prestada de forma gratuita.\n\n"
       "Art. 3º São segurados obrigatórios os filiados nas seguintes categorias:\n\n" + _incisos(4)
       + "\n\nSeção I\nDa inscrição\n\nArt. 4º Considera-se inscrição o cadastro no sistema."
         " Ver anexo ao requerimento.Art. 5º O cadastro será mantido pelo órgão.\n\n"
         "anexo ao requerimento deverá constar a assinatura do segurado.",
    2: "Art. 6º O limite mínimo de idade para ingresso é o seguinte:\n\n" + _incisos(25)
       + "\n\nArt. 7º Esta Instrução entra em vigor na data de sua publicação.\n\n"
         "ANEXO I\n\nFORMULÁRIO DE REQUERIMENTO\n\nNome do requerente: ____________\n\n"
         "Declaro que as informações prestadas são verdadeiras.",
}


def _chunks(doc, **kw):
    return ingest.gerar_chunks(doc, incluir_tabelas=False, **kw)


def test_detecta_legislacao_e_fatia_por_artigo():
    doc = _doc(NORMA)
    chunks = _chunks(doc, max_tokens=300, overlap_tokens=50)
    assert doc.fatiamento["tipo"] == "legislacao" and doc.fatiamento["automatico"]
    artigos = [r for c in chunks for r in c.get("itens", [])]
    # todos os artigos, em ordem, sem a remissão "art. 12" virar artigo
    assert list(dict.fromkeys(artigos)) == [f"Art. {i}º" for i in range(1, 8)]
    # hierarquia como seção e artigos no contexto
    c2 = next(c for c in chunks if "Art. 2º" in c.get("itens", []))
    assert c2["secao"] == ["Título I – DOS SEGURADOS", "Capítulo I – DA FILIAÇÃO"]
    assert "Art. 2º" in c2["contexto"]
    # § e incisos ficam no artigo
    assert "§ 2º Não gera filiação" in c2["texto"]
    c3 = next(c for c in chunks if "Art. 3º" in c.get("itens", []))
    assert "IV - hipótese número 4" in c3["texto"]


def test_artigo_colado_na_linha_anterior_e_resgatado():
    chunks = _chunks(_doc(NORMA), max_tokens=300)
    c5 = next(c for c in chunks if "Art. 5º" in c.get("itens", []))
    assert "Art. 5º O cadastro será mantido" in c5["texto"]
    c4 = next(c for c in chunks if "Art. 4º" in c.get("itens", []))
    assert c4["secao"][-1] == "Seção I – Da inscrição"


def test_anexo_minusculo_nao_desliga_os_artigos_e_anexo_real_sim():
    chunks = _chunks(_doc(NORMA), max_tokens=300)
    assert any("Art. 6º" in c.get("itens", []) for c in chunks)    # depois de "anexo ao requerimento"
    anexo = [c for c in chunks if any("FORMULÁRIO" in c["texto"] for _ in [0])]
    assert anexo and not anexo[0].get("itens")                      # anexo: critério normal
    assert anexo[0]["secao"][0].startswith("ANEXO I")


def test_artigo_longo_continua_com_o_caput():
    chunks = _chunks(_doc(NORMA), max_tokens=300)
    # a última parte pode dividir o trecho com o Art. 7º (curto): agrupamento normal
    partes = [c for c in chunks if "Art. 6º" in c.get("itens", [])]
    assert len(partes) >= 2
    assert partes[1]["texto"].startswith("Art. 6º O limite mínimo de idade")
    assert "(continuação)" in partes[1]["texto"].split("\n")[0]
    assert all(c["tokens"] <= 300 for c in chunks)
    # os 25 incisos estão todos lá (o XVIII tem mais de 7 letras)
    texto = "\n".join(c["texto"] for c in partes)
    assert all(f"hipótese número {i} " in texto for i in range(1, 26))


def test_numero_romano_separado_do_texto_continua_no_artigo():
    pag = {1: "Art. 1º Ficam revogados os seguintes normativos:\n\nLXXXVII\n\n- Memorando-Circular nº 17;"
              "\n\nLXXXVIII\n\n- Portaria nº 927;\n\nArt. 2º Esta Portaria entra em vigor.\n\n"
              "Art. 3º Revogam-se as disposições em contrário."}
    chunks = _chunks(_doc(pag), max_tokens=300)
    c1 = next(c for c in chunks if "Art. 1º" in c.get("itens", []))
    assert "Portaria nº 927" in c1["texto"]


def test_documento_misto_por_regiao():
    """Resolução curta seguida de um manual: só os artigos são fatiados por artigo."""
    manual = ("O monitoramento operacional consiste na análise sistemática dos benefícios "
              "concedidos, com o objetivo de identificar indícios de irregularidade. ") * 6
    pag = {1: "Art. 1º Fica aprovado o Manual.\n\nArt. 2º Esta Resolução entra em vigor.\n\n"
              "Art. 3º Revogam-se as disposições em contrário.",
           2: "MANUAL DO MONITORAMENTO\n\n" + manual, 3: manual}
    chunks = _chunks(_doc(pag), max_tokens=200)
    assert [c.get("itens") for c in chunks][0] == ["Art. 1º", "Art. 2º", "Art. 3º"]
    resto = chunks[1:]
    assert resto and not any(c.get("itens") for c in resto)       # o manual não vira "Art. 3º"


def test_oficio_por_item_com_assunto():
    lista = "\n\n".join(f"{i}. Serviço número {i} do catálogo de atendimento remoto." for i in range(10, 20))
    pag = {1: "Ofício-Circular Conjunto nº 8 /DIRAT/DIRBEN/INSS\n\nEm 5 de julho de 2019.\n\n"
              "Assunto: Alterações do fluxo de requerimento dos serviços de cópia\nde processo e recurso.\n\n"
              "1. Trata-se de orientação sobre o novo fluxo de requerimentos.\n\n"
              "2. Os serviços abaixo passam a ser requeridos pelos canais remotos:\n\n" + lista
              + "\n\n2.1. Com a publicação da Portaria nº 59, o fluxo foi unificado.\n\n"
                "3. Ficam alterados os procedimentos do item 17 do Memorando nº 4.",
           2: "4. Este Ofício entra em vigor na data de sua publicação."}
    doc = _doc(pag)
    chunks = _chunks(doc, max_tokens=120)
    assert doc.fatiamento["tipo"] == "oficio"
    itens = list(dict.fromkeys(r for c in chunks for r in c.get("itens", [])))
    assert itens == ["Item 1", "Item 2", "Item 3", "Item 4"]       # "10."…"19." são lista interna
    assert all(c["secao"] == ["Assunto: Alterações do fluxo de requerimento dos serviços de cópia "
                              "de processo e recurso."] for c in chunks)
    assert all(c["tokens"] <= 120 for c in chunks)


def test_oficio_curto_vira_um_trecho():
    pag = {1: "Nota Técnica nº 12/2025/DIRBEN\n\nAssunto: Prazo de revisão.\n\n"
              "1. Trata-se de consulta sobre o prazo.\n\n2. O prazo é de dez anos.\n\n3. É a nota."}
    chunks = _chunks(_doc(pag), max_tokens=800)
    assert len(chunks) == 1 and chunks[0]["itens"] == ["Item 1", "Item 2", "Item 3"]


def test_slides():
    paginas = {1: "T O L E R Â N C I A A F A L H A S\n\nClassificação de Falhas\n\nUma leitura técnica.",
               2: "01\n\nPor que os sistemas falham?\n\nDefeitos de projeto, de software e de operação.",
               3: "C A S O 0 1\n\nAriane 5 — Voo 501 (1996)\n\n" + "Exceção não tratada na conversão. " * 40}
    doc = _doc(paginas, paisagem=1.0)
    chunks = _chunks(doc, max_tokens=300)
    assert doc.fatiamento["tipo"] == "slides"
    assert chunks[0]["secao"] == ["Classificação de Falhas"]       # slides curtos 1 e 2 juntados
    assert chunks[0]["itens"] == ["Slide 1", "Slide 2"]
    assert chunks[-1]["secao"] == ["Ariane 5 — Voo 501 (1996)"]    # não "C A S O 0 1"
    assert F.titulo_slide("01\n\nPor que os sistemas falham?") == "Por que os sistemas falham?"


def test_material_e_generico_iguais_ao_comportamento_anterior(pdf_com_secoes):
    doc = ingest.ingerir(str(pdf_com_secoes))
    chunks = _chunks(doc, max_tokens=300, overlap_tokens=50)
    assert doc.fatiamento["tipo"] in ("material", "generico")
    antigos = dividir(doc.paginas, doc.headings, max_tokens=300, overlap_tokens=50, prosa=True)
    assert [c["texto"] for c in chunks] == [c.texto for c in antigos]


def test_sinal_fraco_fica_no_comportamento_atual():
    """Remissões soltas a artigos fora de sequência não fazem o texto virar legislação."""
    pag = {1: "Segundo o manual, o servidor deve consultar o normativo.\n\n"
              "Art. 45 da Lei nº 8.213 trata do assunto.\n\nArt. 12. O disposto acima se aplica.\n\n"
              "Art. 30. Ver também o capítulo seguinte."}
    assert F.detectar(_doc(pag)).tipo == "generico"


def test_escolha_manual():
    doc = _doc({1: "Texto sem artigos.\n\nOutro parágrafo qualquer."})
    _chunks(doc, tipo_documento="legislacao")
    assert doc.fatiamento["tipo"] == "legislacao" and not doc.fatiamento["automatico"]
    assert "Nenhum artigo" in doc.fatiamento["aviso"]               # caiu no padrão, com aviso
    with pytest.raises(ValueError):
        _chunks(doc, tipo_documento="romance")


def test_notebook_e_imagem_sao_genericos(notebook):
    doc = ingest.ingerir(str(notebook))
    ingest.gerar_chunks(doc)
    assert doc.fatiamento["tipo"] == "generico"


def test_api_ingest_com_tipo(pdf_com_secoes):
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app)
    with open(pdf_com_secoes, "rb") as f:
        r = c.post("/ingest", files={"arquivo": ("livro.pdf", f, "application/pdf")},
                   data={"tipo_documento": "slides"})
    assert r.status_code == 200 and r.json()["fatiamento"]["tipo"] == "slides"
    with open(pdf_com_secoes, "rb") as f:
        r = c.post("/ingest", files={"arquivo": ("livro.pdf", f, "application/pdf")},
                   data={"tipo_documento": "romance"})
    assert r.status_code == 422
