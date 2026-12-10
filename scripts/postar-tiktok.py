#!/usr/bin/env python3
"""Gera vídeo vertical (9:16) via ffmpeg e publica ofertas da fila social no TikTok com lock e alerta único."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any
import urllib.error
import urllib.request

from estado_compartilhado import (
    find_state_entry,
    get_timezone,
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

TIKTOK_INBOX_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
TIKTOK_DIRECT_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/video/init/"
DEFAULT_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Gera vídeo e envia oferta para o TikTok.")
    parser.add_argument("--queue-file", default="data/social-queue.json")
    parser.add_argument("--state-file", default="data/publicacoes-estado.json")
    parser.add_argument("--start-hour", type=int, default=8)
    parser.add_argument("--end-hour", type=int, default=21)
    parser.add_argument("--timezone", default="America/Sao_Paulo")
    parser.add_argument("--min-interval-minutes", type=int, default=120)
    parser.add_argument("--min-drop-percent", type=float, default=5.0)
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument("--ignore-schedule", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def get_last_tiktok_post(state: dict[str, Any]) -> datetime | None:
    latest = parse_iso_timestamp((state.get("meta") or {}).get("tiktok_last_posted_at"))
    for entry in (state.get("offers") or {}).values():
        if isinstance(entry, dict):
            dt = parse_iso_timestamp(entry.get("tiktok_posted_at"))
            if dt and (latest is None or dt > latest):
                latest = dt
    return latest


def escape_drawtext(text: str) -> str:
    cleaned = " ".join(text.splitlines()).strip()
    return (
        cleaned.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("%", "\\%")
    )


def render_vertical_video(image_path: Path, hook_text: str, out_mp4: Path) -> None:
    if not shutil.which("ffmpeg"):
        raise RuntimeError("Binário 'ffmpeg' não encontrado no ambiente.")

    safe_hook = escape_drawtext(hook_text[:55] or "Achado do dia!")
    font_opt = f":fontfile={DEFAULT_FONT}" if Path(DEFAULT_FONT).is_file() else ""

    filter_complex = (
        "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,boxblur=25:5[bg];"
        "[0:v]scale=920:920:force_original_aspect_ratio=decrease[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2[v1];"
        f"[v1]drawtext=text='{safe_hook}'{font_opt}:fontcolor=white:fontsize=46:"
        "box=1:boxcolor=0x111111@0.82:boxborderw=24:x=(w-text_w)/2:y=220,"
        f"drawtext=text='Link em achadinhosflash.net.br'{font_opt}:fontcolor=yellow:fontsize=38:"
        "box=1:boxcolor=0x111111@0.82:boxborderw=20:x=(w-text_w)/2:y=1620[vout]"
    )

    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-loop",
        "1",
        "-t",
        "6",
        "-i",
        str(image_path),
        "-f",
        "lavfi",
        "-t",
        "6",
        "-i",
        "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-filter_complex",
        filter_complex,
        "-map",
        "[vout]",
        "-map",
        "1:a",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-r",
        "30",
        "-c:a",
        "aac",
        "-shortest",
        str(out_mp4),
    ]
    try:
        subprocess.run(cmd, check=True, timeout=60)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Timeout ao renderizar vídeo MP4 com ffmpeg.") from exc


def upload_to_tiktok(token: str, mp4_path: Path, caption: str, mode: str) -> str:
    video_bytes = mp4_path.read_bytes()
    size = len(video_bytes)
    if size <= 0:
        raise RuntimeError("Arquivo MP4 gerado está vazio.")

    if mode == "direct":
        init_url = TIKTOK_DIRECT_INIT_URL
        init_body: dict[str, Any] = {
            "post_info": {
                "title": caption[:2200],
                "privacy_level": "PUBLIC_TO_EVERYONE",
                "disable_duet": False,
                "disable_comment": False,
                "disable_stitch": False,
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": size,
                "total_chunk_count": 1,
            },
        }
    else:
        init_url = TIKTOK_INBOX_INIT_URL
        init_body = {
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": size,
                "total_chunk_count": 1,
            }
        }

    init_payload = json.dumps(init_body).encode("utf-8")
    init_res: dict[str, Any] | None = None
    for attempt in range(1, 3):
        req_init = urllib.request.Request(
            init_url,
            data=init_payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=UTF-8",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req_init, timeout=30) as resp:
                init_res = json.loads(resp.read().decode("utf-8"))
                break
        except urllib.error.HTTPError as exc:
            detail = redact_secrets(exc.read().decode("utf-8", errors="replace"), token)
            if exc.code == 429 and attempt < 2:
                time.sleep(5)
                continue
            raise RuntimeError(f"Erro HTTP {exc.code} ao iniciar upload TikTok: {detail}") from None
        except urllib.error.URLError as exc:
            reason = redact_secrets(str(exc.reason), token)
            raise RuntimeError(f"Falha de rede ao iniciar upload TikTok: {reason}") from None
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Resposta não-JSON do TikTok: {exc}") from None

    if not isinstance(init_res, dict):
        raise RuntimeError("Resposta inválida ao iniciar upload TikTok.")

    data = init_res.get("data") if isinstance(init_res.get("data"), dict) else {}
    upload_url = str(data.get("upload_url") or "").strip()
    publish_id = str(data.get("publish_id") or "").strip()
    if not upload_url or not publish_id:
        safe_resp = redact_secrets(str(init_res), token)
        raise RuntimeError(f"Resposta inesperada do TikTok: {safe_resp}")

    req_put = urllib.request.Request(
        upload_url,
        data=video_bytes,
        headers={
            "Content-Type": "video/mp4",
            "Content-Length": str(size),
            "Content-Range": f"bytes 0-{size - 1}/{size}",
        },
        method="PUT",
    )
    try:
        with urllib.request.urlopen(req_put, timeout=60) as put_resp:
            if put_resp.status not in (200, 201):
                raise RuntimeError(f"Falha no upload do vídeo TikTok (status {put_resp.status}).")
    except urllib.error.HTTPError as exc:
        detail = redact_secrets(exc.read().decode("utf-8", errors="replace"), token)
        raise RuntimeError(f"Erro HTTP {exc.code} no envio de bytes ao TikTok: {detail}") from None
    except urllib.error.URLError as exc:
        reason = redact_secrets(str(exc.reason), token)
        raise RuntimeError(f"Falha de rede no envio de bytes ao TikTok: {reason}") from None

    return publish_id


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

    token = os.environ.get("TIKTOK_ACCESS_TOKEN", "").strip()
    mode = os.environ.get("TIKTOK_POST_MODE", "inbox").strip().lower()
    if mode not in ("inbox", "direct"):
        print(f"Erro: TIKTOK_POST_MODE inválido ('{mode}'); use 'inbox' ou 'direct'.", file=sys.stderr)
        return 1

    if not args.dry_run and not token:
        print("[INFO] TIKTOK_ACCESS_TOKEN ausente; pulando TikTok.")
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
            print(f"[INFO] TikTok: fora da janela ({start_hour:02d}h-{end_hour:02d}h).")
            return 0

        if not args.ignore_schedule and args.min_interval_minutes > 0:
            latest = get_last_tiktok_post(state)
            if latest is not None:
                elapsed = now_utc - latest
                min_delta = timedelta(minutes=args.min_interval_minutes)
                if elapsed < min_delta:
                    wait_min = max(1, math.ceil((min_delta - elapsed).total_seconds() / 60))
                    print(f"[INFO] TikTok: intervalo mínimo não atingido (aguarde ~{wait_min} min).")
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
                posted_at_key="tiktok_posted_at",
                posted_price_key="tiktok_posted_price_cents",
                drop_alert_key="tiktok_drop_alert_sent",
                min_drop_percent=args.min_drop_percent,
            )
            if eligible:
                candidates.append((slug, item, reason))

    if not candidates:
        print("[INFO] TikTok: nenhuma oferta elegível na fila.")
        return 0

    posted = 0
    for slug, item, reason in candidates[: args.limit]:
        img_path = resolve_safe_project_file(item.get("image_path"))
        if img_path is None:
            print(f"[AVISO] TikTok: imagem ausente ou inválida para '{slug}'.", file=sys.stderr)
            continue

        tk_data = item.get("tiktok") if isinstance(item.get("tiktok"), dict) else {}
        hook = str(tk_data.get("hook") or "Achado do dia!").strip()
        caption = str(tk_data.get("caption") or "").strip()
        price_cents = int(item["price_cents"])
        prod_id = normalize_produto_id(item.get("produto_id"))

        if args.dry_run:
            print(f"[DRY-RUN TikTok] slug={slug} motivo={reason} | hook={hook}")
            posted += 1
            continue

        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                out_mp4 = Path(tmpdir) / f"{slug}.mp4"
                render_vertical_video(img_path, hook, out_mp4)
                publish_id = upload_to_tiktok(token, out_mp4, caption, mode)

            posted_at_iso = datetime.now(timezone.utc).isoformat()
            is_drop = reason.startswith("queda_preco")

            def _apply(st: dict[str, Any], entry: dict[str, Any]) -> None:
                prev_alert = parse_bool(entry.get("tiktok_drop_alert_sent"), default=False)
                entry["tiktok_publish_id"] = publish_id
                entry["tiktok_posted_at"] = posted_at_iso
                entry["tiktok_posted_price_cents"] = price_cents
                entry["tiktok_drop_alert_sent"] = prev_alert or is_drop
                st["meta"]["tiktok_last_posted_at"] = posted_at_iso

            mutate_offer_state_locked(state_path, slug, prod_id, _apply)
        except (RuntimeError, subprocess.CalledProcessError, OSError) as exc:
            print(f"[ERRO] TikTok falhou em '{slug}': {exc}", file=sys.stderr)
            return 1

        posted += 1
        print(f"[OK TikTok ({mode})] slug={slug} publish_id={publish_id} motivo={reason}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())