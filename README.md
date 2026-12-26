# Finora

[![CI](https://github.com/LuchoAquino/finora/actions/workflows/ci.yml/badge.svg)](https://github.com/LuchoAquino/finora/actions/workflows/ci.yml)

Bot de Telegram para finanzas personales. Le mandas un gasto por **texto, audio, foto de una boleta o el PDF del banco**. Extrae los movimientos, te pregunta la categoría y si es un posible duplicado, y los guarda en Postgres y en tu Google Sheet.

| Le mandas | Cómo lo lee |
|---|---|
| ✍️ `lidl 14.60 n26` | Reglas, sin IA. Si el mensaje es complejo, un modelo de texto |
| 🎙 Una nota de voz | Whisper, y después igual que el texto |
| 📷 Una boleta o una captura del banco | Un modelo con visión transcribe; el código decide el total, la moneda y el medio de pago |
| 📄 El estado de cuenta (BCP, N26, BNP Paribas, Revolut) | Un lector por banco, sin IA. Comprueba que los saldos cuadren y lo compara con lo que ya anotaste |

**Cómo está hecho:** Python 3.12, aiogram, SQLAlchemy + Alembic, Postgres, Groq y Gemini, Docker, GitHub Actions, Render y Neon. Todo en planes gratis.

## Probarlo en tu PC

```bash
cp .env.example .env   # y rellena tus claves
make install
make up                # Postgres en Docker
make migrate           # crea las tablas
make check             # comprueba Telegram, Groq, Gemini, Sheets y Postgres
make bot               # arranca el bot
make test
```

`make help` lista todos los comandos.

## Documentación

- [Plan](docs/plan.md): qué se decidió, cómo está armado y qué falta.
- [Bitácora](docs/bitacora/): qué se hizo en cada fase y por qué.
- [Despliegue](docs/despliegue.md): paso a paso en Render y Neon.
