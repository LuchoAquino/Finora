# Finora

Bot de Telegram para mis finanzas personales. Le mandas tus gastos por **texto, audio, foto de una boleta o el PDF del estado de cuenta**. Extrae los movimientos, te pregunta la categoría y si es un posible duplicado, y los guarda en Postgres y en tu Google Sheets.

> 🚧 En construcción: fase 5 (Google Sheets). Ya funcionan texto, notas de voz, fotos, PDFs de estados de cuenta (verificación y duplicados). Plan: [docs/plans/2026-12-finora-v1.md](docs/plans/2026-12-finora-v1.md) · Bitácora: [docs/bitacora/](docs/bitacora/)

## Desarrollo

```bash
cp .env.example .env   # y rellena tus claves (ver docs/bitacora/fase-0.md)
make install
make up                # Postgres local en Docker
make migrate           # crea las tablas
make check             # comprueba Telegram, Groq, Gemini, Sheets y Postgres
make import-notion     # importa tu historial de Notion (opcional)
make bot               # arranca el bot en tu PC
make test
```

`make help` lista todos los comandos.
