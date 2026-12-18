#!/usr/bin/env python3
"""Exporta a aba 'garimpo' do Google Sheets para garimpo/garimpo.csv (UTF-8)."""

from __future__ import annotations

import argparse
import base64
import csv
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_SPREADSHEET_ID = "1jvjgJZPaE4x7DsduYVKT6edcEXwV-T6Qk6EBUqm9UN8"
DEFAULT_RANGE = "garimpo!A1:J"
DEFAULT_OUT = Path("garimpo/garimpo.csv")
SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
DEFAULT_TOKEN_URL = "https://oauth2.googleapis.com/token"
RETRYABLE_HTTP_CODES = {408, 429, 500, 502, 503, 504}
SHEET_ERROR_TOKENS = {"#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!"}

EXPECTED_HEADERS = [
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


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def normalize_private_key(raw_key: str) -> str:
    key = raw_key.replace("\\n", "\n").strip()
    if "BEGIN " not in key or "PRIVATE KEY" not in key:
        raise ValueError("private_key na Service Account não parece ser um PEM válido.")
    return key + "\n"


def build_signed_jwt(sa: dict[str, object], now: int) -> str:
    client_email = str(sa.get("client_email") or "").strip()
    raw_key = str(sa.get("private_key") or "").strip()
    if not client_email or not raw_key:
        raise ValueError("Campos obrigatórios ausentes no JSON da Service Account: client_email/private_key.")

    token_uri = str(sa.get("token_uri") or DEFAULT_TOKEN_URL).strip()
    parsed = urllib.parse.urlparse(token_uri)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError(f"token_uri inválido na Service Account: {token_uri}")

    private_key = normalize_private_key(raw_key)
    header = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    claims = {
        "iss": client_email,
        "scope": SCOPE,
        "aud": token_uri,
        "iat": now,
        "exp": now + 3600,
    }
    payload = b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header}.{payload}".encode("ascii")

    fd, key_path = tempfile.mkstemp(prefix=".sa_key_", suffix=".pem")
    try:
        os.chmod(key_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as kf:
            kf.write(private_key)
        try:
            res = subprocess.run(
                ["openssl", "dgst", "-sha256", "-sign", key_path],
                input=signing_input,
                capture_output=True,
                check=False,
                timeout=15,
            )
        except FileNotFoundError as exc:
            raise RuntimeError("Binário 'openssl' não encontrado no PATH.") from exc
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Tempo esgotado ao assinar JWT com OpenSSL.") from exc

        if res.returncode != 0 or not res.stdout:
            err = res.stderr.decode("utf-8", "replace").strip()
            raise RuntimeError(f"Erro ao assinar JWT via OpenSSL: {err or 'assinatura vazia'}")
    finally:
        try:
            os.remove(key_path)
        except OSError:
            pass

    return f"{header}.{payload}.{b64url(res.stdout)}"


def urlopen_with_retry(
    req: urllib.request.Request,
    *,
    timeout: int,
    max_attempts: int = 3,
    label: str,
) -> str:
    last_err: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace").strip()
            last_err = RuntimeError(f"Falha HTTP ({exc.code}) em {label}: {detail}")
            if exc.code not in RETRYABLE_HTTP_CODES or attempt == max_attempts:
                raise last_err from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last_err = RuntimeError(f"Falha de rede em {label}: {exc}")
            if attempt == max_attempts:
                raise last_err from exc
        time.sleep(min(2 ** (attempt - 1), 8))
    raise last_err or RuntimeError(f"Falha desconhecida em {label}.")


def fetch_access_token(sa: dict[str, object], timeout: int = 15) -> str:
    now = int(time.time())
    assertion = build_signed_jwt(sa, now)
    token_uri = str(sa.get("token_uri") or DEFAULT_TOKEN_URL).strip()

    body = urllib.parse.urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        token_uri,
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )

    raw = urlopen_with_retry(req, timeout=timeout, label="OAuth do Google")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Resposta inválida (não-JSON) do servidor OAuth do Google.") from exc

    token = parsed.get("access_token") if isinstance(parsed, dict) else None
    if not token:
        raise RuntimeError(f"Resposta OAuth sem access_token: {parsed}")
    return str(token)


def normalize_price(val: object, *, field_name: str, row_num: int) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        raise ValueError(f"Linha {row_num} ({field_name}): valor booleano inválido.")
    if isinstance(val, (int, float)):
        num = float(val)
        if not math.isfinite(num) or num < 0:
            raise ValueError(f"Linha {row_num} ({field_name}): preço inválido ({val}).")
        return f"{num:.2f}"

    s = str(val).strip()
    if not s:
        return ""
    if s.upper() in SHEET_ERROR_TOKENS:
        raise ValueError(f"Linha {row_num} ({field_name}): erro de planilha '{s}'.")

    s = re.sub(r"^R\$\s*", "", s, flags=re.IGNORECASE).strip()
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")

    try:
        num = float(s)
    except ValueError as exc:
        raise ValueError(f"Linha {row_num} ({field_name}): preço não numérico '{val}'.") from exc

    if not math.isfinite(num) or num < 0:
        raise ValueError(f"Linha {row_num} ({field_name}): preço fora do intervalo válido ({val}).")
    return f"{num:.2f}"


def fetch_sheet_values(
    token: str,
    spreadsheet_id: str,
    range_name: str,
    timeout: int = 25,
) -> list[list[object]]:
    spreadsheet_id = spreadsheet_id.strip()
    range_name = range_name.strip()
    if not spreadsheet_id or not range_name:
        raise ValueError("spreadsheet_id e range_name são obrigatórios.")

    encoded_range = urllib.parse.quote(range_name, safe="")
    url = (
        f"https://sheets.googleapis.com/v4/spreadsheets/{urllib.parse.quote(spreadsheet_id, safe='')}"
        f"/values/{encoded_range}?valueRenderOption=UNFORMATTED_VALUE"
    )
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
        method="GET",
    )

    raw = urlopen_with_retry(req, timeout=timeout, label="Google Sheets API")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Resposta inválida (não-JSON) da Google Sheets API.") from exc

    values = data.get("values") if isinstance(data, dict) else None
    if not isinstance(values, list) or not values:
        raise RuntimeError("A aba/intervalo consultado retornou vazio.")
    return values


def normalize_rows(raw_values: list[list[object]]) -> tuple[list[list[str]], list[str]]:
    header = [str(c).strip() if c is not None else "" for c in raw_values[0]]
    width = max(len(EXPECTED_HEADERS), len(header))

    if header[: len(EXPECTED_HEADERS)] != EXPECTED_HEADERS:
        raise RuntimeError(
            f"Cabeçalho inesperado na linha 1: {header[:len(EXPECTED_HEADERS)]} "
            f"(esperado: {EXPECTED_HEADERS})"
        )

    normalized: list[list[str]] = [header + [""] * (width - len(header))]
    warnings: list[str] = []
    seen_ids: dict[str, int] = {}

    for idx, row in enumerate(raw_values[1:], start=2):
        padded = [str(c).strip() if c is not None else "" for c in row]
        padded.extend([""] * (width - len(padded)))

        if not any(cell != "" for cell in padded):
            continue

        padded[4] = normalize_price(row[4] if len(row) > 4 else None, field_name="preco_de", row_num=idx)
        padded[5] = normalize_price(row[5] if len(row) > 5 else None, field_name="preco_por", row_num=idx)

        # Normaliza separação de tags sem perder o texto
        if padded[3]:
            padded[3] = ", ".join(t.strip() for t in padded[3].split(",") if t.strip())

        prod_id = padded[8]
        if not prod_id:
            warnings.append(f"Linha {idx}: produto_id vazio.")
        elif prod_id in seen_ids:
            warnings.append(f"Linha {idx}: produto_id duplicado '{prod_id}' (já visto na linha {seen_ids[prod_id]}).")
        else:
            seen_ids[prod_id] = idx

        normalized.append(padded)

    return normalized, warnings


def atomic_write_csv(out_path: Path, rows: list[list[str]]) -> None:
    if out_path.is_symlink():
        raise ValueError(f"Caminho de saída não pode ser symlink: {out_path}")
    if out_path.exists() and out_path.is_dir():
        raise ValueError(f"Caminho de saída aponta para diretório: {out_path}")

    resolved_out = out_path.resolve()
    if "data" in resolved_out.parts:
        raise ValueError(f"Caminho proibido por convenção do projeto (dentro de 'data/'): {out_path}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".garimpo_", suffix=".csv.tmp", dir=str(out_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f, lineterminator="\n")
            writer.writerows(rows)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, out_path)
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


def load_service_account(sa_path_str: str | None) -> dict[str, object]:
    path_str = (sa_path_str or os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "")).strip()
    if not path_str:
        raise RuntimeError(
            "Informe --service-account ou defina GOOGLE_SERVICE_ACCOUNT_FILE."
        )
    sa_path = Path(path_str).expanduser()
    if not sa_path.is_file():
        raise RuntimeError(f"Arquivo de Service Account não encontrado: {sa_path}")

    try:
        with sa_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Falha ao ler JSON da Service Account em {sa_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise RuntimeError("JSON da Service Account deve ser um objeto.")
    return data


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Exporta a aba 'garimpo' do Google Sheets para garimpo/garimpo.csv."
    )
    parser.add_argument(
        "--spreadsheet-id",
        default=os.environ.get("GOOGLE_SHEETS_SPREADSHEET_ID", DEFAULT_SPREADSHEET_ID),
        help="ID da planilha no Google Sheets.",
    )
    parser.add_argument(
        "--range",
        default=os.environ.get("GOOGLE_SHEETS_RANGE", DEFAULT_RANGE),
        dest="range_name",
        help="Intervalo em notação A1 (padrão: garimpo!A1:J).",
    )
    parser.add_argument(
        "--out",
        default=os.environ.get("GARIMPO_CSV_OUT", str(DEFAULT_OUT)),
        help="Caminho de saída do CSV (padrão: garimpo/garimpo.csv).",
    )
    parser.add_argument(
        "--service-account",
        default=None,
        help="Caminho para o JSON da Service Account (ou via GOOGLE_SERVICE_ACCOUNT_FILE).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Valida e normaliza os dados sem gravar o arquivo de saída.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        sa = load_service_account(args.service_account)
        token = fetch_access_token(sa)
        raw_values = fetch_sheet_values(token, args.spreadsheet_id, args.range_name)
        rows, warnings = normalize_rows(raw_values)
        for warn in warnings:
            print(f"[AVISO] {warn}", file=sys.stderr)
        if not args.dry_run:
            atomic_write_csv(Path(args.out), rows)
    except Exception as exc:
        print(f"Erro na exportação do garimpo: {exc}", file=sys.stderr)
        return 1

    action = "Validado (dry-run)" if args.dry_run else f"Exportadas {max(0, len(rows) - 1)} oferta(s) para {args.out}"
    print(action)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
