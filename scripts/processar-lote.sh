#!/usr/bin/env bash
# ==============================================================================
# scripts/processar-lote.sh
#
# O QUE É:
#   Orquestrador de produção para o fluxo local do portal "Achadinhos Flash".
#   Encadeia, em um único comando seguro e auditável, as etapas de:
#     1. Carregamento seguro de variáveis do .env (sem executar shell arbitrário)
#     2. Importação do CSV e criação dos bundles (importar-garimpo.py)
#     3. Detecção exata apenas dos slugs recém-criados neste lote (snapshot diff)
#     4. Geração de lead, ficha e bullets com Gemini (gerar-corpo-oferta.py)
#     5. Validação final de build do Hugo (validar-build.sh)
#
# PRÉ-REQUISITOS:
#   - python3 disponível no PATH
#   - scripts/importar-garimpo.py, scripts/gerar-corpo-oferta.py e scripts/validar-build.sh
#   - .env na raiz do projeto com GEMINI_API_KEY e GEMINI_MODEL (opcional se já no ambiente)
#
# FORMA DE USO:
#   ./scripts/processar-lote.sh                          # Usa garimpo/garimpo.csv
#   ./scripts/processar-lote.sh --csv data/lote2.csv     # Usa um CSV específico
#   ./scripts/processar-lote.sh --dry-run                # Simula sem criar/alterar arquivos
#   ./scripts/processar-lote.sh --skip-ai                # Cria bundles sem chamar o Gemini
#   ./scripts/processar-lote.sh --skip-build             # Pula o validar-build.sh no final
#   ./scripts/processar-lote.sh --help                   # Exibe ajuda
# ==============================================================================

set -Eeuo pipefail
IFS=$'\n\t'

# Resolve a raiz do projeto independentemente de onde o script for chamado
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
ROOT_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd -P)"
cd "$ROOT_DIR"

# Defaults
CSV_FILE="garimpo/garimpo.csv"
DRY_RUN=0
SKIP_AI=0
SKIP_BUILD=0

# Arquivos temporários para snapshot de slugs (limpos automaticamente no EXIT)
TMP_BEFORE=""
TMP_AFTER=""

cleanup() {
  [[ -n "$TMP_BEFORE" && -f "$TMP_BEFORE" ]] && rm -f "$TMP_BEFORE"
  [[ -n "$TMP_AFTER" && -f "$TMP_AFTER" ]] && rm -f "$TMP_AFTER"
}
trap cleanup EXIT

log_info() { printf '\033[1;34m[INFO]\033[0m %s\n' "$*"; }
log_ok()   { printf '\033[1;32m[OK]\033[0m   %s\n' "$*"; }
log_warn() { printf '\033[1;33m[AVISO]\033[0m %s\n' "$*" >&2; }
log_err()  { printf '\033[1;31m[ERRO]\033[0m %s\n' "$*" >&2; }

usage() {
  sed -n '2,28p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

# Carrega .env de forma segura (sem source/eval, tolerante a CRLF e aspas)
load_env_safe() {
  local env_file="$1"
  [[ -f "$env_file" ]] || return 0

  local line key val
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"                                # Remove CR (Windows)
    [[ "$line" =~ ^[[:space:]]*($|#) ]] && continue     # Ignora vazias e comentários
    line="${line#export }"                              # Aceita opcionalmente "export KEY=VAL"

    if [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
      key="${BASH_REMATCH[1]}"
      val="${BASH_REMATCH[2]}"
      # Remove aspas simples ou duplas envolvendo o valor
      if [[ "$val" =~ ^\"(.*)\"$ ]]; then
        val="${BASH_REMATCH[1]}"
      elif [[ "$val" =~ ^\'(.*)\'$ ]]; then
        val="${BASH_REMATCH[1]}"
      fi
      # Só preenche se ainda não estiver definida no ambiente atual
      if [[ -z "${!key:-}" ]]; then
        export "$key=$val"
      fi
    fi
  done < "$env_file"
}

snapshot_slugs() {
  local out_file="$1"
  if [[ -d "content/ofertas" ]]; then
    find "content/ofertas" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | LC_ALL=C sort -u > "$out_file"
  else
    : > "$out_file"
  fi
}

# Parsing flexível de argumentos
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
load_env_safe "${ROOT_DIR}/.env"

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
  log_warn "GEMINI_API_KEY não definida; gerar-corpo-oferta.py usará fallback local."
fi

TMP_BEFORE="$(mktemp)"
TMP_AFTER="$(mktemp)"
snapshot_slugs "$TMP_BEFORE"

# ------------------------------------------------------------------------------
# 1. Importação do CSV -> Criação de bundles
# ------------------------------------------------------------------------------
log_info "[1/3] Processando CSV: ${CSV_FILE} (dry-run=${DRY_RUN})"
IMPORT_CMD=(python3 scripts/importar-garimpo.py --csv "$CSV_FILE")
[[ "$DRY_RUN" -eq 1 ]] && IMPORT_CMD+=(--dry-run)
"${IMPORT_CMD[@]}"

if [[ "$DRY_RUN" -eq 1 ]]; then
  log_ok "Simulação (--dry-run) concluída. Nenhum bundle foi criado e o build não foi disparado."
  exit 0
fi

# ------------------------------------------------------------------------------
# 2. Geração de conteúdo IA apenas para os slugs recém-criados neste lote
# ------------------------------------------------------------------------------
snapshot_slugs "$TMP_AFTER"
mapfile -t NEW_SLUGS < <(LC_ALL=C comm -13 "$TMP_BEFORE" "$TMP_AFTER")

AI_OK=()
AI_FAIL=()

if [[ "$SKIP_AI" -eq 1 ]]; then
  log_warn "[2/3] Etapa de IA pulada (--skip-ai)."
elif [[ "${#NEW_SLUGS[@]}" -eq 0 ]]; then
  log_warn "[2/3] Nenhum novo bundle detectado em content/ofertas/. Nada para gerar com IA."
else
  log_info "[2/3] Gerando conteúdo IA para ${#NEW_SLUGS[@]} novo(s) bundle(s)..."
  for slug in "${NEW_SLUGS[@]}"; do
    log_info " -> Gerando corpo: ${slug}"
    if python3 scripts/gerar-corpo-oferta.py --slug "$slug"; then
      AI_OK+=("$slug")
    else
      log_err "Falha ao gerar corpo para '${slug}'."
      AI_FAIL+=("$slug")
    fi
  done
fi

# ------------------------------------------------------------------------------
# 3. Validação final de build (Hugo)
# ------------------------------------------------------------------------------
BUILD_STATUS="pulado"
if [[ "$SKIP_BUILD" -eq 1 ]]; then
  log_warn "[3/3] Validação de build pulada (--skip-build)."
else
  log_info "[3/3] Executando scripts/validar-build.sh..."
  if ./scripts/validar-build.sh; then
    BUILD_STATUS="aprovado"
  else
    log_err "Falha no validar-build.sh."
    exit 1
  fi
fi

# ------------------------------------------------------------------------------
# Resumo operacional
# ------------------------------------------------------------------------------
printf '\n================ RESUMO DO LOTE ================\n'
printf 'CSV processado : %s\n' "$CSV_FILE"
printf 'Novos bundles  : %d\n' "${#NEW_SLUGS[@]}"
printf 'IA gerada (OK) : %d\n' "${#AI_OK[@]}"
printf 'IA com falha   : %d\n' "${#AI_FAIL[@]}"
printf 'Build Hugo     : %s\n' "$BUILD_STATUS"
printf '================================================\n'

if [[ "${#AI_FAIL[@]}" -gt 0 ]]; then
  log_err "Slugs com falha na IA: ${AI_FAIL[*]}"
  log_info "Você pode reprocessar individualmente com: python3 scripts/gerar-corpo-oferta.py --slug <slug>"
  exit 1
fi

log_ok "Lote finalizado! Confira 'git status' (sem .env ou arquivos temporários) antes do commit/push."