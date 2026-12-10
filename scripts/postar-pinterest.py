#!/usr/bin/env python3
"""Publica ofertas pendentes da fila social no Pinterest (API v5) com lock, janela e alerta único."""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import sys
import time
from typing import Any
import urllib.error
import urllib.request

from estado_compartilhado import (
    find_state_entry,
    get_timezone,
    is_valid_public_http_url,
    is_within_daily_window,
    load_json_dict,
    mutate_offer_state_locked,
    normalize_produto_id,
    parse_bool,
    parse_hour_bound,
    parse_iso_timestamp,
    redact_secrets,
    resolve_safe_project_file,
    should_publish_channel,
    state_file_lock,
)

PINTEREST_API_URL = "https://api.pinterest.com/v5/pins"
MAX_PIN_IMAGE_BYTES = 20 * 1024 * 1024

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
    parser.add_argument("--timezone", default="America/Sao_Paulo")
    parser.add_argument("--min-interval-minutes", type=int, default=45)
    parser.add_argument("--min-drop-percent", type=float, default=5.0)
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument(
        "--use-affiliate-link",
        action="store_true",
        help="Usa o link de afiliado da fila em vez da URL da página do site.",
    )
    parser.add_argument("--ignore-schedule", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def get_last_pinterest_post(state: dict[str, Any]) -> datetime | None:
    latest = parse_iso_timestamp((state.get("meta") or {}).get("pinterest_last_posted_at"))
    for entry in (state.get("offers") or {}).values():
        if isinstance(entry, dict):
            dt = parse_iso_timestamp(entry.get("pinterest_posted_at"))
            if dt and (latest is None or dt > latest):
                latest = dt
    return latest


def resolve_pin_link(item: dict[str, Any], pin_data: dict[str, Any], use_affiliate_link: bool) -> str:
    site_url = str(item.get("site_url") or "").strip()
    affiliate_link = str(item.get("primary_url") or pin_data.get("link") or "").strip()
    chosen = (affiliate_link or site_url) if use_affiliate_link else (site_url or affiliate_link)
    return chosen if is_valid_public_http_url(chosen) else ""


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

    size = image_path.stat().st_size
    if size <= 0 or size > MAX_PIN_IMAGE_BYTES:
        raise RuntimeError(f"Imagem '{image_path.name}' fora do limite permitido ({size} bytes).")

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

    body = json.dumps(payload).encode("utf-8")
    for attempt in range(1, 3):
        req = urllib.request.Request(
            PINTEREST_API_URL,
            data=body,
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
            detail = redact_secrets(exc.read().decode("utf-8", errors="replace"), token, board_id)
            if exc.code == 429 and attempt < 2:
                retry_after = exc.headers.get("Retry-After", "5")
                wait_s = min(30, max(1, int(retry_after))) if retry_after.isdigit() else 5
                time.sleep(wait_s)
                continue
            raise RuntimeError(f"Erro HTTP {exc.code} na API do Pinterest: {detail}") from None
        except urllib.error.URLError as exc:
            reason = redact_secrets(str(exc.reason), token, board_id)
            raise RuntimeError(f"Falha de rede na API do Pinterest: {reason}") from None
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Resposta não-JSON da API do Pinterest: {exc}") from None

    raise RuntimeError("Falha inesperada ao publicar Pin no Pinterest.")


def main() -> int:
    args = parse_args()
    try:
        start_hour = parse_hour_bound(args.start_hour, "--start-hour")
        end_hour = parse_hour_bound(args.end_hour, "--end-hour")
    except ValueError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1

    if args.limit < 0 or args.min_interval_minutes < 0:
        print("Erro: --limit e --min-interval-minutes não podem ser negativos.", file=sys.stderr)
        return 1
    if not math.isfinite(args.min_drop_percent) or args.min_drop_percent < 0:
        print("Erro: --min-drop-percent deve ser finito >= 0.", file=sys.stderr)
        return 1

    token = os.environ.get("PINTEREST_ACCESS_TOKEN", "").strip()
    board_id = os.environ.get("PINTEREST_BOARD_ID", "").strip()
    if not args.dry_run and (not token or not board_id):
        print("[INFO] PINTEREST_ACCESS_TOKEN ou PINTEREST_BOARD_ID ausente; pulando Pinterest.")
        return 0

    tz = get_timezone(args.timezone)
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(tz)

    queue_path = Path(args.queue_file)
    state_path = Path(args.state_file)

    # Leitura rápida sob lock para decidir janela, cadência e candidatos
    with state_file_lock(state_path):
        try:
            queue = load_json_dict(queue_path, {"version": 1, "items": {}}, "items")
            state = load_json_dict(state_path, {"version": 1, "meta": {}, "offers": {}}, "offers")
        except RuntimeError as exc:
            print(f"Erro: {exc}", file=sys.stderr)
            return 1

        if not args.ignore_schedule and not is_within_daily_window(now_local, start_hour, end_hour):
            print(f"[INFO] Pinterest: fora da janela ({start_hour:02d}h-{end_hour:02d}h).")
            return 0

        if not args.ignore_schedule and args.min_interval_minutes > 0:
            latest = get_last_pinterest_post(state)
            if latest is not None:
                elapsed = now_utc - latest
                min_delta = timedelta(minutes=args.min_interval_minutes)
                if elapsed < min_delta:
                    wait_min = max(1, math.ceil((min_delta - elapsed).total_seconds() / 60))
                    print(f"[INFO] Pinterest: intervalo mínimo não atingido (aguarde ~{wait_min} min).")
                    return 0

        items: dict[str, Any] = queue["items"]
        state_offers: dict[str, Any] = state["offers"]
        candidates: list[tuple[str, dict[str, Any], str]] = []

        for slug in sorted(items.keys()):
            item = items[slug]
            if not isinstance(item, dict):
                continue
            price_cents = item.get("price_cents")
            if not isinstance(price_cents, int) or price_cents <= 0:
                continue
            _, prev_entry = find_state_entry(state_offers, slug, item.get("produto_id"))
            eligible, reason = should_publish_channel(
                price_cents,
                prev_entry,
                posted_at_key="pinterest_posted_at",
                posted_price_key="pinterest_posted_price_cents",
                drop_alert_key="pinterest_drop_alert_sent",
                min_drop_percent=args.min_drop_percent,
            )
            if eligible:
                candidates.append((slug, item, reason))

    if not candidates:
        print("[INFO] Pinterest: nenhuma oferta elegível na fila.")
        return 0

    posted = 0
    for slug, item, reason in candidates[: args.limit]:
        pin_data = item.get("pinterest") if isinstance(item.get("pinterest"), dict) else {}
        img_path = resolve_safe_project_file(item.get("image_path"))
        if img_path is None:
            print(f"[AVISO] Pinterest: imagem ausente ou inválida para '{slug}'.", file=sys.stderr)
            continue

        link = resolve_pin_link(item, pin_data, args.use_affiliate_link)
        title = str(pin_data.get("title") or slug).strip()
        description = str(pin_data.get("description") or "").strip()
        price_cents = int(item["price_cents"])
        prod_id = normalize_produto_id(item.get("produto_id"))

        if args.dry_run:
            print(f"[DRY-RUN Pinterest] slug={slug} motivo={reason} | title={title} | link={link}")
            posted += 1
            continue

        try:
            res = post_pin(token, board_id, title, description, link, img_path)
            pin_id = str(res.get("id") or "").strip()
            if not pin_id:
                raise RuntimeError(f"Resposta do Pinterest sem id de Pin: {res}")

            posted_at_iso = datetime.now(timezone.utc).isoformat()
            is_drop = reason.startswith("queda_preco")

            def _apply(st: dict[str, Any], entry: dict[str, Any]) -> None:
                prev_alert = parse_bool(entry.get("pinterest_drop_alert_sent"), default=False)
                entry["pinterest_pin_id"] = pin_id
                entry["pinterest_posted_at"] = posted_at_iso
                entry["pinterest_posted_price_cents"] = price_cents
                entry["pinterest_drop_alert_sent"] = prev_alert or is_drop
                st["meta"]["pinterest_last_posted_at"] = posted_at_iso

            mutate_offer_state_locked(state_path, slug, prod_id, _apply)
        except (RuntimeError, OSError) as exc:
            print(f"[ERRO] Pinterest falhou em '{slug}': {exc}", file=sys.stderr)
            return 1

        posted += 1
        print(f"[OK Pinterest] slug={slug} pin_id={pin_id} motivo={reason}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())