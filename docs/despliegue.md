# Desplegar Finora, paso a paso

El bot va en **Render** y la base en **Neon**, los dos en su plan gratis. Se hace una vez (~15 min); después, cada `git push` a `main` se despliega solo si el CI sale en verde.

## 1. Neon: la base de datos

1. Regístrate en <https://console.neon.tech> con el plan **Free**.
2. Crea un proyecto: nombre `finora`, **Postgres 17**, región **AWS US East (Ohio)**. La región no se puede cambiar después.
3. En el *Dashboard* del proyecto, toca **Connect** y copia el texto `postgresql://…` con el botón de copiar. Se pega en el paso 2. Lleva la contraseña dentro: no la compartas.

## 2. Preparar los datos (en mi PC)

Para el bot (Ctrl+C en `make bot`) y ten Postgres arriba (`make up`). Lo que se anote en local después de este paso no llega a producción.

```bash
make prod-setup
```

Pide la URL de Neon y hace tres cosas: crea `secrets/prod.env`, crea las tablas y copia los datos. Compara filas y sumas antes de confirmar.

`secrets/prod.env` no se escribe a mano: el script copia las claves de `.env` y añade la URL de Neon.

| Archivo | Para qué | ¿En GitHub? |
|---|---|---|
| `.env.example` | Plantilla sin valores | Sí |
| `.env` | El bot en mi PC, con la base local | No |
| `secrets/prod.env` | El bot en Render, con la base de Neon | No |

## 3. Render: el bot

1. Regístrate en <https://dashboard.render.com> **con GitHub**. El plan **Hobby** es gratis.
2. **New → Web Service** → conecta el repo `finora`.
3. Rellena:

   | Campo | Valor |
   |---|---|
   | Name | `finora` |
   | Language | **Docker** |
   | Branch | `main` |
   | Region | **Ohio** (al lado de Neon) |
   | Instance Type | **Free** |

4. En **Environment Variables**, elige importar desde un `.env` y pega **todo** el contenido de `secrets/prod.env`. Para abrirlo:

   ```bash
   xdg-open secrets/prod.env
   ```

5. En **Advanced**: *Health Check Path* `/health` y *Auto-Deploy* **After CI Checks Pass**.
6. **Create Web Service**. El primer despliegue tarda unos minutos. Al arrancar, el bot se conecta solo con Telegram.

**Prueba**, desde el celular y con la PC apagada: `lidl 14.60 n26`.

## 4. Opcional: que no se duerma

Render apaga el servicio tras **15 minutos** sin uso, y el siguiente mensaje tarda **~1 minuto**. No se pierde nada: Telegram reintenta y los borradores están en la base.

Para que responda siempre al instante, crea en <https://cron-job.org> (gratis) una tarea que abra `https://<tu-servicio>.onrender.com/health` cada **10 minutos**. Un mes entero despierto son 744 horas, y Render regala 750: alcanza para **un solo** servicio gratis en la cuenta.

## Después

| Quiero… | Cómo |
|---|---|
| Publicar un cambio | `git push` a `main` |
| Publicar un cambio con una migración nueva | Primero `make prod-migrate`, después `git push` |
| Cambiar una clave | Render → *Environment* |
| Ver los errores | Render → *Logs* |

## Local y producción

| | Local | Producción |
|---|---|---|
| Dónde corre | Mi PC, mientras `make bot` esté abierto | Render |
| Base de datos | Postgres en Docker | Neon |
| Claves | `.env` | Variables de Render (copiadas de `secrets/prod.env`) |
| Mensajes | El bot le pregunta a Telegram (*polling*) | Telegram llama al bot (*webhook*) |
| Para qué | Probar cambios | Anotar mis gastos |

**Preparar local, una sola vez.** Sin esto, las pruebas chocan con producción:

1. **Un bot de prueba.** En @BotFather, `/newbot`, y su token va en `TELEGRAM_BOT_TOKEN` de `.env`. Un bot de Telegram solo puede escuchar en un sitio a la vez; con dos, los dos funcionan al mismo tiempo. `secrets/prod.env` y Render se quedan con el token de siempre.
2. **Un Sheet de prueba.** La base local se copió con mi Sheet real conectado, y cada sincronización **lo reescribe entero**. Antes de anotar nada en el bot de prueba: `/conectar` con el enlace de otro Sheet.

**Cada cambio:** `make up` → `make bot` y probar con el bot de prueba → `make lint` y `make test` → commit → (`make prod-migrate` si hay una migración nueva) → `git push`.

## Qué pasa si se acaba lo gratis

Sin tarjeta registrada, Render y Neon **no cobran: pausan** el servicio hasta el mes siguiente. Por eso, no registres una.
