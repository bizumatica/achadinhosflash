#!/usr/bin/env python3
"""
scripts/gerar-corpo-oferta.py
Gera ou atualiza o corpo editorial padronizado de ofertas do Achadinhos Flash
(shortcodes {{< lead >}} / {{< ficha-oferta >}} e seção '### Por que vale o garimpo?')
usando Gemini API (quando GEMINI_API_KEY estiver definida) com fallback determinístico.

Uso:
  python3 scripts/gerar-corpo-oferta.py --slug fone-philips-tws --dry-run
  python3 scripts/gerar-corpo-oferta.py --all-drafts
  python3 scripts/gerar-corpo-oferta.py --text-file dados-brutos.txt --output-body
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.request
import uuid


ROOT_DIR = Path(__file__).resolve().parent.parent
CONTENT_OFERTAS_DIR = ROOT_DIR / "content" / "ofertas"
FRONTMATTER_RE = re.compile(r"\A(---\s*\r?\n.*?\r?\n---\s*(?:\r?\n|$))(.*)\Z", re.DOTALL)
LEAD_MAX_CHARS = 220
FORBIDDEN_WORDS = ("imperdível", "imperdivel", "aproveite", "arraso", "sensacional")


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


def clean_one_line(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\r", " ").replace("\n", " ")).strip()


def sanitize_lead(raw_lead: str, fallback_title: str, fallback_price: str) -> str:
    txt = clean_one_line(raw_lead)
    txt = re.sub(r"^\{\{<\s*/?lead\s*>\}\}\s*", "", txt, flags=re.I)
    txt = re.sub(r"\s*\{\{<\s*/?lead\s*>\}\}\s*$", "", txt, flags=re.I)
    for bad in FORBIDDEN_WORDS:
        txt = re.sub(rf"\b{re.escape(bad)}\b", "", txt, flags=re.I)
    txt = re.sub(r"\s{2,}", " ", txt).strip(" -–—")

    if not txt:
        price_part = f" por {fallback_price}" if fallback_price else ""
        txt = f"{fallback_title}{price_part}: opção direta para o dia a dia com foco em uso prático."

    if len(txt) > LEAD_MAX_CHARS:
        cut = txt[: LEAD_MAX_CHARS - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
        txt = f"{cut or txt[: LEAD_MAX_CHARS - 1].rstrip()}…"

    return txt


def sanitize_bullet(line: str, prefix: str, default_text: str) -> str:
    cleaned = clean_one_line(line)
    cleaned = re.sub(r"^[-*]\s+", "", cleaned)
    cleaned = re.sub(rf"^\*?\*?{re.escape(prefix)}:?\*?\*?\s*", "", cleaned, flags=re.I)
    for bad in FORBIDDEN_WORDS:
        cleaned = re.sub(rf"\b{re.escape(bad)}\b", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    if not cleaned:
        cleaned = default_text
    if cleaned[-1] not in ".!?":
        cleaned = f"{cleaned}."
    return f"- **{prefix}:** {cleaned}"


def assemble_markdown_body(
    lead_text: str,
    custo_beneficio: str,
    condicoes_compra: str,
    ponto_atencao: str,
    title: str,
    price_por: str,
) -> str:
    safe_lead = sanitize_lead(lead_text, title, price_por)
    b1 = sanitize_bullet(
        custo_beneficio,
        "Custo-benefício",
        "Entrega proposta técnica coerente com a categoria frente a opções próximas no varejo.",
    )
    b2 = sanitize_bullet(
        condicoes_compra,
        "Condições de compra",
        f"Preço de referência verificado em {price_por}; confira frete, cupom e parcelamento na loja.",
    )
    b3 = sanitize_bullet(
        ponto_atencao,
        "Ponto de atenção",
        "Verifique voltagem, dimensões, compatibilidade e condições de estoque antes de finalizar.",
    )

    return (
        f"{{{{< lead >}}}}\n"
        f"{safe_lead}\n"
        f"{{{{< /lead >}}}}\n\n"
        f"{{{{< ficha-oferta >}}}}\n\n"
        f"### Por que vale o garimpo?\n\n"
        f"{b1}\n"
        f"{b2}\n"
        f"{b3}\n"
    )


def heuristic_body_from_text(raw_input: str) -> str:
    lines = [clean_one_line(ln) for ln in raw_input.splitlines() if clean_one_line(ln)]
    title = lines[0] if lines else "Produto em oferta"
    prices = re.findall(r"R\$\s*\d{1,3}(?:\.\d{3})*,\d{2}", raw_input)
    price_por = prices[-1] if prices else (prices[0] if prices else "preço atual")
    price_de = prices[0] if len(prices) >= 2 else ""

    cond = (
        f"De {price_de} por {price_por} (confira frete grátis, cupom e parcelamento na página da loja)."
        if price_de and price_de != price_por
        else f"Valor de {price_por}; verifique frete grátis, cupom aplicável e parcelamento no checkout."
    )
    return assemble_markdown_body(
        lead_text=f"{title} em {price_por}: foco em uso prático e relação entre valor pago e proposta do item.",
        custo_beneficio="Reúne especificações e proposta de uso diretas para a categoria sem exigir adaptações extras.",
        condicoes_compra=cond,
        ponto_atencao="Confira voltagem, medidas, compatibilidade com seu setup e disponibilidade do vendedor antes de comprar.",
        title=title,
        price_por=price_por,
    )


def call_gemini_structured(raw_input: str, model: str) -> str | None:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None

    system_instruction = (
        "Você é um editor de ofertas do portal Achadinhos Flash. "
        "Retorne APENAS um objeto JSON válido (sem markdown, sem explicações) com as chaves exatas: "
        '{"lead": "...", "custo_beneficio": "...", "condicoes_compra": "...", "ponto_atencao": "..."}. '
        "Regras: "
        "1) 'lead': 1 ou 2 frases diretas, NO MÁXIMO 220 caracteres, benefício prático + por que o preço vale a pena. "
        "PROIBIDO usar palavras como 'imperdível', 'imperdivel', 'aproveite', 'sensacional' ou 'arraso'. "
        "2) 'custo_beneficio': 1 linha explicando diferencial técnico/material/prático frente aos concorrentes. "
        "3) 'condicoes_compra': 1 linha sobre frete, parcelamento, desconto ou cupom informado nos dados. "
        "4) 'ponto_atencao': 1 linha sobre cuidado real de uso/compra (voltagem, material, dimensões ou compatibilidade). "
        "Não invente especificações ausentes nos dados."
    )

    payload = {
        "system_instruction": {"parts": [{"text": system_instruction}]},
        "contents": [{"role": "user", "parts": [{"text": raw_input}]}],
        "generationConfig": {
            "temperature": 0.25,
            "responseMimeType": "application/json",
        },
    }

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{urllib.parse.quote(model, safe='')}:generateContent?key={urllib.parse.quote(api_key, safe='')}"
    )
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )

    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            candidates = body.get("candidates") or []
            parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
            raw_json = "".join(str(p.get("text") or "") for p in parts).strip()
            if not raw_json:
                return None
            parsed = json.loads(raw_json)
            if not isinstance(parsed, dict):
                return None

            lines = [clean_one_line(ln) for ln in raw_input.splitlines() if clean_one_line(ln)]
            title = lines[0] if lines else "Oferta"
            prices = re.findall(r"R\$\s*\d{1,3}(?:\.\d{3})*,\d{2}", raw_input)
            price_por = prices[-1] if prices else "preço atual"

            return assemble_markdown_body(
                lead_text=str(parsed.get("lead") or ""),
                custo_beneficio=str(parsed.get("custo_beneficio") or ""),
                condicoes_compra=str(parsed.get("condicoes_compra") or ""),
                ponto_atencao=str(parsed.get("ponto_atencao") or ""),
                title=title,
                price_por=price_por,
            )
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            print(f"[AVISO] Gemini HTTP {exc.code}; usando fallback local.", file=sys.stderr)
            return None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, IndexError) as exc:
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
                continue
            print(f"[AVISO] Falha ao consultar Gemini ({exc}); usando fallback local.", file=sys.stderr)
            return None

    return None


def extract_offer_context_from_bundle(index_md: Path) -> str:
    text = index_md.read_text(encoding="utf-8")
    m = FRONTMATTER_RE.match(text)
    fm = m.group(1) if m else ""

    def field(key: str) -> str:
        found = re.search(rf'(?mi)^{re.escape(key)}:\s*["\']?([^"\'\r\n]+)["\']?', fm)
        return found.group(1).strip() if found else ""

    parts = [
        f"Título: {field('title') or index_md.parent.name}",
        f"Loja: {field('stores')}",
        f"Categoria: {field('categories')}",
        f"Preço De: {field('preco_de')}",
        f"Preço Por: {field('preco_por')}",
        f"Cupom: {field('cupom')}",
    ]
    return "\n".join(p for p in parts if not p.endswith(": "))


def update_bundle_index(index_md: Path, new_body: str, dry_run: bool) -> None:
    text = index_md.read_text(encoding="utf-8")
    m = FRONTMATTER_RE.match(text)
    if not m:
        raise RuntimeError(f"Front matter ausente ou inválido em '{index_md}'.")

    fm_block = m.group(1)
    old_body = m.group(2)

    # Preserva seções extras após '### Por que vale o garimpo?' se existirem, mantendo o bloco principal padronizado
    tail_match = re.search(r"(?ms)^### Como aproveitar esta oferta\b.*$", old_body)
    tail = f"\n{tail_match.group(0).strip()}\n" if tail_match else "\n"

    updated = f"{fm_block}\n{new_body.strip()}{tail}"
    if dry_run:
        print(f"[DRY-RUN] {index_md}:")
        print(updated)
        print("-" * 40)
        return

    atomic_write_text(index_md, updated)
    print(f"[OK] Atualizado '{index_md}'.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Gera corpo padronizado ({{< lead >}} + {{< ficha-oferta >}}) para ofertas."
    )
    parser.add_argument("--slug", default=None, help="Slug da oferta em content/ofertas/<slug>/index.md.")
    parser.add_argument("--all-drafts", action="store_true", help="Aplica apenas em ofertas com draft: true.")
    parser.add_argument("--text-file", default=None, help="Arquivo texto com dados brutos do produto.")
    parser.add_argument("--output-body", action="store_true", help="Imprime apenas o bloco Markdown na saída.")
    parser.add_argument(
        "--model",
        default=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
        help="Modelo Gemini (padrão: gemini-2.5-flash).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Mostra resultado sem gravar arquivos.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    if args.text_file:
        raw_path = Path(args.text_file)
        if not raw_path.is_file():
            print(f"Erro: arquivo não encontrado: '{raw_path}'.", file=sys.stderr)
            return 1
        raw_text = raw_path.read_text(encoding="utf-8")
        rendered = call_gemini_structured(raw_text, args.model) or heuristic_body_from_text(raw_text)
        if args.slug:
            target = CONTENT_OFERTAS_DIR / args.slug / "index.md"
            if not target.is_file():
                print(f"Erro: oferta não encontrada em '{target}'.", file=sys.stderr)
                return 1
            update_bundle_index(target, rendered, dry_run=args.dry_run)
            return 0
        print(rendered if args.output_body else rendered)
        return 0

    targets: list[Path] = []
    if args.slug:
        idx = CONTENT_OFERTAS_DIR / args.slug / "index.md"
        if not idx.is_file():
            print(f"Erro: '{idx}' não encontrado.", file=sys.stderr)
            return 1
        targets.append(idx)
    elif args.all_drafts:
        for idx in sorted(CONTENT_OFERTAS_DIR.glob("*/index.md")):
            txt = idx.read_text(encoding="utf-8")
            if re.search(r"(?mi)^draft:\s*true\s*$", txt):
                targets.append(idx)
    else:
        print("Erro: informe --slug, --all-drafts ou --text-file.", file=sys.stderr)
        return 1

    if not targets:
        print("Nenhuma oferta alvo encontrada.")
        return 0

    for idx in targets:
        ctx = extract_offer_context_from_bundle(idx)
        rendered = call_gemini_structured(ctx, args.model) or heuristic_body_from_text(ctx)
        update_bundle_index(idx, rendered, dry_run=args.dry_run)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())