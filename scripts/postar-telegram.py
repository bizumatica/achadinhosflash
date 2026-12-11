#!/usr/bin/env python3
"""Publica ofertas elegíveis do Hugo no Telegram com janela diária, cadência dinâmica e 1 alerta de queda."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import html
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Iterator
import urllib.error
import urllib.parse
import urllib.request
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


CAPTION_LIMIT = 1024
MAX_TELEGRAM_PHOTO_BYTES = 10 * 1024 * 1024  # 10 MB (limite oficial Telegram sendPhoto)
RUNNER_JITTER_GRACE_MINUTES = 3
WINDOW_END_SAFETY_MINUTES = 15
IMAGE_EXTENSIONS = (".webp", ".jpg", ".jpeg", ".png", ".avif")
PREFERRED_IMAGE_EXTENSIONS = IMAGE_EXTENSIONS[:-1]
MIME_TYPES = {
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".avif": "image/avif",
}


def redact_token(text: str, token: str) -> str:
    if not token:
        return text
    return text.replace(token, "***REDACTED***")


def get_timezone(tz_name: str) -> ZoneInfo | timezone:
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        if tz_name in ("America/Sao_Paulo", "BRT", "-03:00"):
            return timezone(timedelta(hours=-3), name="America/Sao_Paulo")
        print(
            f"[AVISO] Fuso '{tz_name}' indisponível no sistema; usando UTC-3 (America/Sao_Paulo).",
            file=sys.stderr,
        )
        return timezone(timedelta(hours=-3), name="America/Sao_Paulo")


def parse_hour_bound(value: int, flag: str) -> int:
    if not 0 <= value <= 24:
        raise ValueError(f"{flag} deve estar entre 0 e 24 (recebido: {value}).")
    return value


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Envia ofertas para o Telegram com janela diária, cadência dinâmica e 1 alerta de queda."
    )
    parser.add_argument(
        "--content-dir",
        default="content/ofertas",
        help="Diretório raiz dos page bundles de ofertas.",
    )
    parser.add_argument(
        "--config-file",
        default="config/_default/hugo.toml",
        help="Arquivo de configuração do Hugo para extrair baseURL.",
    )
    parser.add_argument(
        "--state-file",
        default="data/publicacoes-estado.json",
        help="Arquivo JSON de controle de estado das publicações.",
    )
    parser.add_argument(
        "--slug",
        default=None,
        help="Filtra apenas a oferta com este slug.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=1,
        help="Máximo de envios por execução do script (padrão: 1).",
    )
    parser.add_argument(
        "--start-hour",
        type=int,
        default=7,
        help="Hora inicial da janela diária (0-24, padrão: 7).",
    )
    parser.add_argument(
        "--end-hour",
        type=int,
        default=21,
        help="Hora final da janela diária (0-24, padrão: 21).",
    )
    parser.add_argument(
        "--timezone",
        default="America/Sao_Paulo",
        help="Fuso horário da janela diária (padrão: America/Sao_Paulo).",
    )
    parser.add_argument(
        "--min-interval-minutes",
        type=int,
        default=35,
        help="Intervalo mínimo em minutos entre publicações no canal (padrão: 35).",
    )
    parser.add_argument(
        "--max-interval-minutes",
        type=int,
        default=120,
        help="Intervalo máximo em minutos usado quando --dynamic-pacing está ativo (padrão: 120).",
    )
    parser.add_argument(
        "--dynamic-pacing",
        action="store_true",
        help="Ajusta o intervalo dinamicamente dividindo o tempo restante da janela pelo tamanho da fila.",
    )
    parser.add_argument(
        "--min-drop-percent",
        type=float,
        default=5.0,
        help="Queda percentual mínima para disparar o alerta único de queda (padrão: 5.0).",
    )
    parser.add_argument(
        "--ignore-schedule",
        action="store_true",
        help="Ignora janela horária e intervalo mínimo (útil para testes pontuais).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simula os envios e exibe payloads sem chamar a API nem alterar estado.",
    )
    return parser.parse_args()


def extract_base_url(config_path: Path) -> str:
    if not config_path.is_file():
        raise FileNotFoundError(
            f"Arquivo de configuração do Hugo não encontrado: '{config_path}'."
        )

    try:
        content = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(f"Falha ao ler '{config_path}': {exc}") from exc

    match = re.search(r'^\s*baseURL\s*=\s*[\'"]([^\'"]+)[\'"]', content, re.MULTILINE)
    if not match:
        raise RuntimeError(f"baseURL não encontrado em '{config_path}'.")

    url = match.group(1).strip()
    if not is_valid_telegram_url(url):
        raise RuntimeError(f"baseURL inválido em '{config_path}': '{url}'.")

    return url if url.endswith("/") else f"{url}/"


def _strip_unquoted_comment(raw_val: str) -> str:
    val = raw_val.strip()
    if not val:
        return ""
    if val[0] in ('"', "'"):
        quote = val[0]
        escaped = False
        for idx in range(1, len(val)):
            ch = val[idx]
            if escaped:
                escaped = False
                continue
            if ch == "\\":
                escaped = True
                continue
            if ch == quote:
                return val[1:idx]
        return val.strip(quote)
    return re.split(r"\s+#", val, maxsplit=1)[0].strip()


def extract_frontmatter(markdown_text: str) -> dict[str, Any]:
    lines = markdown_text.splitlines()
    if not lines:
        return {}

    delimiter = lines[0].strip()
    if delimiter not in ("---", "+++"):
        return {}

    end_idx = next(
        (idx for idx in range(1, len(lines)) if lines[idx].strip() == delimiter),
        None,
    )
    if end_idx is None:
        return {}

    sep = ":" if delimiter == "---" else "="
    data: dict[str, Any] = {}
    for raw_line in lines[1:end_idx]:
        if raw_line.startswith((" ", "\t")):
            continue
        line = raw_line.strip()
        if not line or line.startswith("#") or sep not in line:
            continue
        key, raw_val = line.split(sep, 1)
        data[key.strip()] = _strip_unquoted_comment(raw_val)
    return data


def parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    normalized = str(value).strip().lower()
    if normalized in ("true", "1", "yes", "sim"):
        return True
    if normalized in ("false", "0", "no", "nao"):
        return False
    return default


def parse_price_to_cents(value: Any) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value * 100
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return round(value * 100)

    cleaned = re.sub(r"[^\d,\.]", "", str(value).strip())
    if not cleaned:
        return None

    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    elif "." in cleaned:
        if re.search(r"\.\d{1,2}$", cleaned):
            last_dot = cleaned.rfind(".")
            int_part = cleaned[:last_dot].replace(".", "")
            dec_part = cleaned[last_dot + 1 :]
            cleaned = f"{int_part}.{dec_part}"
        else:
            cleaned = cleaned.replace(".", "")

    try:
        numeric = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(numeric):
        return None
    return round(numeric * 100)


def format_brl(cents: int) -> str:
    formatted = f"{cents / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {formatted}"


def is_valid_telegram_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _resolve_bundle_file(bundle_dir: Path, fm_image: Any) -> Path | None:
    if not fm_image:
        return None
    candidate = (bundle_dir / str(fm_image).lstrip("./")).resolve()
    if candidate.is_file() and bundle_dir.resolve() in candidate.parents:
        return candidate
    return None


def find_bundle_image(bundle_dir: Path, fm_image: Any) -> Path | None:
    explicit = _resolve_bundle_file(bundle_dir, fm_image)
    if explicit and explicit.suffix.lower() in PREFERRED_IMAGE_EXTENSIONS:
        return explicit

    for ext in PREFERRED_IMAGE_EXTENSIONS:
        for file_path in sorted(bundle_dir.iterdir()):
            if file_path.is_file() and file_path.suffix.lower() == ext:
                return file_path

    if explicit:
        return explicit

    for file_path in sorted(bundle_dir.iterdir()):
        if file_path.is_file() and file_path.suffix.lower() in IMAGE_EXTENSIONS:
            return file_path

    return None


def _build_offer(bundle_dir: Path, base_url: str, slug_filter: str | None) -> dict[str, Any] | None:
    if not bundle_dir.is_dir():
        return None
    index_md = bundle_dir / "index.md"
    if not index_md.is_file():
        return None

    slug = bundle_dir.name
    if slug_filter and slug != slug_filter:
        return None

    try:
        markdown_text = index_md.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"[AVISO] Falha ao ler '{index_md}': {exc}", file=sys.stderr)
        return None

    fm = extract_frontmatter(markdown_text)
    if parse_bool(fm.get("draft"), default=False):
        return None

    preco_por_cents = parse_price_to_cents(fm.get("preco_por"))
    if preco_por_cents is None or preco_por_cents <= 0:
        print(f"[AVISO] Oferta '{slug}' sem preco_por válido; ignorada.", file=sys.stderr)
        return None

    preco_de_cents = parse_price_to_cents(fm.get("preco_de"))
    discount_pct: int | None = None
    if preco_de_cents and preco_de_cents > preco_por_cents:
        discount_pct = round(((preco_de_cents - preco_por_cents) / preco_de_cents) * 100)

    site_url = f"{base_url}ofertas/{slug}/"
    raw_affiliate = str(fm.get("link_afiliado") or "").strip()
    has_affiliate = is_valid_telegram_url(raw_affiliate)
    if raw_affiliate and not has_affiliate:
        print(
            f"[AVISO] Oferta '{slug}' com link_afiliado inválido; usando fallback do site.",
            file=sys.stderr,
        )

    prod_id_raw = str(fm.get("produto_id") or "").strip().upper()

    return {
        "slug": slug,
        "produto_id": prod_id_raw or None,
        "title": str(fm.get("title") or slug.replace("-", " ").title()).strip(),
        "price_cents": preco_por_cents,
        "old_price_cents": preco_de_cents,
        "discount_pct": discount_pct,
        "cupom": str(fm.get("cupom") or "").strip(),
        "primary_url": raw_affiliate if has_affiliate else site_url,
        "site_url": site_url,
        "has_affiliate": has_affiliate,
        "image_path": find_bundle_image(bundle_dir, fm.get("image")),
    }


def load_offers(content_dir: Path, base_url: str, slug_filter: str | None) -> list[dict[str, Any]]:
    if not content_dir.is_dir():
        raise FileNotFoundError(f"Diretório de ofertas não encontrado: {content_dir}")

    offers: list[dict[str, Any]] = []
    for bundle_dir in sorted(content_dir.iterdir()):
        offer = _build_offer(bundle_dir, base_url, slug_filter)
        if offer is not None:
            offers.append(offer)
    return offers


def find_previous_state(
    state_offers: dict[str, Any], slug: str, produto_id: str | None
) -> tuple[str | None, dict[str, Any] | None]:
    if slug in state_offers and isinstance(state_offers[slug], dict):
        return slug, state_offers[slug]

    if produto_id:
        target_id = produto_id.strip().upper()
        for existing_slug, entry in state_offers.items():
            if not isinstance(entry, dict):
                continue
            existing_id = str(entry.get("produto_id") or "").strip().upper()
            if existing_id and existing_id == target_id:
                return existing_slug, entry

    return None, None


def should_post(
    offer: dict[str, Any], prev_state: dict[str, Any] | None, min_drop_percent: float
) -> tuple[bool, str]:
    if not prev_state or prev_state.get("telegram_message_id") is None:
        return True, "nova_oferta"

    if parse_bool(prev_state.get("price_drop_alert_sent"), default=False):
        return False, "alerta_queda_ja_enviado"

    last_cents = prev_state.get("last_posted_price_cents")
    current_cents = offer["price_cents"]
    if isinstance(last_cents, int) and last_cents > 0 and current_cents < last_cents:
        drop_pct = ((last_cents - current_cents) / last_cents) * 100.0
        if drop_pct >= min_drop_percent:
            return (
                True,
                f"queda_preco ({format_brl(last_cents)} -> {format_brl(current_cents)}, -{drop_pct:.1f}%)",
            )
        return False, f"queda_abaixo_do_minimo ({drop_pct:.1f}% < {min_drop_percent:.1f}%)"

    return False, "sem_novidade_ou_queda"


def parse_iso_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def get_last_global_post_time(state: dict[str, Any]) -> datetime | None:
    latest: datetime | None = None
    meta = state.get("meta")
    if isinstance(meta, dict):
        meta_dt = parse_iso_timestamp(meta.get("last_posted_at"))
        if meta_dt and (latest is None or meta_dt > latest):
            latest = meta_dt

    offers_state = state.get("offers")
    if isinstance(offers_state, dict):
        for entry in offers_state.values():
            if not isinstance(entry, dict):
                continue
            dt = parse_iso_timestamp(entry.get("telegram_posted_at"))
            if dt and (latest is None or dt > latest):
                latest = dt

    return latest


def is_within_daily_window(local_now: datetime, start_hour: int, end_hour: int) -> bool:
    if start_hour == end_hour:
        return True
    current_minutes = local_now.hour * 60 + local_now.minute
    start_minutes = start_hour * 60
    end_minutes = end_hour * 60
    if start_minutes < end_minutes:
        return start_minutes <= current_minutes < end_minutes
    return current_minutes >= start_minutes or current_minutes < end_minutes


def remaining_window_minutes(local_now: datetime, start_hour: int, end_hour: int) -> float:
    current_minutes = local_now.hour * 60 + local_now.minute + (local_now.second / 60.0)
    if start_hour == end_hour:
        return 24 * 60.0
    start_minutes = start_hour * 60.0
    end_minutes = end_hour * 60.0
    if start_minutes < end_minutes:
        return max(0.0, end_minutes - current_minutes)
    if current_minutes >= start_minutes:
        return (24 * 60.0 - current_minutes) + end_minutes
    return max(0.0, end_minutes - current_minutes)


def compute_effective_interval_minutes(
    local_now: datetime,
    start_hour: int,
    end_hour: int,
    queue_size: int,
    min_minutes: int,
    max_minutes: int,
    dynamic: bool,
) -> tuple[int, str]:
    if not dynamic or queue_size <= 0:
        return min_minutes, f"fixo={min_minutes}min"

    rem_min = remaining_window_minutes(local_now, start_hour, end_hour)
    usable_min = max(0.0, rem_min - WINDOW_END_SAFETY_MINUTES)
    if queue_size == 1 or usable_min <= min_minutes:
        return min_minutes, f"dinamico={min_minutes}min (fila={queue_size}, restante={rem_min:.0f}min)"

    raw_slot = math.floor(usable_min / queue_size)
    effective = max(min_minutes, min(max_minutes, raw_slot))
    return (
        effective,
        f"dinamico={effective}min (fila={queue_size}, restante={rem_min:.0f}min, slot_bruto={raw_slot}min)",
    )


def _format_link_line(label: str, url: str, icon: str = "🔗") -> str:
    if is_valid_telegram_url(url):
        return f'{icon} <a href="{html.escape(url, quote=True)}">{html.escape(label)}</a>'
    return f"{icon} {html.escape(label)}: {html.escape(url)}"


def assemble_caption(title_raw: str, offer: dict[str, Any], reason: str) -> str:
    title = html.escape(title_raw)
    price_now = html.escape(format_brl(offer["price_cents"]))
    header = (
        f"📉 <b>Queda de preço!</b> <b>{title}</b>"
        if reason.startswith("queda_preco")
        else f"🔥 <b>{title}</b>"
    )
    lines = [header]

    if offer["old_price_cents"] and offer["old_price_cents"] > offer["price_cents"]:
        old_fmt = html.escape(format_brl(offer["old_price_cents"]))
        lines.append(f"De: <s>{old_fmt}</s> → <b>Por: {price_now}</b>")
    else:
        lines.append(f"<b>Por: {price_now}</b>")

    if offer["discount_pct"]:
        lines.append(f"🏷️ Desconto: <b>{offer['discount_pct']}% OFF</b>")

    if offer["cupom"]:
        lines.append(f"🎟️ Cupom: <code>{html.escape(offer['cupom'])}</code>")

    lines.append(_format_link_line("Pegar oferta", offer["primary_url"]))
    if offer["has_affiliate"] and offer["site_url"] != offer["primary_url"]:
        lines.append(_format_link_line("Ficha e validação", offer["site_url"], icon="📋"))

    return "\n".join(lines)


def build_caption(offer: dict[str, Any], reason: str) -> str:
    caption = assemble_caption(offer["title"], offer, reason)
    if len(caption) <= CAPTION_LIMIT:
        return caption

    max_len = len(offer["title"])
    while max_len > 10:
        max_len = int(max_len * 0.8)
        candidate = assemble_caption(f"{offer['title'][:max_len].rstrip()}…", offer, reason)
        if len(candidate) <= CAPTION_LIMIT:
            return candidate

    price_now = format_brl(offer["price_cents"])
    plain_fallback = f"🔥 Oferta\nPor: {price_now}\n{offer['primary_url']}"
    return html.escape(plain_fallback[:CAPTION_LIMIT])


def build_reply_markup(url: str) -> str | None:
    if not is_valid_telegram_url(url):
        return None
    return json.dumps(
        {"inline_keyboard": [[{"text": "Pegar oferta", "url": url}]]},
        ensure_ascii=False,
    )


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    return cleaned[:100] or "image.webp"


def build_multipart_photo(
    chat_id: str, caption: str, reply_markup: str | None, image_path: Path
) -> tuple[bytes, str]:
    file_size = image_path.stat().st_size
    if file_size <= 0 or file_size > MAX_TELEGRAM_PHOTO_BYTES:
        raise RuntimeError(
            f"Imagem '{image_path.name}' fora do limite permitido ({file_size} bytes)."
        )

    boundary = f"----AchadinhosFlashBoundary{uuid.uuid4().hex}"
    crlf = "\r\n"

    fields: dict[str, str] = {
        "chat_id": chat_id,
        "caption": caption,
        "parse_mode": "HTML",
    }
    if reply_markup:
        fields["reply_markup"] = reply_markup

    body = bytearray()
    for name, value in fields.items():
        body.extend(
            f"--{boundary}{crlf}"
            f'Content-Disposition: form-data; name="{name}"{crlf}{crlf}'
            f"{value}{crlf}".encode("utf-8")
        )

    safe_filename = _sanitize_filename(image_path.name)
    mime_type = MIME_TYPES.get(image_path.suffix.lower(), "application/octet-stream")
    body.extend(
        f"--{boundary}{crlf}"
        f'Content-Disposition: form-data; name="photo"; filename="{safe_filename}"{crlf}'
        f"Content-Type: {mime_type}{crlf}{crlf}".encode("utf-8")
    )
    body.extend(image_path.read_bytes())
    body.extend(f"{crlf}--{boundary}--{crlf}".encode("utf-8"))

    return bytes(body), f"multipart/form-data; boundary={boundary}"


def telegram_post(token: str, method: str, payload: bytes, content_type: str) -> int:
    api_url = f"https://api.telegram.org/bot{token}/{method}"
    max_attempts = 2

    for attempt in range(1, max_attempts + 1):
        req = urllib.request.Request(
            api_url,
            data=payload,
            headers={"Content-Type": content_type},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw_body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            err_body = redact_token(exc.read().decode("utf-8", errors="replace"), token)
            if exc.code == 429 and attempt < max_attempts:
                retry_after = 3
                try:
                    retry_after = min(
                        30, int(json.loads(err_body).get("parameters", {}).get("retry_after", 3))
                    )
                except (ValueError, TypeError, json.JSONDecodeError):
                    pass
                time.sleep(max(1, retry_after))
                continue
            raise RuntimeError(f"Telegram HTTP {exc.code} em {method}: {err_body}") from None
        except urllib.error.URLError as exc:
            reason = redact_token(str(exc.reason), token)
            raise RuntimeError(f"Falha de rede ao chamar Telegram ({method}): {reason}") from None

        try:
            parsed = json.loads(raw_body)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"Resposta inválida (não-JSON) do Telegram em {method}: {exc}"
            ) from None

        if not isinstance(parsed, dict) or not parsed.get("ok"):
            raise RuntimeError(f"Resposta Telegram ok=false em {method}: {parsed}")

        result = parsed.get("result")
        if not isinstance(result, dict) or "message_id" not in result:
            raise RuntimeError(f"Resposta Telegram sem message_id em {method}: {parsed}")
        return int(result["message_id"])

    raise RuntimeError(f"Falha inesperada ao chamar Telegram ({method}).")


def send_text_message(token: str, chat_id: str, text: str, reply_markup: str | None) -> int:
    params: dict[str, str] = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
    }
    if reply_markup:
        params["reply_markup"] = reply_markup

    form_data = urllib.parse.urlencode(params).encode("utf-8")
    return telegram_post(token, "sendMessage", form_data, "application/x-www-form-urlencoded")


def send_offer(token: str, chat_id: str, offer: dict[str, Any], reason: str) -> int:
    caption = build_caption(offer, reason)
    reply_markup = build_reply_markup(offer["primary_url"])
    image_path: Path | None = offer["image_path"]

    if image_path and image_path.is_file():
        try:
            payload, content_type = build_multipart_photo(
                chat_id, caption, reply_markup, image_path
            )
            return telegram_post(token, "sendPhoto", payload, content_type)
        except (RuntimeError, OSError) as exc:
            print(
                f"[AVISO] sendPhoto falhou para '{offer['slug']}' ({exc}); fallback para sendMessage.",
                file=sys.stderr,
            )

    return send_text_message(token, chat_id, caption, reply_markup)


@contextmanager
def state_file_lock(state_path: Path) -> Iterator[None]:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = state_path.parent / f".{state_path.name}.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_fp:
        fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)


def load_state(state_path: Path) -> dict[str, Any]:
    if not state_path.exists():
        return {"version": 1, "meta": {}, "offers": {}}

    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Falha ao carregar estado em '{state_path}': {exc}") from exc

    if not isinstance(data, dict) or not isinstance(data.get("offers"), dict):
        raise RuntimeError(f"Estrutura inválida no arquivo de estado '{state_path}'.")
    if not isinstance(data.get("meta"), dict):
        data["meta"] = {}
    data.setdefault("version", 1)
    return data


def save_state(state_path: Path, state: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_path.parent / f".{state_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        tmp_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        tmp_path.replace(state_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _record_publication(
    state_offers: dict[str, Any],
    state_path: Path,
    state: dict[str, Any],
    offer: dict[str, Any],
    prev_slug: str | None,
    prev_state: dict[str, Any] | None,
    message_id: int,
    reason: str,
    posted_at_iso: str,
) -> None:
    slug = offer["slug"]
    if prev_slug and prev_slug != slug:
        entry = dict(state_offers.pop(prev_slug))
    else:
        entry = dict(state_offers.get(slug) or {})

    already_alerted = bool(prev_state and parse_bool(prev_state.get("price_drop_alert_sent")))
    is_drop = reason.startswith("queda_preco")

    entry.update(
        {
            "produto_id": offer["produto_id"],
            "telegram_posted_at": posted_at_iso,
            "telegram_message_id": message_id,
            "last_posted_price_cents": offer["price_cents"],
            "price_drop_alert_sent": already_alerted or is_drop,
            "last_url": offer["primary_url"],
            "site_url": offer["site_url"],
        }
    )
    state_offers[slug] = entry
    state["meta"]["last_posted_at"] = posted_at_iso
    try:
        save_state(state_path, state)
    except OSError as exc:
        raise RuntimeError(
            f"Mensagem enviada ({message_id}) para '{slug}', mas falhou ao salvar estado: {exc}"
        ) from exc


def main() -> int:
    args = parse_args()
    try:
        start_hour = parse_hour_bound(args.start_hour, "--start-hour")
        end_hour = parse_hour_bound(args.end_hour, "--end-hour")
    except ValueError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1

    if args.limit < 0:
        print("Erro: --limit não pode ser negativo.", file=sys.stderr)
        return 1
    if args.min_interval_minutes < 0 or args.max_interval_minutes < 0:
        print("Erro: --min-interval-minutes e --max-interval-minutes não podem ser negativos.", file=sys.stderr)
        return 1
    if args.max_interval_minutes < args.min_interval_minutes:
        print("Erro: --max-interval-minutes não pode ser menor que --min-interval-minutes.", file=sys.stderr)
        return 1
    if not math.isfinite(args.min_drop_percent) or args.min_drop_percent < 0:
        print("Erro: --min-drop-percent deve ser um número finito >= 0.", file=sys.stderr)
        return 1

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not args.dry_run and (not token or not chat_id):
        print(
            "Erro: defina TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID no ambiente (ou use --dry-run).",
            file=sys.stderr,
        )
        return 1

    tz = get_timezone(args.timezone)
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(tz)

    state_path = Path(args.state_file)
    try:
        base_url = extract_base_url(Path(args.config_file))
        offers = load_offers(Path(args.content_dir), base_url, args.slug)
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1

    with state_file_lock(state_path):
        try:
            state = load_state(state_path)
        except RuntimeError as exc:
            print(f"Erro: {exc}", file=sys.stderr)
            return 1

        if not args.ignore_schedule and not is_within_daily_window(now_local, start_hour, end_hour):
            print(
                f"Fora da janela diária ({start_hour:02d}h–{end_hour:02d}h em {args.timezone}; "
                f"agora {now_local.strftime('%H:%M')}). Nenhum envio realizado."
            )
            return 0

        state_offers: dict[str, Any] = state["offers"]
        eligible_queue: list[tuple[dict[str, Any], str | None, dict[str, Any] | None, str]] = []
        for offer in offers:
            slug = offer["slug"]
            prev_slug, prev = find_previous_state(state_offers, slug, offer["produto_id"])
            eligible, reason = should_post(offer, prev, args.min_drop_percent)
            if eligible:
                eligible_queue.append((offer, prev_slug, prev, reason))

        if not eligible_queue:
            print("Concluído. Envios processados: 0 (sem novas ofertas ou quedas elegíveis).")
            return 0

        effective_interval, pacing_info = compute_effective_interval_minutes(
            local_now=now_local,
            start_hour=start_hour,
            end_hour=end_hour,
            queue_size=len(eligible_queue),
            min_minutes=args.min_interval_minutes,
            max_minutes=args.max_interval_minutes,
            dynamic=args.dynamic_pacing,
        )

        if not args.ignore_schedule and effective_interval > 0:
            last_post = get_last_global_post_time(state)
            if last_post is not None:
                elapsed = now_utc - last_post
                grace = timedelta(minutes=RUNNER_JITTER_GRACE_MINUTES if args.dynamic_pacing else 0)
                min_delta = max(timedelta(0), timedelta(minutes=effective_interval) - grace)
                if elapsed < min_delta:
                    wait_min = max(1, math.ceil((min_delta - elapsed).total_seconds() / 60))
                    print(
                        f"Intervalo alvo ({pacing_info}) ainda não atingido "
                        f"(aguarde ~{wait_min} min). Nenhum envio realizado."
                    )
                    return 0

        sent_count = 0
        for offer, prev_slug, prev, reason in eligible_queue[: args.limit]:
            slug = offer["slug"]
            if args.dry_run:
                print(f"[DRY-RUN] slug={slug} motivo={reason} cadencia=[{pacing_info}] url={offer['primary_url']}")
                print(build_caption(offer, reason))
                print("-" * 40)
                sent_count += 1
                continue

            posted_at_iso = datetime.now(timezone.utc).isoformat()
            try:
                message_id = send_offer(token, chat_id, offer, reason)
                _record_publication(
                    state_offers,
                    state_path,
                    state,
                    offer,
                    prev_slug,
                    prev,
                    message_id,
                    reason,
                    posted_at_iso,
                )
            except RuntimeError as exc:
                print(f"[ERRO] Falha ao processar '{slug}': {exc}", file=sys.stderr)
                return 1

            print(f"[OK] slug={slug} message_id={message_id} motivo={reason} cadencia=[{pacing_info}]")
            sent_count += 1

    print(
        f"Concluído. Envios processados: {sent_count} "
        f"(restantes na fila: {max(0, len(eligible_queue) - sent_count)}, "
        f"janela: {start_hour:02d}h–{end_hour:02d}h, {pacing_info})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())