# Radar de Licitações

Robô que lê todo dia os editais abertos no PNCP (pncp.gov.br), separa com IA (Google Gemini) os que servem para cada cliente e manda um resumo por e-mail.

- `radar.py`: o robô. Roda todo dia às 06:00 (Brasília) pelo GitHub Actions (`.github/workflows/radar.yml`).
- `docs/index.html`: página de venda e cadastro (GitHub Pages).
- `google/Codigo.gs`: Apps Script da planilha Google que guarda os cadastros e envia os e-mails.
- `clientes.json`: cliente de exemplo para rodar localmente sem a planilha.

Segredos do repositório (Settings > Secrets and variables > Actions): `GEMINI_API_KEY`, `APPS_SCRIPT_URL`, `RADAR_TOKEN`.

Rodar local: `pip install -r requirements.txt` e `python radar.py --dias 7 --sem-ia`.
