# Bitácora · Fase 2: audio y fotos

> Dicto un gasto, o mando la foto de una boleta o una captura del banco, y el bot propone los movimientos.

## 1. Tres entradas, un mismo camino

```
🎙 audio ──▶ Whisper ──▶ texto ─┐   (el bot muestra lo que entendió: 🎙 «…»)
✍️ texto ───────────────────────┴──▶ el camino de la fase 1
📷 foto ──▶ modelo con visión ──▶ boleta  → 1 movimiento: el total
                                   captura → 1 movimiento por fila
                                   otra    → nada
              ▼
   "Leí 7 movimientos · 💳 BCP Crédito (la imagen dice ****1234). ¿Es correcto?"
   [✅ Sí] [💳 Cambiar] [❌ Descartar]        ← un toque por foto, no uno por fila
              ▼
   las mismas tarjetas con ⭐ de siempre
```

## 2. La lección de la fase: el modelo transcribe, el código decide

La primera versión le pedía al modelo el total de la boleta, y fallaba de formas distintas: tomaba "Total Promotion" (lo ahorrado) como total, o leía "$" como soles porque la captura era de un banco peruano. **Cambiar el prompt movía el problema de lugar en vez de resolverlo.**

La solución fue repartir el trabajo:

- **El modelo copia** lo que ve, sin interpretar: el símbolo de moneda tal cual y todas las líneas de totales con su etiqueta.
- **El código decide** con reglas fijas y con tests: "$" siempre es USD; el total sale del comprobante de la tarjeta, después de "à payer" y después de "total", nunca de promociones, IVA ni vuelto.

Copiar es estable para un modelo de visión. Interpretar es donde se equivoca.

## 3. El medio de pago, de la pista más firme a la más débil

1. Lo que escribo en el comentario de la foto.
2. Los últimos 4 dígitos impresos (se registran con `/medio`).
3. "ESPÈCES" / "EFECTIVO" / "CASH".
4. Lo que dedujo la IA.

Las tres primeras son hechos y las resuelve el código. El bot siempre dice **por qué** eligió un medio.

## 4. Límites que aparecieron

| Límite | Qué hace el bot |
|---|---|
| Groq acepta ~2 fotos por minuto | Las procesa **de a una** y, si Groq pide esperar unos segundos, espera y reintenta |
| ~40–50 fotos al día | Al agotarse, pasa a Gemini |
| Whisper inventa frases con audio vacío | Siempre muestra lo que entendió antes de proponer nada |
| Una captura no trae el año | Se toma el más reciente que no quede en el futuro |

## 5. Medición

`make eval-photos` pasa mis fotos por el mismo código que el bot y las compara con respuestas anotadas a mano. En la última pasada completa (5 fotos, 16 movimientos) acertó **16 de 16** en fecha, monto, moneda y medio de pago. Son pocas fotos: medir con más queda para la fase 7.

## 6. Privacidad

La foto y el audio se descargan a memoria, se mandan a la IA y se descartan. Solo queda la **huella SHA-256** de la foto: no permite reconstruirla, pero sí reconocerla si llega otra vez.
