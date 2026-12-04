#!/usr/bin/env bash
# scripts/bootstrap.sh
# Prepara e valida o ambiente local (Hugo Extended, submódulos, .env e permissões)
# sem depender de Docker.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

HUGO_VERSION="${HUGO_VERSION:-0.170.0}"
INSTALL_DIR="${HOME}/.local/bin"

log() { printf '[bootstrap] %s\n' "$*"; }
die() { printf '[bootstrap][ERRO] %s\n' "$*" >&2; exit 1; }

detect_arch() {
  case "$(uname -m)" in
    x86_64|amd64) echo "amd64" ;;
    aarch64|arm64) echo "arm64" ;;
    *) die "Arquitetura não suportada: $(uname -m)" ;;
  esac
}

install_hugo() {
  local arch tmp_dir url
  arch="$(detect_arch)"
  tmp_dir="$(mktemp -d)"
  trap 'rm -rf "$tmp_dir"' RETURN

  url="https://github.com/gohugoio/hugo/releases/download/v${HUGO_VERSION}/hugo_extended_${HUGO_VERSION}_linux-${arch}.tar.gz"
  log "Baixando Hugo Extended v${HUGO_VERSION} (${arch})..."
  curl -fsSL "$url" -o "${tmp_dir}/hugo.tar.gz"
  tar -xzf "${tmp_dir}/hugo.tar.gz" -C "$tmp_dir" hugo

  mkdir -p "$INSTALL_DIR"
  install -m 0755 "${tmp_dir}/hugo" "${INSTALL_DIR}/hugo"
  export PATH="${INSTALL_DIR}:${PATH}"
}

for cmd in bash curl git python3 tar; do
  command -v "$cmd" >/dev/null 2>&1 || die "Dependência obrigatória ausente: ${cmd}"
done

current_hugo=""
if command -v hugo >/dev/null 2>&1; then
  current_hugo="$(hugo version | grep -oE 'v[0-9]+\.[0-9]+\.[0-9]+' | head -n1 | tr -d 'v' || true)"
fi

if [[ "$current_hugo" != "$HUGO_VERSION" ]]; then
  install_hugo
else
  log "Hugo Extended v${HUGO_VERSION} já disponível."
fi

if [[ -f .gitmodules ]]; then
  log "Sincronizando submódulos do tema..."
  git submodule sync --recursive
  git submodule update --init --recursive
fi

if [[ ! -f .env && -f .env.example ]]; then
  cp .env.example .env
  chmod 600 .env
  log ".env criado a partir de .env.example (preencha seus tokens antes de publicar)."
fi

chmod +x scripts/*.sh scripts/*.py 2>/dev/null || true

if [[ ":${PATH}:" != *":${INSTALL_DIR}:"* ]]; then
  log "Aviso: adicione '${INSTALL_DIR}' ao seu PATH no ~/.bashrc ou ~/.zshrc."
fi

log "Validando scripts Python em modo dry-run..."
python3 scripts/postar-telegram.py --dry-run --limit 1 >/dev/null
python3 scripts/preparar-social.py --dry-run --limit 1 >/dev/null

log "Ambiente pronto."