"""
Rumen — app/indice.py
───────────────────────────────────────────────────────────────
Índice local para RAG em um único arquivo SQLite:

  • chunks_vec  (sqlite-vec) → busca semântica pelos embeddings (bge-m3)
  • chunks_fts  (FTS5)       → busca por palavras (BM25): termos técnicos,
                               nomes, siglas que a busca semântica perde
  • busca híbrida            → as duas listas fundidas por Reciprocal Rank Fusion

Sem servidor: o arquivo fica em RUMEN_INDICE (padrão: RUMEN_DATA_DIR/indice.sqlite).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Literal, Optional

from app import llm
from app.config import DATA_DIR

CAMINHO_PADRAO = os.getenv("RUMEN_INDICE", str(DATA_DIR / "indice.sqlite"))
ModoBusca = Literal["hibrido", "semantico", "palavras"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (chave TEXT PRIMARY KEY, valor TEXT);
CREATE TABLE IF NOT EXISTS documentos (
    doc_id TEXT PRIMARY KEY, nome TEXT, titulo TEXT, tipo TEXT, sha256 TEXT,
    total_paginas INTEGER, total_chunks INTEGER, resumo TEXT, metadados TEXT,
    modelo_embedding TEXT, indexado_em REAL
);
CREATE TABLE IF NOT EXISTS chunks (
    rid INTEGER PRIMARY KEY, id TEXT UNIQUE, doc_id TEXT, indice INTEGER, tipo TEXT,
    texto TEXT, paginas TEXT, secao TEXT, contexto TEXT, enriquecimento TEXT, figuras TEXT
);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(doc_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    texto, contexto, extras, tokenize = 'unicode61 remove_diacritics 2'
);
"""


class ErroIndice(RuntimeError):
    pass


def _abrir(caminho: str) -> sqlite3.Connection:
    try:
        import sqlite_vec
    except ImportError as e:
        raise ErroIndice("Pacote sqlite-vec não instalado: pip install sqlite-vec") from e
    if caminho != ":memory:":
        Path(caminho).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(caminho, timeout=30)
    con.row_factory = sqlite3.Row
    con.enable_load_extension(True)
    sqlite_vec.load(con)
    con.enable_load_extension(False)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(_SCHEMA)
    return con


class Indice:
    def __init__(self, caminho: Optional[str] = None):
        self.caminho = caminho or CAMINHO_PADRAO
        self._con = _abrir(self.caminho)

    def fechar(self):
        self._con.close()

    @contextmanager
    def _tx(self):
        try:
            yield self._con
            self._con.commit()
        except Exception:
            self._con.rollback()
            raise

    # ── configuração do vetor (dimensão fixa por índice) ──────────
    def _meta(self, chave: str) -> Optional[str]:
        r = self._con.execute("SELECT valor FROM meta WHERE chave = ?", (chave,)).fetchone()
        return r[0] if r else None

    def _garantir_vetor(self, modelo: str, dimensao: int):
        atual_dim, atual_modelo = self._meta("dimensao"), self._meta("modelo_embedding")
        if atual_dim is None:
            self._con.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS chunks_vec USING vec0("
                f"embedding float[{int(dimensao)}] distance_metric=cosine)")
            self._con.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)",
                                  [("dimensao", str(dimensao)), ("modelo_embedding", modelo)])
        elif int(atual_dim) != dimensao or atual_modelo != modelo:
            raise ErroIndice(
                f"Índice criado com {atual_modelo} ({atual_dim} dims); documento usa "
                f"{modelo} ({dimensao} dims). Use outro arquivo de índice ou reindexe tudo.")

    def _tem_vetor(self) -> bool:
        return self._meta("dimensao") is not None

    # ── escrita ───────────────────────────────────────────────────
    def indexar(self, doc: dict) -> dict:
        """Indexa um documento do formato rumen.documento/v1 (substitui se já existir)."""
        chunks = doc.get("chunks") or []
        if not chunks:
            raise ErroIndice("Documento sem chunks.")
        com_vetor = [c for c in chunks if c.get("embedding")]
        emb = (doc.get("pipeline") or {}).get("embedding") or {}
        modelo = emb.get("modelo") or llm.MODELO_EMBED

        import sqlite_vec
        with self._tx() as con:
            if com_vetor:
                self._garantir_vetor(modelo, len(com_vetor[0]["embedding"]))
            self._remover(con, doc["doc_id"])
            con.execute(
                "INSERT INTO documentos VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (doc["doc_id"], doc.get("nome"), doc.get("titulo"), doc.get("tipo"),
                 doc.get("sha256"), doc.get("total_paginas"), len(chunks),
                 json.dumps(doc.get("resumo"), ensure_ascii=False) if doc.get("resumo") else None,
                 json.dumps(doc.get("metadados") or {}, ensure_ascii=False),
                 modelo if com_vetor else None, time.time()))
            for c in chunks:
                enr = c.get("enriquecimento") or {}
                cur = con.execute(
                    "INSERT INTO chunks (id, doc_id, indice, tipo, texto, paginas, secao, contexto,"
                    " enriquecimento, figuras) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (c["id"], doc["doc_id"], c["indice"], c["tipo"], c["texto"],
                     json.dumps(c["paginas"]), json.dumps(c["secao"], ensure_ascii=False),
                     c.get("contexto", ""), json.dumps(enr, ensure_ascii=False) if enr else None,
                     json.dumps(c.get("figuras") or [])))
                rid = cur.lastrowid
                extras = " ".join([enr.get("resumo", ""), *enr.get("palavras_chave", []),
                                   *enr.get("perguntas", [])])
                con.execute("INSERT INTO chunks_fts (rowid, texto, contexto, extras) VALUES (?,?,?,?)",
                            (rid, c["texto"], c.get("contexto", ""), extras))
                if c.get("embedding"):
                    con.execute("INSERT INTO chunks_vec (rowid, embedding) VALUES (?, ?)",
                                (rid, sqlite_vec.serialize_float32(c["embedding"])))
        return {"doc_id": doc["doc_id"], "chunks": len(chunks), "com_embedding": len(com_vetor)}

    def _remover(self, con, doc_id: str) -> int:
        rids = [r[0] for r in con.execute("SELECT rid FROM chunks WHERE doc_id = ?", (doc_id,))]
        for rid in rids:
            con.execute("DELETE FROM chunks_fts WHERE rowid = ?", (rid,))
            if self._tem_vetor():
                con.execute("DELETE FROM chunks_vec WHERE rowid = ?", (rid,))
        con.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
        con.execute("DELETE FROM documentos WHERE doc_id = ?", (doc_id,))
        return len(rids)

    def remover(self, doc_id: str) -> bool:
        with self._tx() as con:
            return self._remover(con, doc_id) > 0

    # ── leitura ───────────────────────────────────────────────────
    def documentos(self) -> list:
        rows = self._con.execute(
            "SELECT doc_id, nome, titulo, tipo, total_paginas, total_chunks, modelo_embedding,"
            " indexado_em, resumo IS NOT NULL AS tem_resumo FROM documentos ORDER BY indexado_em DESC")
        return [dict(r) for r in rows]

    def documento(self, doc_id: str) -> Optional[dict]:
        r = self._con.execute("SELECT * FROM documentos WHERE doc_id = ?", (doc_id,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["resumo"] = json.loads(d["resumo"]) if d["resumo"] else None
        d["metadados"] = json.loads(d["metadados"] or "{}")
        return d

    def _chunks_por_rid(self, rids: Iterable[int]) -> dict:
        rids = list(rids)
        if not rids:
            return {}
        q = ("SELECT c.*, d.titulo AS doc_titulo, d.nome AS doc_nome FROM chunks c "
             "JOIN documentos d USING (doc_id) WHERE c.rid IN (%s)" % ",".join("?" * len(rids)))
        saida = {}
        for r in self._con.execute(q, rids):
            c = dict(r)
            for k in ("paginas", "secao", "figuras"):
                c[k] = json.loads(c[k]) if c[k] else []
            c["enriquecimento"] = json.loads(c["enriquecimento"]) if c["enriquecimento"] else None
            saida[c.pop("rid")] = c
        return saida

    # ── busca ─────────────────────────────────────────────────────
    def _busca_vetorial(self, pergunta: str, n: int) -> list:
        if not self._tem_vetor():
            return []
        import sqlite_vec
        modelo = self._meta("modelo_embedding")
        vec = llm.embed(modelo, [pergunta])[0]
        rows = self._con.execute(
            "SELECT rowid, distance FROM chunks_vec WHERE embedding MATCH ? AND k = ?",
            (sqlite_vec.serialize_float32(vec), n))
        return [(r[0], 1 - r[1]) for r in rows]  # similaridade cosseno

    def _busca_palavras(self, pergunta: str, n: int) -> list:
        termos = re.findall(r"\w{2,}", pergunta.lower())
        if not termos:
            return []
        consulta = " OR ".join(f'"{t}"' for t in termos)
        rows = self._con.execute(
            "SELECT rowid, bm25(chunks_fts, 1.0, 0.5, 0.7) AS s FROM chunks_fts "
            "WHERE chunks_fts MATCH ? ORDER BY s LIMIT ?", (consulta, n))
        return [(r[0], -r[1]) for r in rows]

    def buscar(self, pergunta: str, k: int = 8, doc_ids: Optional[list] = None,
               modo: ModoBusca = "hibrido", incluir_sem_conteudo: bool = False) -> list:
        """
        Retorna os k chunks mais relevantes, com `score` e as posições em cada busca.
        Filtros (doc_ids, qualidade) são aplicados depois; por isso busca-se uma
        lista maior em cada método.
        """
        n = max(k * 8, 50)
        listas = {}
        if modo in ("hibrido", "semantico"):
            listas["semantico"] = self._busca_vetorial(pergunta, n)
        if modo in ("hibrido", "palavras"):
            listas["palavras"] = self._busca_palavras(pergunta, n)

        # Reciprocal Rank Fusion: robusto a escalas de score diferentes
        fusao: dict = {}
        detalhes: dict = {}
        for nome, lista in listas.items():
            for pos, (rid, s) in enumerate(lista, 1):
                fusao[rid] = fusao.get(rid, 0.0) + 1.0 / (60 + pos)
                detalhes.setdefault(rid, {})[nome] = {"posicao": pos, "score": round(s, 4)}

        ordem = sorted(fusao, key=fusao.get, reverse=True)
        dados = self._chunks_por_rid(ordem)
        resultado = []
        for rid in ordem:
            c = dados.get(rid)
            if not c or (doc_ids and c["doc_id"] not in doc_ids):
                continue
            if not incluir_sem_conteudo and (c["enriquecimento"] or {}).get("qualidade") == "sem_conteudo":
                continue
            c["score"] = round(fusao[rid], 5)
            c["busca"] = detalhes[rid]
            resultado.append(c)
            if len(resultado) >= k:
                break
        return resultado
