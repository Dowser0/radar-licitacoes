// Radar de Licitações: guarda os cadastros nesta planilha e envia os alertas por e-mail.
// Cole este código em Extensões > Apps Script da planilha e implante como "App da Web".

const TOKEN = 'TROQUE_POR_UMA_SENHA'; // a versão real fica só com você, nunca no GitHub // senha que só o robô conhece
const ABA = 'Clientes';
const COLUNAS = ['data', 'empresa', 'nome', 'email', 'whatsapp', 'vende', 'ufs', 'minimo', 'ativo'];

function aba_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sh = ss.getSheetByName(ABA);
  if (!sh) {
    sh = ss.insertSheet(ABA);
    sh.appendRow(COLUNAS);
    sh.setFrozenRows(1);
  }
  return sh;
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

// Robô pede a lista de clientes ativos.
function doGet(e) {
  if (e.parameter.token !== TOKEN) return json_({ erro: 'acesso negado' });
  const linhas = aba_().getDataRange().getValues();
  const cab = linhas.shift();
  return json_(linhas
    .map(l => Object.fromEntries(cab.map((c, i) => [c, l[i]])))
    .filter(c => String(c.ativo).toUpperCase() === 'SIM'));
}

function doPost(e) {
  // Robô pede para enviar um alerta.
  if (e.parameter.acao === 'enviar') {
    if (e.parameter.token !== TOKEN) return json_({ erro: 'acesso negado' });
    const d = JSON.parse(e.postData.contents);
    MailApp.sendEmail({ to: d.para, subject: d.assunto, body: d.texto, name: 'Radar de Licitações' });
    return json_({ ok: true, restantes_hoje: MailApp.getRemainingDailyQuota() });
  }
  // Cadastro vindo do site.
  const p = e.parameter;
  const email = String(p.email || '').trim().slice(0, 200);
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) return json_({ erro: 'e-mail inválido' });
  const limpa = v => String(v || '').replace(/^[=+\-@]/, "'").slice(0, 1000);
  aba_().appendRow([new Date(), limpa(p.empresa), limpa(p.nome), email, limpa(p.whatsapp),
                    limpa(p.vende), limpa(p.ufs), limpa(p.minimo), 'SIM']);
  return json_({ ok: true });
}
