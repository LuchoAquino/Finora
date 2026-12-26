# Finora: plan

> Proyecto 1 de mi portafolio Data/IA. Qué se decidió, cómo está armado y qué falta. El detalle de cada fase, con el porqué, está en la [bitácora](bitacora/).

## 1. Qué es

Un bot de Telegram que reemplaza un registro de gastos hecho a mano en Notion. Le mando un gasto por **texto, audio, foto o el PDF del banco**. El bot lo lee, **me pregunta la categoría y si es un posible duplicado**, y lo guarda en Postgres y en mi Google Sheet, donde están las estadísticas.

**Regla del proyecto:** todo gratis, sin tarjeta.

## 2. Decisiones

| Tema | Decisión |
|---|---|
| Categoría | **Siempre se pregunta.** El bot sugiere una (⭐) según mi historial y yo elijo con un toque |
| Duplicados | **Siempre se pregunta.** El bot nunca fusiona ni borra solo |
| PDFs del banco | Sirven sobre todo para **verificar** lo que ya anoté; importar lo que falta es opcional |
| IA | Solo donde hace falta: fotos, audio y texto libre. Los PDFs y los mensajes simples se leen con reglas |
| Modelos | **Groq** (texto, visión y audio) con **Gemini** de respaldo, los dos gratis |
| Fuente de verdad | **Postgres**. El Google Sheet es una vista que se puede rehacer |
| Producción | **Render** (el bot) + **Neon** (la base). Se despliega solo con cada push si el CI pasa |
| Privacidad | Fotos, audios y PDFs no se guardan: solo su huella SHA-256 |

## 3. Arquitectura

```
Telegram ──POST /telegram──▶ Render (Docker, 1 servidor)
                               ├─ leer ──────▶ texto: reglas → IA · audio: Whisper → texto
                               │               foto: IA con visión · PDF: lector por banco
                               ├─ sugerir ───▶ categoría ⭐ (historial → IA) y medio de pago
                               ├─ preguntar ─▶ botones: categoría, medio, ¿duplicado?
                               ├──▶ Neon (Postgres): movimientos y borradores
                               └──▶ Google Sheets: vista y estadísticas

GitHub ──push a main──▶ Actions (estilo, tests, imagen) ──en verde──▶ Render despliega
```

## 4. Datos

```
users ─┬─< payment_methods
       ├─< categories
       └─< transactions >── payment_methods, categories
```

Una fila por movimiento, con el monto **con signo** (negativo = gasto). Las columnas que no son obvias:

| Columna | Para qué |
|---|---|
| `raw_description` | El texto original del banco o de la boleta. En `description` va el nombre limpio |
| `transfer_id` | Une las dos patas de una transferencia entre mis cuentas |
| `statement_date` | La fecha de cierre de la tarjeta de crédito, calculada |
| `file_hash` | La huella del archivo de origen, para reconocer uno repetido |
| `categories.is_transfer` | Movimientos entre mis cuentas: no cuentan como gasto |

Hay dos tablas de trabajo que no son finanzas: `pending` (borradores que esperan un toque, 24 h) y `processed_updates` (mensajes ya atendidos).

**Posible duplicado** = mismo monto y moneda, fecha a ±3 días, y mismo medio de pago o uno de los dos vacío.

## 5. Fases

| # | Fase | Estado |
|---|---|---|
| 0 | [Preparación](bitacora/fase-0.md): servicios, historial de Notion, primeras medidas | ✅ |
| 1 | [Núcleo](bitacora/fase-1.md): base de datos, texto → movimiento, categoría con ⭐ | ✅ |
| 2 | [Audio y fotos](bitacora/fase-2.md) | ✅ |
| 3 + 4 | [Estados de cuenta y duplicados](bitacora/fase-3.md) | ✅ |
| 5 | [Google Sheets](bitacora/fase-5.md) | ✅ |
| 6 | [Producción](bitacora/fase-6.md): Docker, CI, Render + Neon | 🔧 falta desplegar |
| 6b | **Abrirlo a otros:** límites diarios por persona, `/demo` con datos ficticios, `/borrar` y `/privacidad` | ⏳ |
| 7 | **Evaluación:** aciertos de categoría y de lectura con más muestras, y métricas en el README | ⏳ |

**Límites previstos para 6b** (el dueño no tiene): por persona y día, 15 mensajes, de ellos 5 con IA, 2 fotos y 1 PDF. Entre todos, 20 mensajes con IA y 5 fotos al día, y 10 usuarios como máximo. Hasta entonces, el bot solo responde a los ids de `ALLOWED_USER_IDS`.

## 6. Fuera de la v1

Preguntas en lenguaje natural, productos de cada boleta, editar en el Sheet y que vuelva a la base, deudas y préstamos, y WhatsApp.
