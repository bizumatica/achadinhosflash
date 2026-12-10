#!/usr/bin/env bash
# ==============================================================================
# SCRIPT: scripts/nova-oferta.sh
# DESCRIÇÃO: Automação CLI do portal Achadinhos Flash para criação atômica de
#            Leaf Bundles de ofertas (modo interativo ou --batch-item) e
#            auditoria pré-deploy (--check).
#
# FORMA DE USO:
#   1) Criar nova oferta (interativo, gera rascunho draft: true para revisão):
#      ./scripts/nova-oferta.sh [--no-ai]
#
#   2) Criar oferta via linha de comando (usado pelo scripts/importar-garimpo.py):
#      ./scripts/nova-oferta.sh --batch-item --titulo "..." --loja "..." \
#        --categoria "..." --tags "..." --preco-por "R$ 99,90" \
#        --link "https://..." --imagem "https://..." [--slug "..."] [--no-ai]
#
#   3) Auditar ofertas e taxonomias (executado no CI / validar-build.sh):
#      ./scripts/nova-oferta.sh --check
# ==============================================================================

set -euo pipefail
if (( BASH_VERSINFO[0] > 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] >= 4) )); then
  shopt -s inherit_errexit
fi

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

usage() {
  cat <<'EOF'
Uso:
  ./scripts/nova-oferta.sh [--no-ai]
  ./scripts/nova-oferta.sh --check
  ./scripts/nova-oferta.sh --batch-item --titulo "..." --loja "..." --categoria "..." \
    --preco-por "R$ 99,90" --link "https://..." --imagem "https://..." \
    [--slug "..."] [--tags "..."] [--preco-de "..."] [--cupom "..."] \
    [--produto-id "..."] [--no-sync] [--no-ai]
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

for cmd in curl python3 file; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "❌ Dependência ausente: '$cmd'. Instale-a antes de continuar." >&2
    exit 1
  fi
done

if [[ ! -d "config/_default" || ! -d "content" ]]; then
  echo "❌ Execute este script a partir da raiz do projeto Achadinhos Flash." >&2
  exit 1
fi

# ------------------------------------------------------------------------------
# MODO AUDITORIA (--check)
# ------------------------------------------------------------------------------
run_audit() {
  python3 - "$BASE_DIR" <<'PYEOF'
import os
import re
import sys
from pathlib import Path

base_dir = Path(sys.argv[1])
files = sorted(base_dir.glob("*/index.md"))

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
    "Mercado e Alimentos",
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

FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---(?:\r?\n|$)(.*)\Z", re.DOTALL)
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
BRL_PRICE_RE = re.compile(r"^R\$\s*(?:0|[1-9]\d{0,2}(?:\.\d{3})*),\d{2}$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$")
AMAZON_ID_RE = re.compile(r"^[A-Z0-9]{9,10}$", re.IGNORECASE)
GENERIC_ID_RE = re.compile(r"^[A-Za-z0-9._:-]+$")
URL_RE = re.compile(r"^https?://[^/\s]+/\S+$")


def clean_scalar(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and val[0] in ('"', "'"):
        quote = val[0]
        end_idx = val.find(quote, 1)
        while end_idx != -1 and val[end_idx - 1] == "\\":
            end_idx = val.find(quote, end_idx + 1)
        if end_idx != -1:
            inner = val[1:end_idx]
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
            return re.sub(r"\s+", " ", inner).strip()
    val = re.sub(r"\s+#.*$", "", val).strip()
    return re.sub(r"\s+", " ", val).strip()


def split_front_matter(content: str) -> tuple[str | None, str]:
    m = FRONTMATTER_RE.match(content)
    if not m:
        return None, content
    return m.group(1), m.group(2)


def get_scalar(fm: str, key: str) -> str:
    m = re.search(rf"(?mi)^{re.escape(key)}:\s*(.+)$", fm)
    if not m:
        return ""
    first = m.group(1).strip()
    if first in (">-", ">", "|-", "|"):
        m_block = re.search(
            rf"(?ms)^{re.escape(key)}:\s*[>|]-?\s*\r?\n((?:[ \t]+.*\r?\n?)+)",
            fm,
        )
        if m_block:
            return " ".join(ln.strip() for ln in m_block.group(1).splitlines() if ln.strip())
        return ""
    return clean_scalar(first)


def get_list(fm: str, key: str) -> list[str]:
    block = re.search(
        rf"(?ms)^{re.escape(key)}:\s*\r?\n((?:[ \t]+-[ \t]+.*(?:\r?\n|$))*)",
        fm,
    )
    if block:
        out: list[str] = []
        for line in block.group(1).splitlines():
            item_m = re.match(r"^[ \t]+-[ \t]+(.*)$", line)
            if item_m:
                cleaned = clean_scalar(item_m.group(1))
                if cleaned:
                    out.append(cleaned)
        return out

    inline = re.search(rf"(?mi)^{re.escape(key)}:\s*\[([^\]]*)\]\s*(?:#.*)?$", fm)
    if inline:
        items: list[str] = []
        for part in inline.group(1).split(","):
            cleaned = clean_scalar(part)
            if cleaned:
                items.append(cleaned)
        return items

    scalar_val = get_scalar(fm, key)
    return [scalar_val] if scalar_val else []


def brl_to_cents(preco_str: str) -> int:
    if not BRL_PRICE_RE.match(preco_str):
        return 0
    digits = re.sub(r"[^0-9]", "", preco_str)
    return int(digits) if digits else 0


errors: list[str] = []
seen_products: dict[tuple[str, str], str] = {}
published_count = 0

for filepath in files:
    bundle_dir = filepath.parent
    slug = bundle_dir.name
    rel_path = os.path.relpath(filepath)

    if not SLUG_RE.match(slug):
        errors.append(f"[{rel_path}] Nome de diretório/slug inválido: '{slug}'.")

    try:
        content = filepath.read_text(encoding="utf-8")
    except OSError as exc:
        errors.append(f"[{rel_path}] Erro ao ler arquivo: {exc}")
        continue

    fm, body = split_front_matter(content)
    if fm is None:
        errors.append(f"[{rel_path}] Front matter YAML inválido ou ausente.")
        continue

    categories = get_list(fm, "categories")
    if not categories:
        errors.append(f"[{rel_path}] Campo 'categories' ausente ou vazio.")
    else:
        for cat in categories:
            if cat not in official_categories:
                errors.append(f"[{rel_path}] Categoria fora da taxonomia oficial: '{cat}'.")

    stores = get_list(fm, "stores")
    if not stores:
        errors.append(f"[{rel_path}] Campo 'stores' ausente ou vazio.")
    else:
        for st in stores:
            if st not in official_stores:
                errors.append(f"[{rel_path}] Loja fora da taxonomia oficial: '{st}'.")

    produto_id = get_scalar(fm, "produto_id")
    if produto_id:
        if not GENERIC_ID_RE.match(produto_id):
            errors.append(
                f"[{rel_path}] 'produto_id' contém caracteres inválidos ('{produto_id}')."
            )
        elif "Amazon" in stores and not AMAZON_ID_RE.match(produto_id):
            errors.append(
                f"[{rel_path}] 'produto_id' inválido para Amazon "
                f"(esperado código/ASIN de 9 ou 10 caracteres, recebido '{produto_id}')."
            )
        if stores:
            key = (stores[0], produto_id.upper())
            if key in seen_products:
                errors.append(
                    f"[{rel_path}] Produto duplicado ({stores[0]} / {produto_id}) já cadastrado em '{seen_products[key]}'."
                )
            else:
                seen_products[key] = slug

    sync_val = get_scalar(fm, "sync_preco").lower()
    if sync_val and sync_val not in ("true", "false"):
        errors.append(
            f"[{rel_path}] Campo 'sync_preco' deve ser true ou false (recebido '{sync_val}')."
        )
    if sync_val == "true" and not produto_id:
        errors.append(
            f"[{rel_path}] 'sync_preco: true' exige 'produto_id' preenchido."
        )

    draft_val = get_scalar(fm, "draft").lower()
    if draft_val not in ("true", "false"):
        errors.append(f"[{rel_path}] Campo 'draft' ausente ou inválido.")
        continue

    if draft_val == "true":
        continue

    published_count += 1

    for field in ("title", "description", "preco_por", "preco_verificado_em", "link_afiliado"):
        if not get_scalar(fm, field):
            errors.append(f"[{rel_path}] Campo obrigatório vazio: '{field}'.")

    if not get_list(fm, "tags"):
        errors.append(f"[{rel_path}] Nenhuma tag definida em 'tags'.")

    preco_por = get_scalar(fm, "preco_por")
    cents_por = brl_to_cents(preco_por)
    if preco_por and cents_por <= 0:
        errors.append(
            f"[{rel_path}] 'preco_por' fora do formato BRL (ex: R$ 199,90) ou zerado ({preco_por})."
        )

    preco_de = get_scalar(fm, "preco_de")
    if preco_de:
        cents_de = brl_to_cents(preco_de)
        if cents_de <= 0:
            errors.append(
                f"[{rel_path}] 'preco_de' fora do formato BRL (ex: R$ 299,90) ou zerado ({preco_de})."
            )
        elif cents_por > 0 and cents_de <= cents_por:
            errors.append(
                f"[{rel_path}] Inconsistência de preços: 'preco_de' ({preco_de}) "
                f"deve ser maior que 'preco_por' ({preco_por})."
            )

    verif_val = get_scalar(fm, "preco_verificado_em")
    if verif_val and not ISO_DATE_RE.match(verif_val):
        errors.append(
            f"[{rel_path}] 'preco_verificado_em' fora do formato ISO 8601 ({verif_val})."
        )

    url = get_scalar(fm, "link_afiliado")
    if url and (url in ("https://", "http://") or not URL_RE.match(url)):
        errors.append(
            f"[{rel_path}] 'link_afiliado' inválido ou apontando apenas para a home ({url})."
        )

    for phrase in placeholder_phrases:
        if phrase in body:
            errors.append(f"[{rel_path}] Texto-modelo detectado no corpo: '{phrase}...'.")

    valid_features = [
        p for p in (bundle_dir / f"feature.{ext}" for ext in ("webp", "jpg", "jpeg", "png"))
        if p.is_file() and p.stat().st_size > 0
    ]
    if not valid_features:
        errors.append(
            f"[{rel_path}] Imagem de capa 'feature.webp' (ou jpg/png) ausente ou vazia na pasta."
        )

if errors:
    print("❌ FALHA NA AUDITORIA:", file=sys.stderr)
    for err in errors:
        print(f"   - {err}", file=sys.stderr)
    sys.exit(1)

print(f"✅ Auditoria concluída: {published_count} oferta(s) publicada(s) validada(s) sem erros.")
PYEOF
}

# ------------------------------------------------------------------------------
# FUNÇÕES AUXILIARES DE SANITIZAÇÃO E VALIDAÇÃO
# ------------------------------------------------------------------------------
trim() {
  local s="$1"
  s="${s//$'\r'/}"
  s="${s//$'\n'/ }"
  s="${s#"${s%%[![:space:]]*}"}"
  s="${s%"${s##*[![:space:]]}"}"
  printf '%s' "$s"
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
  if [[ ! "$price" =~ ^R\$[[:space:]]*(0|[1-9][0-9]{0,2}(\.[0-9]{3})*),([0-9]{2})$ ]]; then
    echo "❌ '$label' inválido ('$price'). Use o formato brasileiro com centavos (ex: R$ 199,90)." >&2
    exit 1
  fi
  local digits="${price//[^0-9]/}"
  if (( 10#${digits:-0} <= 0 )); then
    echo "❌ '$label' deve ser maior que zero ('$price')." >&2
    exit 1
  fi
}

price_to_cents_bash() {
  local digits="${1//[^0-9]/}"
  printf '%d' "$((10#${digits:-0}))"
}

require_flag_arg() {
  local flag="$1"
  local remaining="$2"
  if (( remaining < 2 )); then
    echo "❌ A flag '$flag' exige um valor." >&2
    exit 1
  fi
}

validate_safe_public_url() {
  local label="$1"
  local url="$2"
  python3 - "$label" "$url" <<'PYEOF'
import ipaddress
import socket
import sys
import urllib.parse

label, url = sys.argv[1], sys.argv[2]
if not url or any(ch.isspace() for ch in url):
    print(f"❌ '{label}' contém espaços ou está vazio.", file=sys.stderr)
    sys.exit(1)

parsed = urllib.parse.urlparse(url)
if parsed.scheme not in ("http", "https") or not parsed.hostname:
    print(f"❌ '{label}' deve usar http:// ou https:// com host válido.", file=sys.stderr)
    sys.exit(1)

if parsed.username or parsed.password:
    print(f"❌ '{label}' não pode conter credenciais na URL.", file=sys.stderr)
    sys.exit(1)

host = parsed.hostname.lower().strip(".")
if host in ("localhost", "ip6-localhost") or host.endswith((".local", ".internal", ".localhost")):
    print(f"❌ '{label}' aponta para host local/interno não permitido ({host}).", file=sys.stderr)
    sys.exit(1)

def is_forbidden(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )

try:
    if is_forbidden(host):
        print(f"❌ '{label}' aponta para IP privado/reservado ({host}).", file=sys.stderr)
        sys.exit(1)
    sys.exit(0)
except ValueError:
    if "." not in host:
        print(f"❌ '{label}' com domínio inválido ({host}).", file=sys.stderr)
        sys.exit(1)

try:
    infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    for info in infos:
        if is_forbidden(info[4][0]):
            print(f"❌ '{label}' resolve para IP privado/reservado ({host}).", file=sys.stderr)
            sys.exit(1)
except (socket.gaierror, ValueError, OSError):
    pass
PYEOF
}

# ------------------------------------------------------------------------------
# PARSE DE MODOS CLI (--check | --batch-item | interativo)
# ------------------------------------------------------------------------------
BATCH_MODE=0
DISABLE_SYNC=0
NO_AI=0
SLUG_RAW=""
TITULO_RAW=""
LOJA_RAW=""
CAT_RAW=""
TAGS_RAW=""
PRECO_DE_RAW=""
PRECO_POR_RAW=""
CUPOM_RAW=""
LINK_RAW=""
PROD_ID_RAW=""
IMAGEM_RAW=""

if [[ "${1:-}" == "--check" ]]; then
  run_audit
  exit 0
elif [[ "${1:-}" == "--batch-item" ]]; then
  BATCH_MODE=1
  shift
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --slug)       require_flag_arg "$1" $#; SLUG_RAW="$2"; shift 2 ;;
      --titulo)     require_flag_arg "$1" $#; TITULO_RAW="$2"; shift 2 ;;
      --loja)       require_flag_arg "$1" $#; LOJA_RAW="$2"; shift 2 ;;
      --categoria)  require_flag_arg "$1" $#; CAT_RAW="$2"; shift 2 ;;
      --tags)       require_flag_arg "$1" $#; TAGS_RAW="$2"; shift 2 ;;
      --preco-de)   require_flag_arg "$1" $#; PRECO_DE_RAW="$2"; shift 2 ;;
      --preco-por)  require_flag_arg "$1" $#; PRECO_POR_RAW="$2"; shift 2 ;;
      --cupom)      require_flag_arg "$1" $#; CUPOM_RAW="$2"; shift 2 ;;
      --link)       require_flag_arg "$1" $#; LINK_RAW="$2"; shift 2 ;;
      --produto-id) require_flag_arg "$1" $#; PROD_ID_RAW="$2"; shift 2 ;;
      --imagem)     require_flag_arg "$1" $#; IMAGEM_RAW="$2"; shift 2 ;;
      --no-sync)    DISABLE_SYNC=1; shift ;;
      --no-ai)      NO_AI=1; shift ;;
      *)
        echo "❌ Flag desconhecida em --batch-item: '$1'." >&2
        exit 1
        ;;
    esac
  done
elif [[ "${1:-}" == "--no-ai" ]]; then
  NO_AI=1
  shift
  if [[ -n "${1:-}" ]]; then
    echo "❌ Argumento desconhecido: '$1'." >&2
    exit 1
  fi
elif [[ -n "${1:-}" ]]; then
  echo "❌ Argumento desconhecido: '$1'. Use './scripts/nova-oferta.sh', '--check', '--batch-item' ou '--help'." >&2
  exit 1
fi

# ------------------------------------------------------------------------------
# FLUXO DE CRIAÇÃO (INTERATIVO OU BATCH ITEM)
# ------------------------------------------------------------------------------
if [[ "$BATCH_MODE" == "0" ]]; then
  echo "=== ⚡ Nova Oferta — Achadinhos Flash ==="
  read -rp "1. Título do produto: " TITULO_RAW
fi

TITULO=$(trim "$TITULO_RAW")
require_non_empty "Título" "$TITULO"

if [[ "$BATCH_MODE" == "0" ]]; then
  echo ""
  echo "Lojas oficiais:"
  echo "  1) Amazon"
  echo "  2) Mercado Livre"
  echo "  3) Shopee"
  echo "  4) AliExpress"
  echo "  5) Magalu"
  echo "  6) Awin"
  read -rp "2. Escolha a loja (1-6 ou nome): " LOJA_RAW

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
  read -rp "3. Escolha a categoria (1-9 ou nome): " CAT_RAW

  echo ""
  echo "Exemplos de tags:"
  echo "  Produto  : tenis, smartphone, air-fryer, fone-bluetooth, smartwatch, ssd, monitor, cafeteira, parafusadeira, mochila"
  echo "  Uso      : corrida-e-treino, estilo-casual, dia-a-dia, home-office, setup-gamer, cozinha-pratica, casa-inteligente"
  echo "  Comercial: custo-beneficio, frete-gratis, cupom-ativo, menor-preco-historico, ate-50-reais, ate-100-reais"
  read -rp "4. Tags separadas por vírgula (2 a 4 tags): " TAGS_RAW
fi

# Normalização única em Python (slug, loja, categoria e tags)
NORM_OUT=$(python3 - "$TITULO" "$SLUG_RAW" "$LOJA_RAW" "$CAT_RAW" "$TAGS_RAW" <<'PYEOF'
import re
import sys
import unicodedata

titulo, slug_raw, loja_raw, cat_raw, tags_raw = sys.argv[1:6]

def ascii_low(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").strip().lower()

def to_slug(s: str) -> str:
    norm = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", norm).strip("-")
    if len(slug) > 80:
        slug = slug[:80].rsplit("-", 1)[0].strip("-")
    return slug

slug = to_slug(slug_raw) if slug_raw.strip() else to_slug(titulo)
if not slug or not re.match(r"^[a-z0-9]+(?:-[a-z0-9]+)*$", slug):
    print("❌ Não foi possível gerar um slug válido.", file=sys.stderr)
    sys.exit(1)

store_key = re.sub(r"[^a-z0-9]+", "", ascii_low(loja_raw))
stores = {
    "1": "Amazon", "amazon": "Amazon",
    "2": "Mercado Livre", "mercadolivre": "Mercado Livre", "ml": "Mercado Livre",
    "3": "Shopee", "shopee": "Shopee",
    "4": "AliExpress", "aliexpress": "AliExpress",
    "5": "Magalu", "magalu": "Magalu", "magazine": "Magalu", "magazineluiza": "Magalu",
    "6": "Awin", "awin": "Awin",
}
loja = stores.get(store_key)
if not loja:
    print(f"❌ Loja inválida: '{loja_raw}'. Escolha entre as 6 lojas oficiais.", file=sys.stderr)
    sys.exit(1)

cat_key = re.sub(r"[^a-z0-9]+", "", ascii_low(cat_raw))
categories = {
    "1": "Casa e Cozinha", "casaecozinha": "Casa e Cozinha", "casa": "Casa e Cozinha",
    "2": "Celulares e Eletrônicos", "celulareseeletronicos": "Celulares e Eletrônicos",
    "celulares": "Celulares e Eletrônicos", "eletronicos": "Celulares e Eletrônicos",
    "3": "Informática e Gamer", "informaticaegamer": "Informática e Gamer",
    "informatica": "Informática e Gamer", "gamer": "Informática e Gamer",
    "4": "Ferramentas e Automotivo", "ferramentaseautomotivo": "Ferramentas e Automotivo",
    "ferramentas": "Ferramentas e Automotivo", "automotivo": "Ferramentas e Automotivo",
    "5": "Beleza e Cuidados Pessoais", "belezaecuidadospessoais": "Beleza e Cuidados Pessoais",
    "beleza": "Beleza e Cuidados Pessoais",
    "6": "Moda e Vestuário", "modaevestuario": "Moda e Vestuário", "moda": "Moda e Vestuário",
    "7": "Esporte e Saúde", "esporteesaude": "Esporte e Saúde",
    "esporte": "Esporte e Saúde", "saude": "Esporte e Saúde",
    "8": "Papelaria e Livros", "papelariaelivros": "Papelaria e Livros",
    "papelaria": "Papelaria e Livros", "livros": "Papelaria e Livros",
    "9": "Mercado e Alimentos", "mercadoealimentos": "Mercado e Alimentos",
    "mercado": "Mercado e Alimentos", "alimentos": "Mercado e Alimentos",
}
categoria = categories.get(cat_key)
if not categoria:
    print(f"❌ Categoria inválida: '{cat_raw}'. Escolha entre as 9 categorias oficiais.", file=sys.stderr)
    sys.exit(1)

forbidden_tags = {
    "casa-e-cozinha", "celulares-e-eletronicos", "informatica-e-gamer",
    "ferramentas-e-automotivo", "beleza-e-cuidados-pessoais",
    "moda-e-vestuario", "esporte-e-saude", "papelaria-e-livros", "mercado-e-alimentos",
    "amazon", "mercado-livre", "shopee", "aliexpress", "magalu", "awin"
}
raw = tags_raw.strip() or "custo-beneficio, dia-a-dia"
items = []
for part in raw.split(","):
    t = to_slug(part)
    if t and t not in forbidden_tags and t not in items:
        items.append(t)
if not items:
    items = ["custo-beneficio", "dia-a-dia"]
tags_yaml = ", ".join(f'"{x}"' for x in items)

print(slug)
print(loja)
print(categoria)
print(tags_yaml)
PYEOF
)

mapfile -t NORM_LINES <<< "$NORM_OUT"
SLUG="${NORM_LINES[0]}"
LOJA="${NORM_LINES[1]}"
CATEGORIA="${NORM_LINES[2]}"
TAGS_YAML="${NORM_LINES[3]}"

if [[ ! "$SLUG" =~ ^[a-z0-9]+(-[a-z0-9]+)*$ ]]; then
  echo "❌ Slug inválido detectado: '$SLUG'." >&2
  exit 1
fi

DEST_DIR="$BASE_DIR/$SLUG"
if [[ -e "$DEST_DIR" ]]; then
  echo "❌ Já existe uma oferta em '$DEST_DIR'." >&2
  exit 1
fi

if [[ "$BATCH_MODE" == "0" ]]; then
  echo ""
  read -rp "5. Preço De (opcional, ex: R$ 299,90): " PRECO_DE_RAW
fi
PRECO_DE=$(trim "$PRECO_DE_RAW")
if [[ -n "$PRECO_DE" ]]; then
  validate_brl_price "Preço De" "$PRECO_DE"
fi

if [[ "$BATCH_MODE" == "0" ]]; then
  read -rp "6. Preço Por (obrigatório, ex: R$ 199,90): " PRECO_POR_RAW
fi
PRECO_POR=$(trim "$PRECO_POR_RAW")
require_non_empty "Preço Por" "$PRECO_POR"
validate_brl_price "Preço Por" "$PRECO_POR"

if [[ -n "$PRECO_DE" ]]; then
  CENTS_DE=$(price_to_cents_bash "$PRECO_DE")
  CENTS_POR=$(price_to_cents_bash "$PRECO_POR")
  if (( CENTS_DE <= CENTS_POR )); then
    echo "❌ Inconsistência de preços: 'Preço De' ($PRECO_DE) deve ser maior que 'Preço Por' ($PRECO_POR)." >&2
    exit 1
  fi
fi

if [[ "$BATCH_MODE" == "0" ]]; then
  read -rp "7. Cupom (opcional, Enter para pular): " CUPOM_RAW
fi
CUPOM=$(trim "$CUPOM_RAW")

if [[ "$BATCH_MODE" == "0" ]]; then
  read -rp "8. Link de afiliado completo (https://...): " LINK_RAW
fi
LINK=$(trim "$LINK_RAW")
require_non_empty "Link de afiliado" "$LINK"
validate_safe_public_url "Link de afiliado" "$LINK"
if [[ ! "$LINK" =~ ^https?://[^/[:space:]]+/[^[:space:]]+$ ]]; then
  echo "❌ O link de afiliado deve apontar para uma página de produto e não apenas para a home." >&2
  exit 1
fi

if [[ "$BATCH_MODE" == "0" ]]; then
  read -rp "9. ID do produto na loja para API opcional (ex: ASIN Amazon, Enter para pular): " PROD_ID_RAW
fi
PROD_ID=$(trim "$PROD_ID_RAW")
SYNC_PRECO="false"
if [[ -n "$PROD_ID" ]]; then
  if [[ ! "$PROD_ID" =~ ^[A-Za-z0-9._:-]+$ ]]; then
    echo "❌ ID do produto inválido ('$PROD_ID'). Não use espaços ou aspas." >&2
    exit 1
  fi
  if [[ "$LOJA" == "Amazon" ]]; then
    PROD_ID=$(printf '%s' "$PROD_ID" | tr '[:lower:]' '[:upper:]')
    if [[ ! "$PROD_ID" =~ ^[A-Z0-9]{9,10}$ ]]; then
      echo "❌ Código/ASIN da Amazon inválido ('$PROD_ID'). Deve conter 9 ou 10 caracteres alfanuméricos." >&2
      exit 1
    fi
  fi
  if [[ "$DISABLE_SYNC" == "0" ]]; then
    SYNC_PRECO="true"
  fi
fi

if [[ "$BATCH_MODE" == "0" ]]; then
  read -rp "10. URL da imagem ou caminho local: " IMAGEM_RAW
fi
IMAGEM_SRC=$(trim "$IMAGEM_RAW")
require_non_empty "Imagem" "$IMAGEM_SRC"

TEMP_DIR=$(mktemp -d)
RAW_IMG="$TEMP_DIR/raw_image"

if [[ "$BATCH_MODE" == "0" ]]; then
  echo "==> Processando e validando imagem..."
fi

if [[ "$IMAGEM_SRC" =~ ^https?:// ]]; then
  validate_safe_public_url "Imagem" "$IMAGEM_SRC"
  curl -fsSL \
    --proto '=http,https' \
    --proto-redir '=http,https' \
    --max-redirs 5 \
    --connect-timeout 10 \
    --max-time 25 \
    --max-filesize "$MAX_IMAGE_BYTES" \
    -H "Accept: image/webp,image/jpeg,image/png,*/*;q=0.8" \
    -A "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36" \
    "$IMAGEM_SRC" -o "$RAW_IMG"
else
  if [[ ! -f "$IMAGEM_SRC" ]]; then
    echo "❌ Arquivo local não encontrado: '$IMAGEM_SRC'." >&2
    exit 1
  fi
  cp "$IMAGEM_SRC" "$RAW_IMG"
fi

if [[ ! -s "$RAW_IMG" ]]; then
  echo "❌ Arquivo de imagem vazio." >&2
  exit 1
fi

MIME_TYPE=$(file --mime-type -b "$RAW_IMG")
EXT=""
case "$MIME_TYPE" in
  image/jpeg) EXT="jpg" ;;
  image/png)  EXT="png" ;;
  image/webp) EXT="webp" ;;
  image/avif) EXT="avif" ;;
  *)
    echo "❌ Arquivo inválido ou bloqueado pelo servidor (MIME detectado: $MIME_TYPE). Use JPG, PNG, WebP ou AVIF." >&2
    exit 1
    ;;
esac

FINAL_IMG="$TEMP_DIR/feature.$EXT"
mv "$RAW_IMG" "$FINAL_IMG"

if [[ "$EXT" == "avif" ]]; then
  WEBP_OUT="$TEMP_DIR/feature.webp"
  CONVERTED=0

  if command -v magick >/dev/null 2>&1; then
    if magick "$FINAL_IMG" -quality 85 "$WEBP_OUT" >/dev/null 2>&1 && [[ -s "$WEBP_OUT" ]]; then
      CONVERTED=1
    fi
  fi

  if (( CONVERTED == 0 )) && command -v ffmpeg >/dev/null 2>&1; then
    if ffmpeg -y -loglevel error -i "$FINAL_IMG" -q:v 85 "$WEBP_OUT" >/dev/null 2>&1 && [[ -s "$WEBP_OUT" ]]; then
      CONVERTED=1
    fi
  fi

  if (( CONVERTED == 0 )); then
    echo "❌ Imagem AVIF recebida, mas não foi possível converter para WebP (instale 'imagemagick' ou 'ffmpeg')." >&2
    exit 1
  fi

  rm -f "$FINAL_IMG"
  FINAL_IMG="$WEBP_OUT"
  EXT="webp"
elif [[ "$EXT" != "webp" ]]; then
  WEBP_OUT="$TEMP_DIR/feature.webp"
  if command -v cwebp >/dev/null 2>&1; then
    if cwebp -q 85 "$FINAL_IMG" -o "$WEBP_OUT" >/dev/null 2>&1 && [[ -s "$WEBP_OUT" ]]; then
      rm -f "$FINAL_IMG"
      FINAL_IMG="$WEBP_OUT"
      EXT="webp"
    fi
  elif command -v magick >/dev/null 2>&1; then
    if magick "$FINAL_IMG" -quality 85 "$WEBP_OUT" >/dev/null 2>&1 && [[ -s "$WEBP_OUT" ]]; then
      rm -f "$FINAL_IMG"
      FINAL_IMG="$WEBP_OUT"
      EXT="webp"
    fi
  fi
fi

ISO_DATE=$(date -Iseconds)

python3 - "$TEMP_DIR/index.md" "$TITULO" "$ISO_DATE" "$LOJA" "$CATEGORIA" \
  "$TAGS_YAML" "$PRECO_DE" "$PRECO_POR" "$CUPOM" "$LINK" "$PROD_ID" "$SYNC_PRECO" <<'PYEOF'
import re
import sys
import unicodedata
from pathlib import Path

out_path = Path(sys.argv[1])
titulo, iso_date, loja, categoria, tags_yaml, preco_de, preco_por, cupom, link, prod_id, sync_preco = sys.argv[2:13]


def esc(val: str) -> str:
    cleaned = re.sub(r"[\r\n\t]+", " ", val or "")
    cleaned = "".join(ch for ch in cleaned if unicodedata.category(ch)[0] != "C")
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned.replace("\\", "\\\\").replace('"', '\\"')


content = f"""---
title: "{esc(titulo)}"
date: {iso_date}
lastmod: {iso_date}
draft: true
description: "Oferta verificada na {esc(loja)}: {esc(titulo)}. Confira condições de pagamento, avaliação rápida e link oficial."
categories: ["{esc(categoria)}"]
stores: ["{esc(loja)}"]
tags: [{tags_yaml}]
preco_de: "{esc(preco_de)}"
preco_por: "{esc(preco_por)}"
cupom: "{esc(cupom)}"
preco_verificado_em: "{iso_date}"
link_afiliado: "{esc(link)}"
produto_id: "{esc(prod_id)}"
sync_preco: {sync_preco}
---

{{{{< lead >}}}}
Resumo editorial em 1 ou 2 frases diretas: destaque o principal benefício deste produto e por que o valor atual representa uma boa oportunidade frente à média de mercado.
{{{{< /lead >}}}}

{{{{< ficha-oferta >}}}}

### Por que vale o garimpo?

- **Custo-benefício:** Explique em 1 linha o diferencial técnico ou de preço frente aos concorrentes diretos.
- **Condições de compra:** Informe se há frete grátis, entrega rápida (Prime / Full / Envio Nacional) ou parcelamento sem juros.
- **Ponto de atenção:** Registre qualquer detalhe crítico antes da compra (voltagem 110V/220V, dimensões, compatibilidade ou variação de cor/tamanho).

### Como aproveitar esta oferta

1. Clique no botão **Conferir Oferta** acima para acessar a página oficial do produto na loja parceira.
2. Caso exista um cupom exibido na ficha acima, copie o código e aplique-o no carrinho antes de concluir o pedido.
3. Finalize a compra diretamente no ambiente seguro do varejista.

> *Aviso de transparência: Os preços e a disponibilidade dos produtos são checados na data e hora indicadas na ficha e podem sofrer alterações sem aviso prévio pela loja parceira.*
"""

out_path.write_text(content, encoding="utf-8")
PYEOF

if [[ -f "scripts/gerar-corpo-oferta.py" ]]; then
  BODY_CMD=(python3 scripts/gerar-corpo-oferta.py --target-file "$TEMP_DIR/index.md")
  if [[ "$NO_AI" == "1" || -z "${GEMINI_API_KEY:-}" ]]; then
    BODY_CMD+=(--no-ai)
  fi

  if ! "${BODY_CMD[@]}"; then
    echo "⚠️  Falha ao gerar corpo editorial; aplicando fallback local..." >&2
    python3 scripts/gerar-corpo-oferta.py --target-file "$TEMP_DIR/index.md" --no-ai
  fi
fi

chmod 0755 "$TEMP_DIR"
chmod 0644 "$TEMP_DIR"/*

mkdir -p "$BASE_DIR"
mv "$TEMP_DIR" "$DEST_DIR"
TEMP_DIR=""

if [[ "$BATCH_MODE" == "1" ]]; then
  echo "$DEST_DIR/ ($LOJA | $CATEGORIA | $PRECO_POR)"
else
  echo ""
  echo "✅ Rascunho criado com sucesso em: $DEST_DIR/"
  echo "   Categoria: $CATEGORIA | Loja: $LOJA | Tags: [$TAGS_YAML]"
  if [[ -n "$PROD_ID" ]]; then
    echo "   ID API: $PROD_ID (sync_preco: $SYNC_PRECO)"
  fi
  echo "👉 Próximo passo: revise '$DEST_DIR/index.md', mude 'draft: false' e rode './scripts/validar-build.sh --strict --clean'."
  ls -lh "$DEST_DIR"
fi