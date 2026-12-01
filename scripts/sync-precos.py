#!/usr/bin/env python3
"""
scripts/sync-precos.py
Sincroniza preco_por, preco_verificado_em e lastmod das ofertas publicadas
usando APIs oficiais de afiliados (credenciais via variáveis de ambiente).

Uso:
  python3 scripts/sync-precos.py --dry-run
  python3 scripts/sync-precos.py
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
CONTENT_OFERTAS_DIR = ROOT_DIR / "content" / "ofertas"
FRONTMATTER_RE = re.compile(r"\A(---\s*\n)(.*?)(\n---\s*(?:\n|\Z))", re.S)


def now_iso_br() -> str:
    tz_br = dt.timezone(dt.timedelta(hours=-3))
    return dt.datetime.now(tz_br).isoformat(timespec="seconds")


def parse_brl_cents(raw: str) -> int:
    digits = re.sub(r"[^0-9]", "", raw or "")
    return int(digits) if digits else 0


def format_brl(value: float) -> str:
    formatted = f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {formatted}"


def get_scalar(fm: str, key: str) -> str:
    m = re.search(rf"(?m)^{re.escape(key)}:\s*(.+)$", fm)
    if not m:
        return ""
    val = re.sub(r"\s+#.*$", "", m.group(1).strip()).strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return val[1:-1]
    return val


def set_scalar(fm: str, key: str, new_value: str, quoted: bool = True) -> str:
    formatted = f'"{new_value}"' if quoted else new_value
    pattern = rf"(?m)^({re.escape(key)}:\s*)(.+)$"
    updated, count = re.subn(pattern, rf"\g<1>{formatted}", fm, count=1)
    if count == 0:
        return f"{fm.rstrip()}\n{key}: {formatted}\n"
    return updated


def get_first_store(fm: str) -> str:
    m = re.search(r'(?m)^stores:\s*\[([^\]]*)\]', fm)
    if not m:
        return ""
    first = m.group(1).split(",")[0].strip().strip("\"'")
    return first


# ---------------------------------------------------------------------------
# Provedor: Amazon PA-API v5 (AWS Signature Version 4 - stdlib pura)
# Variáveis: AMAZON_ACCESS_KEY, AMAZON_SECRET_KEY, AMAZON_PARTNER_TAG
# ---------------------------------------------------------------------------
def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def fetch_amazon_price(asin: str) -> float | None:
    access_key = os.getenv("AMAZON_ACCESS_KEY", "").strip()
    secret_key = os.getenv("AMAZON_SECRET_KEY", "").strip()
    partner_tag = os.getenv("AMAZON_PARTNER_TAG", "").strip()
    if not (access_key and secret_key and partner_tag):
        return None

    host = "webservices.amazon.com.br"
    region = "us-east-1"
    service = "ProductAdvertisingAPI"
    endpoint = f"https://{host}/paapi5/getitems"
    target = "com.amazon.paapi5.v1.ProductAdvertisingAPIv1.GetItems"

    payload = json.dumps({
        "ItemIds": [asin],
        "Resources": ["Offers.Listings.Price"],
        "PartnerTag": partner_tag,
        "PartnerType": "Associates",
        "Marketplace": "www.amazon.com.br",
    })

    now = dt.datetime.now(dt.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")

    canonical_headers = (
        f"content-encoding:amz-1.0\n"
        f"content-type:application/json; charset=utf-8\n"
        f"host:{host}\n"
        f"x-amz-date:{amz_date}\n"
        f"x-amz-target:{target}\n"
    )
    signed_headers = "content-encoding;content-type;host;x-amz-date;x-amz-target"
    payload_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    canonical_request = f"POST\n/paapi5/getitems\n\n{canonical_headers}\n{signed_headers}\n{payload_hash}"

    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = (
        f"AWS4-HMAC-SHA256\n{amz_date}\n{credential_scope}\n"
        f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
    )

    k_date = _sign(f"AWS4{secret_key}".encode("utf-8"), date_stamp)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, service)
    k_signing = _sign(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    headers = {
        "Content-Encoding": "amz-1.0",
        "Content-Type": "application/json; charset=utf-8",
        "Host": host,
        "X-Amz-Date": amz_date,
        "X-Amz-Target": target,
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
    }

    req = urllib.request.Request(endpoint, data=payload.encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        items = data.get("ItemsResult", {}).get("Items", [])
        listings = items[0].get("Offers", {}).get("Listings", []) if items else []
        amount = listings[0].get("Price", {}).get("Amount") if listings else None
        return float(amount) if amount and float(amount) > 0 else None
    except (urllib.error.URLError, KeyError, IndexError, ValueError, TimeoutError) as exc:
        print(f"Aviso [Amazon {asin}]: falha na consulta ({exc})", file=sys.stderr)
        return None


# Roteador por loja (adicione novos provedores aqui)
PROVIDERS = {
    "Amazon": fetch_amazon_price,
}


def sync_offer(index_md: Path, dry_run: bool) -> bool:
    text = index_md.read_text(encoding="utf-8")
    m = FRONTMATTER_RE.match(text)
    if not m:
        return False

    open_delim, fm, close_delim = m.groups()
    body = text[m.end():]

    if get_scalar(fm, "draft").lower() == "true":
        return False
    if get_scalar(fm, "sync_preco").lower() == "false":
        return False

    slug = index_md.parent.name
    store = get_first_store(fm)
    produto_id = get_scalar(fm, "produto_id")

    if not produto_id or store not in PROVIDERS:
        return False

    new_price = PROVIDERS[store](produto_id)
    time.sleep(1.1)  # Respeita rate limit padrão (1 req/s)

    if new_price is None:
        return False

    new_brl = format_brl(new_price)
    old_brl = get_scalar(fm, "preco_por")
    old_de = get_scalar(fm, "preco_de")
    timestamp = now_iso_br()

    new_fm = set_scalar(fm, "preco_verificado_em", timestamp, quoted=True)
    changed = parse_brl_cents(new_brl) != parse_brl_cents(old_brl)

    if changed:
        new_fm = set_scalar(new_fm, "preco_por", new_brl, quoted=True)
        new_fm = set_scalar(new_fm, "lastmod", timestamp, quoted=False)
        # Evita inconsistência com nova-oferta.sh --check se preco_por >= preco_de
        if old_de and parse_brl_cents(old_de) <= parse_brl_cents(new_brl):
            new_fm = set_scalar(new_fm, "preco_de", "", quoted=True)

    status = f"{old_brl} -> {new_brl}" if changed else f"inalterado ({old_brl})"
    prefix = "[DRY-RUN] " if dry_run else ""
    print(f"{prefix}OK [{slug}] ({store}/{produto_id}): {status}")

    if not dry_run:
        tmp_path = index_md.with_suffix(".md.tmp")
        tmp_path.write_text(f"{open_delim}{new_fm}{close_delim}{body}", encoding="utf-8")
        tmp_path.replace(index_md)  # Escrita atômica

    return changed


def main() -> None:
    parser = argparse.ArgumentParser(description="Sincroniza preços de ofertas via APIs oficiais.")
    parser.add_argument("--dry-run", action="store_true", help="Simula sem alterar arquivos.")
    args = parser.parse_args()

    if not CONTENT_OFERTAS_DIR.is_dir():
        sys.exit(0)

    updated = 0
    for bundle in sorted(CONTENT_OFERTAS_DIR.iterdir()):
        index_md = bundle / "index.md"
        if bundle.is_dir() and index_md.is_file():
            if sync_offer(index_md, dry_run=args.dry_run):
                updated += 1

    print(f"Concluído: {updated} oferta(s) com preço alterado.")


if __name__ == "__main__":
    main()