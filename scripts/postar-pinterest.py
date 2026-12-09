#!/usr/bin/env python3
"""Publica 1 oferta pendente da fila social no Pinterest (API v5) com controle de janela."""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any
import urllib.error
import urllib.request
import uuid

BRT = timezone(timedelta(hours=-3))
PINTEREST_API_URL = "https://api.pinterest.com/v5/pins"

MIME_BY_EXT = {
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Posta ofertas da fila social no Pinterest.")
    parser.add_argument("--queue-file", default="data/social-queue.json")
    parser.add_argument("--state-file", default="data/publicacoes-estado.json")
    parser.add_argument("--start-hour", type=int, default=7)
    parser.add_argument("--end-hour", type=int, default=21)
    parser.add_argument("--min-interval-minutes", type=int, default=45)
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument(
        "--use-affiliate-link",
        action="store_true",
        help="Usa o link de afiliado da fila em vez da URL da página do site.",
    )
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        tmp.write_text(
            json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts)
    except ValueError:
        return None


def within_window_and_interval(
    state_offers: dict[str, Any], now_brt: datetime, start_h: int, end_h: int, min_minutes: int
) -> tuple[bool, str]:
    if not (start_h <= now_brt.hour < end_h):
        return False, f"Fora da janela ({now_brt.hour}h; permitido {start_h}h-{end_h}h BRT)."

    latest: datetime | None = None
    for entry in state_offers.values():
        if isinstance(entry, dict):
            dt = parse_iso(entry.get("pinterest_posted_at"))
            if dt and (latest is None or dt > latest):
                latest = dt

    if latest is not None:
        elapsed = (now_brt.astimezone(timezone.utc) - latest.astimezone(timezone.utc)).total_seconds() / 60.0
        if elapsed < min_minutes:
            return False, f"Intervalo mínimo não atingido ({elapsed:.1f}m < {min_minutes}m)."

    return True, "OK"


def resolve_pin_link(item: dict[str, Any], pin_data: dict[str, Any], use_affiliate_link: bool) -> str:
    site_url = str(item.get("site_url") or "").strip()
    affiliate_link = str(pin_data.get("link") or item.get("primary_url") or "").strip()

    if use_affiliate_link:
        return affiliate_link or site_url
    return site_url or affiliate_link


def post_pin(
    token: str,
    board_id: str,
    title: str,
    description: str,
    link: str,
    image_path: Path,
) -> dict[str, Any]:
    mime = MIME_BY_EXT.get(image_path.suffix.lower())
    if not mime:
        raise RuntimeError(f"Formato de imagem não suportado pelo Pinterest: {image_path.suffix}")

    img_b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    payload: dict[str, Any] = {
        "board_id": board_id,
        "title": title[:100],
        "description": description[:500],
        "media_source": {
            "source_type": "image_base64",
            "content_type": mime,
            "data": img_b64,
        },
    }
    if link:
        payload["link"] = link

    req = urllib.request.Request(
        PINTEREST_API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Erro HTTP {exc.code} na API do Pinterest: {detail}") from exc


def main() -> int:
    args = parse_args()
    token = os.environ.get("PINTEREST_ACCESS_TOKEN", "").strip()
    board_id = os.environ.get("PINTEREST_BOARD_ID", "").strip()

    if not args.dry_run and (not token or not board_id):
        print("[INFO] PINTEREST_ACCESS_TOKEN ou PINTEREST_BOARD_ID ausente; pulando Pinterest.")
        return 0

    now_brt = datetime.now(BRT)
    queue = load_json(Path(args.queue_file), {"version": 1, "items": {}})
    state = load_json(Path(args.state_file), {"version": 1, "offers": {}})
    items: dict[str, Any] = queue.get("items", {})
    state_offers: dict[str, Any] = state.setdefault("offers", {})

    allowed, msg = within_window_and_interval(
        state_offers, now_brt, args.start_hour, args.end_hour, args.min_interval_minutes
    )
    if not allowed and not args.dry_run:
        print(f"[INFO] Pinterest: {msg}")
        return 0

    posted = 0
    for slug in sorted(items.keys()):
        if posted >= args.limit:
            break

        item = items[slug]
        entry = state_offers.get(slug, {})
        if entry.get("pinterest_posted_price_cents") == item.get("price_cents") and entry.get("pinterest_posted_at"):
            continue

        pin_data = item.get("pinterest", {})
        img_path = Path(item.get("image_path", ""))
        if not img_path.is_file():
            print(f"[AVISO] Imagem ausente para '{slug}': {img_path}", file=sys.stderr)
            continue

        link = resolve_pin_link(item, pin_data, args.use_affiliate_link)
        title = pin_data.get("title", slug)
        description = pin_data.get("description", "")

        if args.dry_run:
            print(f"[DRY-RUN Pinterest] slug={slug} | title={title} | link={link}")
            posted += 1
            continue

        res = post_pin(token, board_id, title, description, link, img_path)
        entry["produto_id"] = item.get("produto_id")
        entry["pinterest_pin_id"] = res.get("id")
        entry["pinterest_posted_at"] = datetime.now(timezone.utc).isoformat()
        entry["pinterest_posted_price_cents"] = item.get("price_cents")
        state_offers[slug] = entry
        posted += 1
        print(f"[OK Pinterest] {slug} -> Pin ID {res.get('id')}")

    if not args.dry_run and posted > 0:
        atomic_write_json(Path(args.state_file), state)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())