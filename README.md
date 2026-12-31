# Bot de moderación de spam para grupos de Telegram

Este bot evalúa los mensajes elegibles de grupos de Telegram con el
clasificador Jev de OpenCode Zen. Cuando la probabilidad de spam de un usuario
es estrictamente superior al umbral configurado y el mensaje no es un anuncio
de `anuncio_academia`, intenta banear a ese usuario en todos los grupos activos
donde está presente el bot. Los anuncios de academias y cursos por encima del
umbral están exentos.

El bot está pensado para grupos en español: las instrucciones enviadas al
clasificador, los términos de la lista negra estática y las respuestas en
Telegram están en español. Aun así, la instrucción a Jev indica al modelo que
no marque un mensaje como spam solo por estar en otro idioma.

## Requisitos y puesta en marcha

- Python 3.11 o superior.
- Un bot de Telegram creado con [@BotFather](https://t.me/BotFather).
- Una clave de API de OpenCode Zen con acceso al modelo Jev configurado.

1. Crea el bot con BotFather y mantén su token en privado.
2. Añade el bot a cada grupo como administrador. Concédele permiso para banear
   o restringir miembros y para enviar mensajes al grupo, de modo que pueda
   moderar usuarios e informar del resultado en cada grupo. El bot registra los
   grupos a partir de las actualizaciones de su propia membresía y de los
   mensajes observados en ellos.
3. Instala [uv](https://docs.astral.sh/uv/getting-started/installation/) y
   sincroniza las dependencias del proyecto:

   ```sh
   uv sync --extra test
   ```

4. Define las variables de entorno obligatorias `BOT_TOKEN` y `OPENCODE_API_KEY`.
   Para desarrollo local pueden ir en un archivo `.env` en la raíz del proyecto;
   `.env` está ignorado por git. En el despliegue, utiliza el gestor de secretos
   de la plataforma o su configuración de entorno. No subas nunca credenciales
   reales al repositorio.
5. Define `DB_PATH` apuntando a una ubicación escribible en almacenamiento
   persistente. El valor por defecto es `./data/bot.sqlite3`; el bot crea el
   directorio padre, pero el almacenamiento debe sobrevivir a los reinicios. Con
   esta configuración de SQLite, ejecuta una sola instancia del bot en marcha.
6. Inicia el sondeo continuo (long polling):

   ```sh
   uv run python -m telegram_spam_bot.main
   ```

7. Ejecuta los tests:

   ```sh
   uv run --extra test pytest -q
   ```

## Despliegue con Dokploy

Este bot usa long polling de Telegram, así que no necesita un puerto HTTP
expuesto ni un workflow de GitHub Actions. Dokploy puede construir el
`Dockerfile` incluido y volver a desplegarlo cuando GitHub le avise de un push:

1. En Dokploy, crea una **Application** desde tu repositorio de GitHub y elige
   la rama que quieras desplegar.
2. Selecciona **Dockerfile** como tipo de build y `Dockerfile` como ruta del
   Dockerfile. Activa los despliegues automáticos del repositorio/rama para que
   Dokploy despliegue en cada push.
3. Añade `BOT_TOKEN` y `OPENCODE_API_KEY` como variables de entorno en los
   ajustes de la aplicación. Añade ahí también cualquier ajuste opcional; no
   subas secretos al repositorio ni despliegues un archivo `.env`.
4. Añade almacenamiento persistente montado en `/data` dentro del contenedor.
   La imagen define `DB_PATH=/data/bot.sqlite3`; mantén esa ruta en el volumen
   persistente y asegúrate de que sea escribible por el contenedor (la imagen
   se ejecuta como root).
5. Despliega la aplicación. No hace falta mapear ningún puerto. Ejecuta una sola
   réplica con esta configuración de SQLite; no se admiten varias instancias
   del bot.

Tras la configuración, hacer push a la rama seleccionada dispara una nueva
construcción de la imagen y el despliegue a través de la integración/webhook de
Dokploy con GitHub.

### Configuración

| Variable | Obligatoria | Valor por defecto / significado |
| --- | --- | --- |
| `BOT_TOKEN` | Sí | Token del bot de Telegram obtenido con BotFather. |
| `OPENCODE_API_KEY` | Sí | Clave de API de OpenCode Zen. |
| `JEV_ENDPOINT` | No | `https://opencode.ai/zen/v1/systemone` (debe usar HTTPS). |
| `JEV_MODEL` | No | `jev-1.14`. |
| `JEV_FALLBACK_MODEL` | No | Sin valor. Modelo usado cuando `JEV_MODEL` falla de forma transitoria o se rechaza con 400, 403 o 404. |
| `JEV_MIN_INTERVAL_SECONDS` | No | `5`; segundos mínimos entre peticiones a Jev. `0` desactiva el ritmo. |
| `DB_PATH` | No | `./data/bot.sqlite3`; usa almacenamiento persistente y escribible. |
| `CLASSIFY_FIRST_N` | No | `3` análisis correctos por usuario, de forma global entre grupos. Los mensajes que coinciden con la lista negra estática llegan a Jev incluso tras agotarse ese cupo. |
| `SPAM_THRESHOLD` | No | `0.90`; umbral de baneo por defecto para `no_spam` y `otro`. |
| `SPAM_THRESHOLD_ESTAFA` | No | `0.50`; umbral de baneo aplicado a `spam_estafa`. |
| `SPAM_THRESHOLD_PUBLICIDAD` | No | `0.70`; umbral de baneo aplicado a `spam_publicidad`. |
| `JEV_TIMEOUT_SECONDS` | No | `30` segundos. |
| `LOG_LEVEL` | No | `INFO`. |
| `PROPIETARIO` | No | Sin valor. ID numérico de usuario de Telegram autorizado a enviar mensajes privados al bot para obtener clasificaciones bajo demanda y a usar `/check` en cualquier grupo. |

OpenCode Zen aplica un límite de peticiones por clave de API y responde con HTTP
429 al superarlo. El bot lo gestiona de dos formas. Por un lado, modera su
propio ritmo: `JEV_MIN_INTERVAL_SECONDS` fija la espera mínima entre el inicio
de dos peticiones a Jev, de modo que una ráfaga de mensajes de distintos
usuarios se encola en vez de enviarse toda de golpe. Por otro, cuando una
petición aun así falla por límite de peticiones, error del servidor o error de
red, el cliente pasa al modelo indicado en `JEV_FALLBACK_MODEL` cuando está
definido y es distinto de `JEV_MODEL`; si el endpoint envía una cabecera
`Retry-After`, esa espera sustituye al retraso de reintento. También se pasa al
modelo de respaldo si el modelo principal recibe un 400, 403 o 404 (por
ejemplo, porque se ha retirado); estos estados nunca se reintentan con el mismo
modelo. Una respuesta
inválida nunca se reintenta con otro modelo, y un estado no transitorio como
401 no se reintenta nunca. La configuración barata recomendada es
`JEV_MODEL=jev-1.13-free` junto con `JEV_FALLBACK_MODEL=jev-1.14`, para que un
modelo gratuito limitado no deje pasar spam sin moderar.

Solo se clasifican mensajes de texto y pies de foto no vacíos de miembros humanos
del grupo que no sean administradores y que sean elegibles. Cada mensaje se
clasifica con dos preguntas a Jev: una probabilidad de spam (`is_spam`) y una
categoría entre `no_spam`, `anuncio_academia`, `spam_estafa`, `spam_publicidad` y
`otro`. La pregunta `is_spam` incluye criterios explícitos que tratan como spam
los testimonios de rentabilidad garantizada, los referidos de trading o
inversión, el reclutamiento no solicitado y los anuncios de mudanza del grupo
que además invitan a unirse (o dan un enlace/contacto) a otro grupo o canal,
para que los patrones de estafa y de captación de miembros obtengan una puntuación
más alta. Los anuncios de mudanza sin invitación, enlace o contacto hacia el
nuevo destino, y los simples enlaces de invitación sin esas señales, no se
consideran spam por sí solos; los anuncios de mudanza con invitación, enlace o
contacto entran en `spam_publicidad`. Solo se intenta un baneo cuando `is_spam`
es estrictamente superior al umbral que corresponde a su categoría
(`spam_estafa` 0.50, `spam_publicidad` 0.70, en los demás casos `SPAM_THRESHOLD`)
**y** la categoría no es `anuncio_academia`, de modo que los anuncios legítimos
de academias y cursos (informática, oposiciones, idiomas) se tratan como válidos.
Ese caso se informa con el estado `exempt_ad`. Un fallo de Jev es *fail-open*:
el mensaje no se banea por ese fallo y esa llamada fallida no consume una de las
plazas de análisis correctos del usuario. Una vez detectado spam, los mensajes
posteriores de ese usuario ya no se vuelven a clasificar.

Para la moderación automática del grupo y `/check`, el texto que se envía a ambos
filtros combina el cuerpo o pie de foto del mensaje con los destinos ocultos de
hipervínculos (entidades `text_link`, añadidas como `[Enlace: <url>]`) y con los
botones de teclado en línea que llevan una URL (`url` o `login_url`, añadidos
como `[Botón: <label> -> <url>]`). Los botones de callback sin URL se ignoran, y
las URLs que ya aparecen en el cuerpo no se repiten. Los mensajes que solo
contienen botones con URL también se pueden revisar.

Un filtro estático de palabras clave, sin IA, se ejecuta antes de comprobar el
cupo de `CLASSIFY_FIRST_N` (`BLACKLIST_TERMS` y `matches_blacklist` en
`src/telegram_spam_bot/services/blacklist.py`). Comprueba **cada** mensaje
elegible del grupo, independientemente de cuántos análisis haya tenido ya el
usuario, comparando palabras o frases completas sin distinguir mayúsculas ni
tildes (más el literal `t.me/+`), y convirtiendo las letras cirílicas visuales
habituales a latinas (`а`→`a`, `е`→`e`, `с`→`c`, `р`→`p`, etc.) para resistir el
camuflaje por homoglifos. Los términos cubren detecciones positivas de spam:
señuelos de estafa o inversión, invitaciones de referido u opacas, anuncios de
traslado del grupo (incluyendo `se muda` y frases de llamada a pulsar el botón
como `pulsa el botón` / `botón de abajo`) y cebos de phishing o premios. Los
criterios de spam de Jev tratan igualmente como la mitad de invitación del patrón
el invitar a los miembros a pulsar un botón de acceso en un anuncio de mudanza,
traslado o cierre. La lista negra nunca banea por sí sola: una coincidencia solo
permite al mensaje saltarse `ignored_limit` para que Jev lo revise después de
los primeros N análisis del usuario. Esos mensajes se borran y se modera al
remitente solo cuando Jev los confirma como spam accionable según los umbrales
habituales por categoría; los resultados limpio, academia o error de Jev los
dejan sin moderar. Los mensajes que no coinciden con la lista negra, una vez
agotado el cupo, se ignoran como antes. Las palabras coincidentes y el cuerpo de
los mensajes nunca se registran en logs ni se guardan.

Como ayuda opcional de diagnóstico, el ID de usuario indicado en `PROPIETARIO` puede
enviar mensajes privados al bot y recibir un veredicto `Spam` (`sí`/`no`), la
categoría, la probabilidad de Jev y el umbral configurado. El veredicto `Spam`
refleja la política completa de baneo: es `sí` solo cuando la probabilidad es
estrictamente superior al umbral y la categoría no es `anuncio_academia`. Esta
vía privada es de solo lectura: no modifica contadores, no guarda nada sobre el
mensaje ni intenta baneos. Los demás chats privados se ignoran, y la función está
inactiva cuando `PROPIETARIO` no está definido o está vacío.

## El comando `/check`

Los administradores del grupo, el propietario del grupo y el ID de usuario
indicado en `PROPIETARIO` pueden revisar un mensaje concreto bajo demanda
respondiendo a él con `/check` dentro de un grupo o supergrupo. El comando no
tiene efecto fuera de un grupo. Cualquier otra persona que lo use en un grupo
recibe `No tienes permiso para usar /check en este grupo.`

El mensaje revisado pasa por el mismo flujo que cualquier otro mensaje nuevo del
grupo, por lo que el resultado es el mismo al que habría llegado el bot por sí
solo:

- Se respeta el cupo global de `CLASSIFY_FIRST_N` del usuario salvo que el
  mensaje coincida con la lista negra estática. Cuando el usuario ya tiene
  tantos análisis correctos y el mensaje no coincide con la lista negra, la
  respuesta indica que el usuario ya tiene varios mensajes analizados y no se
  clasifica.
- El umbral aplicable a la categoría de Jev del mensaje decide si es spam, y los
  mensajes `anuncio_academia` siguen exentos.
- Un mensaje de spam se borra en ese grupo y el usuario se banea en todos los
  grupos activos donde está el bot, con el mismo aviso por grupo que en la vía
  automática. Si el usuario ya estaba marcado como spam anteriormente, el bot
  no lo vuelve a banear: solo intenta borrar el mensaje.

La respuesta informa del veredicto `Spam`, la categoría, la probabilidad de Jev
y el umbral aplicado:

```
Spam: sí
Categoría: spam_estafa
Probabilidad: 0.9700
Umbral: 0.50
Mensaje borrado y veto aplicado en los grupos activos.
```

Cuando no hay informe de veredicto, la respuesta explica el motivo:
`Responde a un mensaje con /check para revisarlo.` (`/check` no es una respuesta
a un mensaje), `No se pueden revisar mensajes de bots.` (el autor del mensaje es
un bot), `El mensaje no tiene texto para revisar.` (no hay nada que analizar),
`El usuario ya tiene varios mensajes analizados; no se comprueba.` (cupo agotado
sin coincidencia en la lista negra) o `No se pudo clasificar el mensaje (error técnico).`
(fallo de Jev). Para un usuario ya marcado como spam, la nota es en cambio `El
usuario ya estaba marcado como spam. Mensaje borrado.` o `El usuario ya estaba
marcado como spam. No se pudo borrar el mensaje.`, y para un anuncio de academia
exento la línea de veredicto es `no (exento: anuncio_academia)`.

El texto que no es `/check` se clasifica como siempre, y el mensaje que contiene
el comando nunca se clasifica como contenido de usuario.

## Privacidad y comportamiento de moderación

El texto o pie de foto que se está clasificando se envía al endpoint de Jev
configurado, junto con cualquier URL oculta de `text_link` y las etiquetas/URLs
de los botones en línea extraídas de ese mensaje (en las vías de grupo y
`/check`). Se envía sin IDs de usuario de Telegram, IDs de grupo ni nombres de
grupo. Revisa los términos actuales de privacidad y retención de OpenCode Zen y
del proveedor antes de activar el bot en un grupo, e informa a los miembros del
grupo de que el contenido de los mensajes lo procesa un servicio externo.

El bot no guarda ni registra en logs cuerpos de mensajes, pies de foto,
etiquetas/URLs de botones ni secretos de autorización. SQLite almacena los
metadatos operativos necesarios para moderar: IDs de usuario y de grupo de
Telegram, metadatos de registro de grupos, contadores globales de mensajes y
análisis, la probabilidad numérica de spam, la categoría de spam normalizada y
los resultados por grupo de baneos y avisos junto con códigos de error seguros.
Mantén la base de datos y sus copias de seguridad bajo control de acceso. Los
logs contienen resultados de análisis, la categoría normalizada, IDs de chat y
de usuario de Telegram, códigos de estado HTTP y categorías técnicas de error,
nunca cuerpos de mensajes, pies de foto ni contenido de las respuestas.

### Desbloquear y avisos al propietario

Con `PROPIETARIO` definido (y tras escribir al menos una vez al bot por privado):

- `/unban` (solo en privado) lista los últimos usuarios marcados como spam y
  `/unban <ID>` levanta el veto en los grupos donde se aplicó y marca al usuario
  como de confianza, de modo que sus mensajes no se vuelven a clasificar. El
  usuario tiene que volver a unirse por su cuenta.
- El bot te avisa si la comprobación de Jev al arrancar falla, si fallan tres
  clasificaciones seguidas y cuando Jev vuelve a responder.

Un usuario ya marcado como spam también se expulsa de los grupos añadidos
después, al entrar (si Telegram envía el aviso de nuevo miembro) o al escribir.

Al arrancar, el bot sondea por separado el modelo principal y el de respaldo (si
está definido) con un texto fijo y ajeno a usuarios, y
registra en el log si la conexión y las credenciales funcionan. Cada llamada a
Jev también registra su estado HTTP o error de conexión y el modelo que la ha
atendido, incluido cuándo entra el modelo de respaldo, para poder comprobar en
cualquier momento la conectividad y el límite de peticiones desde los logs.

El sondeo a Telegram (polling) resiste los fallos de red transitorios. aiogram
ya reintenta su propio bucle de `getUpdates`, pero la primera llamada a `getMe`
que hace al iniciarse el sondeo deja escapar un error de conexión. En vez de
dejar que el proceso muera, el bot reintenta el sondeo con una espera
incremental (*backoff*) que se duplica desde 1 segundo hasta 30 y se reinicia
tras una sesión que haya durado al menos 30 segundos.

Cuando la probabilidad es estrictamente superior al umbral y la categoría no es
`anuncio_academia`, el bot borra el mensaje que provocó la detección e intenta
`banChatMember(chat_id, user_id, revoke_messages=True)` en todos los grupos
activos, además de enviar un aviso independiente del resultado en cada grupo
donde esté permitido escribir. Borrar el mensaje que lo provocó requiere el
permiso de administrador para eliminar mensajes (*Delete messages*); si el
borrado falla por falta de ese permiso, el bot publica un aviso en el grupo
pidiendo a los administradores que lo concedan. `revoke_messages=True` solo
revoca el acceso del usuario expulsado a los mensajes enviados antes del baneo
y nunca elimina el spam para el resto del grupo. Los resultados del baneo y de
los avisos se registran de forma independiente: las llamadas a Telegram y
SQLite no pueden garantizar entrega exactamente una vez (*exactly-once*) si el
proceso se detiene a mitad de la operación.

## Licencia

Copyright (C) 2026 Daniel Altea Carmona.

Este programa es software libre: puedes redistribuirlo y/o modificarlo bajo los
términos de la Licencia Pública General Affero de GNU publicada por la Free
Software Foundation, ya sea la versión 3 de la Licencia o (a tu elección)
cualquier versión posterior.

Este programa se distribuye con la esperanza de que sea útil, pero SIN NINGUNA
GARANTÍA; ni siquiera la garantía implícita de COMERCIABILIDAD o IDONEIDAD PARA
UN PROPÓSITO PARTICULAR. Consulta la Licencia Pública General Affero de GNU
para más detalles.

Deberías haber recibido una copia de la licencia junto con este programa; está en
[LICENSE](LICENSE). Si no es así, consulta <https://www.gnu.org/licenses/>.

*(Nota: el texto oficial y vinculante de la licencia es la versión en inglés de
AGPL-3.0 incluida en [LICENSE](LICENSE); el párrafo anterior es una traducción
orientativa.)*

Como el bot se opera como un servicio en red, aplica la sección 13 de la
licencia: si ejecutas una versión modificada, debes ofrecer a sus usuarios
acceso al código fuente correspondiente de tu versión.
