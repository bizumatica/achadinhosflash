#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# ACHADINHOS FLASH — APLICAÇÃO DRY/WCAG NA PÁGINA DE OFERTA + SERVIDOR LOCAL
# Uso: ./scripts/apply-and-serve.sh [--build-only]
# ==============================================================================

BUILD_ONLY=false
if [[ "${1:-}" == "--build-only" ]]; then
  BUILD_ONLY=true
fi

log_info() {
  printf '[INFO] %s\n' "$1"
}

log_warn() {
  printf '[AVISO] %s\n' "$1" >&2
}

log_err() {
  printf '[ERRO] %s\n' "$1" >&2
}

if ! command -v hugo >/dev/null 2>&1; then
  log_err "Binário 'hugo' não encontrado no PATH."
  exit 1
fi

if [[ ! -f "config/_default/hugo.toml" && ! -f "hugo.toml" && ! -f "hugo.yaml" ]]; then
  log_err "Execute este script na raiz do projeto Hugo."
  exit 1
fi

mkdir -p assets/css layouts/shortcodes layouts/partials/ofertas

# 1. Garante partial DRY de extração caso ainda não exista
if [[ ! -s "layouts/partials/ofertas/extract.html" ]]; then
  cat <<'EOF' > layouts/partials/ofertas/extract.html
{{- $loja := "" -}}
{{- with .Params.stores -}}
  {{- if reflect.IsSlice . -}}
    {{- if gt (len .) 0 -}}{{- $loja = index . 0 | printf "%v" | plainify | strings.TrimSpace -}}{{- end -}}
  {{- else -}}
    {{- $loja = printf "%v" . | plainify | strings.TrimSpace -}}
  {{- end -}}
{{- else -}}
  {{- with .Params.loja -}}
    {{- $loja = printf "%v" . | plainify | strings.TrimSpace -}}
  {{- end -}}
{{- end -}}

{{- $precoDe := "" -}}
{{- with .Params.preco_de -}}
  {{- $val := printf "%v" . | plainify | strings.TrimSpace -}}
  {{- if and (ne $val "") (ne $val "R$ 0,00") (ne $val "0,00") -}}
    {{- $precoDe = $val -}}
  {{- end -}}
{{- end -}}

{{- $precoPor := "" -}}
{{- with .Params.preco_por -}}
  {{- $val := printf "%v" . | plainify | strings.TrimSpace -}}
  {{- if and (ne $val "") (ne $val "R$ 0,00") (ne $val "0,00") -}}
    {{- $precoPor = $val -}}
  {{- end -}}
{{- end -}}

{{- $cupom := "" -}}
{{- with .Params.cupom -}}
  {{- $val := printf "%v" . | plainify | strings.TrimSpace -}}
  {{- if ne $val "" -}}
    {{- $cupom = $val -}}
  {{- end -}}
{{- end -}}

{{- $linkAfiliado := "" -}}
{{- with .Params.link_afiliado -}}
  {{- $val := printf "%v" . | plainify | strings.TrimSpace -}}
  {{- if and (or (hasPrefix $val "https://") (hasPrefix $val "http://")) (ne $val "https://") (ne $val "http://") -}}
    {{- $linkAfiliado = $val -}}
  {{- end -}}
{{- end -}}

{{- $thumb := .Resources.GetMatch "feature*" -}}
{{- if not $thumb -}}
  {{- $thumb = .Resources.GetMatch "{*cover*,*thumbnail*}" -}}
{{- end -}}

{{- return (dict
  "title" (.Title | plainify)
  "url" .RelPermalink
  "date" .Date
  "lastmod" .Lastmod
  "loja" $loja
  "precoDe" $precoDe
  "precoPor" $precoPor
  "cupom" $cupom
  "linkAfiliado" $linkAfiliado
  "thumb" $thumb
) -}}
EOF
fi

# 2. Atualiza shortcode ficha-oferta.html (DRY + WCAG)
cat <<'EOF' > layouts/shortcodes/ficha-oferta.html
{{- $page := .Page -}}
{{- $data := partial "ofertas/extract.html" $page -}}

{{- $verificadoTime := $data.lastmod -}}
{{- with $page.Params.preco_verificado_em -}}
  {{- $raw := printf "%v" . | strings.TrimSpace -}}
  {{- if ne $raw "" -}}
    {{- with try (time.AsTime $raw) -}}
      {{- if not .Err -}}
        {{- $verificadoTime = .Value -}}
      {{- end -}}
    {{- end -}}
  {{- end -}}
{{- end -}}
{{- $verificadoFormatado := $verificadoTime.Format "02/01/2006 às 15h04" -}}
{{- $verificadoISO := $verificadoTime.Format "2006-01-02T15:04:05-07:00" -}}

<section aria-label="Ficha da oferta" class="af-ficha">
  {{- with $data.thumb -}}
    {{- with try (.Fill "320x320 Center webp q80") -}}
      {{- if not .Err -}}
        <img
          src="{{ .Value.RelPermalink }}"
          alt="{{ $data.title }}"
          data-pagefind-meta="image[src], image_alt[alt]"
          hidden
          aria-hidden="true"
        >
      {{- end -}}
    {{- end -}}
  {{- end -}}

  {{- range $page.Params.categories -}}
    <span data-pagefind-filter="Categoria:{{ . | plainify }}" hidden aria-hidden="true">{{ . | plainify }}</span>
  {{- end -}}

  <div class="af-ficha__header">
    <div class="af-ficha__meta">
      <span class="af-ficha__badge">⚡ Preço Verificado</span>
      <time datetime="{{ $verificadoISO }}" class="af-ficha__time">
        em <strong>{{ $verificadoFormatado }}</strong> (horário de Brasília)
      </time>
    </div>

    {{- with $data.loja -}}
      <span data-pagefind-filter="Loja:{{ . }}" class="af-ficha__store">
        Loja: {{ . }}
      </span>
    {{- end -}}
  </div>

  <div class="af-ficha__pricing">
    {{- if and (ne $data.precoDe "") (ne $data.precoDe $data.precoPor) -}}
      <p class="af-ficha__price-old">
        <span class="af-sr-only">Preço anterior: </span>
        De: <del>{{ $data.precoDe }}</del>
      </p>
    {{- end -}}

    {{- if ne $data.precoPor "" -}}
      <p data-pagefind-meta="preco:{{ $data.precoPor }}" class="af-ficha__price-now">
        <span class="af-sr-only">Preço atual: </span>
        Por: {{ $data.precoPor }}
      </p>
    {{- else -}}
      <p class="af-ficha__notice">
        Confira o preço atualizado diretamente na loja parceira.
      </p>
    {{- end -}}
  </div>

  {{- with $data.cupom -}}
    <div class="af-ficha__coupon">
      <span class="af-ficha__coupon-label">🎟️ Use o cupom:</span>
      <code class="af-ficha__coupon-code">{{ . }}</code>
    </div>
  {{- end -}}

  {{- with $data.linkAfiliado -}}
    {{- $ctaLabel := printf "Conferir Oferta" -}}
    {{- if ne $data.loja "" -}}
      {{- $ctaLabel = printf "Conferir Oferta (%s)" $data.loja -}}
    {{- end -}}
    {{- $ctaAria := printf "%s para %s (abre em nova aba)" $ctaLabel $data.title -}}
    <div class="af-ficha__cta-wrap">
      <a
        href="{{ . | safeURL }}"
        target="_blank"
        rel="nofollow sponsored noopener noreferrer"
        class="af-ficha__cta"
        aria-label="{{ $ctaAria }}"
      >
        <span aria-hidden="true">🛒</span>
        <span>{{ $ctaLabel }}</span>
        <span aria-hidden="true">↗</span>
      </a>
    </div>
  {{- else -}}
    <p class="af-ficha__notice">
      Link oficial da oferta em atualização.
    </p>
  {{- end -}}

  <div data-pagefind-ignore="all" class="af-ficha__disclaimer">
    <p>• Preço e estoque sujeitos a alteração sem aviso prévio pela loja parceira.</p>
    <p>
      • <strong>Link de afiliado:</strong> podemos receber comissão sem custo adicional para você.
      <a href="{{ "/termos/" | relURL }}" class="af-ficha__inline-link">Saiba como verificamos</a>.
    </p>
  </div>
</section>
EOF

# 3. Acrescenta/atualiza estilos DRY/WCAG da ficha e da capa da oferta em assets/css/custom.css
touch assets/css/custom.css
if ! grep -q "ACHADINHOS FLASH — FICHA DA OFERTA" assets/css/custom.css; then
  cat <<'EOF' >> assets/css/custom.css

/* ==========================================================================
   ACHADINHOS FLASH — FICHA DA OFERTA & CAPA (DRY + WCAG 2.1 AA/AAA)
   ========================================================================== */

/* Contenção limpa da imagem hero em postagens de oferta */
.single_hero_begins img,
article .hero img {
  max-height: 24rem;
  width: 100%;
  object-fit: contain;
  background-color: var(--af-surface-media, #f1f5f9);
  border-radius: 0.75rem;
}

.af-ficha {
  margin: 1.5rem 0;
  padding: 1.25rem;
  border-radius: 1rem;
  border: 1px solid var(--af-border, #cbd5e1);
  background-color: var(--af-surface, #ffffff);
  color: var(--af-text-primary, #0f172a);
}

.af-ficha__header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem 1rem;
  margin-bottom: 0.75rem;
}

.af-ficha__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
}

.af-ficha__badge {
  display: inline-flex;
  align-items: center;
  padding: 0.25rem 0.625rem;
  border-radius: 9999px;
  font-size: 0.75rem;
  font-weight: 700;
  background-color: var(--af-cta-bg, #0f172a);
  color: var(--af-cta-text, #ffffff);
}

.af-ficha__time {
  font-size: 0.8125rem;
  color: var(--af-text-muted, #475569);
}

.af-ficha__store {
  font-size: 0.75rem;
  font-weight: 700;
  letter-spacing: 0.05em;
  text-transform: uppercase;
  padding: 0.25rem 0.625rem;
  border-radius: 0.375rem;
  background-color: var(--af-surface-media, #f1f5f9);
  color: var(--af-text-primary, #0f172a);
  border: 1px solid var(--af-border-subtle, #e2e8f0);
}

.af-ficha__pricing {
  margin: 0.75rem 0;
}

.af-ficha__price-old {
  margin: 0 0 0.25rem 0;
  font-size: 0.875rem;
  color: var(--af-text-muted, #475569);
}

.af-ficha__price-now {
  margin: 0;
  font-size: 1.75rem;
  font-weight: 800;
  line-height: 1.2;
  color: var(--af-price, #0f172a);
}

.af-ficha__notice {
  margin: 0.75rem 0 0 0;
  font-size: 0.875rem;
  font-weight: 600;
  color: var(--af-text-muted, #475569);
}

.af-ficha__coupon {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  margin: 1rem 0;
  padding: 0.75rem 1rem;
  border-radius: 0.75rem;
  border: 2px dashed var(--af-border, #cbd5e1);
  background-color: var(--af-surface-media, #f1f5f9);
}

.af-ficha__coupon-label {
  font-size: 0.875rem;
  font-weight: 600;
  color: var(--af-text-primary, #0f172a);
}

.af-ficha__coupon-code {
  padding: 0.25rem 0.5rem;
  border-radius: 0.375rem;
  font-size: 0.9375rem;
  font-weight: 800;
  letter-spacing: 0.08em;
  background-color: var(--af-surface, #ffffff);
  color: var(--af-text-primary, #0f172a);
  border: 1px solid var(--af-border, #cbd5e1);
  user-select: all;
}

.af-ficha__cta-wrap {
  margin-top: 1rem;
}

.af-ficha__cta {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.5rem;
  min-height: 2.75rem; /* 44px — alvo tátil confortável WCAG 2.5.5 */
  padding: 0.625rem 1.25rem;
  border-radius: 0.625rem;
  background-color: var(--af-cta-bg, #0f172a);
  color: var(--af-cta-text, #ffffff);
  font-size: 0.9375rem;
  font-weight: 700;
  text-decoration: none;
  transition: background-color 150ms ease, transform 150ms ease;
}

.af-ficha__cta:hover {
  background-color: var(--af-cta-bg-hover, #1e293b);
  text-decoration: none;
}

.af-ficha a:focus-visible {
  outline: 2px solid var(--af-focus, #1d4ed8);
  outline-offset: 2px;
  border-radius: 0.375rem;
}

.af-ficha__disclaimer {
  margin-top: 1rem;
  font-size: 0.75rem;
  line-height: 1.5;
  color: var(--af-text-muted, #475569);
}

.af-ficha__disclaimer p {
  margin: 0.25rem 0 0 0;
}

.af-ficha__inline-link {
  color: var(--af-text-primary, #0f172a);
  font-weight: 600;
  text-decoration: underline;
  text-underline-offset: 3px;
}

@media (prefers-reduced-motion: reduce) {
  .af-ficha__cta {
    transition: none;
  }
}
EOF
else
  log_warn "Bloco DRY/WCAG da ficha já presente em assets/css/custom.css; mantendo sem duplicar."
fi

log_info "Rodando build de verificação..."
if ! hugo --gc --minify; then
  log_err "Falha durante o build do Hugo. Revise os templates e o front matter."
  exit 1
fi

if [[ "$BUILD_ONLY" == true ]]; then
  log_info "Build concluído com sucesso (--build-only)."
  exit 0
fi

log_info "Iniciando servidor local em http://localhost:1313 (Ctrl+C para encerrar)..."
exec hugo server --gc --disableFastRender --bind 127.0.0.1 --port 1313