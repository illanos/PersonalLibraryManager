"""ZIP con lo seleccionado en la galería, escrito al vuelo.

La galería deja elegir varias fotos, vídeos y audios y descargarlos de una vez; servidor.py
manda este ZIP. Sin comprimir (fotos y vídeos ya lo están: solo se tardaría más) y sin archivo
temporal: se escribe directamente en la conexión. Al no comprimir, el tamaño del ZIP se sabe
antes de empezar y se anuncia (`Content-Length`): el navegador enseña cuánto falta.

No se usa `zipfile` porque, cuando escribe en algo que no se puede rebobinar (la conexión),
pone el CRC y el tamaño de cada archivo *detrás* de él («data descriptor»), y hay
descompresores que no lo aceptan en archivos sin comprimir (los de Java, en Android). Aquí el
CRC de cada archivo se calcula leyéndolo justo antes de mandarlo (la segunda lectura ya sale de
la caché del sistema), y todo va en su cabecera. ZIP64 solo si hace falta: archivos o ZIP de
4 GB o más, o 65.535 archivos o más.
"""

import os
import re
import struct
import time
import unicodedata
import zlib
from pathlib import Path
from urllib.parse import quote

LIMITE = 0xFFFFFFFF          # desde aquí (tamaño o posición), ZIP64
LIMITE_ENTRADAS = 0xFFFF     # y desde aquí (número de archivos), también
MAXIMO_32, MAXIMO_16 = 0xFFFFFFFF, 0xFFFF   # «mira el registro ZIP64»
TAM_BLOQUE = 1024 * 1024
NOMBRE_UTF8 = 0x0800         # bit 11: los nombres van en UTF-8
_RE_NO_VALE = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]+')   # lo que Windows no admite en un nombre


def nombres_unicos(rutas) -> list:
    """Nombre de cada archivo dentro del ZIP: sin carpetas y sin repetirse (sin distinguir
    mayúsculas, como Windows): IMG_0001.jpg, IMG_0001 (2).jpg…"""
    vistos, nombres = set(), []
    for ruta in rutas:
        ruta = Path(ruta)
        nombre, n = ruta.name, 1
        while nombre.lower() in vistos:
            n += 1
            nombre = f"{ruta.stem} ({n}){ruta.suffix}"
        vistos.add(nombre.lower())
        nombres.append(nombre)
    return nombres


def nombre_descarga(texto: str) -> str:
    """Nombre del .zip a partir del que propone la página, sin nada que Windows no admita."""
    limpio = re.sub(r"\s+", " ", _RE_NO_VALE.sub(" ", texto or "")).strip(" .")
    return (limpio[:100].strip(" .") or "fotos") + ".zip"


def cabecera_disposicion(nombre: str) -> str:
    """`Content-Disposition` para descargar `nombre` (ya limpio, ver `nombre_descarga`):
    en ASCII para los navegadores antiguos y en UTF-8 para los demás."""
    ascii_ = unicodedata.normalize("NFKD", nombre).encode("ascii", "ignore").decode("ascii")
    ascii_ = re.sub(r"\s+", " ", ascii_).strip()
    return f"attachment; filename=\"{ascii_ or 'fotos.zip'}\"; filename*=UTF-8''{quote(nombre)}"


def _fecha_dos(mtime: float) -> tuple:
    """(hora, fecha) en el formato de MS-DOS que usa el ZIP (de 1980 a 2107, cada 2 s)."""
    try:
        t = time.localtime(mtime)
    except (OverflowError, OSError, ValueError):
        t = None
    if t is None or not 1980 <= t.tm_year <= 2107:
        return 0, (1 << 5) | 1                        # 1 de enero de 1980
    return ((t.tm_hour << 11) | (t.tm_min << 5) | (t.tm_sec // 2),
            ((t.tm_year - 1980) << 9) | (t.tm_mon << 5) | t.tm_mday)


class _Entrada:
    __slots__ = ("ruta", "nombre", "tamano", "mtime_ns", "hora", "fecha")

    def __init__(self, ruta: Path, nombre: str):
        st = ruta.stat()
        self.ruta, self.nombre = ruta, nombre.encode("utf-8")
        self.tamano, self.mtime_ns = st.st_size, st.st_mtime_ns
        self.hora, self.fecha = _fecha_dos(st.st_mtime)


def _local(e: _Entrada, crc: int, posicion: int) -> bytes:
    """Cabecera local de un archivo (sin comprimir): con su CRC y sus tamaños."""
    grande = e.tamano >= LIMITE
    extra = struct.pack("<HHQQ", 1, 16, e.tamano, e.tamano) if grande else b""
    version = 45 if grande or posicion >= LIMITE else 20
    tam = MAXIMO_32 if grande else e.tamano
    return struct.pack("<IHHHHHIIIHH", 0x04034B50, version, NOMBRE_UTF8, 0, e.hora, e.fecha,
                       crc, tam, tam, len(e.nombre), len(extra)) + e.nombre + extra


def _central(e: _Entrada, crc: int, posicion: int) -> bytes:
    """Entrada del directorio central: lo mismo y dónde empieza la cabecera local."""
    grande, lejos = e.tamano >= LIMITE, posicion >= LIMITE
    campos = [e.tamano, e.tamano] * grande + [posicion] * lejos   # en este orden (ZIP64)
    extra = struct.pack(f"<HH{len(campos)}Q", 1, 8 * len(campos), *campos) if campos else b""
    version = 45 if campos else 20
    tam = MAXIMO_32 if grande else e.tamano
    return struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, version, version, NOMBRE_UTF8, 0,
                       e.hora, e.fecha, crc, tam, tam, len(e.nombre), len(extra), 0, 0, 0, 0,
                       MAXIMO_32 if lejos else posicion) + e.nombre + extra


def _final(n: int, inicio: int, tam: int) -> bytes:
    """Fin del ZIP: cuántos archivos hay y dónde está el directorio central (`inicio`, `tam`)."""
    zip64 = b""
    if n >= LIMITE_ENTRADAS or inicio >= LIMITE or tam >= LIMITE:
        zip64 = (struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, 45, 45, 0, 0, n, n, tam, inicio)
                 + struct.pack("<IIQI", 0x07064B50, 0, inicio + tam, 1))
    return zip64 + struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, min(n, MAXIMO_16),
                               min(n, MAXIMO_16), min(tam, MAXIMO_32), min(inicio, MAXIMO_32), 0)


def _leer(e: _Entrada, salida=None) -> int:
    """CRC de los `tamano` bytes del archivo (y, con `salida`, los escribe en ella)."""
    crc, restante = 0, e.tamano
    with open(e.ruta, "rb") as f:
        while restante:
            bloque = f.read(min(TAM_BLOQUE, restante))
            if not bloque:
                raise OSError(f"{e.ruta.name} ha cambiado durante la descarga")
            crc = zlib.crc32(bloque, crc)
            if salida is not None:
                salida.write(bloque)
            restante -= len(bloque)
    return crc


class Zip:
    """Un ZIP por mandar: qué archivos lleva, cómo se llaman dentro y cuánto ocupará."""

    def __init__(self, rutas, nombre: str = "fotos.zip"):
        rutas = [Path(r) for r in rutas]
        self.nombre = nombre
        self.entradas = [_Entrada(r, n) for r, n in zip(rutas, nombres_unicos(rutas))]
        posicion = central = 0
        for e in self.entradas:
            central += len(_central(e, 0, posicion))
            posicion += len(_local(e, 0, posicion)) + e.tamano
        self.bytes_archivos = sum(e.tamano for e in self.entradas)
        self.tamano = posicion + central + len(_final(len(self.entradas), posicion, central))

    def vigente(self) -> bool:
        """¿Siguen todos los archivos como cuando se calculó el tamaño?"""
        try:
            return all((st := os.stat(e.ruta)).st_size == e.tamano
                       and st.st_mtime_ns == e.mtime_ns for e in self.entradas)
        except OSError:
            return False

    def escribir(self, salida):
        """Escribe el ZIP en `salida`: exactamente `tamano` bytes. Si un archivo cambia por el
        camino, OSError (mejor una descarga cortada que un ZIP con un archivo estropeado)."""
        posicion, central = 0, []
        for e in self.entradas:
            crc = _leer(e)                           # primera lectura: el CRC
            cabecera = _local(e, crc, posicion)
            salida.write(cabecera)
            if _leer(e, salida) != crc:              # segunda: el contenido
                raise OSError(f"{e.ruta.name} ha cambiado durante la descarga")
            central.append(_central(e, crc, posicion))
            posicion += len(cabecera) + e.tamano
        directorio = b"".join(central)
        salida.write(directorio + _final(len(self.entradas), posicion, len(directorio)))
