# Lagoa BI — Inteligência Comercial SR

Leitura em modo somente leitura do Google Sheets. O modo padrão usa conta de serviço; SOURCE_MODE=link_csv utiliza exportação CSV somente quando a planilha já permite acesso por link. Nunca altere compartilhamento para viabilizar esse modo sem autorização. Configure SHEET_ID, SHEET_TAB, SHEET_GID, BI_USER, BI_PASSWORD e, se necessário, GOOGLE_SERVICE_ACCOUNT_JSON no ambiente privado do Render. Dados e segredos não são versionados. O BI não apresenta dados sem autenticação.
