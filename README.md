# Lagoa BI — Inteligência Comercial SR

Aplicação de leitura autenticada do Google Sheets, com cache de 30 segundos. Configure no Render SHEET_ID, SHEET_TAB, BI_USER, BI_PASSWORD (mínimo 12 caracteres), GOOGLE_SERVICE_ACCOUNT_JSON. Compartilhe a planilha apenas como leitor com o client_email da conta de serviço. Não versionar dados ou credenciais. O serviço não exibe dados sem autenticação. /health verifica o servidor, não a conexão com a planilha.
