/**
 * =============================================================================
 * Gerador e Configurador da Planilha "Achadinhos Flash - Garimpo" (v2)
 *
 * O QUE FAZ:
 *   1. Cria ou atualiza a planilha (funciona tanto via Extensões > Apps Script
 *      quanto como projeto standalone no script.google.com).
 *   2. Configura a aba "taxonomia" com as lojas e categorias exatas aceitas
 *      pelo scripts/importar-garimpo.py.
 *   3. Configura a aba "garimpo" com o cabeçalho exato, listas suspensas
 *      (Data Validation), formatação segura para exportação CSV, linha de
 *      exemplo e alertas visuais (Formatação Condicional) para:
 *        - preco_de menor ou igual a preco_por
 *        - link_afiliado sem http:// ou https://
 *        - produto_id duplicado na própria planilha
 *   4. Preserva ofertas já cadastradas caso você rode o setup novamente.
 *   5. Adiciona o menu "⚡ Achadinhos Flash" na barra do Google Planilhas.
 *
 * COMO USAR:
 *   1. Abra uma planilha no Google Planilhas > Extensões > Apps Script.
 *   2. Cole este código inteiro, salve e clique em "Executar" na função
 *      `configurarPlanilhaGarimpo`.
 *   3. Autorize as permissões solicitadas na primeira execução.
 *   4. Preencha a aba "garimpo" e exporte via:
 *      Arquivo > Fazer download > Valores separados por vírgula (.csv)
 *      salve em: data/garimpo.csv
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
    "Celulares e Eletrônicos",
    "Informática e Gamer",
    "Ferramentas e Automotivo",
    "Beleza e Cuidados Pessoais",
    "Moda e Vestuário",
    "Esporte e Saúde",
    "Papelaria e Livros",
    "Mercado e Alimentos",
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

  // Suporta execução standalone fora de uma planilha aberta
  if (!ss) {
    ss = SpreadsheetApp.create("Achadinhos Flash - Garimpo");
    createdNewFile = true;
  }

  ss.setSpreadsheetLocale("pt_BR");

  const taxSheet = setupTaxonomiaSheet_(ss);
  const garimpoSheet = setupGarimpoSheet_(ss, taxSheet);

  // Remove a aba padrão "Página1" / "Sheet1" se estiver vazia e houver outras abas
  removeDefaultEmptySheet_(ss);
  ss.setActiveSheet(garimpoSheet);

  if (createdNewFile) {
    Logger.log("Planilha criada com sucesso! URL: " + ss.getUrl());
  } else {
    SpreadsheetApp.getUi().alert(
      "Planilha 'Achadinhos Flash' configurada com sucesso!\n\n" +
      "Abas prontas: 'garimpo' e 'taxonomia'.\n" +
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

  sheet.getRange("A1:B1").setValues([["lojas_validas", "categorias_validas"]]);
  sheet.getRange("A1:B1")
    .setFontWeight("bold")
    .setBackground("#1f2937")
    .setFontColor("#ffffff");

  const lojasMatrix = CONFIG.LOJAS.map((item) => [item]);
  const catMatrix = CONFIG.CATEGORIAS.map((item) => [item]);

  sheet.getRange(2, 1, lojasMatrix.length, 1).setValues(lojasMatrix);
  sheet.getRange(2, 2, catMatrix.length, 1).setValues(catMatrix);

  sheet.setFrozenRows(1);
  sheet.autoResizeColumns(1, 2);
  return sheet;
}

function setupGarimpoSheet_(ss, taxSheet) {
  let sheet = ss.getSheetByName(CONFIG.SHEET_GARIMPO);
  const isNew = !sheet;
  if (!sheet) {
    sheet = ss.insertSheet(CONFIG.SHEET_GARIMPO, 0);
  }

  // Cabeçalho sempre sincronizado sem apagar linhas já cadastradas
  const headerRange = sheet.getRange(1, 1, 1, CONFIG.HEADERS.length);
  headerRange.setValues([CONFIG.HEADERS]);
  headerRange
    .setFontWeight("bold")
    .setBackground("#111827")
    .setFontColor("#ffffff")
    .setHorizontalAlignment("center");

  // Garante linhas suficientes para o lote
  if (sheet.getMaxRows() < CONFIG.MAX_ROWS) {
    sheet.insertRowsAfter(sheet.getMaxRows(), CONFIG.MAX_ROWS - sheet.getMaxRows());
  }

  const lastRow = CONFIG.MAX_ROWS;

  // Formatação de tipos para evitar corrupção na exportação CSV
  sheet.getRange(2, 1, lastRow - 1, 4).setNumberFormat("@");      // titulo, loja, categoria, tags
  sheet.getRange(2, 5, lastRow - 1, 2).setNumberFormat('"R$" #,##0.00'); // preco_de, preco_por
  sheet.getRange(2, 7, lastRow - 1, 4).setNumberFormat("@");      // cupom, link, produto_id, imagem

  // Validação suspensa (taxonomia fechada)
  const lojaRange = taxSheet.getRange(2, 1, CONFIG.LOJAS.length, 1);
  const catRange = taxSheet.getRange(2, 2, CONFIG.CATEGORIAS.length, 1);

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

  sheet.getRange(2, 2, lastRow - 1, 1).setDataValidation(ruleLoja);
  sheet.getRange(2, 3, lastRow - 1, 1).setDataValidation(ruleCat);

  // Regras de formatação condicional para detectar erros antes de exportar
  applyConditionalFormatting_(sheet, lastRow);

  // Congela cabeçalho e ajusta larguras
  sheet.setFrozenRows(1);
  const widths = [360, 140, 210, 180, 110, 110, 110, 260, 130, 260];
  widths.forEach((w, idx) => sheet.setColumnWidth(idx + 1, w));

  // Se for aba recém-criada e vazia, insere 2 linhas de exemplo
  if (isNew && sheet.getLastRow() <= 1) {
    populateSampleRows_(sheet);
  }

  return sheet;
}

function applyConditionalFormatting_(sheet, lastRow) {
  const rules = [];

  // 1. Alerta vermelho se preco_de (E) estiver preenchido e for <= preco_por (F)
  const precoRange = sheet.getRange(2, 5, lastRow - 1, 2);
  rules.push(
    SpreadsheetApp.newConditionalFormatRule()
      .whenFormulaSatisfied('=AND(ISNUMBER($E2); ISNUMBER($F2); $E2<=$F2)')
      .setBackground("#fee2e2")
      .setFontColor("#991b1b")
      .setRanges([precoRange])
      .build()
  );

  // 2. Alerta vermelho se link_afiliado (H) estiver preenchido e não começar com http(s)://
  const linkRange = sheet.getRange(2, 8, lastRow - 1, 1);
  rules.push(
    SpreadsheetApp.newConditionalFormatRule()
      .whenFormulaSatisfied('=AND(LEN(TRIM($H2))>0; NOT(REGEXMATCH(TRIM($H2); "^https?://")))')
      .setBackground("#fee2e2")
      .setFontColor("#991b1b")
      .setRanges([linkRange])
      .build()
  );

  // 3. Alerta amarelo se produto_id (I) estiver duplicado na planilha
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
      "fone-sem-fio, tws, bluetooth",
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
      "cozinha, silicone, kit",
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
      "fone-sem-fio, tws, bluetooth",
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