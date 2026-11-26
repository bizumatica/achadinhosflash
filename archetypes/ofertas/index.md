{{- $slug := .Name -}}
{{- if eq $slug "index" -}}
  {{- $slug = path.Base (path.Dir .File.Path) -}}
{{- end -}}
{{- $tituloLimpo := replace $slug "-" " " | title -}}
{{- $agoraISO := now.Format "2006-01-02T15:04:05-07:00" -}}
---
# ==============================================================================
# MANUAL DE PREENCHIMENTO RÁPIDO — ACHADINHOS FLASH (LEAF BUNDLE)
# ==============================================================================
# PASSO 1 — COMO CRIAR UMA NOVA OFERTA NO TERMINAL:
#   hugo new --kind ofertas ofertas/nome-curto-do-produto
#
# PASSO 2 — IMAGEM DE CAPA (OBRIGATÓRIO):
#   Salve a foto limpa do produto na mesma pasta do index.md como:
#   -> feature.webp (1:1 ou 4:3, fundo limpo, < 200KB, sem marcas d'água/preços)
#
# PASSO 3 — CRITÉRIO EDITORIAL "VERIFICADO":
#   Antes de publicar ou revalidar uma oferta, confira na loja oficial:
#   1. Estoque ativo; 2. Preço final no carrinho; 3. Validade do cupom.
#   Atualize 'preco_verificado_em' e 'lastmod' com o horário exato da checagem.
# ==============================================================================

title: "{{ $tituloLimpo }}"
date: {{ $agoraISO }}
lastmod: {{ $agoraISO }}
draft: true

# Resumo único para SEO e redes sociais (120 a 155 caracteres)
description: "Oferta verificada: confira os detalhes, condições de pagamento e o link oficial para {{ $tituloLimpo }}."

# Categorias: "Casa e Cozinha", "Eletrônicos", "Informática", "Beleza e Saúde", "Ferramentas", "Moda", "Geral"
categories: ["Geral"]

# Lojas: "Amazon", "Mercado Livre", "Shopee", "AliExpress", "Magalu", "Awin"
stores: ["Amazon"]

# Tags em minúsculas (sem vírgula sobrando)
tags: ["garimpo", "achadinhos"]

# ==============================================================================
# DADOS DA FICHA DE OFERTA (LIDOS PELO SHORTCODE {{< ficha-oferta >}})
# ==============================================================================
preco_de: ""
preco_por: "R$ 0,00"
cupom: ""

# Data e hora exatas da última checagem manual do preço (Formato ISO 8601)
preco_verificado_em: "{{ $agoraISO }}"

# URL completa gerada no painel oficial de afiliados
link_afiliado: "https://"
---

{{< lead >}}
Resumo editorial em 1 ou 2 frases diretas: destaque o principal benefício deste produto e por que o valor atual representa uma boa oportunidade frente à média de mercado.
{{< /lead >}}

{{< ficha-oferta >}}

### Por que vale o garimpo?

- **Custo-benefício:** Explique em 1 linha o diferencial técnico ou de preço frente aos concorrentes diretos.
- **Condições de compra:** Informe se há frete grátis, entrega rápida (Prime / Full / Envio Nacional) ou parcelamento sem juros.
- **Ponto de atenção:** Registre qualquer detalhe crítico antes da compra (voltagem 110V/220V, dimensões, compatibilidade ou variação de cor/tamanho).

### Como aproveitar esta oferta

1. Clique no botão **Conferir Oferta** acima para acessar a página oficial do produto na loja parceira.
2. Caso exista um cupom exibido na ficha acima, copie o código e aplique-o no carrinho antes de concluir o pedido.
3. Finalize a compra diretamente no ambiente seguro do varejista.

> *Aviso de transparência: Os preços e a disponibilidade dos produtos são checados manualmente na data e hora indicadas na ficha e podem sofrer alterações sem aviso prévio pela loja parceira.*