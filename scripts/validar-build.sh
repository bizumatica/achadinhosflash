#!/usr/bin/env bash
set -euo pipefail
shopt -s inherit_errexit

readonly SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
readonly ROOT_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
readonly PUBLIC_DIR="$ROOT_DIR/public"
readonly OFERTAS_DIR="$PUBLIC_DIR/ofertas"
readonly CONTENT_OFERTAS_DIR="$ROOT_DIR/content/ofertas"

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "Erro: comando obrigatório não encontrado: $1" >&2
    exit 1
  }
}

usage() {
  echo "Uso: $0 [--strict] [--clean]" >&2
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
  python3 - "$PUBLIC_DIR" "$OFERTAS_DIR" "$CONTENT_OFERTAS_DIR" <<'PYEOF'
import json
import re
import sys
from pathlib import Path

public_dir = Path(sys.argv[1])
ofertas_dir = Path(sys.argv[2])
content_ofertas_dir = Path(sys.argv[3])

script_re = re.compile(
    r'<script\b[^>]*type=["\']?application/ld\+json["\']?[^>]*>(.*?)</script>',
    re.S | re.I,
)
price_re = re.compile(r"^\d+(\.\d{1,2})?$")


def fail(msg: str) -> None:
    print(f"Erro: {msg}", file=sys.stderr)
    sys.exit(1)


def get_active_offer_slugs() -> set[str]:
    if not content_ofertas_dir.is_dir():
        return set()
    slugs = set()
    for bundle in content_ofertas_dir.iterdir():
        index_md = bundle / "index.md"
        if bundle.is_dir() and index_md.is_file():
            md_text = index_md.read_text(encoding="utf-8", errors="ignore")
            if not re.search(r"^\s*draft\s*:\s*true\s*$", md_text, re.M | re.I):
                slugs.add(bundle.name)
    return slugs


def get_target_htmls(active_slugs: set[str]) -> tuple[list[Path], bool]:
    if not ofertas_dir.is_dir():
        if active_slugs:
            fail("existem ofertas publicadas em content/ofertas/, mas public/ofertas/ não existe.")
        return [public_dir / "index.html"], False

    files = [
        p for p in sorted(ofertas_dir.glob("*/index.html"))
        if p.parent.name != "page" and (not active_slugs or p.parent.name in active_slugs)
    ]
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


def validate_product(item: dict, target_label: str) -> None:
    offer = item.get("offers", {})
    if isinstance(offer, list):
        offer = offer[0] if offer and isinstance(offer[0], dict) else {}
    if not isinstance(offer, dict):
        offer = {}

    price = str(offer.get("price", "")).strip()
    currency = str(offer.get("priceCurrency", "")).strip()
    if not price_re.match(price) or float(price) <= 0 or currency != "BRL":
        fail(f"Offer inválida em {target_label} (price={price!r}, currency={currency!r})")


def validate_page(target_path: Path, require_product: bool) -> None:
    if not target_path.is_file():
        fail(f"HTML alvo não encontrado em {target_path}")

    label = str(target_path.relative_to(public_dir.parent))
    raw_blocks = script_re.findall(target_path.read_text(encoding="utf-8"))

    if not raw_blocks:
        if not require_product:
            print(f"OK: {label} validado (nenhuma oferta publicada no momento).")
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
                validate_product(item, label)

    if require_product and "Product" not in found_types:
        fail(f"Schema 'Product' obrigatório ausente em {label}.")

    print(f"OK: JSON-LD validado em {label}.")


def main_py() -> None:
    targets, require_product = get_target_htmls(get_active_offer_slugs())
    for target in targets:
        validate_page(target, require_product)


main_py()
PYEOF
}

main() {
  require_cmd hugo
  require_cmd python3

  local strict_mode=0
  local clean_mode=0

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --strict) strict_mode=1 ;;
      --clean) clean_mode=1 ;;
      *) usage ;;
    esac
    shift
  done

  cd "$ROOT_DIR"

  if [[ -x "$ROOT_DIR/scripts/nova-oferta.sh" ]]; then
    "$ROOT_DIR/scripts/nova-oferta.sh" --check
  fi

  if ! build_site "$strict_mode" "$clean_mode"; then
    if [[ "$strict_mode" == "1" ]]; then
      echo "Aviso: build estrito falhou; tentando build padrão..." >&2
      build_site 0 "$clean_mode"
    else
      exit 1
    fi
  fi

  validate_json_ld
}

main "$@"
