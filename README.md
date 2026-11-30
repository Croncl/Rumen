# 🐄 Rumen

> *rumen* (latim) — o primeiro estômago dos ruminantes, onde o alimento é digerido em etapas.

Rumen engole documentos e os digere em etapas: extrai e estrutura conteúdo de **PDFs**, **Jupyter Notebooks (.ipynb)** e imagens, gerando saídas prontas para consumo por LLMs (Claude, GPT, etc.) ou visualização em HTML dark-theme. Também expõe uma **API REST** via FastAPI.

---

## ✅ Capacidades

- Extração de texto (PyMuPDF / pdftotext)
- Extração de figuras (base64 → embed / salvar em disco)
- Extração de tabelas (pdfplumber)
- OCR em imagens (pytesseract — opcional)
- Extração de headings por tamanho de fonte
- Geração de HTML dark-theme auto-contido
- Geração de blocos JSON prontos para LLMs
- API HTTP com endpoints para diagnósticos, extração e download de figuras

---

## ⚙️ Instalação

### 1. Configurar ambiente (Windows — recomendado)

```powershell
.\scripts\setup.ps1
```

Isso cria um `venv` local e instala todas as dependências listadas em `requirements.txt`.

### 2. Instalação manual

```bash
pip install -r requirements.txt
```

Dependências externas (opcionais, para OCR/rasterização):

- Linux: `sudo apt install poppler-utils tesseract-ocr tesseract-ocr-por`
- macOS: `brew install poppler tesseract`
- Windows: instalar Tesseract (ex.: UB-Mannheim) e adicionar ao `PATH`

---

## 🚀 Uso

### CLI

```bash
python -m app.extractor <arquivo> [opções]
```

Exemplos comuns:

```bash
python -m app.extractor livro.pdf                # extrai como TXT (padrão)
python -m app.extractor livro.pdf --modo json     # gera JSON mapeando página→conteúdo
python -m app.extractor livro.pdf --modo blocos --tokens 3000
python -m app.extractor livro.pdf --paginas 1-50 --modo blocos
python -m app.extractor livro.pdf --tabelas           # extrai tabelas somente para JSON
python -m app.extractor livro.pdf --tabelas --tabelas-ocr  # tenta OCR para tabelas não detectadas
python -m app.extractor notebook.ipynb --html     # gera HTML dark-theme para notebook
python -m app.extractor livro.pdf --html --ocr-figuras
python -m app.extractor livro.pdf --diagnostico
```

No Windows com `venv`, use o wrapper:

```powershell
.\scripts\run.ps1 <arquivo> [opções]
```

---

## 📦 Opções principais (CLI)

- `--output`, `-o` : arquivo de saída
- `--modo` : `txt` | `json` | `blocos` (padrão: `txt`)
- `--paginas`, `-p` : seleção de páginas (ex.: `1-10`, `1,5,10-20`)
- `--metodo` : `auto` | `texto` | `visual` | `ocr` (padrão: `auto`)
- `--tokens` : tokens por bloco (modo `blocos`, padrão: 3000)
- `--dpi` : resolução para rasterização (visual)
- `--html` : gera HTML dark-theme auto-contido
- `--figuras` : salva figuras em disco
- `--tabelas` : extrai tabelas para JSON
- `--tabelas-ocr` : tenta extrair tabelas via OCR quando a extração padrão falhar
- `--headings` : lista headings detectados
- `--ocr-figuras` : aplica OCR nas figuras extraídas
- `--diagnostico` : apenas exibe diagnóstico

---

## 🐳 API Web (FastAPI)

O projeto inclui uma API HTTP com documentação automática (Swagger).

### Subir localmente (desenvolvimento)

```bash
# Instalar dependências (se ainda não fez)
pip install -r requirements.txt

# Rodar com hot-reload
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

A interface Web está disponível em `http://localhost:8000/`.

### Endpoints principais

- `GET /` — frontend web
- `GET /health` — status da API
- `POST /diagnostico` — diagnóstico do arquivo
- `POST /extract` — extrai texto (`txt`/`json`/`blocos`)
- `POST /html` — gera HTML dark-theme completo
- `POST /headings` — lista headings
- `POST /figuras` — baixa figuras (ZIP ou JSON)
- `POST /tabelas` — extrai tabelas (PDF only)
- `POST /tabelas` aceita `tabelas_ocr=true` para tentar OCR em tabelas não detectadas

---

## 🔌 Ingestão para RAG / outras aplicações

`POST /ingest` (API) e `--modo jsonl` (CLI) são a porta de entrada única: qualquer PDF,
`.ipynb` ou imagem vira um documento no formato estável **`rumen.documento/v1`**,
com chunks prontos para embeddings, agentes ou análises.

```bash
# API: documento completo (JSON) ou um chunk por linha (JSONL)
curl -F "arquivo=@livro.pdf" -F "max_tokens=800" -F "overlap=100" http://localhost:8000/ingest
curl -F "arquivo=@livro.pdf" -F "formato=jsonl" http://localhost:8000/ingest -o livro.jsonl

# CLI: gera livro.jsonl (chunks) + livro.doc.json (metadados, headings, figuras, tabelas)
python -m app.extractor livro.pdf --modo jsonl --tokens 800 --overlap 100
```

Cada chunk:

```json
{
  "id": "29741751a05ee5c9-0002",      // estável: hash do arquivo + posição
  "doc_id": "29741751a05ee5c9",
  "fonte": "livro.pdf",
  "tipo": "texto",                    // texto | tabela | figura
  "texto": "...",
  "tokens": 450,
  "paginas": [29, 30],
  "secao": ["State Values and Bellman Equation", "Motivating example 1"],
  "contexto": "livro > State Values and Bellman Equation > Motivating example 1",
  "figuras": ["fig-p29-1"]
}
```

Como os blocos são montados:

- **Por seção:** os títulos vêm do sumário (bookmarks) do PDF quando ele existe; senão, do tamanho da fonte. Cada seção começa um chunk novo.
- **Limite rígido de tokens:** parágrafos grandes são quebrados por frase. A contagem usa `tiktoken` se estiver instalado (`pip install tiktoken`); senão, chars/4.
- **Overlap:** quando um chunk é cortado no meio de uma seção, os últimos parágrafos se repetem no início do próximo.
- **Limpeza:** cabeçalhos/rodapés de página e números de página são removidos; palavras hifenizadas no fim da linha são reunidas.
- **Tabelas** viram chunks próprios em Markdown. **Figuras** ficam referenciadas por id (o base64 só sai com `imagens_base64=true`).
- O campo `contexto` serve para ser prefixado ao texto antes de gerar o embedding.

O tamanho máximo de upload é configurável com `RUMEN_MAX_UPLOAD_MB` (padrão: 200).

## 🤖 Enriquecimento com LLMs locais (Ollama)

Etapas opcionais sobre a ingestão. O texto original dos chunks **nunca é reescrito**: o LLM só acrescenta campos.

| Etapa | O que faz | Modelo padrão |
|---|---|---|
| `descrever_figuras` | Captura imagens embutidas **e figuras vetoriais** (diagramas, gráficos, grids) e as descreve usando o texto da página como contexto. Cada descrição vira um chunk `tipo: "figura"`. | `gemma4:12b` |
| `enriquecer` | Por chunk: `resumo`, `palavras_chave`, `perguntas` que ele responde e `qualidade` (`boa` / `ruidosa` / `sem_conteudo`). | `qwen3.5:4b` |
| `resumo` | Resumo hierárquico seções → capítulos → documento (map-reduce sobre os resumos dos chunks). | `qwen3.5:9b-mtp-q8_0` |
| `embeddings` | Vetor de `contexto + resumo + texto` de cada chunk. | `bge-m3:latest` |

```bash
# CLI
python -m app.extractor livro.pdf --modo jsonl --completo
python -m app.extractor livro.pdf --modo jsonl --enriquecer --embeddings

# API (em segundo plano — pode levar de minutos a mais de uma hora em CPU)
curl -F "arquivo=@livro.pdf" -F "descrever_figuras=true" http://localhost:8000/jobs
curl http://localhost:8000/jobs/<id>                    # progresso
curl http://localhost:8000/jobs/<id>/resultado -o livro.rumen.json
curl "http://localhost:8000/jobs/<id>/resultado?formato=jsonl" -o livro.jsonl
curl http://localhost:8000/llm/status                   # Ollama e modelos instalados
```

- Todas as respostas passam por **cache em SQLite**, com chave por modelo, versão do prompt e entrada. Reprocessar o mesmo arquivo é quase instantâneo.
- O processamento para após 3 falhas seguidas (Ollama fora do ar, por exemplo) e verifica os modelos **antes** de começar.
- Os modelos são configuráveis por variável de ambiente: `OLLAMA_URL`, `RUMEN_MODELO_TEXTO`, `RUMEN_MODELO_RESUMO`, `RUMEN_MODELO_VISAO`, `RUMEN_MODELO_EMBED`, `RUMEN_CACHE`, `RUMEN_DATA_DIR`.
- **Docker:** o container acessa o Ollama do host via `host.docker.internal`. No Linux, o Ollama precisa escutar fora do localhost (`OLLAMA_HOST=0.0.0.0` no serviço do Ollama).

## 🔎 RAG: busca e perguntas com citações

Os documentos processados vão para um índice local num único arquivo SQLite. A busca vetorial usa `sqlite-vec` e a busca por palavras usa FTS5, sem servidor. A **busca híbrida** combina:
- **semântica** (embeddings bge-m3): acha o significado, inclusive entre idiomas;
- **palavras** (BM25): acha termos exatos, como nomes, siglas e notação.

As duas listas são fundidas por *Reciprocal Rank Fusion*. Trechos marcados como `sem_conteudo` (sumários, índices) ficam fora.

```bash
# processar + indexar
python -m app.extractor livro.pdf --modo jsonl --completo --indexar
#   ou indexar uma saída existente
python -m app.rag indexar livro.doc.json

python -m app.rag listar
python -m app.rag buscar "equação de Bellman" -k 5
python -m app.rag perguntar "Qual a diferença entre valor de estado e retorno?"
python -m app.rag remover <doc_id>
```

API:

```bash
# jobs são indexados automaticamente (indexar=true por padrão)
curl -F "arquivo=@livro.pdf" http://localhost:8000/jobs

curl -X POST localhost:8000/buscar    -H "Content-Type: application/json" -d '{"pergunta": "equação de Bellman", "k": 5}'
curl -X POST localhost:8000/perguntar -H "Content-Type: application/json" -d '{"pergunta": "O que é valor de estado?"}'
curl localhost:8000/indice/documentos            # lista
curl localhost:8000/indice/documentos/<doc_id>   # metadados + resumo hierárquico
```

`/perguntar` responde **apenas** com base nos trechos encontrados, citando `[n]` e devolvendo as fontes (documento, seção e páginas). Quando os trechos não bastam, avisa (`"suficiente": false`). O modelo padrão é o `qwen3.5:9b-mtp-q8_0` (`RUMEN_MODELO_RESPOSTA`), e cada resposta leva cerca de 30–40 s em CPU. O índice fica em `RUMEN_INDICE` (padrão: `RUMEN_DATA_DIR/indice.sqlite`).

### Testes

```bash
pip install pytest httpx
python -m pytest tests
```

---

## 🔧 Exemplos com `curl` (API)

Diagnóstico:

```bash
curl -F "arquivo=@livro.pdf" http://localhost:8000/diagnostico
```

Blocos para LLM (Claude/GPT):

```bash
curl -F "arquivo=@livro.pdf" \
     -F "modo=blocos" \
     -F "tokens=3000" \
     http://localhost:8000/extract
```

Gerar HTML (salvar como arquivo):

```bash
curl -F "arquivo=@livro.pdf" \
     -F "paginas=1-20" \
     -F "metodo=texto" \
     -F "tamanho_min_img=5" \
     -F "ocr_figuras=false" \
     http://localhost:8000/html -o livro.html
```

Notas sobre `/html`:

- `paginas` aceita seleção como `1-20` ou `1,3,5-10`.
- `metodo` pode ser `auto`, `texto` ou `ocr`.
- `tamanho_min_img` é o tamanho mínimo (KB) para incluir imagens.
- `ocr_figuras` aplica OCR às imagens extraídas e inclui o texto no HTML.
- `tabelas_ocr` tenta extrair tabelas via OCR quando o PDF contém tabelas em imagem.

Baixar figuras como ZIP:

```bash
curl -F "arquivo=@livro.pdf" \
     -F "formato=zip" \
     http://localhost:8000/figuras -o figuras.zip
```

Notebook (blocos):

```bash
curl -F "arquivo=@notebook.ipynb" \
     -F "modo=blocos" \
     -F "tokens=2000" \
     http://localhost:8000/extract
```

---

## 📂 Estrutura do projeto

```
.
├── app/                      # Pacote Python principal
│   ├── __init__.py
│   ├── extractor.py          # Lógica de extração (PDF + .ipynb)
│   └── main.py               # FastAPI — API Web
│
├── materiais/                # PDFs, notebooks e arquivos de estudo
│   ├── *.pdf
│   ├── *.ipynb
│   └── *.txt
│
├── scripts/                  # Utilitários Windows
│   ├── setup.ps1             # Cria venv e instala dependências
│   └── run.ps1               # Inicia a API (suporta -Reload e -Port)
│
├── venv/                     # Ambiente virtual Python (não versionado)
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── .gitignore
└── README.md
```

---

## 📝 Notas rápidas

- A CLI principal é `python -m app.extractor`.
- A saída `txt` agora insere tabelas com blocos CSV marcados em:
  - `[INÍCIO CSV - TABELA ...]` / `[FIM CSV - TABELA ...]`
  - permitindo copiar o bloco direto para um arquivo `.csv`.
- A saída `json` inclui `tabelas` com dados, `html`, `fonte`, `bbox`, `top` e `page_height`.
- A API é implementada em `app/main.py` e consome a lógica de `app/extractor.py`.

---

## CHANGELOG

As mudanças recentes estão registradas em `CHANGELOG.md`.
# 🐄 Rumen

> *rumen* (latim) — o primeiro estômago dos ruminantes, onde o alimento é digerido em etapas.

Rumen engole documentos e os digere em etapas. Extrai e estrutura o conteúdo de arquivos **PDF** e **Jupyter Notebooks (`.ipynb`)** sem depender de nenhuma nuvem, gerando saídas prontas para consumo por LLMs (Claude, GPT, etc.) ou visualização em HTML dark-theme. Serve também como **API REST** via FastAPI.

---

## ✅ Capacidades

### PDF
| Recurso | Detalhe |
|---|---|
| Extração de texto | PyMuPDF (rápido) ou pdftotext (layout fiel) |
| Extração de figuras | Imagens embutidas salvas com base64 / disco |
| Detecção de legendas | Heurística por padrão textual (Fig., Tabela, Fonte:) |
| OCR em imagens | pytesseract — por, eng |
| Headings | Detecção por tamanho de fonte relativo ao corpo |
| Tabelas | pdfplumber — dados brutos + HTML estilizado |
| Metadados | Título, autor, criador, datas |
| HTML dark-theme | Sidebar navegável, figuras inline, tabelas, código |
| Blocos JSON | Chunking por tokens para envio gradual ao Claude, agora com imagens Base64 integradas. |
| Diagnóstico | Relatório completo do PDF, indicando o melhor método de extração e `formato_recomendado`. |

### Web / Multimodal
| Recurso | Detalhe |
|---|---|
| **Frontend Web** | Interface gráfica elegante (Dark Theme, Glassmorphism, Drag & Drop) acessível em `http://localhost:8000/` |
| **Multimodalidade** | O modo `blocos` embute as imagens detectadas diretamente em Base64 dentro do JSON. |
| **Imagens Avulsas** | Suporte para upload direto de imagens (`.jpg`, `.png`, `.webp`) para conversão pronta para IA. |

### Jupyter Notebook (`.ipynb`)
| Recurso | Detalhe |
|---|---|
| Células Markdown | Texto completo extraído |
| Células de Código | `source` limpo, sem `execution_count` ou IDs |
| Outputs de texto | `stream` e `text/plain` (truncados em 1000 chars) |
| Outputs de imagem | `image/png` embutido inline no HTML |
| Headings | Extraídos dos `#` do Markdown |
| HTML dark-theme | Blocos `<pre><code>` para código, figuras inline |
| Blocos JSON | Mesmo sistema de chunking do PDF |

---

## ⚙️ Instalação

### 1. Configurar ambiente (Windows — recomendado)

```powershell
.\scripts\setup.ps1
```

Isso cria um `venv` local e instala todas as dependências automaticamente.

### 2. Instalação manual

```bash
pip install pymupdf pdfplumber pillow pytesseract
```

#### Dependências opcionais (OCR e rasterização)

| Sistema | Comando |
|---|---|
| **Linux** | `sudo apt install poppler-utils tesseract-ocr tesseract-ocr-por` |
| **macOS** | `brew install poppler tesseract` |
| **Windows** | [Instalar Tesseract](https://github.com/UB-Mannheim/tesseract/wiki) + adicionar ao PATH |

> **OCR e `--metodo visual`** só são necessários para PDFs que são scans (imagens). Para PDFs com texto digital, as dependências do `pip` são suficientes.

---

## 🚀 Uso

### Sintaxe geral

```bash
python -m app.extractor <arquivo> [opções]
```

`<arquivo>` pode ser um `.pdf`, um `.ipynb` ou uma Imagem (`.jpg`, `.png`, etc. se usando a Web/API).

No Windows com `venv`, use o wrapper:

```powershell
.\scripts\run.ps1 <arquivo> [opções]
```

---

## 📖 Exemplos de uso

### PDFs

#### Extração básica (texto → .txt)
```bash
python -m app.extractor livro.pdf
```

#### Extração JSON estruturado
```bash
python -m app.extractor livro.pdf --modo json
```

#### Blocos para envio gradual ao Claude
```bash
python -m app.extractor livro.pdf --modo blocos --tokens 3000
```
> Gera um `.json` com array de blocos, cada um com no máximo ~3000 tokens (≈12 000 chars). Ideal para colar um bloco por vez no Claude.

#### Apenas as páginas 1 a 50
```bash
python -m app.extractor livro.pdf --paginas 1-50 --modo blocos --tokens 4000
```

#### Páginas específicas não contíguas
```bash
python -m app.extractor livro.pdf --paginas 1,5,10-20
```

#### Gerar HTML dark-theme completo (figuras + tabelas inline)
```bash
python -m app.extractor livro.pdf --html
```

#### HTML com OCR nas figuras
```bash
python -m app.extractor livro.pdf --html --ocr-figuras
```

#### Diagnóstico do PDF (sem extrair)
```bash
python -m app.extractor livro.pdf --diagnostico
```

#### Listar headings detectados
```bash
python -m app.extractor livro.pdf --headings
```

#### Extrair figuras para disco
```bash
python -m app.extractor livro.pdf --figuras
```
> Salva as imagens em `<nome>_figuras/` + `_metadados.json`.

#### Extrair tabelas para JSON
```bash
python -m app.extractor livro.pdf --tabelas
```

#### PDF que é scan (usar OCR de páginas inteiras)
```bash
python -m app.extractor scan.pdf --metodo ocr
```

#### Definir arquivo de saída customizado
```bash
python -m app.extractor livro.pdf --modo blocos -o minha_saida.json
```

---

### Jupyter Notebooks (`.ipynb`)

#### Extração básica (células → .txt)
```bash
python -m app.extractor notebook.ipynb
```

#### Blocos para o Claude
```bash
python -m app.extractor notebook.ipynb --modo blocos --tokens 2000
```

#### HTML dark-theme com código e gráficos inline
```bash
python -m app.extractor notebook.ipynb --html
```

#### Diagnóstico do notebook
```bash
python -m app.extractor notebook.ipynb --diagnostico
```

#### Listar headings das células Markdown
```bash
python -m app.extractor notebook.ipynb --headings
```

#### Extrair figuras (outputs de imagem) para disco
```bash
python -m app.extractor notebook.ipynb --figuras
```

---

## 🔧 Referência completa de opções

| Argumento | Tipo | Padrão | Descrição |
|---|---|---|---|
| `arquivo` | positional | — | Caminho para o `.pdf` ou `.ipynb` |
| `--output`, `-o` | string | auto | Caminho do arquivo de saída |
| `--modo` | `txt` \| `json` \| `blocos` | `txt` | Formato de saída de texto |
| `--paginas`, `-p` | string | todas | Páginas/células a processar. Ex: `1-30`, `1,5,10-20` |
| `--metodo` | `auto` \| `texto` \| `visual` \| `ocr` | `auto` | Método de extração de texto (PDF apenas) |
| `--tokens` | int | `3000` | Tamanho máximo de cada bloco (modo `blocos`) |
| `--dpi` | int | `150` | Resolução para rasterização (modo `visual`) |
| `--tamanho-min-img` | int | `5` | Tamanho mínimo de imagem a extrair, em KB |
| `--html` | flag | — | Gera HTML dark-theme completo |
| `--figuras` | flag | — | Extrai figuras para disco (sem extrair texto) |
| `--tabelas` | flag | — | Extrai tabelas para JSON (PDF apenas) |
| `--headings` | flag | — | Lista títulos detectados (sem extrair texto) |
| `--ocr-figuras` | flag | — | Aplica OCR nas figuras extraídas |
| `--diagnostico` | flag | — | Exibe relatório e encerra (sem extrair) |

---

## 📂 Arquivos de saída

| Operação | Arquivo gerado |
|---|---|
| `--modo txt` | `<nome>.txt` |
| `--modo json` | `<nome>.json` |
| `--modo blocos` | `<nome>.json` (array de blocos) |
| `--html` | `<nome>.html` |
| `--figuras` | `<nome>_figuras/` (imagens + `_metadados.json`) |
| `--tabelas` | `<nome>_tabelas.json` |
| `--metodo visual` | `<nome>_imagens/` (JPEGs das páginas) |

---

## 🧩 Métodos de extração de texto (PDF)

| Método | Quando usar |
|---|---|
| `auto` *(padrão)* | O script decide com base no diagnóstico |
| `texto` | PDFs digitais normais (mais rápido e preciso) |
| `visual` | PDFs com encoding corrompido — gera imagens para análise manual ou envio visual ao Claude |
| `ocr` | PDFs que são scans de papel — pytesseract lê as páginas rasterizadas |

---

## 💡 Fluxo recomendado para estudo com Claude

```bash
# 1. Diagnosticar o arquivo
python -m app.extractor livro.pdf --diagnostico

# 2. Gerar blocos de ~3000 tokens
python -m app.extractor livro.pdf --modo blocos --tokens 3000 -o blocos.json

# 3. No Claude: colar um bloco por vez e pedir resumo/análise
```

Para notebooks:
```bash
python -m app.extractor HandsOn-Q-Learning.ipynb --modo blocos --tokens 2000 -o blocos_nb.json
```

---

## 🗂️ Estrutura do projeto

```
.
├── app/                      # Pacote Python principal
│   ├── __init__.py
│   ├── extractor.py          # Lógica de extração (PDF + .ipynb)
│   └── main.py               # FastAPI — API Web
│
├── materiais/                # PDFs, notebooks e arquivos de estudo
│   ├── *.pdf
│   ├── *.ipynb
│   └── *.txt
│
├── scripts/                  # Utilitários Windows
│   ├── setup.ps1             # Cria venv e instala dependências
│   └── run.ps1               # Inicia a API (suporta -Reload e -Port)
│
├── venv/                     # Ambiente virtual Python (não versionado)
├── Dockerfile                # Container multi-stage: Tesseract + Poppler
├── docker-compose.yml        # Orquestração do container
├── requirements.txt          # Dependências Python
├── .gitignore
└── README.md
```

---

## 🐳 Docker — API Web (FastAPI)

O script pode ser servido como API HTTP via Docker, expondo todos os endpoints
com documentação interativa automática (Swagger).

### Subir a API

```bash
# Build + start (primeira vez)
docker compose up --build

# Execuções seguintes
docker compose up
```

A API ficará disponível em `http://localhost:8000`.

### Endpoints disponíveis

| Método | Rota | Descrição |
|---|---|---|
| `GET` | `/` | **Interface Web (Frontend)** interativa |
| `GET` | `/health` | Status da API |
| `GET` | `/docs` | Swagger UI interativo |
| `POST` | `/diagnostico` | Relatório do arquivo (inclui `formato_recomendado`) |
| `POST` | `/extract` | Extração de texto (txt / json / blocos) |
| `POST` | `/html` | HTML dark-theme completo |
| `POST` | `/headings` | Lista de headings |
| `POST` | `/figuras` | Figuras em ZIP ou JSON |
| `POST` | `/tabelas` | Tabelas em JSON (PDF only) |

### Exemplos com `curl`

#### Diagnóstico
```bash
curl -F "arquivo=@livro.pdf" http://localhost:8000/diagnostico
```

#### Blocos para o Claude
```bash
curl -F "arquivo=@livro.pdf" \
     -F "modo=blocos" \
     -F "tokens=3000" \
     http://localhost:8000/extract
```

#### Apenas páginas 1-20
```bash
curl -F "arquivo=@livro.pdf" \
     -F "modo=blocos" \
     -F "paginas=1-20" \
     -F "tokens=4000" \
     http://localhost:8000/extract
```

#### HTML dark-theme salvo em arquivo
```bash
curl -F "arquivo=@livro.pdf" \
     http://localhost:8000/html \
     -o livro.html
```

#### HTML com parâmetros (páginas, método, tamanho mínimo de figura, OCR nas figuras)
```bash
curl -F "arquivo=@livro.pdf" \
     -F "paginas=1-20" \
     -F "metodo=texto" \
     -F "tamanho_min_img=10" \
     -F "ocr_figuras=true" \
     http://localhost:8000/html \
     -o livro_p1-20.html
```

#### HTML a partir de uma imagem (ex.: OCR)
```bash
curl -F "arquivo=@imagem.png" \
     -F "metodo=ocr" \
     http://localhost:8000/html \
     -o imagem.html
```

#### Notebook
```bash
curl -F "arquivo=@notebook.ipynb" \
     -F "modo=blocos" \
     -F "tokens=2000" \
     http://localhost:8000/extract
```

#### Baixar figuras como ZIP
```bash
curl -F "arquivo=@livro.pdf" \
     -F "formato=zip" \
     http://localhost:8000/figuras \
     -o figuras.zip
```

### Python (requests)

```python
import requests

# Blocos para o Claude
with open("livro.pdf", "rb") as f:
    r = requests.post(
        "http://localhost:8000/extract",
        files={"arquivo": f},
        data={"modo": "blocos", "tokens": 3000},
    )
blocos = r.json()["blocos"]

# Iterar e enviar ao Claude um a um
for bloco in blocos:
    print(f"Bloco {bloco['bloco']} — {len(bloco['conteudo'])} chars")
```

### Sem Docker (desenvolvimento local)

```bash
# Instalar dependências
pip install -r requirements.txt

# Rodar API com hot-reload
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

---

## ❓ Problemas comuns

**`❌ Arquivo não encontrado`**
