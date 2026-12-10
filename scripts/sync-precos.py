#!/usr/bin/env python3
"""
scripts/sync-precos.py
Sincroniza preços oficiais das ofertas elegíveis (draft: false e sync_preco: true),
atualizando preco_por, preco_de e preco_verificado_em de forma atômica sem alterar
o corpo editorial do Markdown. Quando credenciais de API não estiverem configuradas,
ignora a consulta externa com aviso claro sem quebrar o pipeline.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
import urllib.error
import urllib.request
import uuid


FRONTMATTER_RE = re.compile(r"\A(---\s*\r?\n)(.*?)(\r?\n---(?:\r?\n|$))", re.S)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Sincroniza preços oficiais das ofertas publicadas no portal."
    )
    parser.add_argument("--content-dir", default="content/ofertas", help="Diretório das ofertas.")
    parser.add_argument("--slug", default=None, help="Sincroniza apenas a oferta com este slug.")
    parser.add_argument("--limit", type=int, default=None, help="Máximo de ofertas consultadas.")
    parser.add_argument(
        "--min-age-minutes",
        type=int,
        default=45,
        help="Idade mínima desde preco_verificado_em para consultar novamente (padrão: 45).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Simula sem gravar alterações.")
    return parser.parse_args()


def parse_price_cents(value: Any) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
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


def atomic_write_text(path: Path, content: str) -> None:
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        tmp_path.write_text(content, encoding="utf-8")
        tmp_path.replace(path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def get_fm_scalar(fm: str, key: str) -> str:
    m = re.search(rf"(?mi)^{re.escape(key)}:\s*(.+)$", fm)
    if not m:
        return ""
    val = re.sub(r"\s+#.*$", "", m.group(1).strip()).strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        return val[1:-1].strip()
    return val


def get_fm_first_store(fm: str) -> str:
    m_inline = re.search(r'(?mi)^stores\s*:\s*\[?\s*["\']?([^"\'\],\r\n#]+)', fm)
    if m_inline and m_inline.group(1).strip():
        return m_inline.group(1).strip()
    m_block = re.search(r'(?ms)^stores\s*:\s*\r?\n(?:\s*#.*\r?\n)*\s*-\s*["\']?([^"\'\r\n#]+)', fm)
    return m_block.group(1).strip() if m_block else ""


def set_fm_scalar(fm: str, key: str, formatted_value: str) -> str:
    pattern = re.compile(rf"(?mi)^({re.escape(key)}:\s*).*$")
    replacement = rf'\g<1>"{formatted_value}"'
    if pattern.search(fm):
        return pattern.sub(replacement, fm, count=1)
    newline = "\r\n" if "\r\n" in fm else "\n"
    return f'{fm.rstrip()}{newline}{key}: "{formatted_value}"'


def remove_fm_key(fm: str, key: str) -> str:
    return re.sub(rf"(?mi)^{re.escape(key)}:\s*.*\r?\n?", "", fm).rstrip()


def _sign_aws_v4(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _get_aws_signature_key(secret_key: str, date_stamp: str, region: str, service: str) -> bytes:
    k_date = _sign_aws_v4(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _sign_aws_v4(k_date, region)
    k_service = _sign_aws_v4(k_region, service)
    return _sign_aws_v4(k_service, "aws4_request")


def fetch_amazon_paapi_price_cents(
    asin: str, access_key: str, secret_key: str, partner_tag: str
) -> tuple[int | None, int | None]:
    """Consulta preço oficial na Amazon PA-API 5.0 (brasil: webservices.amazon.com.br, us-east-1)."""
    host = "webservices.amazon.com.br"
    region = "us-east-1"
    service = "ProductAdvertisingAPI"
    endpoint = f"https://{host}/paapi5/getitems"
    target = "com.amazon.paapi5.v1.ProductAdvertisingAPIv1.GetItems"

    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")

    payload_dict = {
        "ItemIds": [asin.upper()],
        "Resources": [
            "Offers.Listings.Price",
            "Offers.Listings.SavingBasis",
        ],
        "PartnerTag": partner_tag,
        "PartnerType": "Associates",
        "Marketplace": "www.amazon.com.br",
    }
    payload = json.dumps(payload_dict, separators=(",", ":")).encode("utf-8")
    payload_hash = hashlib.sha256(payload).hexdigest()

    canonical_headers = (
        f"content-encoding:amz-1.0\n"
        f"content-type:application/json; charset=utf-8\n"
        f"host:{host}\n"
        f"x-amz-date:{amz_date}\n"
        f"x-amz-target:{target}\n"
    )
    signed_headers = "content-encoding;content-type;host;x-amz-date;x-amz-target"
    canonical_request = (
        f"POST\n/paapi5/getitems\n\n{canonical_headers}\n{signed_headers}\n{payload_hash}"
    )

    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = (
        f"AWS4-HMAC-SHA256\n{amz_date}\n{credential_scope}\n"
        f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
    )
    signing_key = _get_aws_signature_key(secret_key, date_stamp, region, service)
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    auth_header = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )

    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Content-Encoding": "amz-1.0",
            "Content-Type": "application/json; charset=utf-8",
            "Host": host,
            "X-Amz-Date": amz_date,
            "X-Amz-Target": target,
            "Authorization": auth_header,
        },
        method="POST",
    )

    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    items = ((data.get("ItemsResult") or {}).get("Items") or [])
    if not items:
        return None, None
    listings = ((items[0].get("Offers") or {}).get("Listings") or [])
    if not listings:
        return None, None

    listing = listings[0]
    price_amount = ((listing.get("Price") or {}).get("Amount"))
    basis_amount = ((listing.get("SavingBasis") or {}).get("Amount"))

    por_cents = round(float(price_amount) * 100) if price_amount is not None else None
    de_cents = round(float(basis_amount) * 100) if basis_amount is not None else None
    return por_cents, de_cents


def is_recently_verified(verif_raw: str, min_age_minutes: int, now: datetime) -> bool:
    if not verif_raw or min_age_minutes <= 0:
        return False
    try:
        dt = datetime.fromisoformat(verif_raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age_sec = (now - dt).total_seconds()
        return age_sec < (min_age_minutes * 60)
    except ValueError:
        return False


def main() -> int:
    args = parse_args()
    if args.limit is not None and args.limit < 0:
        print("Erro: --limit não pode ser negativo.", file=sys.stderr)
        return 1
    if args.min_age_minutes < 0:
        print("Erro: --min-age-minutes não pode ser negativo.", file=sys.stderr)
        return 1

    content_dir = Path(args.content_dir)
    if not content_dir.is_dir():
        print(f"Erro: diretório não encontrado: {content_dir}", file=sys.stderr)
        return 1

    amz_key = os.getenv("AMAZON_ACCESS_KEY", "").strip()
    amz_secret = os.getenv("AMAZON_SECRET_KEY", "").strip()
    amz_tag = os.getenv("AMAZON_PARTNER_TAG", "").strip()
    has_amazon_creds = bool(amz_key and amz_secret and amz_tag)

    now = datetime.now(timezone.utc)
    now_iso = now.replace(microsecond=0).isoformat()
    checked = 0
    updated = 0
    skipped = 0

    for bundle in sorted(content_dir.iterdir()):
        if args.limit is not None and checked >= args.limit:
            break

        index_md = bundle / "index.md"
        if not bundle.is_dir() or not index_md.is_file():
            continue

        slug = bundle.name
        if args.slug and slug != args.slug:
            continue

        try:
            md_text = index_md.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"[AVISO] Falha ao ler '{index_md}': {exc}", file=sys.stderr)
            continue

        m_fm = FRONTMATTER_RE.match(md_text)
        if not m_fm:
            continue

        head_sep, fm, tail_sep = m_fm.group(1), m_fm.group(2), m_fm.group(3)
        body = md_text[m_fm.end() :]

        if get_fm_scalar(fm, "draft").lower() != "false":
            continue
        if get_fm_scalar(fm, "sync_preco").lower() != "true":
            skipped += 1
            continue

        store = get_fm_first_store(fm).lower()
        prod_id = get_fm_scalar(fm, "produto_id").upper()
        if not prod_id:
            skipped += 1
            continue

        if is_recently_verified(get_fm_scalar(fm, "preco_verificado_em"), args.min_age_minutes, now):
            skipped += 1
            continue

        if store != "amazon" or not has_amazon_creds:
            skipped += 1
            continue

        checked += 1
        try:
            new_por, new_de = fetch_amazon_paapi_price_cents(prod_id, amz_key, amz_secret, amz_tag)
            time.sleep(1.1)  # Respeita 1 req/s padrão da PA-API 5.0
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError, KeyError, OSError) as exc:
            print(f"[AVISO] Falha ao consultar preço de '{slug}' ({prod_id}): {exc}", file=sys.stderr)
            continue

        if new_por is None or new_por <= 0:
            continue

        old_por = parse_price_cents(get_fm_scalar(fm, "preco_por"))
        new_fm = set_fm_scalar(fm, "preco_por", format_brl(new_por))
        new_fm = set_fm_scalar(new_fm, "preco_verificado_em", now_iso)

        if new_de and new_de > new_por:
            new_fm = set_fm_scalar(new_fm, "preco_de", format_brl(new_de))
        elif old_por and old_por > new_por:
            new_fm = set_fm_scalar(new_fm, "preco_de", format_brl(old_por))
        else:
            existing_de = parse_price_cents(get_fm_scalar(new_fm, "preco_de"))
            if existing_de is not None and existing_de <= new_por:
                new_fm = remove_fm_key(new_fm, "preco_de")

        if args.dry_run:
            print(f"[DRY-RUN] slug={slug} preco_por={format_brl(new_por)}")
            updated += 1
            continue

        try:
            atomic_write_text(index_md, f"{head_sep}{new_fm}{tail_sep}{body}")
            updated += 1
        except OSError as exc:
            print(f"[AVISO] Falha ao salvar '{index_md}': {exc}", file=sys.stderr)

    print(
        f"Concluído. Sync de preços: consultados={checked} | atualizados={updated} | pulados={skipped}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())