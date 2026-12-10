#!/usr/bin/env bash
# ==============================================================================
# scripts/processar-lote.sh
#
# Orquestrador único da esteira local do portal "Achadinhos Flash":
#   1. Carrega .env de forma segura (sem source/eval)
#   2. Importa o CSV via importar-garimpo.py (que gera slugs SEO e cria bundles
#      atomicamente via nova-oferta.sh + gerar-corpo-oferta.py)
#   3. Audita os novos bundles e aciona gerar-corpo-oferta.py apenas se algum
#      placeholder tiver sobrado
#   4. Executa ./scripts/validar-build.sh --strict --clean
# ==============================================================================

set -Eeuo pipefail
IFS=$'\n\t'

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
ROOT_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd -P)"
cd "$ROOT_DIR"

CSV_FILE="garimpo/garimpo.csv"
DRY_RUN=0
SKIP_AI=0
SKIP_BUILD=0

TMP_BEFORE=""
TMP_AFTER=""
IMPORT_IN_PROGRESS=0

log_info() { printf '\033[1;34m[INFO]\033[0m %s\n' "$*"; }
log_ok()   { printf '\033[1;32m[OK]\033[0m   %s\n' "$*"; }
log_warn() { printf '\033[1;33m[AVISO]\033[0m %s\n' "$*" >&2; }
log_err()  { printf '\033[1;31m[ERRO]\033[0m %s\n' "$*" >&2; }

snapshot_slugs() {
  local out_file="$1"
  if [[ -d "content/ofertas" ]]; then
    find "content/ofertas" -mindepth 1 -maxdepth 1 -type d -exec basename {} \; | LC_ALL=C sort -u > "$out_file"
  else
    : > "$out_file"
  fi
}

cleanup() {
  local exit_code=$?
  if [[ $exit_code -ne 0 && "$IMPORT_IN_PROGRESS" -eq 1 && -n "$TMP_BEFORE" && -f "$TMP_BEFORE" ]]; then
    local partial_file
    partial_file="$(mktemp)"
    snapshot_slugs "$partial_file"
    mapfile -t PARTIAL_SLUGS < <(LC_ALL=C comm -13 "$TMP_BEFORE" "$partial_file")
    rm -f "$partial_file"
    if [[ "${#PARTIAL_SLUGS[@]}" -gt 0 ]]; then
      log_warn "Importação interrompida após criar ${#PARTIAL_SLUGS[@]} bundle(s): ${PARTIAL_SLUGS[*]}"
    fi
  fi
  [[ -n "$TMP_BEFORE" && -f "$TMP_BEFORE" ]] && rm -f "$TMP_BEFORE"
  [[ -n "$TMP_AFTER" && -f "$TMP_AFTER" ]] && rm -f "$TMP_AFTER"
}
trap cleanup EXIT

usage() {
  sed -n '2,15p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

load_env_safe() {
  local env_file="$1"
  [[ -f "$env_file" ]] || return 0

  local line key val
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    [[ "$line" =~ ^[[:space:]]*($|#) ]] && continue
    line="${line#export }"

    if [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
      key="${BASH_REMATCH[1]}"
      val="${BASH_REMATCH[2]}"
      if [[ "$val" =~ ^\"(.*)\"$ ]]; then
        val="${BASH_REMATCH[1]}"
      elif [[ "$val" =~ ^\'(.*)\'$ ]]; then
        val="${BASH_REMATCH[1]}"
      fi
      if [[ -z "${!key:-}" ]]; then
        export "$key=$val"
      fi
    fi
  done < "$env_file"
}

has_placeholder() {
  local idx_file="$1"
  grep -Fq -e "Resumo editorial em 1 ou 2 frases diretas" \
           -e "Destaque principal do produto frente aos concorrentes" \
           -e "Explique em 1 linha o diferencial técnico" \
           -e "Informe se há frete grátis" \
           -e "Registre qualquer detalhe crítico antes da compra" \
           -e "Observação honesta de curadoria" "$idx_file"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --csv)
      [[ $# -ge 2 ]] || { log_err "Faltou informar o caminho após --csv."; exit 2; }
      CSV_FILE="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --skip-ai)
      SKIP_AI=1
      shift
      ;;
    --skip-build)
      SKIP_BUILD=1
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

# ------------------------------------------------------------------------------
# 0. Pré-checagens e ambiente
# ------------------------------------------------------------------------------
if [[ "$SKIP_AI" -eq 0 ]]; then
  load_env_safe "${ROOT_DIR}/.env"
else
  unset GEMINI_API_KEY || true
  log_warn "Modo --skip-ai ativo: geração usará apenas fallback determinístico local."
fi

command -v python3 >/dev/null 2>&1 || { log_err "python3 não encontrado no PATH."; exit 1; }
[[ -f "$CSV_FILE" ]] || { log_err "Arquivo CSV não encontrado: '$CSV_FILE'."; exit 1; }
[[ -s "$CSV_FILE" ]] || { log_err "Arquivo CSV está vazio: '$CSV_FILE'."; exit 1; }
[[ -f "scripts/importar-garimpo.py" ]] || { log_err "scripts/importar-garimpo.py não encontrado."; exit 1; }
[[ -f "scripts/gerar-corpo-oferta.py" ]] || { log_err "scripts/gerar-corpo-oferta.py não encontrado."; exit 1; }
if [[ "$SKIP_BUILD" -eq 0 && ! -x "scripts/validar-build.sh" ]]; then
  log_err "scripts/validar-build.sh não encontrado ou sem permissão de execução (chmod +x)."
  exit 1
fi

if [[ "$SKIP_AI" -eq 0 && -z "${GEMINI_API_KEY:-}" ]]; then
  log_warn "GEMINI_API_KEY não definida; scripts usarão fallback determinístico local."
fi

TMP_BEFORE="$(mktemp)"
TMP_AFTER="$(mktemp)"
snapshot_slugs "$TMP_BEFORE"

# ------------------------------------------------------------------------------
# 1. Importação do CSV -> Slugs SEO + Bundles atômicos (imagem + corpo editorial)
# ------------------------------------------------------------------------------
log_info "[1/3] Importando CSV: ${CSV_FILE} (dry-run=${DRY_RUN})"
IMPORT_CMD=(python3 scripts/importar-garimpo.py --csv "$CSV_FILE")
[[ "$DRY_RUN" -eq 1 ]] && IMPORT_CMD+=(--dry-run)

IMPORT_IN_PROGRESS=1
"${IMPORT_CMD[@]}"
IMPORT_IN_PROGRESS=0

if [[ "$DRY_RUN" -eq 1 ]]; then
  log_ok "Simulação (--dry-run) concluída. Nenhum arquivo foi criado."
  exit 0
fi

# ------------------------------------------------------------------------------
# 2. Verificação editorial dos novos bundles (evita chamada duplicada de IA)
# ------------------------------------------------------------------------------
snapshot_slugs "$TMP_AFTER"
mapfile -t NEW_SLUGS < <(LC_ALL=C comm -13 "$TMP_BEFORE" "$TMP_AFTER")

READY_COUNT=0
REPAIRED_COUNT=0
FAIL_SLUGS=()

if [[ "${#NEW_SLUGS[@]}" -eq 0 ]]; then
  log_warn "[2/3] Nenhum novo bundle criado em content/ofertas/."
else
  log_info "[2/3] Verificando integridade editorial de ${#NEW_SLUGS[@]} novo(s) bundle(s)..."
  for slug in "${NEW_SLUGS[@]}"; do
    idx_path="content/ofertas/${slug}/index.md"
    if [[ ! -f "$idx_path" ]]; then
      FAIL_SLUGS+=("$slug")
      continue
    fi

    if has_placeholder "$idx_path"; then
      log_warn "Placeholder residual em '${slug}'; regenerando corpo..."
      REPAIR_CMD=(python3 scripts/gerar-corpo-oferta.py --slug "$slug")
      [[ "$SKIP_AI" -eq 1 ]] && REPAIR_CMD+=(--no-ai)
      if "${REPAIR_CMD[@]}"; then
        REPAIRED_COUNT=$((REPAIRED_COUNT + 1))
      else
        FAIL_SLUGS+=("$slug")
      fi
    else
      READY_COUNT=$((READY_COUNT + 1))
    fi
  done
fi

# ------------------------------------------------------------------------------
# 3. Validação estrita de build (mesmo padrão do CI)
# ------------------------------------------------------------------------------
BUILD_STATUS="pulado"
if [[ "$SKIP_BUILD" -eq 1 ]]; then
  log_warn "[3/3] Validação de build pulada (--skip-build)."
else
  log_info "[3/3] Executando ./scripts/validar-build.sh --strict --clean..."
  if ./scripts/validar-build.sh --strict --clean; then
    BUILD_STATUS="aprovado"
  else
    log_err "Falha no validar-build.sh --strict --clean."
    exit 1
  fi
fi

printf '\n================ RESUMO DO LOTE ================\n'
printf 'CSV processado      : %s\n' "$CSV_FILE"
printf 'Novos bundles       : %d\n' "${#NEW_SLUGS[@]}"
printf 'Corpos prontos      : %d\n' "$READY_COUNT"
printf 'Corpos regenerados  : %d\n' "$REPAIRED_COUNT"
printf 'Falhas              : %d\n' "${#FAIL_SLUGS[@]}"
printf 'Build Hugo (strict) : %s\n' "$BUILD_STATUS"
printf '================================================\n'

if [[ "${#FAIL_SLUGS[@]}" -gt 0 ]]; then
  log_err "Slugs com falha: ${FAIL_SLUGS[*]}"
  exit 1
fi

log_ok "Lote finalizado! Revise os rascunhos, ajuste 'draft: false' nos aprovados e faça git commit/push."