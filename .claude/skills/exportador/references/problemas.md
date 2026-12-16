# Problemas frecuentes

| Mensaje o síntoma | Causa | Qué hacer |
|---|---|---|
| `No module named exportador` | El paquete no está instalado y no se ejecuta desde `src/` | `PYTHONPATH=utilidades/fotos/src` desde la raíz del monorepo, o, con permiso del usuario, `pip install -e "utilidades/fotos[todo]"` |
| `Falta la librería Pillow` | Sin Pillow | `pip install Pillow` (o `pip install -e utilidades/fotos`) |
| `FFmpeg no está disponible en la terminal` | Sin FFmpeg (o terminal abierta antes de instalarlo) | `winget install Gyan.FFmpeg` y abrir una terminal nueva. En `todo`/`google` los vídeos se omiten con un aviso; `videos` no arranca |
| `AVISO: se omiten N foto(s) HEIC/HEIF` | Falta `pillow-heif` | `pip install pillow-heif` y repetir el mismo comando: solo importará esas |
| `AVISO: se omiten las caras porque falta OpenCV` | `--caras` sin `opencv-python` | `pip install opencv-python` |
| `AVISO: caras con el detector básico (agrupa poco)` | Faltan los modelos YuNet/SFace | `galeria <biblioteca> --descargar-modelos-caras --caras` (una vez, ~38 MB) |
| `AVISO: sin lugares …` | No se han descargado las ciudades | `galeria <biblioteca> --descargar-lugares` (una vez, ~3 MB) |
| `no se han podido descargar …` | Sin conexión | La galería se genera igual; se reintenta la próxima vez |
| `La carpeta de origen no existe` / `La carpeta no existe` | Ruta mal escrita o unidad desconectada | Revisar la ruta (comillas, letra de unidad). Móvil por MTP: copiar antes DCIM al disco |
| `El destino no puede estar dentro del origen ni coincidir con él` | `--destino` dentro de la carpeta que se importa | Elegir una biblioteca fuera del origen |
| `La colección y la biblioteca deben ser carpetas distintas y ninguna dentro de la otra` | `fusionar` con carpetas anidadas | Carpetas hermanas |
| `La biblioteca no existe` (fusionar) | `--destino` aún no creada | Fusionar es para añadir a una biblioteca existente; para una nueva, importar (`todo`) |
| `ERROR: No hay espacio suficiente en el disco de …` (fusionar) | Lo que entra no cabe dejando 2 GB libres; no se copia nada | Liberar espacio o fusionar en otro disco; la simulación ya lo avisa con el espacio necesario |
| `Indica qué reorganizar: --whatsapp y/o --fechas-aproximadas` | `reorganizar` sin opciones | Añadir una de las dos |
| `AVISO: se omiten N vídeo(s): para compararlos hace falta FFmpeg` (fusionar) | Sin FFmpeg | Instalarlo; las fotos se fusionan igual |
| La galería sale en blanco o pide servirla | Se abrió `galeria.html` con doble clic (`file://`) | `galeria <biblioteca> --servir` |
| El puerto está ocupado | Otro servidor en 8080/8765 | Prueba solo los siguientes; o `--puerto N` |
| Desde el móvil u otro equipo no carga la galería (se queda cargando) | Sin `--red` solo escucha en 127.0.0.1; o el Firewall de Windows bloquea a Python; o la IP no es la de ese equipo | `galeria <biblioteca> --servir --red` (o *Ver en otros equipos* en el panel) y usar la dirección que muestra; permitir Python en el firewall solo para redes privadas; comprobar la IP con `ipconfig` en el equipo de la biblioteca |
| `Falta la clave` / `Host no permitido` desde otro equipo | Dirección sin `?clave=`, clave cambiada (`--nueva-clave`) o abierta por nombre en vez de por IP | Abrir la dirección completa que muestra el programa |
| `Solo desde la red de casa` | El otro equipo no tiene una IP privada (p. ej. datos móviles, VPN) | Conectarlo a la Wi-Fi de casa; fuera de casa, con Tailscale (`--tailscale`) y su dirección `https://….ts.net` |
| `No se puede usar --tailscale: …` | Tailscale no instalado o sin conectar en el equipo de la biblioteca, o sin MagicDNS | Lo que dice el mensaje: instalarlo, entrar con la cuenta o activar MagicDNS en la consola de Tailscale |
| Fuera de casa, la dirección `https://….ts.net` no carga | Falta publicarla (`tailscale serve`), el móvil no tiene Tailscale conectado o la galería está cerrada | El usuario lanza una vez la orden `tailscale serve …` que escribe la consola; Tailscale conectado en el móvil; la galería abierta con `--servir --tailscale` |
| `Petición reenviada desde otro equipo` | Hay un proxy o túnel (cloudflared, nginx…) delante de la galería que no es `tailscale serve` | A propósito: lo que llega por un proxy nunca cuenta como este equipo. Para fuera de casa, `--tailscale` |
| El navegador dice «No seguro» en otro equipo | Va por HTTP | `--https` (o casilla *HTTPS* en el panel) e instalar el certificado de casa en ese equipo |
| «La conexión no es privada» / `NET::ERR_CERT_AUTHORITY_INVALID` con `--https` | Ese equipo aún no tiene instalado el certificado de casa | Abrir `http://<IP>:<puerto>/certificado.html?clave=…` (lo muestran el panel y la consola) y seguir los pasos; en Android, con Chrome |
| `AVISO: HTTPS necesita cryptography` | Falta el paquete | `pip install cryptography`; mientras, sigue por HTTP |
| Con `--https`, el equipo de la biblioteca cambió de IP y sale «La conexión no es privada» | El certificado del servidor es de la IP anterior | Cerrar y volver a abrir la galería: se rehace con la misma CA, sin reinstalar nada en los móviles. Mejor reservarle la IP en el router |
| En el móvil, *Compartir* dice que hace falta el candado | La galería va por HTTP: el navegador solo deja compartir archivos con HTTPS (o en el propio equipo) | `--red --https` (o casilla *HTTPS* en el panel) e instalar una vez el certificado de casa; mientras, *Descargar* |
| *Compartir* pide tocar otra vez, o va de 10 en 10 | El navegador exige un toque reciente (y cargar las fotos tarda) y deja 10 archivos y 50 MB por vez | Normal: tocar *Compartir* de nuevo para cada tanda; la siguiente se carga mientras tanto |
| «N no se pueden compartir desde el navegador» | Más de 50 MB (vídeos largos) o un tipo que el navegador no comparte (HEIC, AVI, MKV, AAC…) | *Descargar* y compartirlas desde la galería del móvil |
| El .zip de la galería da «ha caducado» o «ha cambiado» | La dirección del .zip vale una hora, y no si un archivo ha cambiado desde que se pidió | Volver a pulsar *Descargar* |
| No aparecen las fotos de WhatsApp en la galería | Van en su vista aparte | Botón *WhatsApp* de la galería |
| Faltan vídeos cortos en *Vídeos* | Los de menos de 5 s van en su propia categoría | Botón *Fotos en movimiento* de la galería (o *Todo*) |
| No sale el botón *Fotos en movimiento* | No hay vídeos de menos de 5 s, se está en la vista WhatsApp o la galería es anterior a esta categoría | Volver a generarla: `galeria <biblioteca>` (no hace falta `--regenerar`) |
| Una foto borrada a mano ha vuelto | La importación incremental trae lo que falta | Quitarla con *Limpiar repetidas* (papelera + no reimportar) |
| Fotos con *Fecha dudosa* | Sin EXIF ni fecha en el nombre: se usó la del archivo | Normal en fotos reenviadas o descargadas. Si vienen de Google, el JSON del Takeout o una fusión con la copia buena lo arreglan |
| Vídeos `SIN_CAMBIOS` o fotos que pesan igual | Recomprimir no compensaba | Correcto: se conserva el original tal cual |
| La GPU falla (`--hw`) | Codificador no disponible o driver | Se repite por software solo; o `--hw no` |
| Se cortó la luz / Ctrl+C a mitad | — | Volver a lanzar el mismo comando: no quedan archivos a medias y sigue donde iba |
| «database is locked» o va lento al empezar | Otra ejecución (o el panel) usando la misma biblioteca | Una ejecución a la vez por biblioteca |
| Movió el Takeout o la carpeta de origen | — | Relanzar con la ruta nueva: lo ya importado se reconoce por MD5 (la primera vez relee los archivos) |
| Muchas `parecidas` tras fusionar | Ráfagas o fotos muy similares que no son copias | Revisarlas en *Limpiar repetidas* |

Si el problema no está aquí: lee la salida completa (los avisos dicen qué falta), el
informe CSV de la ejecución (`ERROR` con su detalle) y, para dudas de diseño,
`utilidades/fotos/doc/ARQUITECTURA.md`.
