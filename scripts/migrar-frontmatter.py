#!/usr/bin/env python3
"""
scripts/migrar-frontmatter.py
Adiciona `produto_id` e `sync_preco` ao front matter das ofertas existentes em
content/ofertas/*/index.md de forma idempotente e atômica.

Uso:
  python3 scripts/migrar-frontmatter.py --dry-run
  python3 scripts/migrar-frontmatter.py
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
CONTENT_OFERTAS_DIR = ROOT_DIR / "content" / "ofertas"
FRONTMATTER_RE = re.compile(r"\A(---\s*\n)(.*?)(\n---\s*(?:\n|\Z))", re.S)


def get_scalar(fm: str, key: str) -> str:
    m = re.search(rf"(?m)^{re.escape(key)}:\s*(.+)$", fm)
    if not m:
        return ""
    val = re.sub(r"\s+#.*$", "", m.group(1).strip()).strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return val[1:-1]
    return val


def has_key(fm: str, key: str) -> bool:
    return bool(re.search(rf"(?m)^{re.escape(key)}:\s*", fm))


def get_first_store(fm: str) -> str:
    m = re.search(r"(?m)^stores:\s*\[([^\]]*)\]", fm)
    if not m:
        return ""
    return m.group(1).split(",")[0].strip().strip("\"'")


def infer_product_id(store: str, url: str) -> str:
    if not url:
        return ""

    if store == "Amazon":
        for pat in (
            r"/(?:dp|gp/product)/([A-Z0-9]{10})(?:[/?#]|$)",
            r"link\.amazon/([A-Z0-9]{9,10})(?:[/?#]|$)",
        ):
            m = re.search(pat, url, re.I)
            if m:
                return m.group(1).upper()

    elif store == "Mercado Livre":
        m = re.search(r"\b(MLB-?\d{6,})\b", url, re.I)
        if m:
            return m.group(1).upper().replace("-", "")

    return ""


def migrate_file(index_md: Path, dry_run: bool) -> bool:
    text = index_md.read_text(encoding="utf-8")
    m = FRONTMATTER_RE.match(text)
    if not m:
        print(f"Aviso [{index_md.parent.name}]: front matter inválido, ignorado.", file=sys.stderr)
        return False

    open_delim, fm, close_delim = m.groups()
    body = text[m.end():]

    need_id = not has_key(fm, "produto_id")
    need_sync = not has_key(fm, "sync_preco")
    if not (need_id or need_sync):
        return False

    store = get_first_store(fm)
    link = get_scalar(fm, "link_afiliado")
    inferred_id = infer_product_id(store, link) if need_id else get_scalar(fm, "produto_id")
    sync_bool = "true" if inferred_id else "false"

    extra_lines: list[str] = []
    if need_id:
        extra_lines.append(f'produto_id: "{inferred_id}"')
    if need_sync:
        extra_lines.append(f"sync_preco: {sync_bool}")

    insertion = "\n".join(extra_lines)

    # Insere logo após `link_afiliado` se existir; caso contrário, no fim do front matter
    if re.search(r"(?m)^link_afiliado:\s*.+$", fm):
        new_fm = re.sub(
            r"(?m)^(link_afiliado:\s*.+)$",
            rf"\1\n{insertion}",
            fm,
            count=1,
        )
    else:
        new_fm = f"{fm.rstrip()}\n{insertion}"

    slug = index_md.parent.name
    prefix = "[DRY-RUN] " if dry_run else ""
    print(f"{prefix}ATUALIZADO [{slug}] ({store}): {', '.join(extra_lines)}")

    if not dry_run:
        tmp_path = index_md.with_suffix(".md.tmp")
        tmp_path.write_text(f"{open_delim}{new_fm}{close_delim}{body}", encoding="utf-8")
        tmp_path.replace(index_md)

    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Migra front matter das ofertas existentes.")
    parser.add_argument("--dry-run", action="store_true", help="Simula sem gravar alterações.")
    args = parser.parse_args()

    if not CONTENT_OFERTAS_DIR.is_dir():
        print("Erro: diretório content/ofertas/ não encontrado.", file=sys.stderr)
        sys.exit(1)

    changed = 0
    for bundle in sorted(CONTENT_OFERTAS_DIR.iterdir()):
        index_md = bundle / "index.md"
        if bundle.is_dir() and index_md.is_file():
            if migrate_file(index_md, dry_run=args.dry_run):
                changed += 1

    print(f"Concluído: {changed} oferta(s) {'seriam atualizadas' if args.dry_run else 'atualizadas'}.")


if __name__ == "__main__":
    main()