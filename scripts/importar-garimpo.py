#!/usr/bin/env python3
"""
scripts/importar-garimpo.py
Orquestra a importação de ofertas a partir de CSV (Google Planilhas / Calc / Excel),
integrando SEO via scripts/gerar-slugs-seo.py (com fallback local seguro),
sanitização estrita de preços BRL, taxonomia fechada, bloqueio de duplicatas,
proteção anti-SSRF com resolução DNS e delegação atômica ao scripts/nova-oferta.sh.

Uso:
  python3 scripts/importar-garimpo.py --init-csv
  python3 scripts/importar-garimpo.py --dry-run
  python3 scripts/importar-garimpo.py --csv garimpo/garimpo.csv
  python3 scripts/importar-garimpo.py --clean-imported
  python3 scripts/importar-garimpo.py --no-ai --limit 10
"""

from __future__ import annotations

import argparse
import csv
import io
import ipaddress
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from typing import Any
import unicodedata
import urllib.parse
import uuid


ROOT_DIR = Path(__file__).resolve().parent.parent
NOVA_OFERTA_SCRIPT = ROOT_DIR / "scripts" / "nova-oferta.sh"
GERAR_SLUGS_SCRIPT = ROOT_DIR / "scripts" / "gerar-slugs-seo.py"
CONTENT_OFERTAS_DIR = ROOT_DIR / "content" / "ofertas"

CSV_COLUMNS = [
    "titulo",
    "loja",
    "categoria",
    "tags",
    "preco_de",
    "preco_por",
    "cupom",
    "link_afiliado",
    "produto_id",
    "imagem",
]

HEADER_ALIASES = {
    "titulo": "titulo",
    "title": "titulo",
    "produto": "titulo",
    "nome": "titulo",
    "loja": "loja",
    "store": "loja",
    "categoria": "categoria",
    "category": "categoria",
    "tags": "tags",
    "tag": "tags",
    "precode": "preco_de",
    "de": "preco_de",
    "precoantigo": "preco_de",
    "precopor": "preco_por",
    "por": "preco_por",
    "preco": "preco_por",
    "valor": "preco_por",
    "cupom": "cupom",
    "coupon": "cupom",
    "linkafiliado": "link_afiliado",
    "link": "link_afiliado",
    "url": "link_afiliado",
    "produtoid": "produto_id",
    "id": "produto_id",
    "asin": "produto_id",
    "sku": "produto_id",
    "imagem": "imagem",
    "image": "imagem",
    "foto": "imagem",
}

STORE_MAP = {
    "1": "Amazon",
    "amazon": "Amazon",
    "2": "Mercado Livre",
    "mercadolivre": "Mercado Livre",
    "ml": "Mercado Livre",
    "3": "Shopee",
    "shopee": "Shopee",
    "4": "AliExpress",
    "aliexpress": "AliExpress",
    "5": "Magalu",
    "magalu": "Magalu",
    "magazine": "Magalu",
    "magazineluiza": "Magalu",
    "6": "Awin",
    "awin": "Awin",
}

CATEGORY_MAP = {
    "1": "Casa e Cozinha",
    "casaecozinha": "Casa e Cozinha",
    "casa": "Casa e Cozinha",
    "2": "Celulares e Eletrônicos",
    "celulareseeletronicos": "Celulares e Eletrônicos",
    "celulares": "Celulares e Eletrônicos",
    "eletronicos": "Celulares e Eletrônicos",
    "3": "Informática e Gamer",
    "informaticaegamer": "Informática e Gamer",
    "informatica": "Informática e Gamer",
    "gamer": "Informática e Gamer",
    "4": "Ferramentas e Automotivo",
    "ferramentaseautomotivo": "Ferramentas e Automotivo",
    "ferramentas": "Ferramentas e Automotivo",
    "automotivo": "Ferramentas e Automotivo",
    "5": "Beleza e Cuidados Pessoais",
    "belezaecuidadospessoais": "Beleza e Cuidados Pessoais",
    "beleza": "Beleza e Cuidados Pessoais",
    "6": "Moda e Vestuário",
    "modaevestuario": "Moda e Vestuário",
    "moda": "Moda e Vestuário",
    "7": "Esporte e Saúde",
    "esporteesaude": "Esporte e Saúde",
    "esporte": "Esporte e Saúde",
    "saude": "Esporte e Saúde",
    "8": "Papelaria e Livros",
    "papelariaelivros": "Papelaria e Livros",
    "papelaria": "Papelaria e Livros",
    "livros": "Papelaria e Livros",
    "9": "Mercado e Alimentos",
    "mercadoealimentos": "Mercado e Alimentos",
    "mercado": "Mercado e Alimentos",
    "alimentos": "Mercado e Alimentos",
}

SEO_BANNED_WORDS = {
    "oferta",
    "ofertas",
    "promocao",
    "promocoes",
    "imperdivel",
    "barato",
    "barata",
    "desconto",
    "descontos",
    "achadinho",
    "achadinhos",
    "super",
    "mega",
    "incrivel",
    "aproveite",
    "confira",
    "liquidacao",
    "queima",
}

_DNS_CACHE: dict[str, bool] = {}


def sanitize_single_line(text: str) -> str:
    """Remove quebras de linha e caracteres de controle para não corromper YAML/CLI."""
    cleaned = re.sub(r"[\r\n\t]+", " ", text or "")
    cleaned = "".join(ch for ch in cleaned if unicodedata.category(ch)[0] != "C")
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def strip_accents_lower(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-zA-Z0-9]+", "", norm).lower()


def normalize_slug_tokens(raw_slug: str) -> str:
    """Normaliza um slug preservando sufixos numéricos e evitando hífens duplicados."""
    norm = unicodedata.normalize("NFKD", raw_slug).encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", norm).strip("-")
    if len(slug) > 72:
        slug = slug[:72].rsplit("-", 1)[0].strip("-")
    return slug


def slugify_local(text: str) -> str:
    """
    Gera slug URL-safe local preservando especificações técnicas críticas
    (ex.: 'sem-fio', modelos alfanuméricos, medidas) e removendo termos genéricos.
    """
    norm = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    norm = re.sub(r"\bsem\s+fio\b", "semfio", norm)
    norm = re.sub(r"\bcom\s+fio\b", "comfio", norm)
    tokens = re.findall(r"[a-z0-9]+", norm)

    filtered: list[str] = []
    for tok in tokens:
        if tok in SEO_BANNED_WORDS:
            continue
        if tok == "semfio":
            filtered.extend(["sem", "fio"])
        elif tok == "comfio":
            filtered.extend(["com", "fio"])
        else:
            filtered.append(tok)

    slug = "-".join(filtered).strip("-")
    if len(slug) > 72:
        slug = slug[:72].rsplit("-", 1)[0].strip("-")
    return slug


def resolve_seo_slugs_ordered(titles: list[str], use_ai: bool) -> list[str]:
    """
    Resolve slugs SEO mantendo estritamente a ordem e quantidade da lista de entrada,
    sem sobrescrever itens com títulos iguais e com fallback local determinístico.
    """
    fallback_list = [slugify_local(t) for t in titles]
    if not use_ai or not titles or not GERAR_SLUGS_SCRIPT.is_file():
        return fallback_list

    tmp_in = ROOT_DIR / f".tmp-seo-titles-{os.getpid()}-{uuid.uuid4().hex}.txt"
    tmp_out = ROOT_DIR / f".tmp-seo-slugs-{os.getpid()}-{uuid.uuid4().hex}.txt"
    try:
        tmp_in.write_text("\n".join(titles) + "\n", encoding="utf-8")
        res = subprocess.run(
            [
                sys.executable,
                str(GERAR_SLUGS_SCRIPT),
                "--input",
                str(tmp_in),
                "--out-slugs",
                str(tmp_out),
            ],
            cwd=ROOT_DIR,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if res.returncode != 0 or not tmp_out.is_file():
            return fallback_list

        out_lines = [ln.strip() for ln in tmp_out.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if len(out_lines) != len(titles):
            return fallback_list

        resolved: list[str] = []
        for idx, raw_slug in enumerate(out_lines):
            clean = normalize_slug_tokens(raw_slug)
            resolved.append(clean if clean else fallback_list[idx])
        return resolved
    except (OSError, subprocess.TimeoutExpired):
        return fallback_list
    finally:
        for tmp_file in (tmp_in, tmp_out):
            if tmp_file.exists():
                try:
                    tmp_file.unlink()
                except OSError:
                    pass


def nova_oferta_supports_slug_flag() -> bool:
    """Detecta se scripts/nova-oferta.sh aceita --slug sem quebrar versões antigas."""
    try:
        res = subprocess.run(
            ["bash", str(NOVA_OFERTA_SCRIPT), "--help"],
            cwd=ROOT_DIR,
            capture_output=True,
            text=True,
            timeout=5,
        )
        output = (res.stdout or "") + "\n" + (res.stderr or "")
        return "--slug" in output
    except (OSError, subprocess.TimeoutExpired):
        return False


def detect_delimiter(text: str) -> str:
    """Detecta delimitador considerando registros CSV reais (tolerante a quebras entre aspas)."""
    for candidate in (";", ",", "\t"):
        try:
            reader = csv.reader(io.StringIO(text), delimiter=candidate)
            first_row = next(reader, [])
            if len(first_row) >= 5:
                mapped = {HEADER_ALIASES.get(strip_accents_lower(h)) for h in first_row}
                if {"titulo", "loja", "preco_por"}.issubset(mapped):
                    return candidate
        except csv.Error:
            continue

    sample = "\n".join(text.splitlines()[:10])
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
    except csv.Error:
        return ";" if sample.count(";") > sample.count(",") else ","


def parse_price_cents(raw: str) -> int | None:
    """
    Extrai um único valor monetário BRL/numérico válido em centavos.
    Rejeita strings ambíguas com múltiplos valores (ex.: parcelas + à vista).
    """
    val = (raw or "").strip()
    if not val:
        return None

    tokens = re.findall(r"\d+(?:[.,]\d+)*", val)
    if len(tokens) != 1:
        return None
    cleaned = tokens[0]

    if re.match(r"^\d{1,3}(?:\.\d{3})+$", cleaned):
        return int(cleaned.replace(".", "")) * 100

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


def _is_forbidden_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def is_safe_public_http_url(url: str, resolve_dns: bool = True) -> bool:
    """Valida URL HTTP(S) pública bloqueando localhost, IPs privados, credenciais e DNS interno."""
    if not url or any(ch.isspace() for ch in url):
        return False
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False

    host = parsed.hostname.lower().strip(".")
    if host in ("localhost", "ip6-localhost") or host.endswith((".local", ".internal", ".localhost")):
        return False

    try:
        return not _is_forbidden_ip(host)
    except ValueError:
        if "." not in host:
            return False

    if not resolve_dns:
        return True

    if host in _DNS_CACHE:
        return _DNS_CACHE[host]

    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        if not infos:
            _DNS_CACHE[host] = False
            return False
        for info in infos:
            resolved_ip = info[4][0]
            if _is_forbidden_ip(resolved_ip):
                _DNS_CACHE[host] = False
                return False
        _DNS_CACHE[host] = True
        return True
    except (socket.gaierror, ValueError, OSError):
        # Em ambiente offline/sem DNS, permite hostname sintaticamente válido
        return True


def is_valid_image_ref(ref: str, resolve_dns: bool = True) -> bool:
    """Aceita URL HTTP(S) pública válida ou arquivo local existente e não vazio dentro do repo."""
    val = (ref or "").strip()
    if not val:
        return False
    parsed = urllib.parse.urlparse(val)
    if parsed.scheme in ("http", "https"):
        return is_safe_public_http_url(val, resolve_dns=resolve_dns)
    if parsed.scheme:
        return False

    rel_path = Path(val)
    if rel_path.is_absolute() or ".." in rel_path.parts:
        return False
    if not re.search(r"\.(?:jpg|jpeg|png|webp|avif|gif)$", val, flags=re.IGNORECASE):
        return False

    candidate = (ROOT_DIR / rel_path).resolve()
    try:
        candidate.relative_to(ROOT_DIR)
    except ValueError:
        return False
    return candidate.is_file() and candidate.stat().st_size > 0


def _extract_frontmatter_block(text: str) -> str:
    m = re.match(r"\A---\s*\r?\n(.*?)\r?\n---(?:\r?\n|$)", text, flags=re.S)
    return m.group(1) if m else text


def _extract_yaml_first_list_item(fm: str, key: str) -> str:
    # Formato inline: stores: ["Amazon"] ou stores: Amazon
    m_inline = re.search(rf'(?mi)^{re.escape(key)}\s*:\s*\[?\s*["\']?([^"\'\],\r\n#]+)', fm)
    if m_inline and m_inline.group(1).strip():
        return m_inline.group(1).strip()

    # Formato bloco YAML:
    # stores:
    #   - "Amazon"
    m_block = re.search(
        rf'(?ms)^{re.escape(key)}\s*:\s*\r?\n(?:\s*#.*\r?\n)*\s*-\s*["\']?([^"\'\r\n#]+)',
        fm,
    )
    return m_block.group(1).strip() if m_block else ""


def index_existing_catalog(
    content_dir: Path,
) -> tuple[set[str], dict[tuple[str, str], str], dict[str, str]]:
    """Indexa slugs, pares (loja, produto_id) e URLs já existentes para evitar duplicatas."""
    existing_slugs: set[str] = set()
    existing_ids: dict[tuple[str, str], str] = {}
    existing_urls: dict[str, str] = {}

    if not content_dir.is_dir():
        return existing_slugs, existing_ids, existing_urls

    for bundle in content_dir.iterdir():
        if not bundle.is_dir():
            continue
        slug = bundle.name
        existing_slugs.add(slug)
        index_md = bundle / "index.md"
        if not index_md.is_file():
            continue
        try:
            text = index_md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        fm = _extract_frontmatter_block(text)
        m_id = re.search(r'(?mi)^(?:produto_id|asin|sku)\s*[:=]\s*["\']?([^"\'\r\n#,]+)["\']?', fm)
        m_url = re.search(r'(?mi)^(?:link_afiliado|affiliate_url|link|url)\s*[:=]\s*["\']?(https?://[^"\'\r\n]+)["\']?', fm)

        prod_id = m_id.group(1).strip().upper() if m_id else ""
        raw_store = _extract_yaml_first_list_item(fm, "stores") or _extract_yaml_first_list_item(fm, "store")
        store = STORE_MAP.get(strip_accents_lower(raw_store), raw_store)
        if prod_id:
            existing_ids[(store, prod_id)] = slug
        if m_url:
            existing_urls[m_url.group(1).strip()] = slug

    return existing_slugs, existing_ids, existing_urls


def init_csv(csv_path: Path, force: bool) -> int:
    if csv_path.exists() and not force:
        print(f"Erro: '{csv_path}' já existe. Use --force para sobrescrever.", file=sys.stderr)
        return 1
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    sample_rows = [
        [
            "Fone de Ouvido Sem Fio TWS Philips TAT1109BK/00 Bluetooth",
            "Amazon",
            "Celulares e Eletrônicos",
            "fone-sem-fio, tws, bluetooth",
            "R$ 199,90",
            "R$ 129,90",
            "",
            "https://www.amazon.com.br/dp/B000000000?tag=seutag-20",
            "B000000000",
            "https://m.media-amazon.com/images/I/exemplo.jpg",
        ],
        [
            "Kit 12 Utensílios Cozinha Silicone Aristus Resistente 220°C",
            "Mercado Livre",
            "Casa e Cozinha",
            "cozinha, silicone, kit",
            "R$ 45,97",
            "R$ 38,99",
            "",
            "https://mercadolivre.com.br/exemplo-oferta",
            "MLB123456789",
            "https://http2.mlstatic.com/D_exemplo.jpg",
        ],
    ]
    try:
        tmp_path = csv_path.parent / f".{csv_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        with tmp_path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(CSV_COLUMNS)
            writer.writerows(sample_rows)
        tmp_path.replace(csv_path)
    except OSError as exc:
        print(f"Erro ao criar '{csv_path}': {exc}", file=sys.stderr)
        return 1

    print(f"✅ Modelo CSV criado em: {csv_path}")
    print("   Preencha suas ofertas abaixo do cabeçalho e rode: python3 scripts/importar-garimpo.py --dry-run")
    return 0


def atomic_write_csv(csv_path: Path, delimiter: str, headers: list[str], rows: list[dict[Any, Any]]) -> None:
    tmp_path = csv_path.parent / f".{csv_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        with tmp_path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=headers,
                delimiter=delimiter,
                extrasaction="ignore",
                restval="",
            )
            writer.writeheader()
            for r in rows:
                clean_r = {k: (v if isinstance(v, str) else "") for k, v in r.items() if k is not None}
                writer.writerow(clean_r)
        tmp_path.replace(csv_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def normalize_row(raw_row: dict[Any, Any]) -> dict[str, str]:
    normalized: dict[str, str] = {col: "" for col in CSV_COLUMNS}
    for raw_key, raw_val in raw_row.items():
        if raw_key is None or not isinstance(raw_key, str):
            continue
        canonical = HEADER_ALIASES.get(strip_accents_lower(raw_key))
        val_str = sanitize_single_line(raw_val) if isinstance(raw_val, str) else ""
        if canonical and not normalized[canonical] and val_str:
            normalized[canonical] = val_str
    return normalized


def validate_row_preflight(
    row: dict[str, str],
    slug_override: str | None = None,
    resolve_dns: bool = True,
) -> tuple[dict[str, str] | None, str | None]:
    titulo = row["titulo"]
    if not titulo:
        return None, "título vazio"
    if titulo.startswith("-"):
        return None, "título não pode começar com hífen '-'"

    slug = slug_override or slugify_local(titulo)
    if not slug:
        return None, "não foi possível gerar slug válido"

    loja = STORE_MAP.get(strip_accents_lower(row["loja"]))
    if not loja:
        return None, f"loja inválida ({row['loja']!r})"

    categoria = CATEGORY_MAP.get(strip_accents_lower(row["categoria"]))
    if not categoria:
        return None, f"categoria inválida ({row['categoria']!r})"

    por_cents = parse_price_cents(row["preco_por"])
    if por_cents is None or por_cents <= 0:
        return None, f"preco_por inválido ({row['preco_por']!r})"

    de_cents: int | None = None
    if row["preco_de"]:
        de_cents = parse_price_cents(row["preco_de"])
        if de_cents is None or de_cents <= 0:
            return None, f"preco_de inválido ({row['preco_de']!r})"
        if de_cents <= por_cents:
            return None, f"preco_de ({format_brl(de_cents)}) deve ser maior que preco_por ({format_brl(por_cents)})"

    link = row["link_afiliado"]
    if not is_safe_public_http_url(link, resolve_dns=resolve_dns):
        return None, f"link_afiliado inválido ou inseguro ({link!r})"

    prod_id = row["produto_id"]
    if prod_id:
        if prod_id.startswith("-"):
            return None, f"produto_id não pode começar com '-' ({prod_id!r})"
        if not re.match(r"^[A-Za-z0-9._:-]+$", prod_id):
            return None, f"produto_id inválido ({prod_id!r})"
        if loja == "Amazon":
            prod_id = prod_id.upper()
            if not re.match(r"^[A-Z0-9]{9,10}$", prod_id):
                return None, f"ASIN Amazon inválido ({prod_id!r})"

    cupom = row["cupom"]
    if cupom.startswith("-"):
        return None, f"cupom não pode começar com '-' ({cupom!r})"

    tags = ", ".join(t.strip() for t in row["tags"].split(",") if t.strip() and not t.strip().startswith("-"))

    imagem = row["imagem"]
    if not is_valid_image_ref(imagem, resolve_dns=resolve_dns):
        return None, f"imagem inválida, ausente ou arquivo local vazio/inexistente ({imagem!r})"

    return {
        "slug": slug,
        "titulo": titulo,
        "loja": loja,
        "categoria": categoria,
        "tags": tags,
        "preco_de": format_brl(de_cents) if de_cents else "",
        "preco_por": format_brl(por_cents),
        "cupom": cupom,
        "link": link,
        "produto_id": prod_id,
        "imagem": imagem,
    }, None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Importa ofertas em lote a partir de um CSV.")
    parser.add_argument("--csv", default="garimpo/garimpo.csv", help="Caminho do CSV de garimpo.")
    parser.add_argument("--init-csv", action="store_true", help="Cria o CSV modelo com cabeçalho.")
    parser.add_argument("--force", action="store_true", help="Sobrescreve CSV existente no --init-csv.")
    parser.add_argument("--limit", type=int, default=None, help="Limite máximo de importações na rodada.")
    parser.add_argument("--no-sync", action="store_true", help="Grava sync_preco: false mesmo quando há produto_id.")
    parser.add_argument(
        "--no-seo-ai",
        action="store_true",
        help="Não chama scripts/gerar-slugs-seo.py; usa apenas sanitização local de slugs.",
    )
    parser.add_argument(
        "--no-ai",
        action="store_true",
        help="Desativa IA tanto nos slugs quanto na geração do corpo editorial.",
    )
    parser.add_argument(
        "--clean-imported",
        action="store_true",
        help="Remove do CSV as linhas importadas/duplicadas com sucesso, mantendo apenas pendentes/erros.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Valida e mostra itens sem criar pastas.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.limit is not None and args.limit < 0:
        print("Erro: --limit não pode ser negativo.", file=sys.stderr)
        return 1

    use_seo_ai = not (args.no_seo_ai or args.no_ai)
    csv_path = Path(args.csv)
    if args.init_csv:
        return init_csv(csv_path, args.force)

    if not csv_path.is_file():
        print(
            f"Erro: CSV não encontrado em '{csv_path}'. Rode com --init-csv para gerar o modelo.",
            file=sys.stderr,
        )
        return 1

    if not NOVA_OFERTA_SCRIPT.is_file():
        print(f"Erro: '{NOVA_OFERTA_SCRIPT}' não encontrado.", file=sys.stderr)
        return 1

    try:
        raw_text = csv_path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        print(f"Erro ao ler '{csv_path}': {exc}", file=sys.stderr)
        return 1

    if not raw_text.strip():
        print(f"Erro: '{csv_path}' está vazio.", file=sys.stderr)
        return 1

    delimiter = detect_delimiter(raw_text)
    existing_slugs, existing_ids, existing_urls = index_existing_catalog(CONTENT_OFERTAS_DIR)
    supports_slug_flag = nova_oferta_supports_slug_flag()

    created = 0
    skipped = 0
    failed = 0
    remaining_rows: list[dict[Any, Any]] = []
    original_headers: list[str] = CSV_COLUMNS

    try:
        with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, delimiter=delimiter)
            if not reader.fieldnames:
                print(f"Erro: '{csv_path}' está vazio ou sem cabeçalho.", file=sys.stderr)
                return 1

            original_headers = [h for h in reader.fieldnames if isinstance(h, str) and h.strip()]
            mapped_cols = {HEADER_ALIASES.get(strip_accents_lower(h)) for h in original_headers}
            required_cols = {"titulo", "loja", "categoria", "preco_por", "link_afiliado", "imagem"}
            missing = sorted(required_cols - mapped_cols)
            if missing:
                print(
                    f"Erro: cabeçalho do CSV sem colunas obrigatórias: {', '.join(missing)}",
                    file=sys.stderr,
                )
                return 1

            raw_entries: list[tuple[int, dict[Any, Any], dict[str, str]]] = []
            for line_num, raw_row in enumerate(reader, start=2):
                if not any(isinstance(v, str) and v.strip() for v in raw_row.values()):
                    continue
                norm = normalize_row(raw_row)
                raw_entries.append((line_num, raw_row, norm))

        # Pré-resolução ordenada de slugs SEO apenas para linhas ativas
        active_indices = [
            idx
            for idx, (_, _, norm) in enumerate(raw_entries)
            if norm["titulo"] and not norm["titulo"].startswith("#")
        ]
        candidate_titles = [raw_entries[idx][2]["titulo"] for idx in active_indices]
        resolved_slugs = resolve_seo_slugs_ordered(candidate_titles, use_ai=use_seo_ai)
        slug_by_entry_idx = dict(zip(active_indices, resolved_slugs))

        child_env = os.environ.copy()
        if args.no_ai:
            child_env.pop("GEMINI_API_KEY", None)

        for entry_idx, (line_num, raw_row, row) in enumerate(raw_entries):
            if row["titulo"].startswith("#"):
                remaining_rows.append(raw_row)
                continue

            if args.limit is not None and created >= args.limit:
                remaining_rows.append(raw_row)
                continue

            chosen_slug = slug_by_entry_idx.get(entry_idx)
            parsed, err = validate_row_preflight(
                row,
                slug_override=chosen_slug,
                resolve_dns=not args.dry_run,
            )
            if err or parsed is None:
                print(f"[ERRO linha {line_num}] {err}", file=sys.stderr)
                failed += 1
                remaining_rows.append(raw_row)
                continue

            slug = parsed["slug"]
            prod_id_upper = parsed["produto_id"].upper() if parsed["produto_id"] else ""
            dup_id_slug = existing_ids.get((parsed["loja"], prod_id_upper)) if prod_id_upper else None
            dup_url_slug = existing_urls.get(parsed["link"])

            if slug in existing_slugs:
                print(f"[PULADO linha {line_num}] slug '{slug}' já existe.")
                skipped += 1
                continue
            if dup_id_slug:
                print(
                    f"[PULADO linha {line_num}] produto_id '{parsed['produto_id']}' ({parsed['loja']}) "
                    f"já cadastrado em '{dup_id_slug}'."
                )
                skipped += 1
                continue
            if dup_url_slug:
                print(
                    f"[PULADO linha {line_num}] link_afiliado já cadastrado em '{dup_url_slug}'."
                )
                skipped += 1
                continue

            cmd = [
                "bash",
                str(NOVA_OFERTA_SCRIPT),
                "--batch-item",
                "--titulo", parsed["titulo"],
                "--loja", parsed["loja"],
                "--categoria", parsed["categoria"],
                "--tags", parsed["tags"],
                "--preco-de", parsed["preco_de"],
                "--preco-por", parsed["preco_por"],
                "--cupom", parsed["cupom"],
                "--link", parsed["link"],
                "--produto-id", parsed["produto_id"],
                "--imagem", parsed["imagem"],
            ]
            if supports_slug_flag:
                cmd.extend(["--slug", slug])
            if args.no_sync:
                cmd.append("--no-sync")

            if args.dry_run:
                print(
                    f"[DRY-RUN linha {line_num}] slug={slug} | {parsed['loja']} | "
                    f"{parsed['categoria']} | {parsed['preco_por']}"
                )
                existing_slugs.add(slug)
                if prod_id_upper:
                    existing_ids[(parsed["loja"], prod_id_upper)] = slug
                existing_urls[parsed["link"]] = slug
                created += 1
                continue

            try:
                res = subprocess.run(
                    cmd,
                    cwd=ROOT_DIR,
                    env=child_env,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            except subprocess.TimeoutExpired:
                print(
                    f"[ERRO linha {line_num}] '{parsed['titulo']}': tempo esgotado ao executar nova-oferta.sh",
                    file=sys.stderr,
                )
                failed += 1
                remaining_rows.append(raw_row)
                continue
            except OSError as exc:
                print(
                    f"[ERRO linha {line_num}] '{parsed['titulo']}': falha ao iniciar subprocesso ({exc})",
                    file=sys.stderr,
                )
                failed += 1
                remaining_rows.append(raw_row)
                continue

            if res.returncode == 0:
                print(f"[OK linha {line_num}] {res.stdout.strip()}")
                existing_slugs.add(slug)
                if prod_id_upper:
                    existing_ids[(parsed["loja"], prod_id_upper)] = slug
                existing_urls[parsed["link"]] = slug
                created += 1
            else:
                lines = [ln.strip() for ln in (res.stderr or res.stdout).splitlines() if ln.strip()]
                detail = lines[-1] if lines else "falha desconhecida"
                print(f"[ERRO linha {line_num}] '{parsed['titulo']}': {detail}", file=sys.stderr)
                failed += 1
                remaining_rows.append(raw_row)
    except csv.Error as exc:
        print(f"Erro ao interpretar CSV '{csv_path}': {exc}", file=sys.stderr)
        return 1

    if args.clean_imported and not args.dry_run:
        try:
            atomic_write_csv(csv_path, delimiter, original_headers, remaining_rows)
            print(f"CSV limpo: {len(remaining_rows)} linha(s) mantida(s) em '{csv_path}'.")
        except OSError as exc:
            print(f"Erro ao atualizar '{csv_path}' com --clean-imported: {exc}", file=sys.stderr)
            return 1

    print(f"Resumo: criados={created} | pulados={skipped} | erros={failed}")
    return 1 if failed > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())