# Notas — Arquitectura y decisiones

## Qué es

Libreta personal en local: notas de texto, imágenes y notas de voz, con categorías y búsqueda. La
página web es la interfaz principal; la línea de comandos sirve para apuntar deprisa, automatizar y
para que el agente pueda usarla (skill `notas`).

Las rutas de este documento son relativas a `utilidades/notas/`. La lista de módulos y funciones está
en `MAPA.md` (generado); aquí va lo que no se ve en el código.

## Capas

```
Interfaces       cli ───────────── servidor ── plantillas/ (notas.html · notas.css · notas.js)
                  │                   │   └─── tailscale (solo pregunta a la orden `tailscale`)
Operaciones      copia · keep        │
                  │                   │
Base             cuaderno ────── adjuntos ────── errores
```

Cada capa solo usa las de debajo. `cuaderno.Cuaderno` es la única puerta a los datos: valida todo lo
que recibe, así la web y la terminal se comportan igual. Solo se usa la biblioteca estándar; Pillow es
opcional y solo lo importan `medidas` y `miniatura`, en `adjuntos.py`, y `reducir_imagen`, en `keep.py`.

## El cuaderno

```
<cuaderno>/                      ~/Notas, NOTAS_CUADERNO o --cuaderno
├── notas.sqlite                 notas, categorías y qué adjuntos tiene cada una
├── adjuntos/AAAA/MM/…           20261125_074820_8b48dde3.webm
│   └── ../.miniaturas/          se pueden borrar: se vuelven a hacer
├── copias/                      notas_AAAAMMDD_HHMMSS.zip
└── clave-red.txt                solo con `abrir --tailscale`: la clave para entrar desde fuera
```

- **Fuera del repositorio, y por defecto en la carpeta del usuario.** Son datos que no se pueden volver
  a generar. El gestor de fotos guarda sus datos (que sí se pueden) en `datos/`, dentro del proyecto;
  aquí no, porque un `git clean` o borrar una copia de trabajo se llevaría las notas.
- **SQLite para el texto, archivos sueltos para lo demás.** Los adjuntos se pueden ver y copiar sin el
  programa, y la base de datos se mantiene pequeña.
- **Una conexión por operación**, con espera de 30 s si está ocupada. La web (varios hilos) y la
  terminal pueden usar el mismo cuaderno a la vez. Cada escritura es una transacción: o todo o nada.
- **`PRAGMA user_version`** lleva la versión del esquema. `MIGRACIONES` tiene lo que lleva de cada versión
  a la siguiente, y `_preparar` aplica las que falten: un cuaderno nuevo y uno antiguo acaban igual. Uno de
  una versión más nueva se rechaza con un mensaje claro.
- **Los identificadores no se reutilizan** (`AUTOINCREMENT`), y la dirección de cada adjunto lleva el
  nombre de su archivo (`?v=…`): el navegador los puede guardar en la caché para siempre.
- **Fechas en UTC** (ISO 8601 con milisegundos): se ordenan como texto y cada interfaz las enseña en la
  hora local.

### Notas

`titulo`, `texto`, `color`, `fijada`, `archivada`, `papelera` (cuándo se mandó, o nada), `creada`,
`modificada` y `version`. Las importadas, además, `origen` (para no repetirlas) y `detalles`.

- `modificada` y `version` solo suben al cambiar el título o el texto (y `modificada`, también al añadir
  o quitar adjuntos): ponerle un color a una nota vieja no la sube arriba.
- Archivar una nota la suelta, y fijar una archivada la saca del archivo. Estar fijada y archivada a la
  vez no significa nada.
- Una nota en la papelera no se puede cambiar: primero se restaura.

- **Las listas son texto**: cada línea que empieza por `☐` o `☑` es una casilla, y con alguna la nota es una
  lista (`--tipo lista`). Así se editan, se buscan, se copian y se leen sin el programa como cualquier otra
  nota, y una nota puede mezclar texto y casillas.
- **`detalles`** es un JSON con lo que traía una nota importada y no es texto: enlaces con el título de su
  página, con quién se compartió, recordatorio, archivo de origen… Se enseña y se busca, pero no se edita.

### Categorías

Una nota puede tener varias. Se identifican por su nombre sin mayúsculas ni acentos (`clave`): «Cocina»
y «cocina» son la misma, y se enseña como se escribió la primera vez. Se crean al usarlas. Quitar una
categoría no toca sus notas.

### Búsqueda

Todos los términos tienen que aparecer, cada uno en cualquier sitio: título y texto (columna `busqueda`,
ya normalizada), nombres de categorías o nombres de adjuntos. Es una búsqueda de trozos (`instr`), no de
palabras enteras: «instal» encuentra «instalador».

Se descartó FTS5: busca por palabras o prefijos, no por trozos, y hay que mantener su índice. Recorrer
3.000 notas tarda unos 15 ms, de sobra para una libreta personal.

En la página, al buscar desde las vistas normales se mira también en el archivo (aparecen aparte, en
«Archivadas»); la papelera solo se mira si se está en ella.

### Papelera

Nada se borra directamente. Las notas van a la papelera; los adjuntos que se quitan de una nota se
marcan (`quitado`) y se pueden recuperar con «Deshacer». Borran de verdad solo:

- `eliminar`, que ignora las notas que no estén en la papelera;
- `vaciar_papelera`, que pide escribir `VACIAR` y se lleva también los adjuntos quitados.

Ninguna de las dos está en la línea de comandos, a propósito: se hace desde la página, con una pregunta.

## Adjuntos

- **El tipo se decide por los primeros bytes** (`identificar`). El nombre y el tipo que declara el
  navegador solo desempatan WebM y MP4, que pueden llevar audio o vídeo. Así nunca se guarda ni se sirve
  como imagen un HTML o un SVG, que podrían ejecutar código en la página de las notas.
- **Se copian tal cual**, sin recomprimir, a un `.part` que se renombra al final. Si la petición se corta
  o no se puede anotar en la base de datos, no queda nada a medias.
- **Miniaturas** WebP de 720 px, hechas la primera vez que se piden y giradas según su EXIF. No se hacen
  si la imagen es pequeña o animada, ni sin Pillow: se sirve la original.
- Al importar sí se recomprimen (ver «Importar de Google Keep»): la original sigue en el Takeout.
- **HEIC** se rechaza diciendo qué hacer: los navegadores no lo enseñan.

## Importar de Google Keep

`keep.py` lee el Takeout (`leer`) y lo añade al cuaderno (`importar`). Lo que decide:

- **Se lee el JSON**, no el HTML: dice lo mismo, y con las fechas al microsegundo. El texto con formato
  (`textContentHtml`) solo añade negritas y subrayados, que el cuaderno no tiene.
- **La fecha de creación identifica la nota** (`origen`, `keep:<microsegundos>`): Keep no da ningún
  identificador, y el nombre del archivo cambia con el título. Repetir la importación añade las que falten y
  no pisa las que hay, aunque se hayan cambiado.
- **Cada nota se guarda entera o no se guarda**: primero se copian sus adjuntos y luego, en una sola
  transacción, la nota con todo lo suyo. Si se corta a medias, se repite y sigue.
- **Un archivo que falta o está dañado no deja fuera su nota**: se apunta en `detalles.faltan` y se avisa. En
  cambio, si lo que falta es ffmpeg, la nota espera a la siguiente vez: se arregla instalándolo.
- **Las fechas son las de Keep**. Cuándo se añadió cada adjunto está en su nombre (milisegundos, en
  hexadecimal o en decimal); de ahí salen su carpeta y el nombre que se enseña.
- **Los dibujos** no llevan fecha en el nombre. Al dibujar sobre una imagen, Keep deja la original en el
  Takeout sin que la cite ninguna nota: se añade a la nota con un dibujo creada en ese momento. Cualquier otro
  archivo sin dueño va a una nota archivada propia.
- **Imágenes a 1920 px y calidad 80**: en un Takeout real, de 682 MB a 83 MB. Se guardan giradas y con su EXIF
  (fecha, cámara, lugar) menos lo propio de cada fabricante. Si la original ya ocupa menos, se queda.
- **Colores**: Keep tiene doce y el cuaderno ocho; los que comparten pareja se apuntan en `detalles.color`.

## Servidor y API

`http://127.0.0.1:8790/` (o el siguiente puerto libre). Si ese puerto ya lo ocupa este programa con el
mismo cuaderno, solo abre el navegador: dos dobles clics no arrancan dos servidores.

| Ruta | Qué hace |
|---|---|
| `GET /` · `GET /estaticos/…` | La página |
| `GET /api/estado` | Token, totales, categorías, colores, si llega de fuera (`remoto`) |
| `GET /api/notas` | Lista: `vista`, `buscar`, `categoria`, `tipo`, `orden` |
| `POST /api/notas` · `GET`/`PATCH /api/notas/ID` | Crear, leer, cambiar (con `version`, 409 si hay conflicto) |
| `POST /api/notas/ID/adjuntos` | El cuerpo es el archivo; `X-Nombre` y `X-Duracion` en cabeceras |
| `POST /api/adjuntos/ID/quitar` · `…/recuperar` | Quitar un adjunto, o recuperarlo |
| `POST /api/lote` | `{ids, accion, valor}` sobre varias notas |
| `POST /api/categorias` · `PATCH`/`DELETE /api/categorias/ID` | Categorías |
| `POST /api/papelera/vaciar` | `{confirmar: "VACIAR"}` |
| `GET /api/copia` | Copia de seguridad (ZIP) |
| `GET /adjuntos/ID` · `…/miniatura` | El archivo (con rangos; `?descargar=1` para bajarlo) |

Los archivos se suben tal cual, uno por petición, en vez de en un formulario `multipart`: no hace falta
interpretarlo y se puede ir escribiendo a disco según llega.

### Seguridad

Cualquier web abierta en el navegador puede mandar peticiones a `127.0.0.1`. Por eso:

- **Solo escucha en 127.0.0.1** y rechaza las cabeceras `Host` que no sean locales (*DNS rebinding*).
- **La API y los adjuntos solo responden a la propia página** (`Sec-Fetch-Site`): otra web no puede leer
  nada, ni incrustar una imagen, ni tampoco otro programa local en otro puerto (la galería de fotos).
- **Cambiar algo exige el mismo origen y un token** de esa ejecución, que se lee de `/api/estado`. Si el
  programa se reinicia, la página recibe `codigo: "token"`, pide el nuevo y repite sola.
- **CSP sin nada en línea ni de fuera**, `nosniff`, y la página nunca interpreta HTML: se construye nodo
  a nodo con `el()`. Los enlaces del texto solo son `http(s)` y se abren sin `opener`.
- Los mensajes de error se dan después de leer lo que quede de la petición: si no, el navegador ve una
  conexión cortada en vez del mensaje.
- **Lo que reenvía un proxy no cuenta como este equipo**: si llegan cabeceras `X-Forwarded-…`,
  `Forwarded`, `Tailscale-User-Login` o `Cf-Connecting-IP` (las pone un proxy, nunca un navegador) y el
  `Host` no es el de Tailscale, se rechaza. Así, poner delante un túnel (cloudflared, nginx…) que
  cambie el `Host` a `127.0.0.1` no deja las notas abiertas a quien llegue por él.

### Desde fuera de casa (`abrir --tailscale`)

Tailscale une los equipos del usuario en una red privada cifrada de punta a punta (su *tailnet*).
`tailscale serve --bg --https=8443 http://127.0.0.1:8790` publica las notas solo dentro de esa red, con
HTTPS y un certificado de Let's Encrypt para el nombre del equipo (`equipo.tailnet.ts.net`), y reenvía
cada petición a `127.0.0.1` conservando ese nombre en el `Host` (además de `X-Forwarded-For` y la
identidad del usuario, `Tailscale-User-Login`, que borra si las manda el cliente). Por eso:

- **El servidor sigue escuchando solo en 127.0.0.1.** No hay puerto abierto a la red de casa ni a
  internet; Tailscale tampoco abre ninguno (sus conexiones son salientes).
- **Por qué `tailscale serve` y no la IP de Tailscale (`100.x.y.z`)**: con HTTPS se puede grabar
  (`getUserMedia` solo funciona en un contexto seguro), el certificado es de verdad (nada que instalar
  en el móvil) y no hace falta escuchar en otra interfaz.
- **Quién es «de fuera»**: una petición desde 127.0.0.1 cuyo `Host` (sin puerto) es el nombre del
  equipo en la tailnet. `tailscale.nombre_equipo()` lo lee de `tailscale status --json` al arrancar;
  sin Tailscale conectado o sin MagicDNS, `--tailscale` no arranca y dice por qué.
- **Clave**: aleatoria (96 bits), en `<cuaderno>/clave-red.txt` para que el enlace guardado en el móvil
  siga valiendo (`--nueva-clave` la cambia). La primera petición la trae en `?clave=` (solo un `GET`); el
  servidor la deja en una cookie `notas_clave` (`HttpOnly`, `Secure`, `SameSite=Strict`). Sin ella,
  403 con `codigo: "clave"` y sin el token. No va en la copia de seguridad.
- **Lo demás, igual que en este equipo**: mismo origen (`Origin` = `https://equipo…:8443`),
  `Sec-Fetch-Site` y token para cambiar algo.
- **Menos permisos**: desde fuera no se puede vaciar la papelera, descargar la copia completa ni
  eliminar para siempre (403 con `codigo: "remoto"`; la página oculta esos botones porque
  `/api/estado` dice `remoto: true`). Excepción: eliminar notas sin título, texto ni adjuntos (tampoco
  quitados), que es lo que hace la página con una nota nueva que se queda vacía (`Cuaderno.vacias`).
  Quien tuviera el móvil y la clave podría mandar notas a la papelera, pero no borrar nada.
- La consola avisa la primera vez que entra cada equipo, con su IP de Tailscale y su usuario.
- Si se abren con `--tailscale` y ya estaban abiertas sin él, se avisa de que hay que cerrarlas: el
  servidor que ya está no cambia.
- `tailscale.py` es el mismo que el de la galería de fotos (que usa el 443), repetido a propósito.

## La página

HTML, CSS y JavaScript sin dependencias, en tres archivos (la CSP no admite nada en línea). Los colores
claro y oscuro salen de `light-dark()`; las preferencias (tema, orden, vista) se guardan en el navegador.
La vista va en la dirección (`#categoria=3`), así se puede recargar o ir atrás.

- **Rejilla**: cada tarjeta va a la columna más corta, de 60 en 60 según se baja. Con 3.000 notas, la
  carga completa tarda en torno a 0,1 s.
- **Guardado automático**: a los 0,7 s de dejar de escribir y al cerrar. Los guardados van en fila
  (`editor.cadena`): nunca hay dos a la vez. Sin conexión se reintenta cada 3 s, y no deja cerrar la nota
  sin preguntar.
- **Conflictos**: si el texto ha cambiado en otra ventana, se elige entre guardar lo propio encima, usar
  lo otro o guardar lo propio como otra nota. Nunca se pierde ninguno de los dos sin decidirlo.
- **Notas vacías**: una nota nueva que se queda sin nada desaparece al cerrarla; si ya existía, o llegó a
  tener adjuntos, va a la papelera.
- **Grabadora**: `MediaRecorder` en Opus (WebM u Ogg según el navegador), con pausa y nivel. La duración la
  mide la página, porque los WebM que graba el navegador no la llevan. Cerrar la nota mientras se graba
  guarda la grabación; si no se puede subir, se queda en la nota para reintentar o descargarla.
- **Reproductor** propio en vez del del navegador: cabe en la tarjeta, no descarga nada hasta que se pulsa,
  solo suena uno a la vez y tiene velocidad.
- **Avisos**: se mueven dentro del diálogo que esté abierto, porque lo de fuera no se puede pulsar.

## Pruebas

```powershell
python -m unittest discover -s tests -t .
```

`test_pagina.py` comprueba que lo que usa el JavaScript (identificadores, iconos, colores, rutas de la API)
existe de verdad, y que la página no tiene nada en línea ni de fuera. `test_skill.py`, que la skill
explica todos los comandos y opciones y no cita ninguno que no exista. Lo que necesita un navegador
(grabar, reproducir, arrastrar) se prueba a mano: ver `CLAUDE.md`.

## Posibles ampliaciones

- Transcribir las notas de voz en local (p. ej. con `faster-whisper`, opcional) para poder buscar en ellas.
- Un botón para empezar una lista (ahora hay que escribir `☐` la primera vez).
- Abrir `--tailscale` desde `notas.bat`, o dejarlas abiertas como un servicio que arranque con el equipo.
