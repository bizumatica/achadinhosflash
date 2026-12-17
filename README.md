# ⚡ Achadinhos Flash

![Status](https://img.shields.io/badge/status-em%20operação-16a34a?style=flat-square)
![Hugo](https://img.shields.io/badge/hugo-v0.170%2B%20extended-ff4088?logo=hugo&logoColor=white&style=flat-square)
![Theme](https://img.shields.io/badge/tema-Blowfish%20(Modules)-3b82f6?style=flat-square)
![Search](https://img.shields.io/badge/busca-Pagefind%20(WASM)-0ea5e9?style=flat-square)
![Build](https://img.shields.io/badge/build-panicOnWarning-16a34a?style=flat-square)
![Deploy](https://img.shields.io/badge/deploy-Cloudflare%20Pages-f38020?logo=cloudflarepages&logoColor=white&style=flat-square)
![License](https://img.shields.io/badge/license-MIT-8532D3?logo=creativecommons&logoColor=white&style=flat-square)

> Portal estático de alta performance dedicado à curadoria editorial de promoções relâmpago, descontos verificados e achadinhos nas maiores lojas online do Brasil.

O **Achadinhos Flash** ([achadinhosflash.net.br](https://achadinhosflash.net.br/)) opera sob arquitetura **zero-backend** sobre **Hugo (Extended)**, **Blowfish** e **Pagefind**, combinando otimização automática de mídia em **WebP**, busca estática instantânea (`Ctrl+K` / `⌘K`), conformidade legal (**LGPD** e *Affiliate Disclosure*), validação automatizada pré-deploy e distribuição contínua via Telegram e redes sociais.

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
| **Auditoria de Fluxo** | `scripts/auditar-fluxo.py` + `scripts/validar-build.sh` | Checagem de integridade do pipeline, ausência de CSV em `data/`, auditoria de ofertas e build estático (`--strict --clean`) |
| **Sync & Distribuição** | `scripts/sync-precos.py` + `scripts/postar-telegram.py` + `scripts/preparar-social.py` | Sync de preços (Amazon PA-API 5.0), bot do Telegram com cadência dinâmica e fila/publicação social (`postar-pinterest.py` / `postar-tiktok.py`) |
| **CI/CD & Agendamento** | `.github/workflows/pipeline.yml` + `cron-job.org` | Workflow automatizado (`validate-build-and-distribute`) disparado via `workflow_dispatch` externo (`5,35 7-20 * * *` BRT) e fallback `schedule` |
| **Automação CLI** | `scripts/nova-oferta.sh` + `scripts/build-busca.sh` | Criação atômica de rascunhos, auditoria anti-placeholder (`--check`), conversão WebP e indexação Pagefind |
| **Dados & Filas** | `data/{publicacoes-estado,social-queue,sharing,repoColors}.json` | Estado de publicações (`last_posted_price_cents` e `price_drop_alert_sent`), fila social, compartilhamento e dados auxiliares |
| **Compliance** | `content/{sobre,privacidade,termos}.md` | Metodologia de verificação, LGPD, política de cookies e declarações obrigatórias de afiliados |
| **Edge & Segurança** | `static/_headers` + `static/_redirects` | CSP compatível com WASM, HSTS, políticas de cache do Pagefind/WebP e redirecionamentos 301 |
| **Cache & Saída** | `resources/_gen/` + `public/` | Artefatos WebP pré-compilados no Git e saída estática gerada pelo Hugo + Pagefind |

### Fluxo Ponta a Ponta

```mermaid
flowchart LR
    classDef etapa fill:#161b22,stroke:#30363d,color:#e6edf3,stroke-width:1.5px
    classDef ia fill:#1f2937,stroke:#3b82f6,color:#dbeafe,stroke-width:1.5px
    classDef orq fill:#0f291e,stroke:#10b981,color:#d1fae5,stroke-width:2px
    classDef estado fill:#1e1b4b,stroke:#6366f1,color:#e0e7ff,stroke-width:1.5px
    classDef alerta fill:#3f2c06,stroke:#d97706,color:#fef3c7,stroke-width:1.5px

    subgraph C1["1. Garimpo e Esteira Local"]
        direction TB
        A0["gerador-gplan.js<br/>garimpo/garimpo.csv (fora de data/)"]:::etapa
        B0["processar-lote.sh (.env seguro)<br/>importar-garimpo.py + slugs SEO + nova-oferta.sh"]:::orq
        B1["gerar-corpo-oferta.py (novos slugs)<br/>lead, ficha-oferta e 3 bullets"]:::ia
        B2["validar-build.sh --strict --clean<br/>git pull --rebase + push"]:::etapa
        A0 --> B0 --> B1 --> B2
    end

    subgraph C2["2. Gatilhos e CI/CD"]
        direction TB
        G0["cron-job.org (POST workflow_dispatch)<br/>5,35 7-20 * * * BRT | PAT actions:write<br/>fallback: schedule 10 10-23 * * * UTC"]:::orq
        D1["sync-precos.py (Amazon PA-API 5.0)<br/>min-age 45m | preco_por / preco_de"]:::etapa
        D2["validar-build.sh --strict --clean<br/>Hugo 0.170.0 + JSON-LD"]:::etapa
        D3["postar-telegram.py (--dynamic-pacing)<br/>35-120m, 07h-21h BRT | limit=1<br/>queda >= 5% (1 alerta/oferta)"]:::etapa
        D4["preparar-social.py<br/>Pinterest / TikTok opcionais (continue-on-error)"]:::etapa
        G0 --> D1 --> D2 --> D3 --> D4
    end

    subgraph C3["3. Estado, Social e Cuidados"]
        direction TB
        E1[("publicacoes-estado.json<br/>last_posted_price_cents, drop_sent, msg_id")]:::estado
        E2[("social-queue.json<br/>Rascunhos sociais")]:::estado
        F1["Curadoria e postagem social<br/>Commit CI [skip ci] + rebase local"]:::etapa
        F2["Renovar PAT antes de 29/07/2027<br/>Sem .env no Git | CSV fora de data/"]:::alerta
        E2 --> F1
        F1 -.-> F2
    end

    B2 --> D1
    D3 --> E1
    D4 --> E2
    F1 -.-> D1
```

---

## ⚙️ Automação & Distribuição (CI/CD)

- **Workflow:** `.github/workflows/pipeline.yml` (Hugo Extended `0.170.0` com cache) executa em sequência: `sync-precos.py` → `validar-build.sh --strict --clean` → `postar-telegram.py` → `preparar-social.py` → `ffmpeg` (condicional a `TIKTOK_ACCESS_TOKEN`) → `postar-pinterest.py` / `postar-tiktok.py` (`continue-on-error: true`) → commit/push de estado e preços (`[skip ci]`).
- **Disparo Externo:** `cron-job.org` envia HTTP `POST` (`workflow_dispatch`) para a API do GitHub com expressão `5,35 7-20 * * *` (`America/Sao_Paulo`), garantindo confiabilidade além do `schedule` nativo.
- **Cadência Dinâmica (Telegram):** janela diária `07h–21h BRT`, intervalo proporcional ao tempo restante e ao tamanho da fila com piso de `35 min` e teto de `120 min` (`--dynamic-pacing --limit 1`).
- **Alertas de Queda:** ofertas já publicadas são reenviadas apenas se houver queda de preço `>= 5.0%` em relação a `last_posted_price_cents` (limitado a 1 alerta por oferta via `price_drop_alert_sent`).
- **Sincronização de Preços:** `sync-precos.py` consulta automaticamente ofertas da **Amazon** (`draft: false`, `sync_preco: true` e `produto_id` preenchido) via PA-API 5.0, respeitando `--min-age-minutes 45`. Itens de outras lojas ou sem credenciais são ignorados sem quebrar o pipeline.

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

# 5. Testar o bot do Telegram em modo simulação (sem enviar nem gravar estado)
python3 scripts/postar-telegram.py \
  --start-hour 7 --end-hour 21 \
  --min-interval-minutes 35 --max-interval-minutes 120 \
  --dynamic-pacing --limit 1 --dry-run

# 6. Rodar auditoria anti-placeholder + build estático + índice Pagefind + servidor local
./scripts/build-busca.sh --serve

# 7. Validar pipeline completo antes de sincronizar e publicar no Git
./scripts/validar-build.sh --strict --clean
git status
git pull --rebase origin main
```

---

## 🔒 Segurança & Boas Práticas

- **Links Externos:** Todos os links de afiliados utilizam `rel="nofollow sponsored noopener noreferrer"` e são validados contra URLs locais/privadas ou malformadas.
- **Trava Anti-Placeholder:** `./scripts/nova-oferta.sh --check` impede o build caso existam ofertas publicadas com texto-modelo, preços zerados, links genéricos ou ausência de `preco_verificado_em`.
- **CSV Fora de `data/`:** Arquivos `.csv` de garimpo residem em `garimpo/garimpo.csv` para evitar erro de tipo no Hugo (`unexpected data type [][]string`).
- **Headers de Edge:** `static/_headers` aplica `CSP` (com `'wasm-unsafe-eval'` para o Pagefind), `HSTS`, `X-Frame-Options: DENY` e controle de cache diferenciado para `/pagefind/pagefind-entry.json`.
- **Token do `cron-job.org`:** Fine-grained PAT restrito ao repositório com escopo `actions: write` (expiração em **29/07/2027 BRT** — renovar com ~15 dias de antecedência).
- **Higiene de Segredos e Temporários:** Arquivos `.env*`, chaves privadas (`*.pem`, `*.key`), rascunhos temporários (`dados-oferta.txt`, `titulos.txt`), `.hugo_build.lock` e diretórios temporários (`tmp/`) são bloqueados via `.gitignore` — sempre confira `git status` antes do commit.

---

[![Mantenedor: Julio Prata (bizumatica)](https://img.shields.io/badge/mantenedor-Julio%20Prata%20%7C%20bizumatica-181717?style=flat-square&logo=github&logoColor=white)](https://github.com/bizumatica)
[![Portal: achadinhosflash.net.br](https://img.shields.io/badge/portal-achadinhosflash.net.br-f38020?style=flat-square&logo=cloudflare&logoColor=white)](https://achadinhosflash.net.br/)