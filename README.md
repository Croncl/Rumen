# 🐄 Rumen

> *rumen* (latim) — o primeiro estômago dos ruminantes, onde o alimento é digerido em etapas.

Rumen engole documentos e os digere em etapas: extrai e estrutura o conteúdo de **PDFs**, **Jupyter Notebooks (`.ipynb`)** e imagens sem depender de nenhuma nuvem. Gera saídas prontas para LLMs (Claude, GPT etc.), HTML dark-theme e chunks para RAG. Com um Ollama local, descreve figuras, resume, gera embeddings e responde perguntas com citações. Tudo é exposto por CLI e por uma **API REST** (FastAPI).

---

## ✅ Capacidades

### PDF
| Recurso | Detalhe |
|---|---|
| Texto | PyMuPDF (rápido) ou pdftotext (layout fiel); OCR para scans |
| Figuras | Imagens embutidas e figuras vetoriais (diagramas, gráficos), em base64 ou disco |
| Legendas | Heurística por padrão textual (Fig., Tabela, Fonte:) |
| Tabelas | pdfplumber (dados brutos + HTML), com fallback por OCR |
| Fórmulas | Equações em destaque → LaTeX com pix2tex, opcional ([detalhes](#-fórmulas-em-latex)) |
| Headings | Sumário (bookmarks) do PDF ou tamanho de fonte relativo ao corpo |
| Metadados | Título, autor, criador, datas |
| Diagnóstico | Indica o melhor método de extração e o `formato_recomendado` |

### Jupyter Notebook (`.ipynb`)
| Recurso | Detalhe |
|---|---|
| Células Markdown | Texto completo; headings vêm dos `#` |
| Células de código | `source` limpo, sem `execution_count` ou IDs |
| Outputs | `stream` e `text/plain` (truncados em 1000 chars); `image/png` inline |

### Saídas
- **TXT / JSON / blocos** por tokens para envio gradual a um LLM (com imagens base64 no modo `blocos`).
- **HTML dark-theme** autocontido, com sidebar, figuras, tabelas e código.
- **Documento `rumen.documento/v1`** com chunks por seção para RAG ([detalhes](#-ingestão-para-rag--outras-aplicações)).
- **Imagens avulsas** (`.jpg`, `.png`, `.webp`) pela API.

---

## ⚙️ Instalação

```bash
python -m venv venv && source venv/bin/activate   # Windows: .\scripts\setup.ps1
pip install -r requirements.txt
```

Dependências de sistema, necessárias só para OCR e `--metodo visual` (PDFs escaneados):

| Sistema | Comando |
|---|---|
| Linux | `sudo apt install poppler-utils tesseract-ocr tesseract-ocr-por` |
| macOS | `brew install poppler tesseract` |
| Windows | [Tesseract (UB-Mannheim)](https://github.com/UB-Mannheim/tesseract/wiki) + adicionar ao `PATH` |

Para converter fórmulas em LaTeX (opcional; torch só de CPU, ~1 GB):

```bash
pip install -r requirements-formulas.txt
```

Para as etapas com LLM, instale o [Ollama](https://ollama.com) e baixe os modelos da [tabela de enriquecimento](#-enriquecimento-com-llms-locais-ollama).

---

## 🚀 Uso — CLI

```bash
python -m app.extractor <arquivo> [opções]     # Windows com venv: .\scripts\run.ps1 <arquivo> [opções]
```

```bash
python -m app.extractor livro.pdf --diagnostico                 # relatório, sem extrair
python -m app.extractor livro.pdf                               # texto → livro.txt
python -m app.extractor livro.pdf --modo json
python -m app.extractor livro.pdf --modo blocos --tokens 3000   # blocos de ~3000 tokens
python -m app.extractor livro.pdf --paginas 1,5,10-20 --modo blocos
python -m app.extractor livro.pdf --html --ocr-figuras
python -m app.extractor livro.pdf --headings
python -m app.extractor livro.pdf --figuras                     # livro_figuras/ + _metadados.json
python -m app.extractor livro.pdf --tabelas --tabelas-ocr
python -m app.extractor scan.pdf --metodo ocr
python -m app.extractor notebook.ipynb --modo blocos --tokens 2000 -o blocos_nb.json
python -m app.extractor livro.pdf --modo jsonl --completo --indexar   # RAG com LLM local
```

### Opções

| Argumento | Padrão | Descrição |
|---|---|---|
| `--output`, `-o` | auto | Arquivo de saída |
| `--modo` | `txt` | `txt` \| `json` \| `blocos` \| `jsonl` (documento + chunks para RAG) |
| `--paginas`, `-p` | todas | Ex.: `1-30`, `1,5,10-20` |
| `--metodo` | `auto` | `auto` \| `texto` \| `visual` \| `ocr` (PDF) |
| `--tokens` | 3000 (`blocos`) / 800 (`jsonl`) | Tokens máximos por bloco |
| `--overlap` | 0 (`blocos`) / 100 (`jsonl`) | Tokens repetidos entre blocos da mesma seção |
| `--dpi` | 300 | Resolução para rasterização/OCR |
| `--tamanho-min-img` | 5 | Tamanho mínimo de imagem, em KB |
| `--html` | — | HTML dark-theme com figuras e tabelas inline |
| `--figuras` | — | Salva figuras em disco |
| `--tabelas` / `--tabelas-ocr` | — | Tabelas em JSON / com fallback por OCR |
| `--headings` | — | Lista títulos detectados |
| `--ocr-figuras` | — | OCR nas figuras extraídas |
| `--diagnostico` | — | Exibe o relatório e encerra |
| `--formulas` | — | Fórmulas em destaque → LaTeX (só com `--modo jsonl`, PDF digital) |
| `--descrever-imagens`, `--enriquecer`, `--resumo`, `--embeddings`, `--completo`, `--indexar`, `--idioma` | — | Etapas com LLM (só com `--modo jsonl`) — ver abaixo |

### Métodos de extração (PDF)

| Método | Quando usar |
|---|---|
| `auto` | Decide com base no diagnóstico |
| `texto` | PDFs digitais (mais rápido e preciso) |
| `visual` | Encoding corrompido: gera imagens das páginas (`<nome>_imagens/`) |
| `ocr` | Scans de papel |

Na saída `txt`, as tabelas vêm entre `[INÍCIO CSV - TABELA ...]` e `[FIM CSV - TABELA ...]`, prontas para colar num `.csv`.

---

## 🐳 API Web (FastAPI)

```bash
uvicorn app.main:app --reload                    # http://localhost:8000  (outra porta: --port 8001)
```

Interface web em `/`, documentação interativa (Swagger) em `/docs`. A interface tem quatro abas:

- **📄 Extrair**: gera a saída de sempre (HTML, blocos JSON para LLM, texto ou diagnóstico), com a opção *Fórmulas em LaTeX*. Em *Também processar com IA*, dá para marcar biblioteca, enriquecimento, resumo e figuras. A saída fica pronta na hora, e a IA continua em segundo plano, com o progresso na mesma aba. Com nada marcado, o comportamento é o de antes.
- **📚 Biblioteca** e **💬 Perguntar**: documentos indexados e perguntas com citações.
- **⚙️ Configurações**: chaves de API e a ordem dos provedores de cada tarefa ([detalhes](#-apis-externas-e-fallback)).

| Método | Rota | Descrição |
|---|---|---|
| `GET` | `/health` | Status da API |
| `POST` | `/diagnostico` | Relatório do arquivo |
| `POST` | `/extract` | Texto (`txt` / `json` / `blocos`) |
| `POST` | `/html` | HTML dark-theme |
| `POST` | `/headings` | Headings |
| `POST` | `/figuras` | Figuras em ZIP ou JSON |
| `POST` | `/tabelas` | Tabelas (PDF; `tabelas_ocr=true` para OCR) |
| `POST` | `/ingest` | Documento + chunks para RAG (JSON ou JSONL) |
| `GET`/`PUT` | `/config` · `POST /config/testar` | Provedores, chaves (gravadas no `.env`) e ordem de uso por tarefa |
| `GET` | `/llm/modelos` | Modelos instalados no Ollama e quais servem para cada tarefa |
| `POST` | `/jobs` · `GET /jobs/{id}` · `GET /jobs/{id}/resultado` | Ingestão com LLM em segundo plano |
| `GET` | `/llm/status` | Ollama e modelos instalados |
| `POST` | `/buscar` · `/perguntar` | Busca híbrida e perguntas com citações |
| `GET`/`DELETE` | `/indice/documentos[/{doc_id}]` | Documentos indexados |

```bash
curl -F "arquivo=@livro.pdf" http://localhost:8000/diagnostico
curl -F "arquivo=@livro.pdf" -F "modo=blocos" -F "tokens=3000" -F "paginas=1-20" http://localhost:8000/extract
curl -F "arquivo=@livro.pdf" -F "paginas=1-20" -F "metodo=texto" -F "ocr_figuras=true" http://localhost:8000/html -o livro.html
curl -F "arquivo=@imagem.png" -F "metodo=ocr" http://localhost:8000/html -o imagem.html
curl -F "arquivo=@livro.pdf" -F "formato=zip" http://localhost:8000/figuras -o figuras.zip
```

Em Python:

```python
import requests

with open("livro.pdf", "rb") as f:
    r = requests.post("http://localhost:8000/extract", files={"arquivo": f},
                      data={"modo": "blocos", "tokens": 3000})
for bloco in r.json()["blocos"]:
    print(f"Bloco {bloco['bloco']} — {len(bloco['conteudo'])} chars")
```

### Docker

```bash
docker compose up --build      # primeira vez; depois, docker compose up
```

A imagem inclui o pix2tex (fórmulas em LaTeX), o que soma cerca de 1 GB. Para uma imagem mais leve, defina `COM_FORMULAS: "false"` em `docker-compose.yml`.

O container acessa o Ollama do host via `host.docker.internal`. No Linux, o Ollama precisa escutar fora do localhost (`OLLAMA_HOST=0.0.0.0` no serviço do Ollama).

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

### 📑 Fatiamento adaptativo por tipo de documento

O Rumen escolhe a estratégia de fatiamento pelo tipo de documento. Detecta o tipo automaticamente e, quando não reconhece nada específico, usa o fatiamento por seção de sempre.

| Tipo | Como é reconhecido | Como é fatiado |
|---|---|---|
| **Legislação** (leis, INs, decretos, portarias) | linhas começando com "Art. Nº", **em sequência** (1º, 2º, 3º…) | Por artigo, com §, incisos e alíneas juntos. Hierarquia Livro › Título › Capítulo › Seção como seção do trecho. Artigos curtos são agrupados. Artigo longo é dividido repetindo o início do caput ("Art. 8º Considera-se… (continuação)"). |
| **Ofício/nota** (ofícios, notas, memorandos, pareceres) | cabeçalho "Ofício nº", "Nota Técnica nº"… e "Assunto:" | Curto: 1 ou 2 trechos inteiros. Longo: por item numerado ("1.", "2.1."), com o assunto no contexto de cada trecho. |
| **Material de estudo** (livros, apostilas, manuais) | sumário (bookmarks) ou títulos | Por capítulo e seção (o comportamento de sempre). |
| **Slides** | páginas em paisagem com pouco texto | Um trecho por slide, juntando slides vizinhos muito curtos, com o título do slide como seção. |
| **Outro** | nenhum padrão claro | Por seção quando houver, senão por tamanho. |

- **Detecção conservadora.** A estratégia especial só é usada com sinal forte. Na legislação, os artigos precisam vir em sequência, e remissões ("nos termos do art. 12") nunca abrem trecho novo. Na dúvida, fica o comportamento atual.
- **Documentos mistos por região.** Numa norma com anexos, ou numa resolução seguida de um manual, só a parte em artigos é fatiada por artigo; o resto segue o critério normal.
- **O limite de tokens vale sempre.** Nenhum artigo, item ou slide é cortado ao meio se couber num trecho.
- **Metadados.** Cada trecho traz `itens` (por exemplo `["Art. 2º", "Art. 3º"]`), que também entram no `contexto` usado no embedding. O documento registra o tipo usado em `fatiamento`.
- **Escolha manual.** Campo *Tipo de documento* na interface; `tipo_documento` em `/ingest` e `/jobs`; `--tipo-documento` na CLI.
- Calibrado com 8 normas (937 artigos, nenhum perdido ou cortado sem necessidade), um ofício-circular, aulas em slides, um manual e artigos científicos. Para material de estudo e genérico, os trechos são idênticos aos de antes.

### 🧮 Fórmulas em LaTeX

Em artigos e livros técnicos, as equações saem do PDF como texto quebrado:
índices fora do lugar, frações desmontadas, símbolos soltos. Com `--formulas`
(CLI) ou `formulas=true` (`/ingest` e `/jobs`), as **fórmulas em destaque** (em
linha própria) são convertidas em LaTeX:

```bash
python -m app.extractor artigo.pdf --modo jsonl --formulas
curl -F "arquivo=@artigo.pdf" -F "formulas=true" http://localhost:8000/ingest
```

No texto do chunk, a fórmula aparece como parágrafo próprio, com o número da equação:

```
Here g(s) is a diffusivity function with the form

$$g(s)=\frac{1}{1+s^{2}/K^{2}},\quad K>0.$$ (1.1)
```

O documento ganha a lista `formulas` (cada chunk aponta para as suas em `formulas`):

```json
{"id": "eq-p2-2", "pagina": 2, "numero": "1.1", "latex": "g(s)=\\frac{1}{1+s^{2}/K^{2}},\\quad K>0.",
 "texto_original": "1 g(s) = 1 + s2/K2 , K > 0.", "bbox": [196.2, 177.7, 319.0, 201.2]}
```

Como funciona:

1. **Detecção, sem modelo.** As linhas com fonte matemática (Computer Modern,
   Latin Modern Math, STIX Math, Cambria Math…) ou símbolos matemáticos, e sem
   prosa ao lado, são agrupadas numa região. Equações no meio da frase (inline)
   ficam como estão.
2. **Reconhecimento** com o [pix2tex](https://github.com/lukas-blecher/LaTeX-OCR),
   que roda em Python, em CPU, sem Ollama. Leva cerca de 0,5 s por fórmula,
   mais uns 10 s para carregar o modelo uma vez. O recorte é feito numa resolução
   ajustada ao tamanho da fonte. Linhas de prosa coladas são pintadas de branco
   antes do OCR.
3. **Validação.** O LaTeX só entra se as chaves e os `\begin`/`\end` estiverem
   balanceados e não houver repetição em laço. Se falhar, o pix2tex tenta mais
   duas escalas. Se nenhuma passar, **fica o texto original**. Os resultados
   ficam no mesmo cache SQLite do LLM.

Limitações: só vale para **PDFs digitais**. Em scans (`--metodo ocr`) não há
informação de fonte para detectar as fórmulas. O OCR também erra: num artigo
típico, cerca de 80% das fórmulas viram LaTeX correto ou quase correto. Por
isso o `texto_original` é sempre mantido. A interface web renderiza as fórmulas
com KaTeX.

O tamanho máximo de upload é configurável com `RUMEN_MAX_UPLOAD_MB` (padrão: 200).

## 🤖 Enriquecimento com LLMs (local ou APIs externas)

Etapas opcionais sobre a ingestão. O texto original dos chunks **nunca é reescrito**: o LLM só acrescenta campos.

| Etapa | O que faz | Modelo padrão |
|---|---|---|
| `descrever_figuras` (CLI: `--descrever-imagens`) | Captura imagens embutidas **e figuras vetoriais** (diagramas, gráficos, grids) e as descreve usando o texto da página como contexto. Cada descrição vira um chunk `tipo: "figura"`. | `gemma4:12b` |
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

- **Trechos sem conteúdo não vão para a IA.** Antes de enriquecer, uma heurística identifica trechos que são inteiramente sumário, índice remissivo ou lista de referências. Eles são marcados como `sem_conteudo` (com `pulado` indicando o tipo), ficam fora da busca, como já acontecia quando o LLM os classificava assim, e não gastam chamada. A heurística é conservadora: trechos mistos (fim de capítulo seguido do início das referências) e cabeçalhos de artigo continuam indo para a IA. Calibrada em artigos, livros, um manual e uma instrução normativa, sem nenhum falso positivo. O card do job mostra quantos foram pulados.
- Todas as respostas passam por **cache em SQLite**, com chave por modelo, versão do prompt e entrada. Reprocessar o mesmo arquivo é quase instantâneo.
- O processamento para após 3 falhas seguidas (Ollama fora do ar, por exemplo) e verifica os modelos **antes** de começar.
- Os modelos locais padrão são configuráveis por variável de ambiente: `OLLAMA_URL`, `RUMEN_MODELO_TEXTO`, `RUMEN_MODELO_RESUMO`, `RUMEN_MODELO_VISAO`, `RUMEN_MODELO_EMBED`, `RUMEN_CACHE`, `RUMEN_DATA_DIR`.

### ☁️ APIs externas e fallback

Além do Ollama, cada tarefa pode usar APIs externas compatíveis com OpenAI:

| Provedor | Variável | Grátis? | Modelo sugerido |
|---|---|---|---|
| Groq | `GROQ_API_KEY` | sim | `openai/gpt-oss-120b` |
| Google Gemini | `GEMINI_API_KEY` | sim | `gemini-3.5-flash-lite` (também descreve figuras) |
| OpenRouter | `OPENROUTER_API_KEY` | sim, com restrição (50 req/dia) | `openrouter/free` |
| DeepSeek | `DEEPSEEK_API_KEY` | não | `deepseek-flash` |
| Mistral | `MISTRAL_API_KEY` | sim, com restrição (plano Experiment) | `mistral-small-latest` (também descreve figuras), `mistral-medium-latest` |
| ModelScope | `MODELSCOPE_API_KEY` | sim, com restrição (~2.000 chamadas/dia, 500 por modelo) | `Qwen/Qwen3.8-27B` (também descreve figuras), `Qwen/Qwen3.5-122B-A10B` |
| Hugging Face | `HF_TOKEN` | não (exige créditos) | `openai/gpt-oss-120b` |

As cotas gratuitas mudam com frequência. Confira as da sua conta no painel de cada provedor.

- **Ordem por tarefa.** *Enriquecer trechos*, *Resumo*, *Descrever figuras* e *Perguntas* têm, cada uma, uma lista ordenada de provedor e modelo. A chamada vai para o primeiro da lista. Se ele falhar (cota esgotada, HTTP 429, fora do ar, JSON inválido), passa para o próximo. Um provedor sem chave é pulado. Depois de um 429, o provedor fica em pausa pelo tempo do `Retry-After`.
- **Padrão: só local.** Sem configuração, tudo roda no Ollama, como antes. O botão *Usar APIs gratuitas* aplica a ordem Groq → Gemini → Mistral → ModelScope → OpenRouter → Ollama.
- **Privacidade.** Com uma API externa na lista, o texto dos trechos (e as imagens, em *Descrever figuras*) é enviado ao provedor.
- **Chaves no `.env`.** Na aba Configurações, você escolhe o provedor, cola a chave e ela é gravada no `.env` local (raiz do projeto, ou `RUMEN_ENV_FILE`; no Docker, `/data/.env`), com permissão 600 e já ignorado pelo git. Passa a valer na hora e é carregada de novo ao iniciar a API e as CLIs. Depois disso, a interface e a API só informam **se** a chave existe e de onde veio, nunca o valor. Uma variável definida no shell antes de iniciar tem precedência e não pode ser trocada pela interface.
- **Modelos locais.** Para o Ollama, o modelo é escolhido numa lista com o que está instalado, filtrada pela capacidade que o próprio Ollama informa: modelos de texto para enriquecer, resumo e perguntas; só modelos com visão para descrever figuras. Os de embedding não aparecem nessas listas.
- **Segurança.** A API não tem senha. Por isso o CORS fica fechado (só a própria interface usa a API; para liberar outras origens, use `RUMEN_CORS`) e o Docker publica a porta só em `127.0.0.1`.
- **ModelScope tem dois sites**, e o token só vale naquele em que foi criado: modelscope.ai (internacional, `https://api-inference.modelscope.ai/v1`, o padrão) ou modelscope.cn (China). O site é escolhido no cartão da chave. Só esses dois endereços oficiais são aceitos.
- **Erros de conta** (401 chave inválida, 402 sem crédito ou assinatura, 403 acesso negado) põem o provedor em pausa por 1 hora, para o job não insistir nele. Salvar uma chave nova ou um *Testar* bem-sucedido tira o provedor da pausa.
- **Embeddings ficam no Ollama** (`bge-m3`). Trocar o modelo exigiria reindexar a biblioteca, e a maioria das APIs gratuitas não oferece embeddings.
- Cada trecho registra qual provedor respondeu (`enriquecimento.modelo`, por exemplo `groq:openai/gpt-oss-120b`), e o cache guarda as respostas por provedor e modelo.

```bash
curl localhost:8000/config                                    # provedores e ordem (sem as chaves)
curl -X PUT localhost:8000/config -H "Content-Type: application/json" \
     -d '{"chaves": {"groq": "gsk_..."}, "tarefas": {"texto": [{"provedor": "groq", "modelo": "openai/gpt-oss-120b"}, {"provedor": "ollama", "modelo": "qwen3.5:4b"}]}}'
curl -X POST localhost:8000/config/testar -H "Content-Type: application/json" \
     -d '{"provedor": "groq", "modelo": "openai/gpt-oss-120b"}'
```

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

`/perguntar` responde **apenas** com base nos trechos encontrados, citando `[n]` e devolvendo as fontes (documento, seção e páginas). Quando os trechos não bastam, avisa (`"suficiente": false`). O modelo segue a ordem da tarefa *Perguntas*. O padrão local é o `qwen3.5:9b-mtp-q8_0` (`RUMEN_MODELO_RESPOSTA`), que leva cerca de 30–40 s por resposta em CPU. O índice fica em `RUMEN_INDICE` (padrão: `RUMEN_DATA_DIR/indice.sqlite`).


---

## 🧪 Testes

```bash
pip install pytest httpx
python -m pytest tests
```

Os testes usam um Ollama e APIs falsos e uma configuração temporária: não precisam de modelos, chaves nem internet.

---

## 📂 Estrutura do projeto

```
app/
├── extractor.py    # extração (PDF, .ipynb, imagens) + CLI
├── ingest.py       # documento rumen.documento/v1, figuras vetoriais, deduplicação
├── chunking.py     # chunks por seção com limite de tokens e overlap
├── fatiamento.py   # fatiamento adaptativo: legislação, ofício, slides, material
├── limpeza.py      # cabeçalhos/rodapés, hifenização, caracteres
├── formulas.py     # fórmulas em destaque → LaTeX (detecção + pix2tex)
├── enriquecer.py   # descrição de figuras, resumos, embeddings (Ollama)
├── llm.py          # cliente Ollama e APIs externas, fallback, cache SQLite
├── config.py       # provedores, chaves e ordem de uso por tarefa
├── jobs.py         # processamento em segundo plano
├── indice.py       # índice SQLite (sqlite-vec + FTS5)
├── rag.py          # busca híbrida e perguntas com citações + CLI
├── main.py         # API FastAPI
└── static/         # frontend web
scripts/            # setup.ps1 e run.ps1 (Windows)
tests/
Dockerfile, docker-compose.yml, requirements.txt
```
