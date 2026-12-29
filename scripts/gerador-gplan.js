/**
 * =============================================================================
 * Gerador e Configurador da Planilha "Achadinhos Flash - Garimpo" (v3)
 * =============================================================================
 */

const CONFIG = {
  SHEET_GARIMPO: "garimpo",
  SHEET_TAXONOMIA: "taxonomia",
  MAX_ROWS: 500,
  HEADERS: [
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
  ],
  LOJAS: [
    "Amazon",
    "Mercado Livre",
    "Shopee",
    "AliExpress",
    "Magalu",
    "Awin",
  ],
  CATEGORIAS: [
    "Casa e Cozinha",
    "Eletrodomésticos",
    "Celulares e Eletrônicos",
    "Informática e Gamer",
    "Ferramentas e Automotivo",
    "Beleza e Cuidados Pessoais",
    "Moda e Vestuário",
    "Esporte e Saúde",
    "Papelaria e Livros",
    "Mercado e Alimentos",
  ],
  TAGS: [
    // Produto
    "tenis",
    "smartphone",
    "air-fryer",
    "fone-bluetooth",
    "smartwatch",
    "ssd",
    "monitor",
    "cafeteira",
    "parafusadeira",
    "mochila",
    "ventilador",
    "geladeira",
    "frigobar",
    "firestick",
    "lanche",
    // Uso
    "corrida-e-treino",
    "estilo-casual",
    "dia-a-dia",
    "happy-hour",
    "home-office",
    "setup-gamer",
    "cozinha-pratica",
    "casa-inteligente",
    "conforto-termico",
    "volta-as-aulas",
    "papelaria",
    // Comercial
    "custo-beneficio",
    "frete-gratis",
    "cupom-ativo",
    "menor-preco-historico",
    "ate-50-reais",
    "ate-100-reais",
  ],
};

function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu("⚡ Achadinhos Flash")
    .addItem("Atualizar Taxonomia e Regras", "configurarPlanilhaGarimpo")
    .addItem("Inserir 2 Linhas de Exemplo", "inserirExemplos")
    .addItem("Limpar Ofertas (Manter Cabeçalho)", "limparOfertasConfirmado")
    .addToUi();
}

function configurarPlanilhaGarimpo() {
  let ss = SpreadsheetApp.getActiveSpreadsheet();
  let createdNewFile = false;

  if (!ss) {
    ss = SpreadsheetApp.create("Achadinhos Flash - Garimpo");
    createdNewFile = true;
  }

  ss.setSpreadsheetLocale("pt_BR");

  const taxSheet = setupTaxonomiaSheet_(ss);
  const garimpoSheet = setupGarimpoSheet_(ss, taxSheet);

  removeDefaultEmptySheet_(ss);
  ss.setActiveSheet(garimpoSheet);

  if (createdNewFile) {
    Logger.log("Planilha criada com sucesso! URL: " + ss.getUrl());
  } else {
    SpreadsheetApp.getUi().alert(
      "Planilha 'Achadinhos Flash' atualizada com sucesso!\n\n" +
      "Abas sincronizadas: 'garimpo' e 'taxonomia' (incluindo sugestões de tags).\n" +
      "Para exportar: Arquivo > Fazer download > Valores separados por vírgula (.csv)."
    );
  }
}

function setupTaxonomiaSheet_(ss) {
  let sheet = ss.getSheetByName(CONFIG.SHEET_TAXONOMIA);
  if (!sheet) {
    sheet = ss.insertSheet(CONFIG.SHEET_TAXONOMIA);
  }
  sheet.clearContents();
  sheet.clearFormats();

  sheet.getRange("A1:C1").setValues([["lojas_validas", "categorias_validas", "tags_sugeridas"]]);
  sheet.getRange("A1:C1")
    .setFontWeight("bold")
    .setBackground("#1f2937")
    .setFontColor("#ffffff");

  const lojasMatrix = CONFIG.LOJAS.map((item) => [item]);
  const catMatrix = CONFIG.CATEGORIAS.map((item) => [item]);
  const tagsMatrix = CONFIG.TAGS.map((item) => [item]);

  sheet.getRange(2, 1, lojasMatrix.length, 1).setValues(lojasMatrix);
  sheet.getRange(2, 2, catMatrix.length, 1).setValues(catMatrix);
  sheet.getRange(2, 3, tagsMatrix.length, 1).setValues(tagsMatrix);

  sheet.setFrozenRows(1);
  sheet.autoResizeColumns(1, 3);
  return sheet;
}

function setupGarimpoSheet_(ss, taxSheet) {
  let sheet = ss.getSheetByName(CONFIG.SHEET_GARIMPO);
  const isNew = !sheet;
  if (!sheet) {
    sheet = ss.insertSheet(CONFIG.SHEET_GARIMPO, 0);
  }

  const headerRange = sheet.getRange(1, 1, 1, CONFIG.HEADERS.length);
  headerRange.setValues([CONFIG.HEADERS]);
  headerRange
    .setFontWeight("bold")
    .setBackground("#111827")
    .setFontColor("#ffffff")
    .setHorizontalAlignment("center");

  if (sheet.getMaxRows() < CONFIG.MAX_ROWS) {
    sheet.insertRowsAfter(sheet.getMaxRows(), CONFIG.MAX_ROWS - sheet.getMaxRows());
  }

  const lastRow = CONFIG.MAX_ROWS;

  // Formatação de tipos para evitar corrupção na exportação CSV
  sheet.getRange(2, 1, lastRow - 1, 4).setNumberFormat("@");              // titulo, loja, categoria, tags
  sheet.getRange(2, 5, lastRow - 1, 2).setNumberFormat('"R$" #,##0.00'); // preco_de, preco_por
  sheet.getRange(2, 7, lastRow - 1, 4).setNumberFormat("@");              // cupom, link, produto_id, imagem

  // Validação suspensa fechada para Loja e Categoria
  const lojaRange = taxSheet.getRange(2, 1, CONFIG.LOJAS.length, 1);
  const catRange = taxSheet.getRange(2, 2, CONFIG.CATEGORIAS.length, 1);
  const tagsRange = taxSheet.getRange(2, 3, CONFIG.TAGS.length, 1);

  const ruleLoja = SpreadsheetApp.newDataValidation()
    .requireValueInRange(lojaRange, true)
    .setAllowInvalid(false)
    .setHelpText("Selecione uma loja válida da aba 'taxonomia'.")
    .build();

  const ruleCat = SpreadsheetApp.newDataValidation()
    .requireValueInRange(catRange, true)
    .setAllowInvalid(false)
    .setHelpText("Selecione uma categoria válida da aba 'taxonomia'.")
    .build();

  // Validação suspensa aberta para Tags (sugere da lista, mas permite digitar 2 a 4 tags ou novas)
  const ruleTags = SpreadsheetApp.newDataValidation()
    .requireValueInRange(tagsRange, true)
    .setAllowInvalid(true)
    .setHelpText("Escolha da lista ou digite 2 a 4 tags separadas por vírgula (ex: fone-bluetooth, dia-a-dia, custo-beneficio).")
    .build();

  sheet.getRange(2, 2, lastRow - 1, 1).setDataValidation(ruleLoja);
  sheet.getRange(2, 3, lastRow - 1, 1).setDataValidation(ruleCat);
  sheet.getRange(2, 4, lastRow - 1, 1).setDataValidation(ruleTags);

  applyConditionalFormatting_(sheet, lastRow);

  sheet.setFrozenRows(1);
  const widths = [360, 140, 210, 230, 110, 110, 110, 260, 130, 260];
  widths.forEach((w, idx) => sheet.setColumnWidth(idx + 1, w));

  if (isNew && sheet.getLastRow() <= 1) {
    populateSampleRows_(sheet);
  }

  return sheet;
}

function applyConditionalFormatting_(sheet, lastRow) {
  const rules = [];

  const precoRange = sheet.getRange(2, 5, lastRow - 1, 2);
  rules.push(
    SpreadsheetApp.newConditionalFormatRule()
      .whenFormulaSatisfied('=AND(ISNUMBER($E2); ISNUMBER($F2); $E2<=$F2)')
      .setBackground("#fee2e2")
      .setFontColor("#991b1b")
      .setRanges([precoRange])
      .build()
  );

  const linkRange = sheet.getRange(2, 8, lastRow - 1, 1);
  rules.push(
    SpreadsheetApp.newConditionalFormatRule()
      .whenFormulaSatisfied('=AND(LEN(TRIM($H2))>0; NOT(REGEXMATCH(TRIM($H2); "^https?://")))')
      .setBackground("#fee2e2")
      .setFontColor("#991b1b")
      .setRanges([linkRange])
      .build()
  );

  const idRange = sheet.getRange(2, 9, lastRow - 1, 1);
  rules.push(
    SpreadsheetApp.newConditionalFormatRule()
      .whenFormulaSatisfied('=AND(LEN(TRIM($I2))>0; COUNTIF($I$2:$I$500; $I2)>1)')
      .setBackground("#fef3c7")
      .setFontColor("#92400e")
      .setRanges([idRange])
      .build()
  );

  sheet.setConditionalFormatRules(rules);
}

function populateSampleRows_(sheet) {
  const samples = [
    [
      "Fone de Ouvido Sem Fio TWS Philips TAT1109BK/00 Bluetooth",
      "Amazon",
      "Celulares e Eletrônicos",
      "fone-bluetooth, dia-a-dia, custo-beneficio",
      199.90,
      129.90,
      "",
      "https://www.amazon.com.br/dp/B000000000?tag=seutag-20",
      "B000000000",
      "https://m.media-amazon.com/images/I/exemplo.jpg",
    ],
    [
      "Kit 12 Utensílios Cozinha Silicone Aristus Resistente 220°C",
      "Mercado Livre",
      "Casa e Cozinha",
      "cozinha-pratica, custo-beneficio, ate-50-reais",
      45.97,
      38.99,
      "",
      "https://mercadolivre.com.br/exemplo-oferta",
      "MLB123456789",
      "https://http2.mlstatic.com/D_exemplo.jpg",
    ],
  ];
  sheet.getRange(2, 1, samples.length, CONFIG.HEADERS.length).setValues(samples);
}

function inserirExemplos() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = ss.getSheetByName(CONFIG.SHEET_GARIMPO);
  if (!sheet) return;
  const nextRow = Math.max(2, sheet.getLastRow() + 1);
  const samples = [
    [
      "Fone de Ouvido Sem Fio TWS Philips TAT1109BK/00 Bluetooth",
      "Amazon",
      "Celulares e Eletrônicos",
      "fone-bluetooth, dia-a-dia, custo-beneficio",
      199.90,
      129.90,
      "",
      "https://www.amazon.com.br/dp/B000000000?tag=seutag-20",
      "B000000000",
      "https://m.media-amazon.com/images/I/exemplo.jpg",
    ],
  ];
  sheet.getRange(nextRow, 1, 1, CONFIG.HEADERS.length).setValues(samples);
}

function limparOfertasConfirmado() {
  const ui = SpreadsheetApp.getUi();
  const resp = ui.alert(
    "Confirmar limpeza",
    "Deseja apagar todas as linhas de ofertas da aba 'garimpo' (mantendo o cabeçalho)?",
    ui.ButtonSet.YES_NO
  );
  if (resp !== ui.Button.YES) return;

  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = ss.getSheetByName(CONFIG.SHEET_GARIMPO);
  if (sheet && sheet.getLastRow() > 1) {
    sheet.getRange(2, 1, sheet.getLastRow() - 1, CONFIG.HEADERS.length).clearContent();
  }
}

function removeDefaultEmptySheet_(ss) {
  const sheets = ss.getSheets();
  if (sheets.length <= 2) return;
  for (const s of sheets) {
    const name = s.getName();
    if ((name === "Página1" || name === "Sheet1") && s.getLastRow() === 0) {
      ss.deleteSheet(s);
    }
  }
}