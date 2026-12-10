#!/usr/bin/env python3
"""Gera fila/copies para Pinterest, Instagram e TikTok de forma idempotente, com lock e limpeza."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import sys
from typing import Any
import unicodedata

from estado_compartilhado import (
    atomic_write_json,
    find_state_entry,
    is_valid_public_http_url,
    load_json_dict,
    normalize_produto_id,
    parse_bool,
    should_publish_channel,
    state_file_lock,
)

IMAGE_EXTENSIONS = (".webp", ".jpg", ".jpeg", ".png", ".avif")
PREFERRED_IMAGE_EXTENSIONS = IMAGE_EXTENSIONS[:-1]
PINTEREST_TITLE_LIMIT = 100
PINTEREST_DESC_LIMIT = 500
SOCIAL_CAPTION_LIMIT = 2200


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Prepara payloads sociais (Pinterest, Instagram e TikTok) a partir das ofertas."
    )
    parser.add_argument("--content-dir", default="content/ofertas", help="Diretório das ofertas.")
    parser.add_argument("--config-file", default="config/_default/hugo.toml", help="Config do Hugo.")
    parser.add_argument("--state-file", default="data/publicacoes-estado.json", help="Estado global.")
    parser.add_argument("--queue-file", default="data/social-queue.json", help="Fila social gerada.")
    parser.add_argument("--slug", default=None, help="Filtra apenas a oferta com este slug.")
    parser.add_argument("--limit", type=int, default=None, help="Limite máximo de itens por execução.")
    parser.add_argument(
        "--min-drop-percent",
        type=float,
        default=5.0,
        help="Queda percentual mínima para disparar o alerta único social (padrão: 5.0).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Exibe payloads sem gravar arquivos.")
    return parser.parse_args()


def extract_base_url(config_path: Path) -> str:
    fallback = "https://example.com/"
    if not config_path.exists():
        return fallback
    try:
        content = config_path.read_text(encoding="utf-8")
    except OSError:
        return fallback

    match = re.search(r'^\s*baseURL\s*=\s*[\'"]([^\'"]+)[\'"]', content, re.MULTILINE)
    if not match or not match.group(1).strip():
        return fallback
    url = match.group(1).strip()
    return url if url.endswith("/") else f"{url}/"


def _unquote_scalar(val: str) -> str:
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        inner = val[1:-1]
        if val[0] == '"':
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        return inner.strip()
    return val.strip()


def parse_frontmatter(markdown_text: str) -> dict[str, Any]:
    lines = markdown_text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}

    end_idx = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end_idx is None:
        return {}

    data: dict[str, Any] = {}
    current_list_key: str | None = None
    multiline_key: str | None = None
    multiline_buf: list[str] = []

    def flush_multiline() -> None:
        nonlocal multiline_key, multiline_buf
        if multiline_key is not None:
            data[multiline_key] = " ".join(multiline_buf).strip()
            multiline_key = None
            multiline_buf = []

    for raw_line in lines[1:end_idx]:
        if multiline_key is not None:
            if raw_line.startswith((" ", "\t")) and raw_line.strip():
                multiline_buf.append(raw_line.strip())
                continue
            flush_multiline()

        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        if current_list_key and raw_line.lstrip().startswith("- "):
            item = _unquote_scalar(raw_line.lstrip()[2:].strip())
            if item:
                data[current_list_key].append(item)
            continue

        current_list_key = None
        if ":" not in stripped:
            continue

        key, raw_val = stripped.split(":", 1)
        clean_key = key.strip()
        val = re.sub(r"\s+#.*$", "", raw_val.strip()).strip()

        if val in (">-", ">", "|-", "|"):
            multiline_key = clean_key
            multiline_buf = []
        elif val == "":
            data[clean_key] = []
            current_list_key = clean_key
        elif val.startswith("[") and val.endswith("]"):
            data[clean_key] = [
                _unquote_scalar(item.strip())
                for item in val[1:-1].split(",")
                if item.strip()
            ]
        else:
            data[clean_key] = _unquote_scalar(val)

    flush_multiline()
    return data


def parse_price_cents(value: Any) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value * 100
    if isinstance(value, float):
        return round(value * 100) if math.isfinite(value) else None

    cleaned = re.sub(r"[^\d,\.]", "", str(value).strip())
    if not cleaned:
        return None
    if "," in cleaned and "." in cleaned:
        cleaned = (
            cleaned.replace(".", "").replace(",", ".")
            if cleaned.rfind(",") > cleaned.rfind(".")
            else cleaned.replace(",", "")
        )
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")

    try:
        cents = round(float(cleaned) * 100)
        return cents if 0 < cents <= 100_000_000 else None
    except ValueError:
        return None


def format_brl(cents: int) -> str:
    formatted = f"{cents / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {formatted}"


def _ascii_slug_token(raw: str) -> str:
    normalized = unicodedata.normalize("NFKD", raw)
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-zA-Z0-9]", "", ascii_only).lower()


def _build_hashtags(tags: list[str]) -> str:
    cleaned = [f"#{token}" for tag in tags if (token := _ascii_slug_token(tag))]
    return " ".join(dict.fromkeys(["#achadinhos", "#ofertas", "#promocao", *cleaned]))


def truncate_clean(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[: max(1, limit - 1)].rstrip()
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0].rstrip()
    return f"{cut}…"


def find_bundle_image(bundle: Path, fm_image: Any) -> Path | None:
    if not bundle.is_dir():
        return None
    bundle_resolved = bundle.resolve()
    if fm_image:
        candidate = (bundle / str(fm_image).lstrip("./")).resolve()
        if (
            candidate.is_file()
            and bundle_resolved in candidate.parents
            and candidate.stat().st_size > 0
        ):
            return candidate
    for ext in PREFERRED_IMAGE_EXTENSIONS:
        for p in sorted(bundle.iterdir()):
            if p.is_file() and p.suffix.lower() == ext and p.stat().st_size > 0:
                return p
    for p in sorted(bundle.iterdir()):
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS and p.stat().st_size > 0:
            return p
    return None


def build_social_payload(offer: dict[str, Any], reason: str) -> dict[str, Any]:
    title = offer["title"]
    price = format_brl(offer["price_cents"])
    cupom = offer["cupom"]
    store = offer["store"]
    hashtags = _build_hashtags(offer["tags"])
    disclaimer = "Preço, cupom e estoque sujeitos a alteração."

    prefix = "Queda de preço! " if reason.startswith("queda_preco") else ""
    store_tag = f" ({store})" if store else ""
    cupom_line = f"\nCupom: {cupom}" if cupom else ""
    cupom_inline = f" | Cupom: {cupom}" if cupom else ""

    pin_title = truncate_clean(f"{prefix}{title} por {price}{store_tag}", PINTEREST_TITLE_LIMIT)
    pin_desc = truncate_clean(
        f"{prefix}{title} por {price}{store_tag}.{cupom_line}\n{disclaimer}\n{hashtags}",
        PINTEREST_DESC_LIMIT,
    )
    ig_caption = truncate_clean(
        f"{prefix}Achado verificado{store_tag}: {title}\n"
        f"Por: {price}{cupom_line}\n"
        f"Link na bio / destaques.\n\n"
        f"{disclaimer}\n{hashtags}",
        SOCIAL_CAPTION_LIMIT,
    )
    tt_caption = truncate_clean(
        f"{prefix}{title} por {price}{cupom_inline}. {disclaimer} {hashtags}",
        SOCIAL_CAPTION_LIMIT,
    )

    return {
        "slug": offer["slug"],
        "produto_id": offer["produto_id"],
        "reason": reason,
        "price_cents": offer["price_cents"],
        "primary_url": offer["primary_url"],
        "site_url": offer["site_url"],
        "image_path": offer["image_path"],
        "prepared_at": datetime.now(timezone.utc).isoformat(),
        "pinterest": {
            "title": pin_title,
            "description": pin_desc,
            "link": offer["site_url"],
        },
        "instagram": {
            "caption": ig_caption,
        },
        "tiktok": {
            "hook": truncate_clean(f"{prefix}Olha esse preço{store_tag}: {price}!", 150),
            "caption": tt_caption,
        },
    }


def _load_offer(
    bundle: Path, content_root: Path, base_url: str, slug_filter: str | None
) -> dict[str, Any] | None:
    index_md = bundle / "index.md"
    if not bundle.is_dir() or not index_md.is_file():
        return None
    slug = bundle.name
    if slug_filter and slug != slug_filter:
        return None

    try:
        fm = parse_frontmatter(index_md.read_text(encoding="utf-8"))
    except OSError as exc:
        print(f"[AVISO] Falha ao ler '{index_md}': {exc}", file=sys.stderr)
        return None

    if parse_bool(fm.get("draft"), default=True):
        return None

    price_cents = parse_price_cents(fm.get("preco_por"))
    if price_cents is None or price_cents <= 0:
        return None

    site_url = f"{base_url}ofertas/{slug}/"
    raw_affiliate = str(fm.get("link_afiliado") or "").strip()
    primary_url = raw_affiliate if is_valid_public_http_url(raw_affiliate) else site_url

    img = find_bundle_image(bundle, fm.get("image"))
    rel_img: str | None = None
    if img is not None:
        try:
            rel_img = img.resolve().relative_to(Path.cwd().resolve()).as_posix()
        except ValueError:
            try:
                rel_img = (Path(content_root.name) / img.relative_to(content_root.resolve())).as_posix()
            except ValueError:
                rel_img = img.as_posix()

    stores = fm.get("stores") if isinstance(fm.get("stores"), list) else []
    tags = fm.get("tags") if isinstance(fm.get("tags"), list) else []

    return {
        "slug": slug,
        "produto_id": normalize_produto_id(fm.get("produto_id")),
        "title": str(fm.get("title") or slug.replace("-", " ").title()).strip(),
        "price_cents": price_cents,
        "cupom": str(fm.get("cupom") or "").strip(),
        "store": stores[0] if stores else "",
        "tags": tags,
        "primary_url": primary_url,
        "site_url": site_url,
        "image_path": rel_img,
    }


def main() -> int:
    args = parse_args()
    if args.limit is not None and args.limit < 0:
        print("Erro: --limit não pode ser negativo.", file=sys.stderr)
        return 1
    if not math.isfinite(args.min_drop_percent) or args.min_drop_percent < 0:
        print("Erro: --min-drop-percent deve ser finito >= 0.", file=sys.stderr)
        return 1

    content_dir = Path(args.content_dir)
    if not content_dir.is_dir():
        print(f"Erro: diretório não encontrado: {content_dir}", file=sys.stderr)
        return 1

    state_path = Path(args.state_file)
    queue_path = Path(args.queue_file)
    try:
        base_url = extract_base_url(Path(args.config_file))
    except RuntimeError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1

    active_offers: list[dict[str, Any]] = []
    active_slugs: set[str] = set()
    for bundle in sorted(content_dir.iterdir()):
        offer = _load_offer(bundle, content_dir, base_url, None)
        if offer is not None:
            active_slugs.add(offer["slug"])
            if not args.slug or offer["slug"] == args.slug:
                active_offers.append(offer)

    with state_file_lock(state_path):
        try:
            state = load_json_dict(state_path, {"version": 1, "meta": {}, "offers": {}}, "offers")
            queue = load_json_dict(queue_path, {"version": 1, "items": {}}, "items")
        except RuntimeError as exc:
            print(f"Erro: {exc}", file=sys.stderr)
            return 1

        state_offers: dict[str, Any] = state["offers"]
        queue_items: dict[str, Any] = queue["items"]
        processed = 0
        queue_dirty = False

        # Remove da fila social ofertas que foram arquivadas (draft: true) ou excluídas
        if args.slug is None:
            stale_slugs = [s for s in list(queue_items.keys()) if s not in active_slugs]
            for stale in stale_slugs:
                queue_items.pop(stale, None)
                queue_dirty = True

        for offer in active_offers:
            if args.limit is not None and processed >= args.limit:
                break

            slug = offer["slug"]
            prev_slug, prev_state = find_state_entry(state_offers, slug, offer["produto_id"])
            eligible, reason = should_publish_channel(
                offer["price_cents"],
                prev_state,
                posted_at_key="social_prepared_at",
                posted_price_key="social_prepared_price_cents",
                drop_alert_key="social_drop_alert_sent",
                min_drop_percent=args.min_drop_percent,
            )
            if not eligible:
                continue

            payload = build_social_payload(offer, reason)
            if args.dry_run:
                print(f"[DRY-RUN] slug={slug} motivo={reason}")
                print(json.dumps(payload, ensure_ascii=False, indent=2))
                print("-" * 40)
                processed += 1
                continue

            already_alerted = bool(prev_state and parse_bool(prev_state.get("social_drop_alert_sent")))
            is_drop = reason.startswith("queda_preco")

            if prev_slug and prev_slug != slug:
                queue_items.pop(prev_slug, None)
                entry = dict(state_offers.pop(prev_slug))
            else:
                entry = dict(state_offers.get(slug) or {})

            entry["produto_id"] = offer["produto_id"] or normalize_produto_id(entry.get("produto_id"))
            entry["social_prepared_at"] = payload["prepared_at"]
            entry["social_prepared_price_cents"] = offer["price_cents"]
            entry["social_drop_alert_sent"] = already_alerted or is_drop
            state_offers[slug] = entry
            queue_items[slug] = payload
            processed += 1
            queue_dirty = True

        if not args.dry_run and (processed > 0 or queue_dirty):
            try:
                atomic_write_json(queue_path, queue)
                if processed > 0:
                    atomic_write_json(state_path, state)
            except OSError as exc:
                print(f"Erro ao gravar fila/estado social: {exc}", file=sys.stderr)
                return 1

    print(f"Concluído. Ofertas preparadas para redes sociais: {processed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())