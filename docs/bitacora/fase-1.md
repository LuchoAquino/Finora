# Bitácora · Fase 1: el núcleo

> Escribo "lidl 14.60 n26" en Telegram, el bot me pregunta la categoría y lo guarda. Mi historial de Notion ya está en la base.

## 1. El recorrido de un mensaje

```
"lidl 14.60 n26"
      ▼
① quick_parse (parsing.py) ── ¿lo entendió seguro? ──no──▶ ② llm.extract: Groq → si falla, Gemini
      │ sí: sin IA, al instante                                 responde un JSON con esquema fijo
      └──────────────────────┬──────────────────────────────────┘
                             ▼
              ③ un borrador (Draft) por movimiento
                             ▼
              ④ ⭐ categorize.py: mi historial → parecido → lo que dijo la IA
                             ▼
              ⑤ tarjeta con botones de categoría
                             ▼
              ⑥ un toque → `transactions` → "✅ Guardado"
```

## 2. Decisiones

| Decisión | Por qué |
|---|---|
| **Camino rápido sin IA** | La cuota diaria es corta. Ante la duda no adivina: pasa el mensaje a la IA |
| **Salida estructurada** | El modelo tiene que responder un JSON con el esquema exacto, o se rechaza |
| **Listas cerradas** | Solo puede elegir mis medios de pago y categorías; si inventa uno, se descarta |
| **La ⭐ sale primero de mi historial** | Es gratis y ya sé que acierta el 82 % |
| **Alembic** | El esquema tiene historial: en producción se aplican solo los cambios nuevos |
| **`repository.py` tiene todas las consultas** | El bot no escribe SQL: si cambia el esquema, se toca un archivo |
| **`ALLOWED_USER_IDS`** | Sin esa lista, cualquiera que encuentre el bot gastaría mi cuota |

**Transferencias.** "pasé 10 de bnp a n26" crea dos filas (−10 y +10) con el mismo `transfer_id`. `/deshacer` borra las dos.

**Moneda.** Sale del medio de pago (N26 → EUR). Si cambio el medio, cambia la moneda, salvo que yo la haya escrito.

**Comisiones del banco.** Van en "Bank fees" y cuentan como gasto: es dinero que sale de verdad, y así las cuentas cuadran con el banco.

## 3. Un error que enseñó algo

La columna `date` tapaba al tipo `date` de Python dentro de la clase, y Alembic generó una columna obligatoria que debía ser opcional. **Siempre hay que leer la migración autogenerada antes de aplicarla.**
