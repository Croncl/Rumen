"""
Rumen — app/extractor.py
───────────────────────────────────────────────────────────────
CLI do motor de extração (a lógica fica em app/extracao/).

USO:
  python -m app.extractor livro.pdf
  python -m app.extractor livro.pdf --html
  python -m app.extractor notebook.ipynb --modo blocos --tokens 3000
  python -m app.extractor livro.pdf --diagnostico
"""

import argparse
import json
import os
import sys
from pathlib import Path

from app.extracao import (  # noqa: F401 — reexportados por compatibilidade
    diagnosticar, diagnosticar_ipynb, extrair_dados_ipynb, extrair_figuras,
    extrair_headings, extrair_metadados, extrair_tabelas, extrair_texto_com_fallback,
    extrair_texto_ocr, gerar_html, parse_paginas, rasterizar_paginas,
    salvar_blocos_para_claude, salvar_figuras_disco, salvar_json, salvar_txt)


def main():
    p = argparse.ArgumentParser(
        description="Extrai texto, figuras e tabelas de PDFs e IPYNB localmente.")
    p.add_argument("arquivo", help="Arquivo PDF ou Notebook (.ipynb)")
    p.add_argument("--output", "-o")
    p.add_argument("--modo", choices=["txt", "json", "blocos", "jsonl"], default="txt",
                   help="jsonl = documento normalizado + chunks para RAG (um por linha)")
    p.add_argument("--paginas", "-p",
                   help="Ex: '1-30' ou '1,5,10-20'")
    p.add_argument("--metodo", choices=["auto", "texto", "visual", "ocr"], default="auto")
    p.add_argument("--dpi", type=int, default=300,
                   help="DPI para rasterização/OCR (padrão: 300)")
    p.add_argument("--tokens", type=int, default=None,
                   help="Tokens máximos por bloco (padrão: 3000 em blocos, 800 em jsonl)")
    p.add_argument("--overlap", type=int, default=None,
                   help="Tokens repetidos entre blocos da mesma seção (padrão: 0 em blocos, 100 em jsonl)")
    p.add_argument("--tamanho-min-img", type=int, default=5,
                   help="Tamanho mínimo de imagem em KB (padrão: 5)")
    p.add_argument("--html", action="store_true",
                   help="Gera HTML dark-theme com figuras e tabelas inline")
    p.add_argument("--figuras", action="store_true",
                   help="Extrai figuras como arquivos de imagem")
    p.add_argument("--tabelas", action="store_true",
                   help="Extrai tabelas como JSON")
    p.add_argument("--tabelas-ocr", action="store_true",
                   help="Tentar extrair tabelas via OCR quando o método padrão falhar")
    p.add_argument("--headings", action="store_true",
                   help="Lista headings detectados por tamanho de fonte")
    p.add_argument("--ocr-figuras", action="store_true",
                   help="Aplica OCR nas figuras extraídas (requer pytesseract)")
    p.add_argument("--diagnostico", action="store_true",
                   help="Apenas exibe diagnóstico, sem extrair")
    p.add_argument("--tipo-documento", default="auto",
                   choices=["auto", "legislacao", "oficio", "material", "slides", "generico"],
                   help="Estratégia de fatiamento (só --modo jsonl): auto detecta pelo conteúdo")
    p.add_argument("--formulas", action="store_true",
                   help="Fórmulas em destaque → LaTeX com pix2tex (só --modo jsonl, PDF digital)")
    llm_grp = p.add_argument_group("LLM (Ollama) — só com --modo jsonl")
    llm_grp.add_argument("--descrever-imagens", action="store_true",
                         help="Modelo de visão descreve figuras (inclui figuras vetoriais)")
    llm_grp.add_argument("--enriquecer", action="store_true",
                         help="Resumo, palavras-chave e perguntas por chunk")
    llm_grp.add_argument("--resumo", action="store_true",
                         help="Resumo hierárquico seções → capítulos → documento (implica --enriquecer)")
    llm_grp.add_argument("--embeddings", action="store_true",
                         help="Embeddings de cada chunk (bge-m3)")
    llm_grp.add_argument("--completo", action="store_true",
                         help="Todas as etapas de LLM acima")
    llm_grp.add_argument("--indexar", action="store_true",
                         help="Indexa o resultado para busca/perguntas (python -m app.rag)")
    llm_grp.add_argument("--idioma", default="português",
                         help="Idioma das descrições/resumos (padrão: português)")
    args = p.parse_args()
    from app import config
    config.carregar_env()   # chaves de API do .env local

    if not os.path.exists(args.arquivo):
        print(f"❌ Arquivo não encontrado: {args.arquivo}")
        sys.exit(1)

    stem = Path(args.arquivo).stem
    ext = Path(args.arquivo).suffix.lower()
    is_ipynb = (ext == ".ipynb")

    print(f"\n📄 Analisando: {args.arquivo}")
    if is_ipynb:
        diag = diagnosticar_ipynb(args.arquivo)
        print(f"   Células:       {diag['paginas']}")
        print(f"   Tem imagens:   {'✅ Sim' if diag['tem_imagens'] else '—'}")
    else:
        diag = diagnosticar(args.arquivo)
        print(f"   Páginas:       {diag['paginas']}")
        print(f"   Texto OK:      {'✅' if diag['texto_extraivel'] else '❌ Não extraível'}")
        print(f"   Fontes OK:     {'✅' if diag['fontes_ok'] else '⚠️  Encoding corrompido'}")
        print(f"   Scan:          {'⚠️  Sim' if diag['parece_scan'] else '✅ Não'}")
        print(f"   Tem imagens:   {'✅ Sim' if diag['tem_imagens'] else '—'}")
        print(f"   Tem tabelas:   {'✅ Sim' if diag['tem_tabelas'] else '—'}")
        print(f"   Método sugeri: {diag['metodo_recomendado'].upper()}")
        
    if diag.get("metadados"):
        print(f"\n📋 Metadados:")
        for k, v in diag["metadados"].items():
            if v:
                print(f"   {k:20s}: {v}")

    if args.diagnostico:
        return

    paginas = parse_paginas(args.paginas) if args.paginas else None

    # ── Ingestão normalizada (RAG / integração com outras aplicações)
    if args.modo == "jsonl":
        from app import enriquecer as enr
        from app import ingest
        from app.formulas import ErroFormulas
        from app.llm import ErroLLM
        metodo_ing = args.metodo if args.metodo in ("auto", "texto", "ocr") else "auto"
        etapas = enr.Etapas(
            descrever_figuras=args.descrever_imagens or args.completo,
            enriquecer=args.enriquecer or args.completo,
            resumo=args.resumo or args.completo,
            embeddings=args.embeddings or args.completo)

        def _progresso(etapa, feito, total):
            fim = "\n" if feito >= total else ""
            print(f"\r   ⏳ {etapa:15s} {feito}/{total}", end=fim, flush=True)

        try:
            d = enr.executar(
                args.arquivo, etapas=etapas, idioma=args.idioma, progresso=_progresso,
                ingest_kwargs=dict(paginas=paginas, metodo=metodo_ing,
                                   tabelas_ocr=args.tabelas_ocr, ocr_figuras=args.ocr_figuras,
                                   tamanho_min_img=args.tamanho_min_img, dpi=args.dpi,
                                   formulas=args.formulas),
                chunk_kwargs=dict(max_tokens=args.tokens or 800,
                                  overlap_tokens=100 if args.overlap is None else args.overlap,
                                  tipo_documento=args.tipo_documento))
        except (ErroLLM, ErroFormulas) as e:
            print(f"\n❌ {e}")
            sys.exit(2)
        chunks = d.pop("chunks")
        saida = args.output or f"{stem}.jsonl"
        with open(saida, "w", encoding="utf-8") as f:
            f.write(ingest.para_jsonl(chunks))
        with open(Path(saida).with_suffix(".doc.json"), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        for aviso in d["avisos"]:
            print(f"   ⚠️  {aviso}")
        if args.indexar:
            from app.indice import Indice
            r = Indice().indexar({**d, "chunks": chunks})
            print(f"   🔎 Indexado: {r['chunks']} chunks ({r['com_embedding']} com embedding)")
        if d.get("resumo"):
            print(f"\n📝 Resumo do documento:\n{d['resumo']['documento']['resumo']}\n")
        fat = d.get("fatiamento") or {}
        if fat:
            origem = "detectado automaticamente" if fat.get("automatico") else "escolhido"
            print(f"   📑 Fatiamento: {fat['nome']} ({fat['como']}), {origem}")
            if fat.get("aviso"):
                print(f"   ⚠️  {fat['aviso']}")
        print(f"✅ {len(chunks)} chunks: {saida}  (+ {Path(saida).with_suffix('.doc.json')})")
        return

    # Extrair todos os dados
    if is_ipynb:
        resultado, figs_extraidas, headings_extraidos, metadados_extraidos = extrair_dados_ipynb(args.arquivo)
        tabs_extraidas = []
        metodo_usado = "texto"
    else:
        resultado = {}
        figs_extraidas = []
        tabs_extraidas = []
        headings_extraidos = []
        metadados_extraidos = extrair_metadados(args.arquivo)
        
        # ── Extração de texto PDF com fallback automático
        metodo = args.metodo if args.metodo != "auto" else diag["metodo_recomendado"]
        
        if metodo == "texto":
            # Usa fallback automático
            resultado, metodo_usado = extrair_texto_com_fallback(args.arquivo, paginas, dpi=args.dpi)
        elif metodo == "visual":
            pasta = f"{stem}_imagens"
            imgs = rasterizar_paginas(args.arquivo, paginas=paginas, dpi=args.dpi, pasta_saida=pasta)
            print(f"   ✅ {len(imgs)} imagens geradas em: {pasta}/")
            print("   📌 Envie as imagens ao Claude para leitura visual.")
            return
        elif metodo == "ocr":
            print(f"\n🔧 Método de extração: OCR (pytesseract)")
            resultado = extrair_texto_ocr(args.arquivo, paginas=paginas, dpi=args.dpi)
            metodo_usado = "ocr"
        else:
            resultado, metodo_usado = extrair_texto_com_fallback(args.arquivo, paginas, dpi=args.dpi)

    # ── Só headings
    if args.headings:
        print("\n🔍 Headings detectados:")
        heads = headings_extraidos if is_ipynb else extrair_headings(args.arquivo)
        for h in heads:
            indent = "  " * (h["nivel"]-1)
            lbl = "célula" if is_ipynb else "pág"
            print(f"  {lbl} {h['pagina']:4d} | h{h['nivel']} | {indent}{h['texto'][:70]}")
        return

    # ── Só figuras
    if args.figuras:
        print(f"\n🖼️  Extraindo figuras...")
        figs = figs_extraidas if is_ipynb else extrair_figuras(args.arquivo, paginas=paginas, tamanho_minimo_kb=args.tamanho_min_img, descrever_com_ocr=args.ocr_figuras)
        salvar_figuras_disco(figs, f"{stem}_figuras")
        return

    # ── Só tabelas
    if args.tabelas:
        if is_ipynb:
            print("\n⚠️ Tabelas não são suportadas em extração isolada de IPYNB.")
            return
        print(f"\n📊 Extraindo tabelas...")
        tabs = extrair_tabelas(args.arquivo, paginas=paginas, ocr_fallback=args.tabelas_ocr)
        saida = args.output or f"{stem}_tabelas.json"
        tabs_json = [{k: v for k, v in t.items() if k != "html"} for t in tabs]
        with open(saida, "w", encoding="utf-8") as f:
            json.dump(tabs_json, f, ensure_ascii=False, indent=2)
        print(f"✅ {saida}")
        return

    # ── HTML completo
    if args.html:
        print("\n🎨 Gerando HTML...")
        if not is_ipynb:
            if diag["tem_imagens"]:
                print("   Extraindo figuras para embed inline...")
                figs_extraidas = extrair_figuras(args.arquivo, paginas=paginas, tamanho_minimo_kb=args.tamanho_min_img, descrever_com_ocr=args.ocr_figuras)
            if diag["tem_tabelas"]:
                print("   Extraindo tabelas...")
                tabs_extraidas = extrair_tabelas(args.arquivo, paginas=paginas, ocr_fallback=args.tabelas_ocr)
            headings_extraidos = extrair_headings(args.arquivo)

        saida = args.output or f"{stem}.html"
        gerar_html(resultado, figs_extraidas, tabs_extraidas, headings_extraidos, metadados_extraidos, saida, is_ipynb=is_ipynb)
        return

    # ── Saída texto / json / blocos
    saida = args.output or f"{stem}.{'json' if args.modo == 'blocos' else args.modo}"
    print(f"\n💾 Salvando ({args.modo})...")
    
    if args.modo == "txt":
        # Extrair tabelas para incluir no TXT (apenas PDF)
        if not is_ipynb and diag.get("tem_tabelas"):
            print("   Extraindo tabelas para incluir no TXT...")
            tabs_extraidas = extrair_tabelas(args.arquivo, paginas=paginas, ocr_fallback=args.tabelas_ocr)
        salvar_txt(resultado, saida, tabelas=tabs_extraidas if not is_ipynb else None)
    elif args.modo == "json":
        # Extrair tabelas, headings e metadados para JSON estruturado
        if not is_ipynb:
            if diag.get("tem_tabelas"):
                print("   Extraindo tabelas...")
                tabs_extraidas = extrair_tabelas(args.arquivo, paginas=paginas, ocr_fallback=args.tabelas_ocr)
            headings_extraidos = extrair_headings(args.arquivo)
        salvar_json(resultado, saida, tabelas=tabs_extraidas if not is_ipynb else None,
                   headings=headings_extraidos if not is_ipynb else None,
                   metadados=metadados_extraidos if not is_ipynb else None)
    elif args.modo == "blocos":
        if not is_ipynb:
            headings_extraidos = extrair_headings(args.arquivo)
        salvar_blocos_para_claude(resultado, saida, args.tokens or 3000,
                                  headings=headings_extraidos, overlap=args.overlap or 0,
                                  is_ipynb=is_ipynb)

    total_chars  = sum(len(t) for t in resultado.values())
    total_tokens = total_chars // 4
    print(f"\n📊 Resultado:")
    lbl = "Células processadas" if is_ipynb else "Páginas processadas"
    print(f"   {lbl} : {len(resultado)}")
    print(f"   Método usado        : {metodo_usado if not is_ipynb else 'texto'}")
    print(f"   Caracteres totais   : {total_chars:,}")
    print(f"   Tokens estimados    : ~{total_tokens:,}")
    if total_tokens > 50_000:
        print(f"   💡 Grande demais para uma mensagem — use --modo blocos --tokens 3000")


if __name__ == "__main__":
    main()
