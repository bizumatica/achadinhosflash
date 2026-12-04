#!/usr/bin/env python3
"""Publica ofertas elegíveis do Hugo no Telegram com controle de estado."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import html
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
import uuid


CAPTION_LIMIT = 1024
# Formatos preferidos no sendPhoto; .avif fica como fallback por menor compatibilidade na API.
IMAGE_EXTENSIONS = (".webp", ".jpg", ".jpeg", ".png", ".avif")
PREFERRED_IMAGE_EXTENSIONS = IMAGE_EXTENSIONS[:-1]
MIME_TYPES = {
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".avif": "image/avif",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Envia ofertas publicadas para o Telegram de forma idempotente."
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
        default=None,
        help="Limita a quantidade máxima de envios na execução.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simula os envios e exibe payloads sem chamar a API nem alterar estado.",
    )
    return parser.parse_args()


def extract_base_url(config_path: Path) -> str:
    # Fallback seguro evita quebra de formatação quando baseURL não está definido.
    fallback = "https://example.com/"
    if not config_path.exists():
        return fallback

    try:
        content = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"[AVISO] Falha ao ler '{config_path}': {exc}", file=sys.stderr)
        return fallback

    match = re.search(r'^\s*baseURL\s*=\s*[\'"]([^\'"]+)[\'"]', content, re.MULTILINE)
    if not match:
        return fallback

    url = match.group(1).strip()
    if not url:
        return fallback
    return url if url.endswith("/") else f"{url}/"


def extract_frontmatter(markdown_text: str) -> dict[str, Any]:
    # Parser leve de front matter simples (YAML `---` ou TOML `+++`) sem libs externas.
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
        line = raw_line.strip()
        if not line or line.startswith("#") or sep not in line:
            continue
        key, raw_val = line.split(sep, 1)
        val = raw_val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        data[key.strip()] = val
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
    # Aritmética em centavos evita erros de ponto flutuante na comparação de preços.
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value * 100
    if isinstance(value, float):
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

    try:
        return round(float(cleaned) * 100)
    except ValueError:
        return None


def format_brl(cents: int) -> str:
    formatted = f"{cents / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {formatted}"


def is_valid_telegram_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _resolve_bundle_file(bundle_dir: Path, fm_image: Any) -> Path | None:
    if not fm_image:
        return None
    # Garante que o caminho explícito permaneça contido dentro do page bundle.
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

    return {
        "slug": slug,
        "produto_id": str(fm.get("produto_id") or "").strip() or None,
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

    # Fallback por produto_id evita repostagem se o slug da oferta for renomeado.
    if produto_id:
        for existing_slug, entry in state_offers.items():
            if isinstance(entry, dict) and entry.get("produto_id") == produto_id:
                return existing_slug, entry

    return None, None


def should_post(offer: dict[str, Any], prev_state: dict[str, Any] | None) -> tuple[bool, str]:
    if not prev_state or prev_state.get("telegram_message_id") is None:
        return True, "nova_oferta"

    last_cents = prev_state.get("last_posted_price_cents")
    current_cents = offer["price_cents"]
    if isinstance(last_cents, int) and current_cents < last_cents:
        return True, f"queda_preco ({format_brl(last_cents)} -> {format_brl(current_cents)})"

    return False, "sem_novidade_ou_queda"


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

    # Reduz progressivamente o título para manter tags HTML íntegras dentro do limite.
    max_len = len(offer["title"])
    while max_len > 10:
        max_len = int(max_len * 0.8)
        candidate = assemble_caption(f"{offer['title'][:max_len].rstrip()}…", offer, reason)
        if len(candidate) <= CAPTION_LIMIT:
            return candidate

    price_now = html.escape(format_brl(offer["price_cents"]))
    return f"🔥 <b>Oferta</b>\n<b>Por: {price_now}</b>\n{html.escape(offer['primary_url'])}"[:CAPTION_LIMIT]


def build_reply_markup(url: str) -> str | None:
    if not is_valid_telegram_url(url):
        return None
    return json.dumps(
        {"inline_keyboard": [[{"text": "Pegar oferta", "url": url}]]},
        ensure_ascii=False,
    )


def build_multipart_photo(
    chat_id: str, caption: str, reply_markup: str | None, image_path: Path
) -> tuple[bytes, str]:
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

    mime_type = MIME_TYPES.get(image_path.suffix.lower(), "application/octet-stream")
    body.extend(
        f"--{boundary}{crlf}"
        f'Content-Disposition: form-data; name="photo"; filename="{image_path.name}"{crlf}'
        f"Content-Type: {mime_type}{crlf}{crlf}".encode("utf-8")
    )
    body.extend(image_path.read_bytes())
    body.extend(f"{crlf}--{boundary}--{crlf}".encode("utf-8"))

    return bytes(body), f"multipart/form-data; boundary={boundary}"


def telegram_post(token: str, method: str, payload: bytes, content_type: str) -> int:
    api_url = f"https://api.telegram.org/bot{token}/{method}"
    req = urllib.request.Request(
        api_url,
        data=payload,
        headers={"Content-Type": content_type},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw_body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram HTTP {exc.code} em {method}: {err_body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Falha de rede ao chamar Telegram ({method}): {exc.reason}") from exc

    parsed = json.loads(raw_body)
    if not parsed.get("ok"):
        raise RuntimeError(f"Resposta Telegram ok=false em {method}: {parsed}")
    return int(parsed["result"]["message_id"])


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
        except RuntimeError as exc:
            # Fallback para texto evita perder a publicação quando o Telegram rejeita a mídia.
            print(
                f"[AVISO] sendPhoto falhou para '{offer['slug']}' ({exc}); fallback para sendMessage.",
                file=sys.stderr,
            )

    return send_text_message(token, chat_id, caption, reply_markup)


def load_state(state_path: Path) -> dict[str, Any]:
    if not state_path.exists():
        return {"version": 1, "offers": {}}

    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Falha ao carregar estado em '{state_path}': {exc}") from exc

    if not isinstance(data, dict) or not isinstance(data.get("offers"), dict):
        raise RuntimeError(f"Estrutura inválida no arquivo de estado '{state_path}'.")
    return data


def save_state(state_path: Path, state: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    # Grava em arquivo temporário único e substitui atomicamente para evitar estado parcial.
    tmp_path = state_path.parent / f".{state_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    tmp_path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    tmp_path.replace(state_path)


def _record_publication(
    state_offers: dict[str, Any],
    state_path: Path,
    state: dict[str, Any],
    offer: dict[str, Any],
    prev_slug: str | None,
    message_id: int,
) -> None:
    slug = offer["slug"]
    if prev_slug and prev_slug != slug:
        state_offers.pop(prev_slug, None)

    state_offers[slug] = {
        "produto_id": offer["produto_id"],
        "telegram_posted_at": datetime.now(timezone.utc).isoformat(),
        "telegram_message_id": message_id,
        "last_posted_price_cents": offer["price_cents"],
        "last_url": offer["primary_url"],
        "site_url": offer["site_url"],
    }
    try:
        save_state(state_path, state)
    except OSError as exc:
        raise RuntimeError(
            f"Mensagem enviada ({message_id}) para '{slug}', mas falhou ao salvar estado: {exc}"
        ) from exc


def main() -> int:
    args = parse_args()
    if args.limit is not None and args.limit < 0:
        print("Erro: --limit não pode ser negativo.", file=sys.stderr)
        return 1

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not args.dry_run and (not token or not chat_id):
        print(
            "Erro: defina TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID no ambiente (ou use --dry-run).",
            file=sys.stderr,
        )
        return 1

    state_path = Path(args.state_file)
    try:
        base_url = extract_base_url(Path(args.config_file))
        offers = load_offers(Path(args.content_dir), base_url, args.slug)
        state = load_state(state_path)
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1

    state_offers: dict[str, Any] = state["offers"]
    sent_count = 0

    for offer in offers:
        if args.limit is not None and sent_count >= args.limit:
            break

        slug = offer["slug"]
        prev_slug, prev = find_previous_state(state_offers, slug, offer["produto_id"])
        eligible, reason = should_post(offer, prev)
        if not eligible:
            continue

        if args.dry_run:
            print(f"[DRY-RUN] slug={slug} motivo={reason} url={offer['primary_url']}")
            print(build_caption(offer, reason))
            print("-" * 40)
            sent_count += 1
            continue

        try:
            message_id = send_offer(token, chat_id, offer, reason)
            _record_publication(state_offers, state_path, state, offer, prev_slug, message_id)
        except RuntimeError as exc:
            print(f"[ERRO] Falha ao processar '{slug}': {exc}", file=sys.stderr)
            return 1

        print(f"[OK] slug={slug} message_id={message_id} motivo={reason}")
        sent_count += 1

    print(f"Concluído. Envios processados: {sent_count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())