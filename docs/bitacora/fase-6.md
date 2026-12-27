# Bitácora · Fase 6: producción

> El bot vive en Render y los datos en Neon, sin mi PC y sin pagar nada. Desplegado en diciembre de 2026 ([guía](../despliegue.md)).

## 1. Dónde vive

Empecé con Google Cloud Run y lo descarté al configurarlo: aunque el uso entraba en la capa gratis, pedía un **prepago de 30 €**. **Render** da un servidor de 512 MB sin costo y despliega desde GitHub, así que además sobraron todos los scripts de despliegue.

| Pieza | Servicio | Por qué |
|---|---|---|
| Bot | **Render** Free | Lee el `Dockerfile` del repo; despliega solo cuando el CI pasa |
| Base | **Neon** Free | Postgres de verdad. El gratis de Render se borra a los 30 días |
| CI | **GitHub Actions** | Gratis en repos públicos |

## 2. De preguntar a que me avisen

En mi PC, el bot le pregunta a Telegram en bucle si hay mensajes (*polling*). En producción es al revés: Telegram llama a `POST /telegram` (*webhook*). Eso trae tres problemas nuevos:

| Problema | Solución |
|---|---|
| Render **apaga** el servidor tras 15 min sin uso y la memoria se pierde | Los borradores viven en Postgres (tabla `pending`, 24 h) |
| Mientras despierta, Telegram puede **reenviar** el mismo mensaje | `processed_updates` recuerda los ya atendidos |
| Cualquiera podría mandar mensajes falsos a esa URL | Cada llamada debe traer un secreto; si no, **401** |

- **El secreto se calcula a partir del token del bot**: una clave menos que configurar.
- **El bot se conecta solo:** Render le dice su URL pública y él la registra en Telegram al arrancar.
- **`make bot` no apaga producción:** si el bot está desplegado, se niega y explica qué hacer.
- **No arranca abierto:** mientras no haya límites por persona, exige `ALLOWED_USER_IDS`.

**Los borradores van firmados.** Se guardan con `pickle`, que puede ejecutar código al leerse. Por eso llevan una firma HMAC: solo se abre lo que escribió el propio bot.

## 3. Un bot más liviano

Al arrancar usaba **475 MB**, casi todo el servidor gratis. La mitad era LiteLLM, una librería para hablar con 100 proveedores de IA, y yo uso dos. Como Groq y Gemini aceptan el mismo formato, la reemplacé por ~110 líneas (`llm_client.py`): **232 MB**.

## 4. Docker

- Dos etapas: una instala, y la final lleva solo Python y las dependencias, con un usuario sin privilegios.
- `.dockerignore` es una lista de **permitidos**: se ignora todo salvo el código. Con una lista de prohibidos, un PDF nuevo se colaría por olvido.
- Sin el "layout con IA" de pymupdf: ~150 MB que Finora no usa.

📏 Con la misma CPU que da Render (0,1), la imagen tarda **~40 s** en estar lista y usa ~200 MB. Por eso la guía incluye un ping opcional que la mantiene despierta.

## 5. CI

En cada push a `main` y en cada PR: estilo, migraciones desde cero, tests con un Postgres de verdad, y que la imagen arranque y rechace llamadas sin secreto. No usa ninguna clave. Los tests que leen mis PDFs reales se saltan, porque esos archivos no están en el repo.

## 6. Pasar los datos

`make prod-setup` crea las tablas en Neon y copia mis datos en **una sola transacción**: compara filas y sumas antes de confirmar, y no hace nada si ya hay datos.

🐛 La primera copia real falló aunque los datos eran iguales: yo comparaba las sumas en el orden que daba cada base, y Neon ordena el texto distinto que mi Postgres. Ahora se ordenan en Python antes de comparar.

Las migraciones se corren desde mi PC (`make prod-migrate`) y no al arrancar el servidor: con tan poca CPU, cada arranque sería más lento.
