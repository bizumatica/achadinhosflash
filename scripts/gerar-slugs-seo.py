#!/usr/bin/env python3
"""
scripts/gerar-slugs-seo.py
Converte títulos brutos de produtos (um por linha) em títulos SEO curtos
(3 a 6 palavras, preservando modelos e especificações técnicas) e slugs URL-safe
sem perder ordem, quantidade ou unicidade.

Uso:
  python3 scripts/gerar-slugs-seo.py --input titulos.txt --dry-run
  python3 scripts/gerar-slugs-seo.py --input titulos.txt --out-slugs slugs.txt
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid


ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OFFERS_DIR = ROOT_DIR / "content" / "ofertas"

# NOTA: "sem" e "com" NÃO estão aqui porque alteram sentido técnico ("sem fio", "com microfone")
STOPWORDS_PT = {
    "a", "as", "o", "os", "um", "uma", "uns", "umas",
    "de", "da", "das", "do", "dos", "em", "na", "nas", "no", "nos",
    "para", "por", "sob", "sobre", "entre", "ate", "até",
    "e", "ou", "que", "ja", "já", "mais", "muito", "super", "ultra",
    "marca", "cor", "modelo", "premium", "profissional", "original",
    "preto", "preta", "branco", "branca", "azul", "vermelho", "cinza", "rosa", "prata",
    "ouvido", "horas", "bateria", "resistentes", "calor", "antiaderentes", "duraveis", "modernos",
}

TECH_SPEC_RE = re.compile(
    r"^(?:"
    r"[A-Z0-9]{2,}(?:[-/][A-Z0-9]+)+|"       # Códigos/SKUs ex: TAT1109BK/00
    r"\d+(?:[.,]\d+)?\s*(?:w|v|mah|gb|tb|hz|kg|g|ml|l|cm|mm|m|pol|btu|bar|psi|rpm|h|°c|c)\b|"
    r"tws|bluetooth|wifi|wi-fi|usb-c|hdmi|nvme|ssd|led|rgb|inox|silicone|bivolt|110v|220v"
    r")$",
    re.IGNORECASE,
)


def load_dotenv_safe(env_path: Path) -> None:
    """Carrega variáveis de .env sem sobrescrever variáveis já definidas no ambiente."""
    if not env_path.is_file():
        return
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        print(f"[AVISO] Falha ao ler '{env_path}': {exc}", file=sys.stderr)
        return

    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue

        key, val = line.split("=", 1)
        key = key.strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            continue
        if key in os.environ and os.environ[key].strip():
            continue

        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        else:
            val = re.sub(r"\s+#.*$", "", val).strip()

        os.environ[key] = val


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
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


def _strip_accents_lower(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return norm.lower()


def _extract_smart_fallback(original: str, max_words: int = 6) -> str:
    """Extrai termo principal + marca/modelo + especificações técnicas quando sem API."""
    text = re.sub(r"(\d+)\s*horas?", r"\1h", original, flags=re.I)
    text = re.sub(r"(\d+)\s*°\s*c\b", r"\1°C", text, flags=re.I)
    raw_tokens = [tok.strip(".,;:!?()[]\"'") for tok in text.split()]
    raw_tokens = [tok for tok in raw_tokens if tok]

    has_tws = any(tok.lower() == "tws" for tok in raw_tokens)
    cleaned_tokens: list[str] = []
    i = 0
    while i < len(raw_tokens):
        cur_low = _strip_accents_lower(raw_tokens[i])
        nxt_low = _strip_accents_lower(raw_tokens[i + 1]) if i + 1 < len(raw_tokens) else ""
        if cur_low == "sem" and nxt_low == "fio":
            if not has_tws:
                cleaned_tokens.append("Sem Fio")
            i += 2
            continue
        if cur_low in ("com", "sem"):
            i += 1
            continue
        if cur_low not in STOPWORDS_PT or TECH_SPEC_RE.match(raw_tokens[i]) or re.search(r"\d", raw_tokens[i]):
            cleaned_tokens.append(raw_tokens[i])
        i += 1

    head: list[str] = []
    specs: list[str] = []
    for tok in cleaned_tokens:
        if TECH_SPEC_RE.match(tok) or re.search(r"\d", tok):
            if tok not in specs:
                specs.append(tok)
        elif len(head) < 3 and tok not in head:
            head.append(tok)

    combined = (head + specs)[:max_words]
    if len(combined) < 3:
        for tok in cleaned_tokens:
            if tok not in combined:
                combined.append(tok)
            if len(combined) >= 4:
                break

    return " ".join(combined).strip() or "Oferta Produto"


def clean_seo_title(raw_title: str, original_fallback: str) -> str:
    txt = (raw_title or "").replace("\r", " ").replace("\n", " ").strip()
    txt = re.sub(r"^\s*(?:[-*•]+|\d+[.)\]])\s+", "", txt)
    txt = txt.strip("\"'`“”‘’.,:;!?")
    txt = re.sub(r"\s+", " ", txt).strip()

    if not txt:
        return _extract_smart_fallback(original_fallback, max_words=6)

    orig_norm = _strip_accents_lower(original_fallback)
    txt_norm = _strip_accents_lower(txt)

    if "sem fio" in orig_norm and not re.search(r"\bsem\s+fio\b", txt_norm):
        if re.search(r"\btws\b", txt, flags=re.I) and re.search(r"\bfio\b", txt, flags=re.I):
            txt = re.sub(r"\s*\bfio\b\s*", " ", txt, flags=re.I)
        elif re.search(r"\bfio\b", txt, flags=re.I):
            txt = re.sub(r"\bfio\b", "TWS", txt, flags=re.I)
        txt = re.sub(r"\s+", " ", txt).strip()

    words = txt.split()
    if len(words) > 6:
        words = words[:6]
    return " ".join(words).strip() or _extract_smart_fallback(original_fallback, max_words=6)


def to_slug(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", norm).strip("-").lower()
    return slug or "oferta"


def get_existing_slugs(offers_dir: Path | None) -> set[str]:
    if not offers_dir or not offers_dir.is_dir():
        return set()
    try:
        return {p.name for p in offers_dir.iterdir() if p.is_dir()}
    except OSError:
        return set()


def deduplicate_slugs(candidates: list[str], reserved_slugs: set[str] | None = None) -> list[str]:
    seen: dict[str, int] = {}
    reserved = set(reserved_slugs or ())
    unique: list[str] = []

    for base in candidates:
        count = seen.get(base, 0) + 1
        seen[base] = count
        candidate = base if count == 1 else f"{base}-{count}"

        while candidate in reserved:
            count += 1
            seen[base] = count
            candidate = f"{base}-{count}"

        reserved.add(candidate)
        unique.append(candidate)

    return unique


def call_gemini_titles_chunk(titles: list[str], model: str) -> list[str] | None:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or not titles:
        print("[AVISO] GEMINI_API_KEY ausente; usando extração local.", file=sys.stderr)
        return None

    prompt_text = (
        "Você é um editor técnico focado em SEO e arquitetura de informação para sites.\n"
        "Reescreva cada título recebido de forma curta, clara e objetiva para virar slug de URL.\n\n"
        "Regras obrigatórias:\n"
        "1. Retorne um JSON com a chave 'titles' contendo EXATAMENTE a mesma quantidade e ordem da entrada.\n"
        "2. Cada título encurtado deve ter entre 3 e 6 palavras (idealmente até 45 caracteres).\n"
        "3. Coloque o tipo do produto no início, seguido da marca/modelo/código (ex.: TAT1109BK/00) e da "
        "especificação técnica principal (ex.: TWS, 24h Bateria, 220°C, 12 Peças).\n"
        "4. Remova palavras genéricas (Premium, Profissional, Modernos, Duráveis, Cor Preto, de Ouvido).\n"
        "5. Se o produto for 'sem fio', NUNCA escreva 'Fio' isolado; use 'TWS' ou 'Sem Fio'.\n"
        "6. Não invente dados e não use emojis, aspas ou pontuação final.\n\n"
        "Exemplos:\n"
        "- Entrada: PHILIPS, Fone de Ouvido Sem Fio TWS, TAT1109BK/00, Bluetooth, Com Microfone, Até 24 horas de bateria, Preto\n"
        "  Saída: Fone Philips TWS TAT1109BK/00 24h Bateria\n"
        "- Entrada: Kit 12 Utensílios De Cozinha Em Silicone Premium Com Cabo De Madeira Marca Aristus Resistentes Ao Calor Até 220°c\n"
        "  Saída: Kit 12 Utensílios Silicone Aristus 220°C\n\n"
        "Entrada:\n" + "\n".join(f"{i+1}. {t}" for i, t in enumerate(titles))
    )

    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt_text}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{urllib.parse.quote(model, safe='')}:generateContent"
    )
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )

    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            candidates = data.get("candidates") or []
            parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
            raw_json = "".join(str(p.get("text") or "") for p in parts).strip()
            if not raw_json:
                return None
            parsed = json.loads(raw_json)
            out_list = parsed.get("titles") if isinstance(parsed, dict) else None
            if not isinstance(out_list, list) or len(out_list) != len(titles):
                print(
                    "[AVISO] Resposta do Gemini com contagem divergente; usando extração local.",
                    file=sys.stderr,
                )
                return None
            return [
                clean_seo_title(str(out_list[i] or ""), titles[i])
                for i in range(len(titles))
            ]
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="ignore")[:200]
            if exc.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            print(f"[AVISO] Gemini HTTP {exc.code} ({err_body}); usando extração local.", file=sys.stderr)
            return None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
                continue
            print(f"[AVISO] Falha na chamada Gemini ({exc}); usando extração local.", file=sys.stderr)
            return None

    return None


def generate_seo_titles_and_slugs(
    raw_titles: list[str],
    model: str,
    chunk_size: int = 20,
    no_ai: bool = False,
    reserved_slugs: set[str] | None = None,
) -> list[tuple[str, str]]:
    if chunk_size <= 0:
        raise ValueError("chunk_size deve ser maior que zero.")

    seo_titles: list[str] = []
    for start in range(0, len(raw_titles), chunk_size):
        chunk = raw_titles[start : start + chunk_size]
        ai_chunk = None if no_ai else call_gemini_titles_chunk(chunk, model)
        if ai_chunk is not None:
            seo_titles.extend(ai_chunk)
        else:
            seo_titles.extend(_extract_smart_fallback(item, max_words=6) for item in chunk)
        if not no_ai and start + chunk_size < len(raw_titles):
            time.sleep(0.5)

    unique_slugs = deduplicate_slugs([to_slug(t) for t in seo_titles], reserved_slugs=reserved_slugs)
    return list(zip(seo_titles, unique_slugs))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Gera títulos SEO curtos e slugs únicos a partir de uma lista de títulos."
    )
    parser.add_argument("--input", required=True, help="Arquivo TXT com um título por linha.")
    parser.add_argument("--out-titles", default=None, help="Arquivo de saída para os títulos SEO.")
    parser.add_argument("--out-slugs", default=None, help="Arquivo de saída para os slugs (um por linha).")
    parser.add_argument(
        "--offers-dir",
        default=str(DEFAULT_OFFERS_DIR),
        help="Diretório de ofertas existentes para evitar colisão de slugs.",
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=20,
        help="Quantidade de títulos enviados por requisição ao Gemini (padrão: 20).",
    )
    parser.add_argument(
        "--no-ai",
        action="store_true",
        help="Usa apenas o fallback determinístico sem chamar a API.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Modelo Gemini (padrão: GEMINI_MODEL do ambiente ou gemini-2.5-flash).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Exibe o mapeamento sem gravar arquivos.")
    return parser.parse_args()


def main() -> int:
    load_dotenv_safe(ROOT_DIR / ".env")
    args = parse_args()
    model = (args.model or os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()

    if args.chunk_size <= 0:
        print("Erro: --chunk-size deve ser maior que zero.", file=sys.stderr)
        return 1

    in_path = Path(args.input)
    if not in_path.is_file():
        print(f"Erro: arquivo de entrada não encontrado: '{in_path}'.", file=sys.stderr)
        return 1

    try:
        raw_lines = [
            ln.strip() for ln in in_path.read_text(encoding="utf-8-sig").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
    except OSError as exc:
        print(f"Erro ao ler arquivo de entrada '{in_path}': {exc}", file=sys.stderr)
        return 1

    if not raw_lines:
        print("Nenhum título encontrado para processar.")
        return 0

    reserved = get_existing_slugs(Path(args.offers_dir)) if args.offers_dir else set()

    try:
        pairs = generate_seo_titles_and_slugs(
            raw_lines,
            model=model,
            chunk_size=args.chunk_size,
            no_ai=args.no_ai,
            reserved_slugs=reserved,
        )
    except ValueError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1

    seo_titles = [t for t, _ in pairs]
    slugs = [s for _, s in pairs]

    if args.dry_run:
        for orig, (seo_t, slg) in zip(raw_lines, pairs):
            print(f"ORIG : {orig}")
            print(f"SEO  : {seo_t}")
            print(f"SLUG : {slg}")
            print("-" * 40)
        return 0

    try:
        if args.out_titles:
            atomic_write_text(Path(args.out_titles), "\n".join(seo_titles) + "\n")
        if args.out_slugs:
            atomic_write_text(Path(args.out_slugs), "\n".join(slugs) + "\n")
    except OSError as exc:
        print(f"Erro ao gravar arquivo de saída: {exc}", file=sys.stderr)
        return 1

    if not args.out_titles and not args.out_slugs:
        for slg in slugs:
            print(slg)

    print(f"Concluído: {len(slugs)} slug(s) gerado(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())