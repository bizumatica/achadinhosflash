#!/usr/bin/env bash
# ==============================================================================
# SCRIPT: scripts/nova-oferta.sh
# DESCRIÇÃO: Automação CLI do portal Achadinhos Flash para criação atômica de
#            Leaf Bundles de ofertas (com taxonomia fechada, sanitização YAML,
#            validação monetária e conversão WebP) e auditoria pré-deploy.
#
# FORMA DE USO:
#   1) Criar nova oferta (interativo, gera rascunho draft: true para revisão):
#      ./scripts/nova-oferta.sh
#
#   2) Auditar ofertas e taxonomias (executado no CI do Cloudflare Pages):
#      ./scripts/nova-oferta.sh --check
#
# EXEMPLO DE FLUXO COMPLETO:
#   ./scripts/nova-oferta.sh
#   # -> Informe título, loja (1-6), categoria (1-8), tags, preços, link e imagem
#   # -> Edite content/ofertas/<slug>/index.md substituindo os textos-modelo
#   # -> Altere 'draft: true' para 'draft: false'
#   ./scripts/build-busca.sh --serve
# ==============================================================================

set -euo pipefail
shopt -s inherit_errexit

readonly BASE_DIR="content/ofertas"
readonly MAX_IMAGE_BYTES=15728640 # Limite de 15 MB por imagem baixada
TEMP_DIR=""

cleanup() {
  local exit_code=$?
  if [[ -n "$TEMP_DIR" && -d "$TEMP_DIR" ]]; then
    rm -rf "$TEMP_DIR"
  fi
  if [[ $exit_code -ne 0 ]]; then
    echo "❌ Operação interrompida (código: $exit_code). Nenhum arquivo parcial foi mantido." >&2
  fi
}
trap cleanup EXIT

# Verifica dependências essenciais do sistema
for cmd in curl python3 file; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "❌ Dependência ausente: '$cmd'. Instale-a antes de continuar." >&2
    exit 1
  fi
done

# Garante execução a partir da raiz do projeto Hugo
if [[ ! -d "config/_default" || ! -d "content" ]]; then
  echo "❌ Execute este script a partir da raiz do projeto Achadinhos Flash." >&2
  exit 1
fi

# ------------------------------------------------------------------------------
# MODO AUDITORIA (--check): Bloqueia placeholders, taxonomias fora do padrão
# (inclusive em rascunhos/exemplos), preços inválidos, links genéricos e
# imagens ausentes antes do build.
# ------------------------------------------------------------------------------
run_audit() {
  python3 - "$BASE_DIR" <<'PYEOF'
import glob
import os
import re
import sys

base_dir = sys.argv[1]
files = sorted(glob.glob(os.path.join(base_dir, "*", "index.md")))

if not files:
    print("⚠️  Nenhuma oferta encontrada em content/ofertas/.")
    sys.exit(0)

official_categories = {
    "Casa e Cozinha",
    "Celulares e Eletrônicos",
    "Informática e Gamer",
    "Ferramentas e Automotivo",
    "Beleza e Cuidados Pessoais",
    "Moda e Vestuário",
    "Esporte e Saúde",
    "Papelaria e Livros",
    "Mercado e Alimentos"
}

official_stores = {
    "Amazon",
    "Mercado Livre",
    "Shopee",
    "AliExpress",
    "Magalu",
    "Awin",
}

placeholder_phrases = [
    "Resumo editorial em 1 ou 2 frases diretas",
    "Destaque principal do produto frente aos concorrentes",
    "Explique em 1 linha o diferencial técnico",
    "Informe se há frete grátis",
    "Registre qualquer detalhe crítico antes da compra",
    "Observação honesta de curadoria",
]


def clean_scalar(raw: str) -> str:
    val = re.sub(r"\s+#.*$", "", raw.strip()).strip()
    if len(val) >= 2 and (
        (val.startswith('"') and val.endswith('"'))
        or (val.startswith("'") and val.endswith("'"))
    ):
        val = val[1:-1]
    return re.sub(r"\s+", " ", val).strip()


def split_front_matter(content: str) -> tuple[str | None, str]:
    m = re.match(r"^---\s*\r?\n(.*?)\r?\n---(?:\r?\n|$)(.*)$", content, re.DOTALL)
    if not m:
        return None, content
    return m.group(1), m.group(2)


def get_scalar(fm: str, key: str) -> str:
    m = re.search(rf"(?mi)^{re.escape(key)}:\s*(.+)$", fm)
    return clean_scalar(m.group(1)) if m else ""


def get_list(fm: str, key: str) -> list[str]:
    block = re.search(
        rf"(?ms)^{re.escape(key)}:\s*\r?\n((?:[ \t]+-[ \t]+.*(?:\r?\n|$))*)",
        fm,
    )
    if block:
        out = []
        for line in block.group(1).splitlines():
            item_m = re.match(r"^[ \t]+-[ \t]+(.*)$", line)
            if item_m:
                cleaned = clean_scalar(item_m.group(1))
                if cleaned:
                    out.append(cleaned)
        return out

    inline = re.search(rf"(?mi)^{re.escape(key)}:\s*\[([^\]]*)\]\s*$", fm)
    if inline:
        return [
            cleaned
            for part in inline.group(1).split(",")
            if (cleaned := clean_scalar(part))
        ]

    scalar_val = get_scalar(fm, key)
    return [scalar_val] if scalar_val else []


def price_is_zero_or_invalid(preco_str: str) -> bool:
    digits = re.sub(r"[^0-9]", "", preco_str)
    if not digits:
        return True
    return int(digits) <= 0


errors: list[str] = []
published_count = 0

for filepath in files:
    bundle_dir = os.path.dirname(filepath)
    rel_path = os.path.relpath(filepath)

    try:
        with open(filepath, "r", encoding="utf-8") as f:
            content = f.read()
    except OSError as exc:
        errors.append(f"[{rel_path}] Erro ao ler arquivo: {exc}")
        continue

    fm, body = split_front_matter(content)
    if fm is None:
        errors.append(f"[{rel_path}] Front matter YAML inválido ou ausente.")
        continue

    # Blindagem global de taxonomias: bloqueia categorias/lojas fora do padrão
    # mesmo em rascunhos ou postagens de exemplo.
    categories = get_list(fm, "categories")
    if not categories:
        errors.append(f"[{rel_path}] Campo 'categories' ausente ou vazio.")
    else:
        for cat in categories:
            if cat not in official_categories:
                errors.append(
                    f"[{rel_path}] Categoria fora da taxonomia oficial: '{cat}'."
                )

    stores = get_list(fm, "stores")
    if not stores:
        errors.append(f"[{rel_path}] Campo 'stores' ausente ou vazio.")
    else:
        for st in stores:
            if st not in official_stores:
                errors.append(f"[{rel_path}] Loja fora da taxonomia oficial: '{st}'.")

    draft_val = get_scalar(fm, "draft").lower()
    if draft_val not in ("true", "false"):
        errors.append(f"[{rel_path}] Campo 'draft' ausente ou inválido.")
        continue

    if draft_val == "true":
        continue

    published_count += 1

    # 1. Campos escalares obrigatórios em oferta publicada
    for field in ("title", "description", "preco_por", "preco_verificado_em", "link_afiliado"):
        if not get_scalar(fm, field):
            errors.append(f"[{rel_path}] Campo obrigatório vazio: '{field}'.")

    # 2. Valida presença de pelo menos 1 tag
    if not get_list(fm, "tags"):
        errors.append(f"[{rel_path}] Nenhuma tag definida em 'tags'.")

    # 3. Valida preço zerado ou inválido
    preco_por = get_scalar(fm, "preco_por")
    if preco_por and price_is_zero_or_invalid(preco_por):
        errors.append(f"[{rel_path}] 'preco_por' inválido ou zerado em oferta publicada ({preco_por}).")

    # 4. Valida formato ISO 8601 de preco_verificado_em
    verif_val = get_scalar(fm, "preco_verificado_em")
    if verif_val and not re.match(
        r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$", verif_val
    ):
        errors.append(
            f"[{rel_path}] 'preco_verificado_em' fora do formato ISO 8601 ({verif_val})."
        )

    # 5. Valida link_afiliado completo
    url = get_scalar(fm, "link_afiliado")
    if url and (url in ("https://", "http://") or not re.match(r"^https?://[^/]+/.+", url)):
        errors.append(
            f"[{rel_path}] 'link_afiliado' inválido ou apontando apenas para a home ({url})."
        )

    # 6. Bloqueia texto-modelo residual no corpo
    for phrase in placeholder_phrases:
        if phrase in body:
            errors.append(f"[{rel_path}] Texto-modelo detectado no corpo: '{phrase}...'.")

    # 7. Verifica existência da imagem de capa feature.*
    has_feature = any(
        os.path.isfile(os.path.join(bundle_dir, f"feature.{ext}"))
        for ext in ("webp", "jpg", "jpeg", "png")
    )
    if not has_feature:
        errors.append(
            f"[{rel_path}] Imagem de capa 'feature.webp' (ou jpg/png) ausente na pasta."
        )

if errors:
    print("❌ FALHA NA AUDITORIA ANTI-PLACEHOLDER:", file=sys.stderr)
    for err in errors:
        print(f"   - {err}", file=sys.stderr)
    sys.exit(1)

print(f"✅ Auditoria concluída: {published_count} oferta(s) publicada(s) validada(s) sem erros.")
PYEOF
}

if [[ "${1:-}" == "--check" ]]; then
  run_audit
  exit 0
elif [[ -n "${1:-}" ]]; then
  echo "❌ Argumento desconhecido: '$1'. Use apenas './scripts/nova-oferta.sh' ou './scripts/nova-oferta.sh --check'." >&2
  exit 1
fi

# ------------------------------------------------------------------------------
# FUNÇÕES AUXILIARES DE SANITIZAÇÃO E VALIDAÇÃO
# ------------------------------------------------------------------------------
slugify() {
  python3 -c '
import sys, unicodedata, re
text = unicodedata.normalize("NFKD", sys.argv[1]).encode("ascii", "ignore").decode("ascii")
print(re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower())
' "$1"
}

trim() {
  local s="$1"
  s="${s#"${s%%[![:space:]]*}"}"
  s="${s%"${s##*[![:space:]]}"}"
  printf '%s' "$s"
}

escape_yaml() {
  python3 -c '
import sys
val = sys.argv[1].replace("\r", " ").replace("\n", " ").strip()
print(val.replace("\\", "\\\\").replace("\"", "\\\""), end="")
' "$1"
}

require_non_empty() {
  local label="$1"
  local value="$2"
  if [[ -z "${value// /}" ]]; then
    echo "❌ O campo '$label' é obrigatório." >&2
    exit 1
  fi
}

validate_brl_price() {
  local label="$1"
  local price="$2"
  if [[ ! "$price" =~ ^R\$[[:space:]]*[1-9][0-9.]*,[0-9]{2}$ ]]; then
    echo "❌ '$label' inválido ('$price'). Use o formato brasileiro com centavos e valor maior que zero (ex: R$ 199,90)." >&2
    exit 1
  fi
}

price_to_cents() {
  python3 -c '
import sys, re
digits = re.sub(r"[^0-9]", "", sys.argv[1])
print(int(digits) if digits else 0)
' "$1"
}

# ------------------------------------------------------------------------------
# FLUXO INTERATIVO DE CRIAÇÃO
# ------------------------------------------------------------------------------
echo "=== ⚡ Nova Oferta — Achadinhos Flash ==="

# 1. Título e Slug
read -rp "1. Título do produto: " TITULO_RAW
TITULO=$(trim "$TITULO_RAW")
require_non_empty "Título" "$TITULO"

SLUG=$(slugify "$TITULO")
if [[ -z "$SLUG" ]]; then
  echo "❌ Não foi possível gerar um slug válido a partir do título." >&2
  exit 1
fi

DEST_DIR="$BASE_DIR/$SLUG"
if [[ -e "$DEST_DIR" ]]; then
  echo "❌ Já existe uma oferta em '$DEST_DIR'." >&2
  exit 1
fi

# 2. Loja Oficial (Eixo 1)
echo ""
echo "Lojas oficiais:"
echo "  1) Amazon"
echo "  2) Mercado Livre"
echo "  3) Shopee"
echo "  4) AliExpress"
echo "  5) Magalu"
echo "  6) Awin"
read -rp "2. Escolha a loja (1-6 ou nome): " LOJA_RAW
LOJA_KEY=$(printf '%s' "$(trim "$LOJA_RAW")" | tr '[:upper:]' '[:lower:]')
case "$LOJA_KEY" in
  1|amazon*)                        LOJA="Amazon" ;;
  2|"mercado livre"|ml|mercadolivre) LOJA="Mercado Livre" ;;
  3|shopee*)                        LOJA="Shopee" ;;
  4|aliexpress*)                    LOJA="AliExpress" ;;
  5|magalu*|magazine*)              LOJA="Magalu" ;;
  6|awin*)                          LOJA="Awin" ;;
  *)
    echo "❌ Loja inválida: '$LOJA_RAW'. Escolha entre as 6 lojas oficiais." >&2
    exit 1
    ;;
esac

# 3. Categoria Oficial (Eixo 2)
echo ""
echo "Categorias oficiais:"
echo "  1) Casa e Cozinha"
echo "  2) Celulares e Eletrônicos"
echo "  3) Informática e Gamer"
echo "  4) Ferramentas e Automotivo"
echo "  5) Beleza e Cuidados Pessoais"
echo "  6) Moda e Vestuário"
echo "  7) Esporte e Saúde"
echo "  8) Papelaria e Livros"
echo "  9) Mercado e Alimentos"
read -rp "3. Escolha a categoria (1-9): " CAT_RAW
CAT_KEY=$(printf '%s' "$(trim "$CAT_RAW")" | tr '[:upper:]' '[:lower:]')
case "$CAT_KEY" in
  1|casa*)                  CATEGORIA="Casa e Cozinha" ;;
  2|celular*|eletronic*)    CATEGORIA="Celulares e Eletrônicos" ;;
  3|informatic*|gamer*)     CATEGORIA="Informática e Gamer" ;;
  4|ferrament*|automotiv*)  CATEGORIA="Ferramentas e Automotivo" ;;
  5|beleza*|cuidado*)       CATEGORIA="Beleza e Cuidados Pessoais" ;;
  6|moda*|vest*)            CATEGORIA="Moda e Vestuário" ;;
  7|esporte*|saude*)        CATEGORIA="Esporte e Saúde" ;;
  8|papelaria*|livro*)      CATEGORIA="Papelaria e Livros" ;;
  9|mercado*|alimentos*)      CATEGORIA="Mercado e Alimentos" ;;
  *)
    echo "❌ Categoria inválida: '$CAT_RAW'. Escolha um número de 1 a 8." >&2
    exit 1
    ;;
esac

# 4. Etiquetas / Tags (Eixo 3 — com trava anti-canibalização)
echo ""
echo "Exemplos de tags:"
echo "  Produto : tenis, smartphone, air-fryer, fone-bluetooth, smartwatch, ssd, monitor, cafeteira, parafusadeira, mochila"
echo "  Uso     : corrida-e-treino, estilo-casual, dia-a-dia, home-office, setup-gamer, cozinha-pratica, casa-inteligente"
echo "  Comercial: custo-beneficio, frete-gratis, cupom-ativo, menor-preco-historico, ate-50-reais, ate-100-reais"
read -rp "4. Tags separadas por vírgula (2 a 4 tags): " TAGS_RAW

TAGS_YAML=$(python3 -c '
import sys, unicodedata, re

forbidden = {
    "casa-e-cozinha", "celulares-e-eletronicos", "informatica-e-gamer",
    "ferramentas-e-automotivo", "beleza-e-cuidados-pessoais",
    "moda-e-vestuario", "esporte-e-saude", "papelaria-e-livros", "mercado-e-alimentos",
    "amazon", "mercado-livre", "shopee", "aliexpress", "magalu", "awin"
}

raw = sys.argv[1].strip() or "custo-beneficio, dia-a-dia"
items = []
for part in raw.split(","):
    t = unicodedata.normalize("NFKD", part).encode("ascii", "ignore").decode("ascii")
    t = re.sub(r"[^a-zA-Z0-9]+", "-", t).strip("-").lower()
    if t and t not in forbidden and t not in items:
        items.append(t)

if not items:
    items = ["custo-beneficio", "dia-a-dia"]

print(", ".join(f"\"{x}\"" for x in items))
' "$TAGS_RAW")

# 5. Preços e Coerência Monetária
echo ""
read -rp "5. Preço De (opcional, ex: R$ 299,90): " PRECO_DE_RAW
PRECO_DE=$(trim "$PRECO_DE_RAW")
if [[ -n "$PRECO_DE" ]]; then
  validate_brl_price "Preço De" "$PRECO_DE"
fi

read -rp "6. Preço Por (obrigatório, ex: R$ 199,90): " PRECO_POR_RAW
PRECO_POR=$(trim "$PRECO_POR_RAW")
require_non_empty "Preço Por" "$PRECO_POR"
validate_brl_price "Preço Por" "$PRECO_POR"

if [[ -n "$PRECO_DE" ]]; then
  CENTS_DE=$(price_to_cents "$PRECO_DE")
  CENTS_POR=$(price_to_cents "$PRECO_POR")
  if (( CENTS_DE <= CENTS_POR )); then
    echo "❌ Inconsistência de preços: 'Preço De' ($PRECO_DE) deve ser maior que 'Preço Por' ($PRECO_POR)." >&2
    exit 1
  fi
fi

# 6. Cupom e Link de Afiliado
read -rp "7. Cupom (opcional, Enter para pular): " CUPOM_RAW
CUPOM=$(trim "$CUPOM_RAW")

read -rp "8. Link de afiliado completo (https://...): " LINK_RAW
LINK=$(trim "$LINK_RAW")
require_non_empty "Link de afiliado" "$LINK"
if [[ ! "$LINK" =~ ^https?://[^/]+/.+ ]]; then
  echo "❌ O link de afiliado deve ser uma URL completa com caminho/parâmetros (não apenas a home da loja)." >&2
  exit 1
fi

# 7. Download/Cópia Segura e Conversão da Imagem
read -rp "9. URL da imagem ou caminho local: " IMAGEM_RAW
IMAGEM_SRC=$(trim "$IMAGEM_RAW")
require_non_empty "Imagem" "$IMAGEM_SRC"

TEMP_DIR=$(mktemp -d)
RAW_IMG="$TEMP_DIR/raw_image"

echo "==> Processando e validando imagem..."
if [[ "$IMAGEM_SRC" =~ ^https?:// ]]; then
  curl -fsSL \
    --proto '=http,https' \
    --max-filesize "$MAX_IMAGE_BYTES" \
    --max-time 25 \
    -A "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36" \
    "$IMAGEM_SRC" -o "$RAW_IMG"
else
  if [[ ! -f "$IMAGEM_SRC" ]]; then
    echo "❌ Arquivo local não encontrado: '$IMAGEM_SRC'." >&2
    exit 1
  fi
  cp "$IMAGEM_SRC" "$RAW_IMG"
fi

MIME_TYPE=$(file --mime-type -b "$RAW_IMG")
EXT=""
case "$MIME_TYPE" in
  image/jpeg) EXT="jpg" ;;
  image/png)  EXT="png" ;;
  image/webp) EXT="webp" ;;
  *)
    echo "❌ Arquivo inválido ou bloqueado pelo servidor (MIME detectado: $MIME_TYPE). Use JPG, PNG ou WebP." >&2
    exit 1
    ;;
esac

FINAL_IMG="$TEMP_DIR/feature.$EXT"
mv "$RAW_IMG" "$FINAL_IMG"

if [[ "$EXT" != "webp" ]]; then
  if command -v cwebp >/dev/null 2>&1; then
    if cwebp -q 85 "$FINAL_IMG" -o "$TEMP_DIR/feature.webp" >/dev/null 2>&1; then
      rm -f "$FINAL_IMG"
      FINAL_IMG="$TEMP_DIR/feature.webp"
    fi
  elif command -v magick >/dev/null 2>&1; then
    if magick "$FINAL_IMG" -quality 85 "$TEMP_DIR/feature.webp" >/dev/null 2>&1; then
      rm -f "$FINAL_IMG"
      FINAL_IMG="$TEMP_DIR/feature.webp"
    fi
  fi
fi

# 8. Geração Atômica do Leaf Bundle
SAFE_TITULO=$(escape_yaml "$TITULO")
SAFE_LOJA=$(escape_yaml "$LOJA")
SAFE_CATEGORIA=$(escape_yaml "$CATEGORIA")
SAFE_PRECO_DE=$(escape_yaml "$PRECO_DE")
SAFE_PRECO_POR=$(escape_yaml "$PRECO_POR")
SAFE_CUPOM=$(escape_yaml "$CUPOM")
SAFE_LINK=$(escape_yaml "$LINK")
ISO_DATE=$(date -Iseconds)

cat << EOF > "$TEMP_DIR/index.md"
---
title: "$SAFE_TITULO"
date: $ISO_DATE
lastmod: $ISO_DATE
draft: true
description: "Oferta verificada na $SAFE_LOJA: $SAFE_TITULO por $SAFE_PRECO_POR. Confira condições de pagamento e link oficial."
categories: ["$SAFE_CATEGORIA"]
stores: ["$SAFE_LOJA"]
tags: [$TAGS_YAML]
preco_de: "$SAFE_PRECO_DE"
preco_por: "$SAFE_PRECO_POR"
cupom: "$SAFE_CUPOM"
preco_verificado_em: "$ISO_DATE"
link_afiliado: "$SAFE_LINK"
---

{{< lead >}}
Resumo editorial em 1 ou 2 frases diretas: destaque o principal benefício deste produto e por que o valor atual representa uma boa oportunidade frente à média de mercado.
{{< /lead >}}

{{< ficha-oferta >}}

### Por que vale o garimpo?

- **Custo-benefício:** Explique em 1 linha o diferencial técnico ou de preço frente aos concorrentes diretos.
- **Condições de compra:** Informe se há frete grátis, entrega rápida (Prime / Full / Envio Nacional) ou parcelamento sem juros.
- **Ponto de atenção:** Registre qualquer detalhe crítico antes da compra (voltagem 110V/220V, dimensões, compatibilidade ou variação de cor/tamanho).

### Como aproveitar esta oferta

1. Clique no botão **Conferir Oferta** acima para acessar a página oficial do produto na loja parceira.
2. Caso exista um cupom exibido na ficha acima, copie o código e aplique-o no carrinho antes de concluir o pedido.
3. Finalize a compra diretamente no ambiente seguro do varejista.

> *Aviso de transparência: Os preços e a disponibilidade dos produtos são checados manualmente na data e hora indicadas na ficha e podem sofrer alterações sem aviso prévio pela loja parceira.*
EOF

chmod 0755 "$TEMP_DIR"
chmod 0644 "$TEMP_DIR"/*

mkdir -p "$BASE_DIR"
mv "$TEMP_DIR" "$DEST_DIR"
TEMP_DIR=""

echo ""
echo "✅ Rascunho criado com sucesso em: $DEST_DIR/"
echo "   Categoria: $CATEGORIA | Loja: $LOJA | Tags: [$TAGS_YAML]"
echo "👉 Próximo passo: edite '$DEST_DIR/index.md', mude 'draft: false' e rode './scripts/build-busca.sh --serve'."
ls -lh "$DEST_DIR"