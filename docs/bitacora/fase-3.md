# Bitácora · Fases 3 y 4: estados de cuenta y duplicados

> Mando el PDF del banco, el bot lo lee sin IA, comprueba que cuadre y lo compara con lo que ya anoté. Van juntas porque importar un PDF sin detectar duplicados contaría todo dos veces.

## 1. Cuatro lectores, cero IA

El PDF de un banco tiene texto digital y un formato fijo: leerlo con reglas es exacto y gratis.

| Banco | Cómo se lee | Cómo se sabe el signo |
|---|---|---|
| **BCP** | Por la posición de cada palabra | La columna: cargos o abonos |
| **BCP Crédito** | Por la posición de cada palabra | Un `-` al final del monto = pago |
| **N26** | Por líneas | Viene impreso |
| **BNP Paribas** | Por la posición de cada palabra | La columna: débito o crédito |
| **Revolut** | Por líneas | El saldo corrido: si baja, salió dinero |

**Autoverificación:** saldo inicial + movimientos leídos = saldo final impreso, periodo por periodo. Si no cuadra (el banco cambió el formato, o el lector se saltó algo), el bot lo dice y **no guarda nada**. Con mis PDFs reales cuadran todos los periodos de los 4 bancos.

**La tarjeta de crédito del BCP tiene su propio lector** (`bcp_card.py`): el PDF no se parece al de ahorros. Mezcla soles y dólares, así que cada moneda se verifica por separado. Además cuenta deuda, no saldo: un consumo suma y un pago resta, y el lector invierte los signos. Una compra en euros sale en dólares, como la cobra el banco.

## 2. Primero verificar, importar es opcional

La primera versión importaba directamente, y al probarla salió algo importante: **a veces junto varios cargos en una sola anotación** (lavandería −2 −2 −1 → "Lavadora −5"). Importar esos cargos los contaba dos veces. Ahora el PDF produce primero un informe:

```
✅ coinciden uno a uno
🧺 anotaciones mías que juntan varios cargos      "Lavadora −5 = −2 −2 −1"
➕ están en el banco y no los anoté
➖ los anoté y el banco no los tiene
[➕ Importar los que faltan]   [👍 Listo, no importar nada]
```

Si importo, los que tienen una ⭐ clara se guardan en lote y solo los dudosos llegan uno por uno.

## 3. La regla de duplicados

**Mismo monto y moneda, ±3 días, y mismo medio de pago o uno vacío.** Se aplica a todo: texto, audio, fotos y PDFs. El bot siempre muestra los dos y pregunta.

- **Uno a uno:** dos cargos iguales no pueden coincidir con la misma anotación; el segundo es nuevo.
- **Primero la misma fecha:** así una coincidencia a ±2 días no le quita la pareja a la exacta.
- **Grupos:** combinaciones de 2 a 6 cargos que sumen **exactamente** la anotación, a ±10 días.
- **El mismo archivo:** se reconoce por su huella, antes de gastar una petición de IA.

**Lo que probé y quité:** sugerir "casi coincidencias" (otra fecha, monto parecido, signo contrario). El signo contrario casi siempre es un reembolso o un préstamo devuelto: dos movimientos distintos.

## 4. La ⭐ en lote

1. Reglas fijas del banco: comisiones e impuestos → Bank fees; pago de la tarjeta → Credit card payments.
2. Una transferencia a mi propio nombre → entre mis cuentas. Mis nombres van en `OWN_NAMES` del `.env`, no en el código.
3. Mi historial. Para las transferencias, solo si la descripción es **idéntica**: el parecido difuso daba categorías absurdas, porque el nombre de una persona no dice nada del gasto.

## 5. `/deshacer` un lote

Postgres da el mismo `now()` a todas las filas de una transacción. Así, "lo último que guardé" son las filas con el `created_at` más reciente: sirve igual para un gasto, una transferencia o un lote entero, sin columnas nuevas.

## 6. Límites aceptados

- Las transferencias que llegan por PDF quedan como dos movimientos sueltos. Suman cero igual.
- Un PDF de otro banco no se reconoce: el bot lo dice y no guarda nada.
