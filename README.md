# ⚡ Achadinhos Flash

![Status](https://img.shields.io/badge/status-em%20operação-16a34a?style=flat-square)
![Hugo](https://img.shields.io/badge/hugo-v0.170%2B%20extended-ff4088?logo=hugo&logoColor=white&style=flat-square)
![Theme](https://img.shields.io/badge/tema-Blowfish%20(Modules)-3b82f6?style=flat-square)
![Search](https://img.shields.io/badge/busca-Pagefind%20(WASM)-0ea5e9?style=flat-square)
![Build](https://img.shields.io/badge/build-panicOnWarning-16a34a?style=flat-square)
![Deploy](https://img.shields.io/badge/deploy-Cloudflare%20Pages-f38020?logo=cloudflarepages&logoColor=white&style=flat-square)
![License](https://img.shields.io/badge/license-MIT-8532D3?logo=creativecommons&logoColor=white&style=flat-square)

> Portal estático de alta performance dedicado à curadoria editorial de promoções relâmpago, descontos verificados e achadinhos nas maiores lojas online do Brasil.

O **Achadinhos Flash** ([achadinhosflash.net.br](https://achadinhosflash.net.br/)) opera sob arquitetura **zero-backend** sobre **Hugo (Extended)**, **Blowfish** e **Pagefind**, combinando otimização automática de mídia em **WebP**, busca estática instantânea (`Ctrl+K` / `⌘K`), conformidade legal (**LGPD** e *Affiliate Disclosure*) e validação automatizada pré-deploy.

---

## 🛠️ Arquitetura & Mapa do Projeto

| Camada | Caminho / Ferramenta | Responsabilidade |
| :--- | :--- | :--- |
| **Core & Módulos** | `config/_default/hugo.toml` | Configuração base (`pt-br`), permalinks traduzidos (`/lojas/`, `/categorias/`, `/etiquetas/`) e mounts seletivos do Blowfish |
| **Navegação** | `config/_default/menus.pt-br.toml` | Cabeçalho principal, gatilho da busca modal e links institucionais/sociais do rodapé |
| **UI & Conversão** | `layouts/` + `assets/css/custom.css` | Shortcode `ficha-oferta` (com timestamp de verificação), página `404.html`, rodapé responsivo e paleta WCAG AA |
| **Ofertas (Bundles)** | `content/ofertas/<slug>/` | *Leaf Bundles* autocontidos (`index.md` + `feature.webp` processada via Hugo Pipes) |
| **Busca Estática** | `pagefind.yml` + `layouts/_default/busca.html` | Indexação pós-build (`public/pagefind/`) com filtros por Loja e Categoria + modal `⌘K` sob demanda |
| **Garimpo & Planilha** | `garimpo/garimpo.csv` + `scripts/gerador-gplan.js` | Base CSV fora de `data/` (evita conflito com o Hugo) e script Apps Script para configurar abas `garimpo` e `taxonomia` |
| **Pipeline & IA** | `scripts/processar-lote.sh` + `scripts/importar-garimpo.py` | Orquestração em lote, slugs SEO (`gerar-slugs-seo.py`), deduplicação, corpo via IA (`gerar-corpo-oferta.py`) e validação |
| **Auditoria de Fluxo** | `scripts/auditar-fluxo.py` + `scripts/validar-build.sh` | Checagem de integridade do pipeline, ausência de CSV em `data/`, auditoria de ofertas e build estático |
| **Automação CLI** | `scripts/nova-oferta.sh` + `scripts/build-busca.sh` | Criação atômica de rascunhos, auditoria anti-placeholder (`--check`), conversão WebP e indexação Pagefind |
| **Dados & Filas** | `data/{publicacoes-estado,social-queue,sharing,repoColors}.json` | Estado de publicações, fila social, compartilhamento e dados auxiliares do tema/pipeline |
| **Compliance** | `content/{sobre,privacidade,termos}.md` | Metodologia de verificação, LGPD, política de cookies e declarações obrigatórias de afiliados |
| **Edge & Segurança** | `static/_headers` + `static/_redirects` | CSP compatível com WASM, HSTS, políticas de cache do Pagefind/WebP e redirecionamentos 301 |
| **Cache & Saída** | `resources/_gen/` + `public/` | Artefatos WebP pré-compilados no Git e saída estática gerada pelo Hugo + Pagefind |

---

## 🚀 Operação Local

### Pré-requisitos
- **Hugo Extended** (`v0.170+`) e **Go** (`1.21+`, para resolução de *Hugo Modules*)
- **Python 3**, **`curl`** e **`file`** (para sanitização, validação MIME e scripts de lote)
- **`cwebp`** (`libwebp`) ou **`magick`** (para conversão automática de imagens para WebP)
- Binário nativo **`pagefind`** (`v1.3.0`) ou **Node.js/npx** (para indexação local da busca)
- Variável **`GEMINI_API_KEY`** configurada no ambiente ou em `.env` (com fallback local quando ausente)

### Fluxo de Trabalho

```bash
# 1. Clonar o repositório e baixar os módulos do tema
git clone [https://github.com/bizumatica/achadinhosflash.git](https://github.com/bizumatica/achadinhosflash.git)
cd achadinhosflash && hugo mod get

# 2. Auditar integridade do fluxo antes de processar lotes
python3 scripts/auditar-fluxo.py

# 3. Simular e executar o processamento do lote CSV (fora de data/)
./scripts/processar-lote.sh --csv garimpo/garimpo.csv --dry-run
./scripts/processar-lote.sh --csv garimpo/garimpo.csv

# 4. (Opcional) Criar oferta avulsa no modo interativo
./scripts/nova-oferta.sh

# 5. Rodar auditoria anti-placeholder + build estático + índice Pagefind + servidor local
./scripts/build-busca.sh --serve

# 6. Validar pipeline completo antes de sincronizar e publicar no Git
./scripts/validar-build.sh && hugo --gc --minify --panicOnWarning
git status
git pull --rebase origin main

```

---

## 🔒 Segurança & Boas Práticas

* **Links Externos:** Todos os links de afiliados utilizam `rel="nofollow sponsored noopener noreferrer"` e são validados contra URLs locais/privadas ou malformadas.
* **Trava Anti-Placeholder:** `./scripts/nova-oferta.sh --check` impede o build caso existam ofertas publicadas com texto-modelo, preços zerados, links genéricos ou ausência de `preco_verificado_em`.
* **CSV Fora de `data/`:** Arquivos `.csv` de garimpo residem em `garimpo/garimpo.csv` para evitar erro de tipo no Hugo (`unexpected data type [][]string`).
* **Headers de Edge:** `static/_headers` aplica `CSP` (com `'wasm-unsafe-eval'` para o Pagefind), `HSTS`, `X-Frame-Options: DENY` e controle de cache diferenciado para `/pagefind/pagefind-entry.json`.
* **Higiene de Segredos e Temporários:** Arquivos `.env*`, chaves privadas (`*.pem`, `*.key`), rascunhos temporários (`dados-oferta.txt`, `titulos.txt`), `.hugo_build.lock` e diretórios temporários (`tmp/`) são bloqueados via `.gitignore` — sempre confira `git status` antes do commit.

---

**Mantenedor:** Julio Prata ([bizumatica](https://github.com/bizumatica)) · **Status:** Em produção no Cloudflare Pages ([achadinhosflash.net.br](https://achadinhosflash.net.br/)).

```

```