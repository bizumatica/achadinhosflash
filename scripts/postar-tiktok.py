#!/usr/bin/env python3
"""Gera vídeo vertical (9:16) via ffmpeg e publica 1 oferta da fila social no TikTok."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any
import urllib.error
import urllib.request
import uuid

BRT = timezone(timedelta(hours=-3))
TIKTOK_INBOX_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
TIKTOK_DIRECT_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/video/init/"
DEFAULT_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Gera vídeo e envia oferta para o TikTok.")
    parser.add_argument("--queue-file", default="data/social-queue.json")
    parser.add_argument("--state-file", default="data/publicacoes-estado.json")
    parser.add_argument("--start-hour", type=int, default=8)
    parser.add_argument("--end-hour", type=int, default=21)
    parser.add_argument("--min-interval-minutes", type=int, default=120)
    parser.add_argument("--limit", type=int, default=1)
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
            dt = parse_iso(entry.get("tiktok_posted_at"))
            if dt and (latest is None or dt > latest):
                latest = dt

    if latest is not None:
        elapsed = (now_brt.astimezone(timezone.utc) - latest.astimezone(timezone.utc)).total_seconds() / 60.0
        if elapsed < min_minutes:
            return False, f"Intervalo mínimo não atingido ({elapsed:.1f}m < {min_minutes}m)."

    return True, "OK"


def escape_drawtext(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("%", "\\%")
    )


def render_vertical_video(image_path: Path, hook_text: str, out_mp4: Path) -> None:
    if not shutil.which("ffmpeg"):
        raise RuntimeError("Binário 'ffmpeg' não encontrado no ambiente.")

    safe_hook = escape_drawtext(hook_text[:55])
    font_opt = f":fontfile={DEFAULT_FONT}" if Path(DEFAULT_FONT).is_file() else ""

    # Fundo desfocado 1080x1920 + imagem nítida centralizada + faixa de texto superior e CTA inferior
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
    subprocess.run(cmd, check=True)


def upload_to_tiktok(token: str, mp4_path: Path, caption: str, mode: str) -> str:
    video_bytes = mp4_path.read_bytes()
    size = len(video_bytes)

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

    req_init = urllib.request.Request(
        init_url,
        data=json.dumps(init_body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req_init, timeout=30) as resp:
            init_res = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Erro HTTP {exc.code} ao iniciar upload TikTok: {detail}") from exc

    data = init_res.get("data", {})
    upload_url = data.get("upload_url")
    publish_id = data.get("publish_id", "")
    if not upload_url:
        raise RuntimeError(f"Resposta inesperada do TikTok: {init_res}")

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
    with urllib.request.urlopen(req_put, timeout=60) as put_resp:
        if put_resp.status not in (200, 201):
            raise RuntimeError(f"Falha no upload do vídeo TikTok (status {put_resp.status}).")

    return publish_id


def main() -> int:
    args = parse_args()
    token = os.environ.get("TIKTOK_ACCESS_TOKEN", "").strip()
    mode = os.environ.get("TIKTOK_POST_MODE", "inbox").strip().lower()

    if not args.dry_run and not token:
        print("[INFO] TIKTOK_ACCESS_TOKEN ausente; pulando TikTok.")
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
        print(f"[INFO] TikTok: {msg}")
        return 0

    posted = 0
    for slug in sorted(items.keys()):
        if posted >= args.limit:
            break

        item = items[slug]
        entry = state_offers.get(slug, {})
        if entry.get("tiktok_posted_price_cents") == item.get("price_cents") and entry.get("tiktok_posted_at"):
            continue

        img_path = Path(item.get("image_path", ""))
        if not img_path.is_file():
            print(f"[AVISO] Imagem ausente para '{slug}': {img_path}", file=sys.stderr)
            continue

        tk_data = item.get("tiktok", {})
        hook = tk_data.get("hook", "Achado do dia!")
        caption = tk_data.get("caption", "")

        if args.dry_run:
            print(f"[DRY-RUN TikTok] slug={slug} | hook={hook}")
            posted += 1
            continue

        with tempfile.TemporaryDirectory() as tmpdir:
            out_mp4 = Path(tmpdir) / f"{slug}.mp4"
            render_vertical_video(img_path, hook, out_mp4)
            publish_id = upload_to_tiktok(token, out_mp4, caption, mode)

        entry["produto_id"] = item.get("produto_id")
        entry["tiktok_publish_id"] = publish_id
        entry["tiktok_posted_at"] = datetime.now(timezone.utc).isoformat()
        entry["tiktok_posted_price_cents"] = item.get("price_cents")
        state_offers[slug] = entry
        posted += 1
        print(f"[OK TikTok ({mode})] {slug} -> publish_id={publish_id}")

    if not args.dry_run and posted > 0:
        atomic_write_json(Path(args.state_file), state)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())