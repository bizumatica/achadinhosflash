#!/usr/bin/env python3
"""
scripts/auditar-fluxo.py
Valida a saúde e a consistência ponta a ponta do fluxo "Achadinhos Flash":
  - Garante que não existam arquivos *.csv dentro de data/ (evita erro do Hugo)
  - Verifica existência e permissões dos scripts core e do CSV em garimpo/garimpo.csv
  - Confere regras essenciais no .gitignore (.env, dados-oferta.txt, titulos.txt)
  - Checa variáveis de ambiente opcionais/recomendadas (ex.: GEMINI_API_KEY)
  - Emite saída legível e código de saída 0 (ok) ou 1 (problemas encontrados)

Uso:
  python3 scripts/auditar-fluxo.py
  python3 scripts/auditar-fluxo.py --strict
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys


ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
DEFAULT_CSV = ROOT_DIR / "garimpo" / "garimpo.csv"
GITIGNORE_PATH = ROOT_DIR / ".gitignore"

REQUIRED_SCRIPTS = [
    ROOT_DIR / "scripts" / "importar-garimpo.py",
    ROOT_DIR / "scripts" / "gerar-slugs-seo.py",
    ROOT_DIR / "scripts" / "gerar-corpo-oferta.py",
    ROOT_DIR / "scripts" / "processar-lote.sh",
    ROOT_DIR / "scripts" / "validar-build.sh",
    ROOT_DIR / "scripts" / "gerador-gplan.js",
]

EXECUTABLE_SCRIPTS = [
    ROOT_DIR / "scripts" / "processar-lote.sh",
    ROOT_DIR / "scripts" / "validar-build.sh",
]

REQUIRED_GITIGNORE_ENTRIES = [
    ".env",
    "dados-oferta.txt",
    "titulos.txt",
]


def load_dotenv_if_present(env_path: Path) -> None:
    """Carrega variáveis simples de .env sem executar código arbitrário."""
    if not env_path.is_file():
        return
    try:
        lines = env_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def check_csv_outside_hugo_data(data_dir: Path) -> list[str]:
    """Impede que arquivos CSV fiquem em data/, onde o Hugo pode rejeitar [][]string."""
    errors: list[str] = []
    if not data_dir.is_dir():
        return errors
    try:
        for csv_file in data_dir.rglob("*.csv"):
            rel = csv_file.relative_to(ROOT_DIR)
            errors.append(
                f"CSV encontrado dentro de data/ ('{rel}'): mova para 'garimpo/' para não quebrar o build do Hugo."
            )
    except OSError as exc:
        errors.append(f"Falha ao inspecionar '{data_dir}': {exc}")
    return errors


def check_scripts_and_permissions() -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    for script in REQUIRED_SCRIPTS:
        if not script.is_file():
            errors.append(f"Arquivo obrigatório ausente: '{script.relative_to(ROOT_DIR)}'.")

    for exe_script in EXECUTABLE_SCRIPTS:
        if exe_script.is_file() and not os.access(exe_script, os.X_OK):
            warnings.append(
                f"Script sem permissão de execução (+x): '{exe_script.relative_to(ROOT_DIR)}'."
            )

    return errors, warnings


def check_gitignore(gitignore_path: Path) -> list[str]:
    warnings: list[str] = []
    if not gitignore_path.is_file():
        return ["Arquivo .gitignore não encontrado na raiz do repositório."]

    try:
        content = gitignore_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [f"Não foi possível ler .gitignore: {exc}"]

    existing_lines = {ln.strip() for ln in content.splitlines() if ln.strip() and not ln.strip().startswith("#")}
    for entry in REQUIRED_GITIGNORE_ENTRIES:
        if entry not in existing_lines:
            warnings.append(f"Entrada '{entry}' não encontrada no .gitignore.")
    return warnings


def check_csv_input(csv_path: Path) -> list[str]:
    warnings: list[str] = []
    if not csv_path.is_file():
        warnings.append(
            f"CSV de entrada '{csv_path.relative_to(ROOT_DIR)}' ainda não existe (exporte do Google Planilhas ou rode --init-csv)."
        )
        return warnings
    try:
        if csv_path.stat().st_size == 0:
            warnings.append(f"CSV '{csv_path.relative_to(ROOT_DIR)}' está vazio.")
    except OSError as exc:
        warnings.append(f"Erro ao acessar '{csv_path}': {exc}")
    return warnings


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Audita a consistência do fluxo de garimpo e build.")
    parser.add_argument(
        "--csv",
        default=str(DEFAULT_CSV),
        help="Caminho esperado do CSV de garimpo (padrão: garimpo/garimpo.csv).",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Trata avisos como falha (retorna exit code 1 se houver qualquer aviso).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    load_dotenv_if_present(ROOT_DIR / ".env")

    errors: list[str] = []
    warnings: list[str] = []

    errors.extend(check_csv_outside_hugo_data(DATA_DIR))
    s_err, s_warn = check_scripts_and_permissions()
    errors.extend(s_err)
    warnings.extend(s_warn)
    warnings.extend(check_gitignore(GITIGNORE_PATH))
    warnings.extend(check_csv_input(Path(args.csv)))

    if not os.environ.get("GEMINI_API_KEY", "").strip():
        warnings.append("GEMINI_API_KEY não definida; etapas de IA usarão fallback local.")

    for err in errors:
        print(f"[ERRO]  {err}", file=sys.stderr)
    for warn in warnings:
        print(f"[AVISO] {warn}")

    if not errors and not warnings:
        print("[OK] Fluxo íntegro e alinhado com o pipeline atual.")
        return 0

    print(f"Resumo da auditoria: {len(errors)} erro(s), {len(warnings)} aviso(s).")
    if errors:
        return 1
    if args.strict and warnings:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())