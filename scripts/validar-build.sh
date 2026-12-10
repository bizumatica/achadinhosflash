#!/usr/bin/env bash
# ==============================================================================
# SCRIPT: scripts/validar-build.sh
# DESCRIÇÃO: Pipeline determinístico de validação do Achadinhos Flash:
#            1) Sincronização opcional de preços (--sync-prices)
#            2) Auditoria estrita de front matter e taxonomias (nova-oferta.sh --check)
#            3) Build Hugo (--strict respeitado sem fallback silencioso)
#            4) Auditoria de JSON-LD (Product/Offer), SEO, canonical, coerência
#               de preços e ausência de shortcodes/placeholders vazados no HTML
# ==============================================================================

set -euo pipefail
if (( BASH_VERSINFO[0] > 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] >= 4) )); then
  shopt -s inherit_errexit
fi

readonly SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
readonly ROOT_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
readonly PUBLIC_DIR="$ROOT_DIR/public"
readonly OFERTAS_DIR="$PUBLIC_DIR/ofertas"
readonly CONTENT_OFERTAS_DIR="$ROOT_DIR/content/ofertas"
readonly AUDIT_SCRIPT="$ROOT_DIR/scripts/nova-oferta.sh"
readonly SYNC_SCRIPT="$ROOT_DIR/scripts/sync-precos.py"

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "❌ Erro: comando obrigatório não encontrado: $1" >&2
    exit 1
  }
}

usage() {
  echo "Uso: $0 [--strict] [--clean] [--sync-prices]" >&2
  exit 2
}

build_site() {
  local strict="$1"
  local clean="$2"
  local flags=(--minify)

  [[ "$clean" == "1" ]] && flags+=(--gc --cleanDestinationDir)
  [[ "$strict" == "1" ]] && flags+=(--panicOnWarning)

  hugo "${flags[@]}"
}

validate_json_ld() {
  local strict_flag="$1"
  python3 - "$PUBLIC_DIR" "$OFERTAS_DIR" "$CONTENT_OFERTAS_DIR" "$strict_flag" <<'PYEOF'
import datetime as dt
import json
import re
import sys
from pathlib import Path

public_dir = Path(sys.argv[1])
ofertas_dir = Path(sys.argv[2])
content_ofertas_dir = Path(sys.argv[3])
strict_mode = sys.argv[4] == "1"

FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---(?:\r?\n|$)", re.S)
BRL_PRICE_RE = re.compile(r"^R\$\s*(0|[1-9]\d{0,2}(?:\.\d{3})*),(\d{2})$")
JSON_PRICE_RE = re.compile(r"^(\d+)(?:\.(\d{1,2}))?$")
SCRIPT_LD_RE = re.compile(
    r'<script\b[^>]*type=["\']?application/ld\+json["\']?[^>]*>(.*?)</script>',
    re.S | re.I,
)
TITLE_TAG_RE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.S | re.I)
META_DESC_RE = re.compile(
    r'<meta\b[^>]*name=["\']?description["\']?[^>]*content=["\']([^"\']+)["\']',
    re.I,
)
CANONICAL_RE = re.compile(
    r"""<link\b[^>]*rel=["']?canonical["']?[^>]*href=["']?([^"'\s>]+)["']?""",
    re.I,
)
NOINDEX_RE = re.compile(
    r'<meta\b[^>]*name=["\']?robots["\']?[^>]*content=["\'][^"\']*noindex',
    re.I,
)
UNRENDERED_SHORTCODE_RE = re.compile(r"\{\{[<%]\s*[\w/-]+")
LEAKED_PLACEHOLDERS = (
    "Resumo editorial em 1 ou 2 frases diretas",
    "Destaque principal do produto frente aos concorrentes",
    "Explique em 1 linha o diferencial técnico",
    "Informe se há frete grátis",
    "Registre qualquer detalhe crítico antes da compra",
    "Observação honesta de curadoria",
)


def fail(msg: str) -> None:
    print(f"❌ Erro: {msg}", file=sys.stderr)
    sys.exit(1)


def clean_scalar(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and val[0] in ('"', "'"):
        quote = val[0]
        end_idx = val.find(quote, 1)
        while end_idx != -1 and val[end_idx - 1] == "\\":
            end_idx = val.find(quote, end_idx + 1)
        if end_idx != -1:
            inner = val[1:end_idx]
            return inner.replace('\\"', '"').replace("\\\\", "\\").strip()
    val = re.sub(r"\s+#.*$", "", val).strip()
    return val


def get_fm_scalar(fm: str, key: str) -> str:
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


def brl_to_cents(raw: str) -> int:
    m = BRL_PRICE_RE.match(raw.strip())
    if not m:
        return 0
    reais = int(m.group(1).replace(".", ""))
    centavos = int(m.group(2))
    return reais * 100 + centavos


def decimal_to_cents(raw: str) -> int:
    m = JSON_PRICE_RE.match(raw.strip())
    if not m:
        return 0
    reais = int(m.group(1))
    centavos = int((m.group(2) or "0").ljust(2, "0"))
    return reais * 100 + centavos


def get_active_offers_meta() -> dict[str, dict]:
    if not content_ofertas_dir.is_dir():
        return {}

    offers: dict[str, dict] = {}
    now = dt.datetime.now(dt.timezone.utc)

    for bundle in sorted(content_ofertas_dir.iterdir()):
        index_md = bundle / "index.md"
        if not (bundle.is_dir() and index_md.is_file()):
            continue

        try:
            md_text = index_md.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            fail(f"Codificação UTF-8 inválida em {index_md}: {exc}")

        m_fm = FRONTMATTER_RE.match(md_text)
        if not m_fm:
            fail(f"Front matter ausente ou malformado em {index_md}")

        fm = m_fm.group(1)
        draft_val = get_fm_scalar(fm, "draft").lower()
        if draft_val == "true":
            continue
        if draft_val != "false":
            fail(f"Valor de 'draft' inválido em {index_md}: {draft_val!r}")

        preco_raw = get_fm_scalar(fm, "preco_por")
        cents = brl_to_cents(preco_raw)
        if cents <= 0:
            fail(f"'preco_por' inválido ou zerado em {index_md}: {preco_raw!r}")

        preco_de_raw = get_fm_scalar(fm, "preco_de")
        if preco_de_raw:
            de_cents = brl_to_cents(preco_de_raw)
            if de_cents <= cents:
                fail(
                    f"'preco_de' ({preco_de_raw!r}) deve ser maior que 'preco_por' ({preco_raw!r}) em {index_md}"
                )

        verif_raw = get_fm_scalar(fm, "preco_verificado_em")
        if verif_raw:
            try:
                verif_dt = dt.datetime.fromisoformat(verif_raw)
                if verif_dt.tzinfo is None:
                    verif_dt = verif_dt.replace(tzinfo=dt.timezone.utc)
                age_days = (now - verif_dt).days
                if age_days > 7:
                    print(
                        f"⚠️  Aviso [{bundle.name}]: preco_verificado_em tem {age_days} dia(s) ({verif_raw}).",
                        file=sys.stderr,
                    )
            except ValueError:
                fail(f"'preco_verificado_em' inválido em {index_md}: {verif_raw!r}")

        offers[bundle.name] = {
            "preco_raw": preco_raw,
            "cents": cents,
        }

    return offers


def get_target_htmls(active_slugs: set[str]) -> tuple[list[Path], bool]:
    if not ofertas_dir.is_dir():
        if active_slugs:
            fail("existem ofertas publicadas em content/ofertas/, mas public/ofertas/ não existe.")
        return [public_dir / "index.html"], False

    generated_dirs = [
        p.parent for p in sorted(ofertas_dir.glob("*/index.html"))
        if p.parent.name != "page"
    ]

    for d in generated_dirs:
        if d.name not in active_slugs:
            msg = (
                f"diretório órfão detectado em public/ofertas/{d.name}/ "
                f"(rode com --clean para limpar artefatos antigos)."
            )
            if strict_mode:
                fail(msg)
            print(f"⚠️  Aviso: {msg}", file=sys.stderr)

    files = [d / "index.html" for d in generated_dirs if d.name in active_slugs]
    if active_slugs and not files:
        fail("existem ofertas publicadas em content/ofertas/, mas nenhum HTML foi gerado em public/ofertas/.")

    return (files, True) if files else ([public_dir / "index.html"], False)


def extract_schema_items(parsed: object) -> list[dict]:
    if isinstance(parsed, list):
        return [item for item in parsed if isinstance(item, dict)]
    if isinstance(parsed, dict):
        graph = parsed.get("@graph")
        if isinstance(graph, list):
            return [item for item in graph if isinstance(item, dict)]
        return [parsed]
    return []


def normalize_types(raw_type: object) -> list[str]:
    if isinstance(raw_type, str):
        return [raw_type]
    if isinstance(raw_type, list):
        return [t for t in raw_type if isinstance(t, str)]
    return []


def validate_product(item: dict, target_label: str, expected_meta: dict | None) -> None:
    name = str(item.get("name", "")).strip()
    if not name:
        fail(f"Product sem 'name' em {target_label}")

    image = item.get("image")
    has_image = (isinstance(image, str) and bool(image.strip())) or (
        isinstance(image, list) and any(isinstance(i, str) and i.strip() for i in image)
    )
    if not has_image:
        fail(f"Product sem 'image' no JSON-LD em {target_label}")

    offer = item.get("offers", {})
    if isinstance(offer, list):
        offer = offer[0] if offer and isinstance(offer[0], dict) else {}
    if not isinstance(offer, dict):
        offer = {}

    price = str(offer.get("price", "")).strip()
    currency = str(offer.get("priceCurrency", "")).strip()
    html_cents = decimal_to_cents(price)

    if html_cents <= 0 or currency != "BRL":
        fail(f"Offer inválida em {target_label} (price={price!r}, currency={currency!r})")

    offer_url = str(offer.get("url", "")).strip()
    if offer_url and not re.match(r"^https?://[^/\s]+", offer_url):
        fail(f"Offer com 'url' inválida em {target_label}: {offer_url!r}")

    if expected_meta is not None:
        if html_cents != expected_meta["cents"]:
            fail(
                f"Divergência de preço em {target_label}: front matter={expected_meta['preco_raw']!r} "
                f"({expected_meta['cents']}c) vs JSON-LD={price!r} ({html_cents}c)"
            )


def validate_page(target_path: Path, require_product: bool, expected_meta: dict | None) -> None:
    if not target_path.is_file():
        fail(f"HTML alvo não encontrado em {target_path}")

    label = str(target_path.relative_to(public_dir.parent))
    try:
        html_text = target_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        fail(f"Codificação UTF-8 inválida em {label}: {exc}")

    title_match = TITLE_TAG_RE.search(html_text)
    if not title_match or not re.sub(r"<[^>]+>", "", title_match.group(1)).strip():
        fail(f"Tag <title> ausente ou vazia em {label}")

    if UNRENDERED_SHORTCODE_RE.search(html_text):
        fail(f"Shortcode não renderizado detectado no HTML de {label}")

    for placeholder in LEAKED_PLACEHOLDERS:
        if placeholder in html_text:
            fail(f"Texto placeholder residual detectado no HTML de {label}: {placeholder!r}")

    if require_product:
        if NOINDEX_RE.search(html_text):
            fail(f"Meta robots 'noindex' detectada em oferta publicada: {label}")
        desc_m = META_DESC_RE.search(html_text)
        if not desc_m or not desc_m.group(1).strip():
            fail(f"Meta description ausente ou vazia em {label}")
        canon_m = CANONICAL_RE.search(html_text)
        if not canon_m or not re.match(r"^https?://[^/\s]+", canon_m.group(1).strip()):
            fail(f"Link canonical ausente ou inválido em {label}")

    raw_blocks = SCRIPT_LD_RE.findall(html_text)
    if not raw_blocks:
        if not require_product:
            print(f"✅ OK: {label} validado (nenhuma oferta publicada no momento).")
            return
        fail(f"nenhum bloco JSON-LD encontrado em {label}.")

    found_types: list[str] = []
    for idx, raw in enumerate(raw_blocks, 1):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            fail(f"JSON-LD inválido no bloco {idx} de {label}: {exc}")

        for item in extract_schema_items(parsed):
            item_types = normalize_types(item.get("@type"))
            found_types.extend(item_types)
            print(f"[{label} | Bloco {idx}] @type={','.join(item_types) or None}")
            if "Product" in item_types:
                validate_product(item, label, expected_meta)

    if require_product and "Product" not in found_types:
        fail(f"Schema 'Product' obrigatório ausente em {label}.")

    print(f"✅ OK: JSON-LD e SEO validados em {label}.")


def main_py() -> None:
    if not (public_dir / "index.html").is_file():
        fail("public/index.html não foi gerado pelo build do Hugo.")
    if not (public_dir / "sitemap.xml").is_file():
        fail("public/sitemap.xml não foi gerado pelo build do Hugo.")

    offers_meta = get_active_offers_meta()
    targets, require_product = get_target_htmls(set(offers_meta.keys()))
    for target in targets:
        slug = target.parent.name
        validate_page(target, require_product, offers_meta.get(slug))


main_py()
PYEOF
}

main() {
  require_cmd bash
  require_cmd hugo
  require_cmd python3

  local strict_mode=0
  local clean_mode=0
  local sync_prices=0

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --strict) strict_mode=1 ;;
      --clean) clean_mode=1 ;;
      --sync-prices) sync_prices=1 ;;
      *) usage ;;
    esac
    shift
  done

  if [[ ! -d "$ROOT_DIR/config/_default" || ! -d "$ROOT_DIR/content" ]]; then
    echo "❌ Erro: raiz do projeto Hugo inválida em '$ROOT_DIR'." >&2
    exit 1
  fi

  cd "$ROOT_DIR"

  if [[ "$sync_prices" == "1" ]]; then
    if [[ -f "$SYNC_SCRIPT" ]]; then
      python3 "$SYNC_SCRIPT"
    else
      echo "❌ Erro: --sync-prices solicitado, mas '$SYNC_SCRIPT' não foi encontrado." >&2
      exit 1
    fi
  fi

  if [[ ! -f "$AUDIT_SCRIPT" ]]; then
    echo "❌ Erro: script de auditoria obrigatório não encontrado em '$AUDIT_SCRIPT'." >&2
    exit 1
  fi
  bash "$AUDIT_SCRIPT" --check

  if ! build_site "$strict_mode" "$clean_mode"; then
    if [[ "$strict_mode" == "1" ]]; then
      echo "❌ Erro: build estrito (--panicOnWarning) falhou. Corrija os avisos do Hugo antes de prosseguir." >&2
    fi
    exit 1
  fi

  validate_json_ld "$strict_mode"
}

main "$@"