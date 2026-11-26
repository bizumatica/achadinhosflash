#!/usr/bin/env bash
# ==============================================================================
# SCRIPT: scripts/build-busca.sh
# DESCRIÇÃO: Executa a auditoria anti-placeholder, gera o build estático do
#            Hugo e constrói o índice de busca do Pagefind em public/pagefind/.
#            Prioriza o binário nativo 'pagefind' (sem depender de Node.js) e
#            usa 'npx' como fallback (ex.: ambiente CI do Cloudflare Pages).
#
# FORMA DE USO:
#   ./scripts/build-busca.sh              # Apenas gera public/ + índice Pagefind
#   ./scripts/build-busca.sh --serve      # Gera e sobe servidor local para testar
#   ./scripts/build-busca.sh --skip-check # Pula auditoria (apenas teste local)
# ==============================================================================

set -euo pipefail
shopt -s inherit_errexit

readonly PAGEFIND_VERSION="1.3.0"
SERVE=false
SKIP_CHECK=false

# Interpreta os argumentos de linha de comando
for arg in "$@"; do
  case "$arg" in
    --serve)      SERVE=true ;;
    --skip-check) SKIP_CHECK=true ;;
    *)
      echo "❌ Argumento desconhecido: $arg" >&2
      exit 1
      ;;
  esac
done

# Verifica se o compilador Hugo está disponível
if ! command -v hugo >/dev/null 2>&1; then
  echo "❌ Dependência ausente: 'hugo'." >&2
  exit 1
fi

# Executa o Pagefind usando o binário nativo local ou npx no ambiente CI
run_pagefind() {
  if command -v pagefind >/dev/null 2>&1; then
    pagefind "$@"
  elif command -v npx >/dev/null 2>&1; then
    npx --yes "pagefind@${PAGEFIND_VERSION}" "$@"
  else
    echo "❌ Nem o binário 'pagefind' nem 'npx' foram encontrados no PATH." >&2
    echo "   Instale o binário nativo em ~/.local/bin/pagefind ou o pacote nodejs/npm." >&2
    exit 1
  fi
}

# Roda a auditoria anti-placeholder antes do build (a menos que --skip-check seja passado)
if [[ "$SKIP_CHECK" == false && -x "./scripts/nova-oferta.sh" ]]; then
  ./scripts/nova-oferta.sh --check
fi

echo "==> Gerando build estático do Hugo..."
hugo --gc --minify --panicOnWarning

echo "==> Indexando HTML com Pagefind..."
run_pagefind --site public

# Opcionalmente inicia o servidor HTTP embutido do Pagefind para testes locais
if [[ "$SERVE" == true ]]; then
  echo "==> Iniciando servidor local com busca ativa (Ctrl+C para encerrar)..."
  run_pagefind --site public --serve
fi