# Bitácora · Fase 5: Google Sheets

> El Sheet se llena solo y se ve como mi Notion.

## 1. Postgres es la verdad, el Sheet es una vista

En cada cambio, el bot **reescribe la pestaña completa** en vez de editar filas sueltas. Son unos cientos de filas en una sola llamada, y a cambio el Sheet nunca queda desincronizado: si una escritura falla, la siguiente lo arregla.

## 2. Conectarlo

`/conectar` da un correo (la cuenta de servicio). Se comparte un Sheet vacío con él como Editor, y `/conectar <link>` arma las pestañas y escribe todo. No hay plantilla que copiar.

| Pestaña | Contenido |
|---|---|
| **Movimientos** | Las mismas columnas que Notion, más unas auxiliares ocultas |
| **Resumen** | Gasto e ingreso por mes, y gasto por mes y categoría, en EUR |
| **Por medio de pago** | Suma por medio y moneda, y gasto por mes y medio |
| **Config** | Tasas de `GOOGLEFINANCE` y las categorías que son transferencias |

Las estadísticas son **fórmulas del Sheet**: se actualizan con la tasa del día y se pueden tocar sin cambiar código. Las transferencias entre mis cuentas quedan fuera.

## 3. Tres problemas del Sheet real

1. **`#ERROR!` en las fórmulas.** La API las lee en el idioma del Sheet, y en francés o español los argumentos se separan con `;`. El bot escribe una fórmula de prueba y, si falla, convierte las comas.
2. **Fechas ambiguas.** "12/01" es enero en Francia y diciembre en EE. UU. Se escriben como número de serie, con formato de fecha.
3. **Montos con 7 decimales** al convertir a EUR. Se arregló con el formato de celda.

**Seguridad:** los datos van en modo `RAW`. Una descripción que empiece con `=` queda como texto y nunca se ejecuta como fórmula.

## 4. Sincronizar sin molestar

```
guardo o borro ──(3 s sin más cambios)──▶ una sola escritura
```

Confirmar 10 tarjetas seguidas dispara una escritura, no 10. Corre en segundo plano: "✅ Guardado" llega al instante. Si Google falla, queda en el log y la base ya tiene el dato. `/sincronizar` lo fuerza y repara las pestañas.
