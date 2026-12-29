#!/usr/bin/env bash
# ==============================================================================
# scripts/aprovar-ofertas.sh (v2)
#
# Aprova rascunhos em content/ofertas/<slug>/index.md com travas de segurança:
#   - Validação estrita de argumentos, slugs e modo único
#   - Proteção contra path traversal e symlinks
#   - Alteração restrita ao frontmatter YAML (entre "---") e escrita atômica
#   - Bloqueio de placeholders residuais e checagem de campos mínimos
#   - Compatível com --dry-run (padrão seguro antes de aplicar)
# ==============================================================================

set -Eeuo pipefail
IFS=$'\n\t'

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
ROOT_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd -P)"
cd "$ROOT_DIR"

OFERTAS_DIR="content/ofertas"
DRY_RUN=0
MODE=""
TARGET_SLUG=""
RECENT_COUNT=0
SKIP_FIELD_CHECK=0

log_info() { printf '\033[1;34m[INFO]\033[0m %s\n' "$*"; }
log_ok()   { printf '\033[1;32m[OK]\033[0m   %s\n' "$*"; }
log_warn() { printf '\033[1;33m[AVISO]\033[0m %s\n' "$*" >&2; }
log_err()  { printf '\033[1;31m[ERRO]\033[0m %s\n' "$*" >&2; }

usage() {
  cat <<'EOF'
Uso:
  scripts/aprovar-ofertas.sh [--dry-run] [--skip-field-check] (--slug SLUG | --recent N | --all-drafts)

Opções:
  --slug SLUG         Aprova apenas o bundle especificado em content/ofertas/SLUG
  --recent N          Aprova os N diretórios de oferta modificados mais recentemente
  --all-drafts        Avalia todos os bundles em content/ofertas/
  --dry-run           Simula a aprovação sem modificar arquivos
  --skip-field-check  Ignora validação de campos mínimos (preco_por / link_afiliado)
  -h, --help          Exibe esta ajuda
EOF
}

set_mode() {
  local new_mode="$1"
  if [[ -n "$MODE" ]]; then
    log_err "Use apenas um modo por execução (--slug, --recent ou --all-drafts)."
    exit 2
  fi
  MODE="$new_mode"
}

validate_slug() {
  local slug="$1"
  if [[ ! "$slug" =~ ^[a-z0-9][a-z0-9._-]*$ ]] || [[ "$slug" == *".."* ]]; then
    log_err "Slug inválido ou inseguro: '$slug'."
    exit 2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --skip-field-check)
      SKIP_FIELD_CHECK=1
      shift
      ;;
    --slug)
      [[ $# -ge 2 && -n "${2:-}" ]] || { log_err "Informe um slug válido após --slug."; exit 2; }
      set_mode "slug"
      TARGET_SLUG="$2"
      validate_slug "$TARGET_SLUG"
      shift 2
      ;;
    --recent)
      [[ $# -ge 2 && "${2:-}" =~ ^[1-9][0-9]*$ ]] || { log_err "Informe um inteiro positivo após --recent."; exit 2; }
      set_mode "recent"
      RECENT_COUNT="$2"
      shift 2
      ;;
    --all-drafts)
      set_mode "all"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      log_err "Argumento desconhecido: '$1'. Use --help para ver as opções."
      exit 2
      ;;
  esac
done

[[ -n "$MODE" ]] || { usage >&2; exit 2; }
[[ -d "$OFERTAS_DIR" && ! -L "$OFERTAS_DIR" ]] || { log_err "Diretório inválido ou symlink: '$OFERTAS_DIR'."; exit 1; }
command -v python3 >/dev/null 2>&1 || { log_err "python3 não encontrado no PATH."; exit 1; }

# Toda a coleta de candidatos, validação de frontmatter, bloqueio de symlinks,
# checagem de placeholders e escrita atômica é feita em uma única passagem Python.
python3 - "$OFERTAS_DIR" "$MODE" "$TARGET_SLUG" "$RECENT_COUNT" "$DRY_RUN" "$SKIP_FIELD_CHECK" <<'EOF'
import os
import re
import sys
import tempfile
from pathlib import Path

ofertas_dir = Path(sys.argv[1]).resolve(strict=True)
mode = sys.argv[2]
target_slug = sys.argv[3]
recent_count = int(sys.argv[4]) if sys.argv[4] else 0
dry_run = sys.argv[5] == "1"
skip_field_check = sys.argv[6] == "1"

PLACEHOLDERS = (
    "Resumo editorial em 1 ou 2 frases diretas",
    "Destaque principal do produto frente aos concorrentes",
    "Explique em 1 linha o diferencial técnico",
    "Informe se há frete grátis",
    "Registre qualquer detalhe crítico antes da compra",
    "Observação honesta de curadoria",
)

DRAFT_RE = re.compile(r"^(draft\s*:\s*)true(\s*(?:#.*)?)$")
FRONTMATTER_SEP = "---"

def info(msg): print(f"\033[1;34m[INFO]\033[0m {msg}")
def ok(msg):   print(f"\033[1;32m[OK]\033[0m   {msg}")
def warn(msg): print(f"\033[1;33m[AVISO]\033[0m {msg}", file=sys.stderr)
def err(msg):  print(f"\033[1;31m[ERRO]\033[0m {msg}", file=sys.stderr)

def list_bundle_dirs():
    dirs = []
    for entry in os.scandir(ofertas_dir):
        if entry.is_dir(follow_symlinks=False):
            dirs.append(Path(entry.path))
    return dirs

if mode == "slug":
    candidate = ofertas_dir / target_slug
    if candidate.is_symlink() or not candidate.is_dir():
        err(f"Bundle inválido ou symlink: '{target_slug}'.")
        sys.exit(1)
    if candidate.resolve().parent != ofertas_dir:
        err(f"Caminho fora de '{ofertas_dir}': '{target_slug}'.")
        sys.exit(1)
    targets = [candidate]
elif mode == "recent":
    dirs = list_bundle_dirs()
    dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    targets = dirs[:recent_count]
else:
    targets = sorted(list_bundle_dirs(), key=lambda p: p.name)

def parse_frontmatter(text: str):
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != FRONTMATTER_SEP:
        return None, None, None
    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].rstrip("\r\n") == FRONTMATTER_SEP:
            end_idx = i
            break
    if end_idx is None:
        return None, None, None
    return lines[:end_idx + 1], lines[end_idx + 1:], end_idx

def missing_required_fields(fm_text: str):
    missing = []
    for field in ("preco_por", "link_afiliado"):
        m = re.search(rf"(?m)^{field}\s*:\s*(.+?)\s*$", fm_text)
        if not m or m.group(1).strip(' "\'') == "":
            missing.append(field)
    return missing

approved = 0
would_approve = 0
skipped = 0
errors = 0

for bundle in targets:
    slug = bundle.name
    idx = bundle / "index.md"

    if idx.is_symlink() or not idx.is_file():
        warn(f"Bundle sem index.md regular (ou symlink): '{slug}'")
        skipped += 1
        continue

    try:
        raw = idx.read_text(encoding="utf-8")
    except OSError as exc:
        err(f"Falha ao ler '{idx}': {exc}")
        errors += 1
        continue

    fm_lines, body_lines, _ = parse_frontmatter(raw)
    if fm_lines is None:
        warn(f"Frontmatter YAML inválido em '{slug}'; pulando.")
        skipped += 1
        continue

    fm_text = "".join(fm_lines)
    if any(p in raw for p in PLACEHOLDERS):
        warn(f"Placeholder residual em '{slug}'; pulando.")
        skipped += 1
        continue

    if not skip_field_check:
        missing = missing_required_fields(fm_text)
        if missing:
            warn(f"Campos obrigatórios ausentes/vazios em '{slug}' ({', '.join(missing)}); pulando.")
            skipped += 1
            continue

    changed = False
    new_fm_lines = []
    for line in fm_lines:
        stripped = line.rstrip("\r\n")
        eol = line[len(stripped):]
        m = DRAFT_RE.match(stripped)
        if m and not changed:
            new_fm_lines.append(f"{m.group(1)}false{m.group(2)}{eol}")
            changed = True
        else:
            new_fm_lines.append(line)

    if not changed:
        skipped += 1
        continue

    if dry_run:
        info(f"[DRY-RUN] Aprovaria: {slug}")
        would_approve += 1
        continue

    new_content = "".join(new_fm_lines) + "".join(body_lines)
    orig_mode = idx.stat().st_mode & 0o777
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=str(bundle),
            prefix=".aprovar-",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp.write(new_content)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp_path = Path(tmp.name)
        os.chmod(tmp_path, orig_mode)
        os.replace(tmp_path, idx)
        ok(f"Aprovada: {slug}")
        approved += 1
    except OSError as exc:
        if tmp_path and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        err(f"Falha ao gravar '{idx}': {exc}")
        errors += 1

print("\n=============== RESUMO DE APROVAÇÃO ===============")
print(f"Avaliadas          : {len(targets)}")
if dry_run:
    print(f"Aprovaria (dry-run): {would_approve}")
else:
    print(f"Aprovadas          : {approved}")
print(f"Puladas            : {skipped}")
print(f"Erros              : {errors}")
print("===================================================")

sys.exit(1 if errors > 0 else 0)
EOF