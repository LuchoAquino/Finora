# Bitácora · Fase 0: preparación

> Antes de escribir el bot: montar el proyecto, comprobar que los servicios gratis alcanzan y responder con datos las preguntas que podían cambiar el diseño.

## 1. El proyecto

| Decisión | Por qué |
|---|---|
| **`uv`** para dependencias | Rápido, y `uv.lock` fija las versiones: mi PC, el CI y producción instalan lo mismo |
| **Estructura `src/`** | Obliga a instalar el paquete, así que los tests prueban lo mismo que corre en producción |
| **`.env` + `pydantic-settings`** | Los secretos nunca van en el código, y `SecretStr` evita que uno salga impreso en un log |
| **`data/private/` ignorada por git** | Ahí van mi historial y mis PDFs. Un repo público con eso sería un problema de privacidad |
| **Postgres en Docker** | La misma base que en producción: sin sorpresas al desplegar |
| **`ruff`** | Estilo y errores comunes en milisegundos (`make lint`) |

## 2. `make check`: ¿responden los servicios?

Comprueba cada servicio por separado: Postgres, Telegram, Groq, Gemini y Google Sheets. Si falta una clave, lo dice y sigue con los demás.

Lo más útil fue leer los **límites reales de Groq** en las cabeceras de una petición mínima, porque en internet cada fuente decía algo distinto: **100 peticiones al día por modelo**. De ahí sale una regla del proyecto: gastar IA solo cuando hace falta.

## 3. Lo que dijo mi historial de Notion

Con cientos de movimientos ya anotados a mano pude medir antes de programar:

| Pregunta | Respuesta | Decisión |
|---|---|---|
| Si sugiero la categoría que más usé para esa descripción, ¿acierto? | Hay historial parecido en el 58 % de los casos, y ahí **acierta el 82 %** | Sugerir, pero **preguntar siempre** |
| ¿"Mismo monto, mismo medio y ±3 días" encuentra duplicados? | Marca 1 de cada ~18 movimientos, y todos eran legítimos | **Preguntar**: si fusionara solo, borraría gastos reales |
| ¿Se pueden unir las dos patas de una transferencia? | Sí, la mayoría | `transfer_id`; las sueltas quedan sueltas |

El 82 % se midió sin trampa: aprender de los movimientos antiguos y probar con los recientes. Es la marca a superar en la fase 7.

## 4. Dos datos del banco

- **El ciclo de la tarjeta de crédito se calcula, no se escribe.** Cierra el día 10, o el viernes anterior si cae en fin de semana. `billing.py` coincide con los 24 cierres publicados por el banco en dos años.
- **El dinero va en `Decimal`, nunca en `float`.** Con `float`, `0.1 + 0.2 = 0.30000000000000004`.
