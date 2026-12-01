"""
Rumen — app/rag.py
───────────────────────────────────────────────────────────────
Perguntas sobre os documentos indexados, com respostas citando as fontes.

  perguntar()  busca híbrida no índice → LLM responde só com base nos trechos,
               citando [n]; se os trechos não bastarem, diz isso.

CLI:
  python -m app.rag indexar livro.doc.json      (ou o .json de um job)
  python -m app.rag listar
  python -m app.rag buscar  "o que é a equação de Bellman?"
  python -m app.rag perguntar "o que é a equação de Bellman?"
  python -m app.rag remover <doc_id>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional

from app import llm
from app.indice import ErroIndice, Indice


SCHEMA_RESPOSTA = {
    "type": "object",
    "properties": {
        "resposta": {"type": "string"},
        "citacoes": {"type": "array", "items": {"type": "integer"}},
        "suficiente": {"type": "boolean"},
    },
    "required": ["resposta", "citacoes", "suficiente"],
}

PROMPT_RESPOSTA = """Responda à PERGUNTA usando somente os TRECHOS numerados abaixo.
- Cite as fontes no texto com [n], logo após a informação que vem do trecho n.
- Se os trechos não forem suficientes, diga claramente o que falta e marque suficiente=false.
- Não use conhecimento externo e não invente números, fórmulas ou nomes.
- Responda em {idioma}, de forma direta.
- citacoes: lista dos números dos trechos realmente usados.

PERGUNTA: {pergunta}

TRECHOS:
{trechos}"""


def _formatar_trecho(n: int, c: dict) -> str:
    local = f"{c['doc_titulo']}"
    if c["secao"]:
        local += " > " + " > ".join(c["secao"])
    if c["paginas"]:
        local += f" (p. {', '.join(map(str, c['paginas']))})"
    return f"[{n}] {local}\n{c['texto']}"


def perguntar(pergunta: str, k: int = 6, doc_ids: Optional[list] = None,
              idioma: str = "português", indice: Optional[Indice] = None,
              modelo: Optional[str] = None) -> dict:
    """`modelo` força um modelo do Ollama; sem ele, usa a ordem da tarefa "resposta"."""
    idx = indice or Indice()
    trechos = idx.buscar(pergunta, k=k, doc_ids=doc_ids)
    if not trechos:
        return {"resposta": "Nenhum trecho relevante encontrado no índice.",
                "suficiente": False, "fontes": [], "modelo": modelo or ""}

    prompt = PROMPT_RESPOSTA.format(
        idioma=idioma, pergunta=pergunta,
        trechos="\n\n".join(_formatar_trecho(i, c) for i, c in enumerate(trechos, 1)))
    r, modelo = llm.gerar_json("resposta", prompt, SCHEMA_RESPOSTA, max_tokens=900,
                               modelo=modelo)

    citadas = sorted({n for n in r.get("citacoes", []) if 1 <= n <= len(trechos)})
    fontes = [{
        "n": i, "citada": i in citadas, "chunk_id": c["id"], "doc_id": c["doc_id"],
        "documento": c["doc_titulo"], "secao": c["secao"], "paginas": c["paginas"],
        "tipo": c["tipo"], "score": c["score"], "trecho": c["texto"][:400],
    } for i, c in enumerate(trechos, 1)]
    return {"resposta": (r.get("resposta") or "").strip(), "suficiente": bool(r.get("suficiente")),
            "fontes": fontes, "modelo": modelo}


# ══════════════════════════════════════════════════════════════
# Carregamento de documentos (saídas da CLI ou de jobs)
# ══════════════════════════════════════════════════════════════

def carregar_documento(caminho: str) -> dict:
    """Aceita o .json completo de um job, ou o par <nome>.doc.json + <nome>.jsonl da CLI."""
    p = Path(caminho)
    d = json.loads(p.read_text("utf-8"))
    if "chunks" not in d:
        jsonl = p.with_name(p.name.replace(".doc.json", ".jsonl"))
        if not jsonl.exists():
            raise ErroIndice(f"Chunks não encontrados: esperado {jsonl}")
        d["chunks"] = [json.loads(l) for l in jsonl.read_text("utf-8").splitlines() if l.strip()]
    if not str(d.get("schema", "")).startswith("rumen.documento/"):
        raise ErroIndice(f"{caminho} não é um documento do Rumen.")
    return d


# ══════════════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════════════

def main(argv=None):
    from app import config
    config.carregar_env()   # chaves de API do .env local
    p = argparse.ArgumentParser(prog="python -m app.rag", description="Índice e perguntas (RAG)")
    p.add_argument("--indice", help="Arquivo do índice (padrão: RUMEN_INDICE)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("indexar", help="Indexa .doc.json (CLI) ou .json (job)")
    s.add_argument("arquivos", nargs="+")
    sub.add_parser("listar", help="Lista documentos indexados")
    s = sub.add_parser("remover", help="Remove um documento do índice")
    s.add_argument("doc_id")
    for nome in ("buscar", "perguntar"):
        s = sub.add_parser(nome)
        s.add_argument("pergunta")
        s.add_argument("-k", type=int, default=6)
        s.add_argument("--doc", action="append", dest="doc_ids", help="Restringe a um doc_id")
        if nome == "buscar":
            s.add_argument("--modo", choices=["hibrido", "semantico", "palavras"], default="hibrido")
    args = p.parse_args(argv)

    try:
        idx = Indice(args.indice)
        if args.cmd == "indexar":
            for arq in args.arquivos:
                r = idx.indexar(carregar_documento(arq))
                print(f"✅ {arq}: {r['chunks']} chunks ({r['com_embedding']} com embedding) → {r['doc_id']}")
        elif args.cmd == "listar":
            for d in idx.documentos():
                print(f"{d['doc_id']}  {d['total_chunks']:5d} chunks  {d['titulo']}  ({d['nome']})")
        elif args.cmd == "remover":
            print("✅ removido" if idx.remover(args.doc_id) else "⚠️  doc_id não encontrado")
        elif args.cmd == "buscar":
            for i, c in enumerate(idx.buscar(args.pergunta, k=args.k, doc_ids=args.doc_ids,
                                             modo=args.modo), 1):
                print(f"\n[{i}] score={c['score']} {c['contexto']} p.{c['paginas']} {c['busca']}")
                print("    " + c["texto"][:300].replace("\n", " "))
        elif args.cmd == "perguntar":
            r = perguntar(args.pergunta, k=args.k, doc_ids=args.doc_ids, indice=idx)
            print(f"\n{r['resposta']}\n")
            if not r["suficiente"]:
                print("⚠️  Os trechos encontrados podem não bastar para uma resposta completa.\n")
            for f in r["fontes"]:
                if f["citada"]:
                    print(f"[{f['n']}] {f['documento']} > {' > '.join(f['secao'])} (p. {f['paginas']})")
    except (ErroIndice, llm.ErroLLM) as e:
        print(f"❌ {e}")
        sys.exit(2)


if __name__ == "__main__":
    main()
