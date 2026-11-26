# ⚡ Achadinhos Flash

![Status](https://img.shields.io/badge/status-em%20operação-16a34a?style=flat-square)
![Hugo](https://img.shields.io/badge/hugo-v0.167%2B%20extended-ff4088?logo=hugo&logoColor=white&style=flat-square)
![Theme](https://img.shields.io/badge/tema-Blowfish%20(Modules)-3b82f6?style=flat-square)
![Search](https://img.shields.io/badge/busca-Pagefind%20(WASM)-0ea5e9?style=flat-square)
![Build](https://img.shields.io/badge/build---panicOnWarning-16a34a?style=flat-square)
![Deploy](https://img.shields.io/badge/deploy-Cloudflare%20Pages-f38020?logo=cloudflarepages&logoColor=white&style=flat-square)
![License](https://img.shields.io/badge/license-MIT-8532D3?logo=creativecommons&logoColor=white&style=flat-square)

> Portal estático de alta performance dedicado à curadoria editorial de promoções relâmpago, descontos verificados e achadinhos nas maiores lojas online do Brasil.

O **Achadinhos Flash** (`https://achadinhosflash.net.br/`) opera sob arquitetura **zero-backend** sobre **Hugo (Extended)**, **Blowfish** e **Pagefind**, combinando otimização automática de mídia em **WebP**, busca estática instantânea (`Ctrl+K` / `⌘K`), conformidade legal (**LGPD** e *Affiliate Disclosure*) e validação automatizada pré-deploy[cite: 14].

---

## 🛠️ Arquitetura & Mapa do Projeto

| Camada | Caminho / Ferramenta | Responsabilidade |
| :--- | :--- | :--- |
| **Core & Módulos** | `config/_default/hugo.toml` | Configuração base (`pt-br`), permalinks traduzidos (`/lojas/`, `/categorias/`, `/etiquetas/`) e mounts seletivos do Blowfish[cite: 14] |
| **Navegação** | `config/_default/menus.pt-br.toml` | Cabeçalho principal, gatilho da busca modal e links institucionais/sociais do rodapé[cite: 14] |
| **Ofertas (Bundles)** | `content/ofertas/<slug>/` | *Leaf Bundles* autocontidos (`index.md` + `feature.webp` processada via Hugo Pipes)[cite: 14] |
| **Busca Estática** | `pagefind.yml` + `layouts/_default/busca.html` | Indexação pós-build (`public/pagefind/`) com filtros por Loja e Categoria + modal `⌘K` sob demanda |
| **Compliance** | `content/{sobre,privacidade,termos}.md` | Metodologia de verificação, LGPD, política de cookies e declarações obrigatórias de afiliados[cite: 14] |
| **UI & Conversão** | `layouts/` + `assets/css/custom.css` | Shortcode `ficha-oferta` (com timestamp de verificação), página `404.html`, rodapé responsivo e paleta WCAG AA[cite: 14] |
| **Automação CLI** | `scripts/nova-oferta.sh` + `scripts/build-busca.sh` | Criação atômica de rascunhos, auditoria anti-placeholder (`--check`), conversão WebP e indexação Pagefind[cite: 14] |
| **Edge & Segurança** | `static/_headers` + `static/_redirects` | CSP compatível com WASM, HSTS, políticas de cache do Pagefind/WebP e redirecionamentos 301 |
| **Cache de Build** | `resources/_gen/` | Artefatos WebP pré-compilados versionados no Git para deploys rápidos no Cloudflare Pages[cite: 14] |

---

## 🚀 Operação Local

### Pré-requisitos
* **Hugo Extended** (`v0.167+`) e **Go** (`1.21+`, para resolução de *Hugo Modules*)[cite: 14]
* **Python 3**, **`curl`** e **`file`** (para sanitização e validação MIME no `nova-oferta.sh`)[cite: 14]
* **`cwebp`** (`libwebp`) ou **`magick`** (para conversão automática de imagens para WebP)[cite: 14]
* Binário nativo **`pagefind`** (`v1.3.0`) ou **Node.js/npx** (para indexação local da busca)

### Fluxo de Trabalho

```bash
# 1. Clonar o repositório e baixar os módulos do tema
git clone [https://github.com/bizumatica/achadinhosflash.git](https://github.com/bizumatica/achadinhosflash.git)
cd achadinhosflash && hugo mod get

# 2. Criar uma nova oferta (modo interativo; gera Leaf Bundle em content/ofertas/ como draft: true)
./scripts/nova-oferta.sh

# 3. Editar content/ofertas/<slug>/index.md, preencher a curadoria e alterar para draft: false

# 4. Rodar auditoria anti-placeholder + build estático + índice Pagefind + servidor local
./scripts/build-busca.sh --serve

# 5. Validar pipeline completo de produção antes do git push
./scripts/nova-oferta.sh --check && hugo --gc --minify --panicOnWarning

```

---

## 🔒 Segurança & Boas Práticas

* **Links Externos:** Todos os links de afiliados utilizam `rel="nofollow sponsored noopener noreferrer"`.


* **Trava Anti-Placeholder:** `./scripts/nova-oferta.sh --check` impede o build caso existam ofertas publicadas com texto-modelo, preços zerados, links genéricos ou ausência de `preco_verificado_em`.
* **Headers de Edge:** `static/_headers` aplica `CSP` (com `'wasm-unsafe-eval'` para o Pagefind), `HSTS`, `X-Frame-Options: DENY` e controle de cache diferenciado para `/pagefind/pagefind-entry.json`.
* **Higiene de Segredos:** Arquivos `.env*`, chaves privadas (`*.pem`, `*.key`), `.hugo_build.lock` e diretórios temporários (`tmp/`) são bloqueados via `.gitignore`.



---

**Mantenedor:** Julio Prata ([bizumatica](https://github.com/bizumatica)) · **Status:** Em produção no Cloudflare Pages (`https://achadinhosflash.net.br/`).

```

---

### Validação Local

```bash
hugo --gc --minify --panicOnWarning

```