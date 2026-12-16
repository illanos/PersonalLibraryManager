# Notas

Una de las utilidades de [PersonalLibraryManager](../../README.md): tu libreta personal, con notas de
**texto**, **imágenes** y **notas de voz**, en una página web que funciona en tu equipo y no sube
nada a ningún sitio.

- **Apunta** escribiendo, pegando o soltando imágenes, o **grabando tu voz** desde la propia página.
  Una nota puede llevar las tres cosas.
- **Categorías**: ponle una o varias a cada nota, filtra por ellas o agrupa la vista por categoría.
- **Busca** en títulos, textos, categorías y nombres de archivo, sin distinguir mayúsculas ni acentos;
  con `"frase exacta"` y `-palabra` para excluir.
- **Organiza**: fija arriba lo importante, ponle color, archiva lo que ya no usas, y elige varias notas
  a la vez para moverlas de golpe.
- **Listas con casillas**: las líneas que empiezan por ☐ o ☑ se marcan pulsándolas.
- **Trae tus notas de Google Keep**, con sus listas, etiquetas, colores, fechas, imágenes y audios.
- **Se guarda solo** mientras escribes. Si tienes la misma nota abierta en dos ventanas, no se pisan.
- **Papelera**: nada se borra sin querer; todo se puede deshacer o restaurar.
- **Copia de seguridad** en un ZIP, desde la página o la terminal.
- También **desde la terminal**: crear, buscar, editar y ordenar notas.

## Instalación

Solo necesitas **Python 3.10 o superior**; no hay dependencias obligatorias.

| Paquete | Para qué | ¿Obligatorio? |
|---|---|---|
| `Pillow` | Miniaturas, para que la página vaya ligera con muchas fotos, y reducir las imágenes al importar | No: sin él se usa la imagen original |
| [ffmpeg](https://ffmpeg.org) | Pasar a M4A las notas de voz de Google Keep al importarlas | No: sin él, esas notas no se importan |

```powershell
pip install Pillow                    # opcional
pip install -e utilidades/notas       # opcional: el comando `notas` en la terminal
```

## Primeros pasos

Doble clic en **`notas.bat`**, en la raíz del repositorio (Windows), o

```powershell
cd utilidades/notas/src
python -m notas abrir
```

Se abre `http://127.0.0.1:8790/` en el navegador. La primera vez que grabes, el navegador te pedirá
permiso para usar el micrófono. Cierra la ventana de la consola para apagarlo.

| Tecla | Qué hace |
|---|---|
| `n` | Nota nueva |
| `/` | Buscar |
| `Esc` | Cerrar la nota (se guarda sola) o quitar la selección |
| `Mayús` + clic en ✓ | Elegir todas desde la última elegida |

## Dónde se guardan

En la carpeta `Notas` de tu usuario (`C:\Users\Tú\Notas`), **fuera del repositorio**:

```
Notas/
├── notas.sqlite     los textos, categorías, colores…
├── adjuntos/        imágenes y notas de voz, por año y mes, tal cual las añadiste (al importar, reducidas)
├── copias/          copias de seguridad
└── clave-red.txt    solo si las abres con --tailscale: la clave para el móvil
```

Para usar otra carpeta (por ejemplo, una que se sincronice o en otro disco): `--cuaderno CARPETA` o la
variable de entorno `NOTAS_CUADERNO`. No abras el mismo cuaderno desde dos equipos a la vez.

## Desde la terminal

Con el paquete instalado, `notas` equivale a `python -m notas`.

```powershell
# Crear
notas nueva "Llamar al dentista" --categoria Salud --fijar
notas nueva "Plano del garaje" --titulo "Garaje" --adjunto C:\fotos\plano.jpg --categoria Casa

# Buscar y ver
notas listar --buscar "instalador cocina"
notas listar --categoria Casa --tipo voz
notas ver 12

# Cambiar
notas editar 12 --anadir "Presupuesto: 300 €" --color menta
notas editar 12 --poner-categoria Cocina --archivar
notas borrar 12              # a la papelera
notas restaurar 12

# Categorías y copia de seguridad
notas categorias --renombrar Cocina Reformas
notas copia D:\copias
```

`notas <comando> -h` enseña todas las opciones.

## Importar de Google Keep

1. Pide tus datos en [takeout.google.com](https://takeout.google.com) marcando solo **Keep** (Conservar) y
   descomprime el ZIP.
2. Mira qué se importaría, sin escribir nada: `notas importar "D:\Takeout" --simular`
3. Impórtalas: `notas importar "D:\Takeout"` (en otra carpeta, `--cuaderno CARPETA`).

Se conservan el título, el texto, las listas con lo que está marcado, las etiquetas (como categorías), el
color, si estaba fijada, archivada o en la papelera, las fechas, las imágenes y las notas de voz. Además,
en los detalles de cada nota: los enlaces con el título de su página, con quién se compartió y si tenía
recordatorio. El formato del texto (negrita, subrayado…) no se conserva.

Las imágenes se guardan a 1920 píxeles y calidad 80, de sobra para verlas en pantalla: `--lado` y
`--calidad` lo cambian, y `--lado 0` las deja como están. Puedes repetir la importación con un Takeout más
nuevo: solo añade las notas que falten. El Takeout no se toca.

## Desde el móvil, fuera de casa (Tailscale)

Con [Tailscale](https://tailscale.com) (gratis para uso personal) puedes abrir las notas desde el móvil
estés donde estés, sin abrir nada a internet: Tailscale une tus equipos en una red privada cifrada de
punta a punta, y nadie más llega a ella.

1. Instala Tailscale en el equipo de las notas y en el móvil, y entra en los dos con la misma cuenta.
2. Abre las notas con `notas abrir --tailscale`. Escribe dos cosas:
   - La dirección para el móvil, `https://<equipo>.<tu-tailnet>.ts.net:8443/?clave=…`. Ábrela tal
     cual una vez (lleva una clave, que el móvil recuerda) y guárdala en favoritos o en la pantalla
     de inicio.
   - La primera vez, la orden que las publica en tu red de Tailscale. Lánzala una vez en ese equipo
     (se mantiene al reiniciar): `tailscale serve --bg --https=8443 http://127.0.0.1:8790`. Si
     Tailscale pide activar los certificados HTTPS, acéptalo.

Va con HTTPS (con candado y sin instalar nada), así que también puedes grabar notas de voz desde el móvil.
Desde fuera no se puede vaciar la papelera, eliminar notas para siempre ni descargar la copia completa:
eso sigue solo en el equipo de las notas. `--nueva-clave` cambia la clave si la dirección acaba donde
no debe. El servidor sigue escuchando solo en `127.0.0.1`: llega `tailscale serve`, no internet.

## Copia de seguridad

**Descargar copia** (abajo a la izquierda en la página) o `notas copia`. El ZIP lleva todo, incluido
un `notas.json` legible sin el programa. Para restaurarla, descomprímela en una carpeta vacía y ábrela
con `notas abrir --cuaderno "<esa carpeta>"`.

## Límites

- Es para **este equipo**: no se sincroniza entre ordenadores. Desde el móvil u otro equipo, solo con
  Tailscale (ver arriba).
- La búsqueda **no entra en lo que se dice** en las notas de voz (no las transcribe): ponles un título.
- Las imágenes **HEIC** del iPhone no se ven en los navegadores: guárdalas antes como JPEG.

## Pruebas

```powershell
cd utilidades/notas
python -m unittest discover -s tests -t .
```

## Más información

[doc/ARQUITECTURA.md](doc/ARQUITECTURA.md) explica cómo está hecho y por qué, y [MAPA.md](MAPA.md), dónde
está cada cosa en el código.

## Licencia

[MIT](../../LICENSE)
