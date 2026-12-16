"""Servidor local de las notas: la página web y su API.

Solo para este equipo y solo para su propia página:
  - Escucha en 127.0.0.1 y rechaza cabeceras Host que no sean locales ("DNS rebinding").
  - La API y los adjuntos solo responden a la propia página (Sec-Fetch-Site): otra web no
    puede ni incrustar tus imágenes.
  - Todo lo que cambia algo exige el mismo origen y un token secreto de esta ejecución, que
    solo puede leer la propia página: otra web no puede provocarlo (CSRF).
  - Los adjuntos se sirven con el tipo comprobado al guardarlos, y la página con una CSP
    que solo admite su propio código.
  - Tailscale (`tailscale="equipo.tailnet.ts.net"`, `abrir --tailscale`): para abrirlas
    desde fuera de casa. Sigue escuchando solo en 127.0.0.1; `tailscale serve` las publica
    en la tailnet del usuario con HTTPS y reenvía aquí cada petición con ese nombre en el
    Host. A esas peticiones se les pide además la clave del cuaderno (`?clave=` en la
    dirección, que se guarda en una cookie) y no pueden vaciar la papelera, descargar la
    copia completa ni eliminar para siempre (salvo una nota vacía, que la página descarta
    al cerrarla). Una petición reenviada por un proxy (cabeceras X-Forwarded-…) que no
    llegue con ese nombre no se atiende.

API (JSON): GET /api/estado, /api/notas, /api/notas/ID, /api/copia · POST /api/notas,
/api/notas/ID/adjuntos (el archivo tal cual), /api/lote, /api/categorias,
/api/adjuntos/ID/quitar|recuperar, /api/papelera/vaciar · PATCH /api/notas/ID,
/api/categorias/ID · DELETE /api/categorias/ID.
"""

import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import sys
import tempfile
import urllib.request
import threading
import webbrowser
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import __version__
from . import adjuntos as adj
from .copia import escribir_copia, nombre_copia
from .cuaderno import COLORES, Cuaderno
from .errores import AdjuntoNoValido, Conflicto, ErrorNotas, NoEncontrada

PUERTO = 8790
CABECERA_TOKEN = "X-Notas-Token"
TOKEN = secrets.token_urlsafe(24)      # de esta ejecución (anti-CSRF)
PLANTILLAS = Path(__file__).with_name("plantillas")
ESTATICOS = {
    "notas.html": "text/html; charset=utf-8", "notas.css": "text/css; charset=utf-8",
    "notas.js": "text/javascript; charset=utf-8", "icono.svg": "image/svg+xml",
}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; "
       "media-src 'self' blob:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'none'")
MAX_JSON = 4 * 1024 * 1024
MAX_DESCARTAR = 64 * 1024 * 1024
TAM_BLOQUE = 256 * 1024
_RE_RANGO = re.compile(r"bytes=(\d*)-(\d*)")

# Desde otros equipos (Tailscale)
ARCHIVO_CLAVE = "clave-red.txt"          # en la carpeta del cuaderno
_RE_CLAVE = re.compile(r"[A-Za-z0-9_-]{16,64}")
COOKIE_CLAVE = "notas_clave"
DURACION_COOKIE = 365 * 24 * 3600
# Las pone un proxy (tailscale serve, cloudflared, nginx…): la petición viene de otro equipo
# aunque llegue desde 127.0.0.1. Un navegador no las manda nunca por su cuenta.
CABECERAS_PROXY = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "Forwarded",
                   "X-Real-IP", "Tailscale-User-Login", "Cf-Connecting-IP")
# Lo que solo se puede hacer en el equipo de las notas (borrar mucho de una vez, llevárselo todo)
SOLO_EN_ESTE_EQUIPO = {"_vaciar", "_copia"}


def es_local(nombre_host: str) -> bool:
    nombre = (nombre_host or "").strip("[]").lower()
    if nombre == "localhost":
        return True
    try:
        return ipaddress.ip_address(nombre).is_loopback
    except ValueError:
        return False


def _iguales(a: str, b: str) -> bool:
    """Compara secretos en tiempo constante (admite texto no ASCII sin fallar)."""
    return hmac.compare_digest(a.encode("utf-8", "replace"), b.encode("utf-8", "replace"))


def clave_red(carpeta: Path, nueva: bool = False) -> str:
    """La clave para abrir las notas de `carpeta` desde otros equipos (Tailscale).

    Se guarda en `<cuaderno>/clave-red.txt` para que el enlace guardado en el móvil siga
    valiendo; `nueva=True` la cambia y los equipos que tenían la anterior dejan de entrar.
    Si no se puede guardar, vale solo hasta cerrar las notas.
    """
    ruta = Path(carpeta) / ARCHIVO_CLAVE
    if not nueva:
        try:
            clave = ruta.read_text(encoding="utf-8").strip()
            if _RE_CLAVE.fullmatch(clave):
                return clave
        except OSError:
            pass
    clave = secrets.token_urlsafe(12)
    try:
        tmp = ruta.with_name(ruta.name + ".part")
        tmp.write_text(clave + "\n", encoding="utf-8")
        os.replace(tmp, ruta)
    except OSError as exc:
        print(f"Aviso: no se pudo guardar la clave ({exc}); vale solo hasta cerrar las notas.")
    return clave


class PeticionNoValida(Exception):
    def __init__(self, estado: HTTPStatus, texto: str, codigo: str = None):
        super().__init__(texto)
        self.estado, self.codigo = estado, codigo


class _Cuerpo:
    """El cuerpo de una petición, sabiendo cuánto queda por leer."""

    def __init__(self, flujo, longitud: int):
        self.flujo, self.pendiente = flujo, longitud

    def read(self, n: int) -> bytes:
        n = min(n, self.pendiente)
        datos = self.flujo.read(n) if n > 0 else b""
        self.pendiente -= len(datos)
        return datos


class ManejadorNotas(BaseHTTPRequestHandler):
    cuaderno: Cuaderno = None          # lo pone crear_servidor en una subclase
    server_version = "Notas"
    timeout = 120
    remoto = False                     # la petición llega de otro equipo (por Tailscale)
    _poner_cookie = False

    RUTAS = [
        ("GET", r"/", "_pagina"),
        ("GET", r"/estaticos/([a-z]+\.[a-z]+)", "_estatico"),
        ("GET", r"/api/estado", "_estado"),
        ("GET", r"/api/notas", "_listar"),
        ("POST", r"/api/notas", "_crear"),
        ("GET", r"/api/notas/(\d{1,15})", "_nota"),
        ("PATCH", r"/api/notas/(\d{1,15})", "_editar"),
        ("POST", r"/api/notas/(\d{1,15})/adjuntos", "_adjuntar"),
        ("POST", r"/api/lote", "_lote"),
        ("POST", r"/api/adjuntos/(\d{1,15})/(quitar|recuperar)", "_quitar_adjunto"),
        ("POST", r"/api/categorias", "_crear_categoria"),
        ("PATCH", r"/api/categorias/(\d{1,15})", "_renombrar_categoria"),
        ("DELETE", r"/api/categorias/(\d{1,15})", "_borrar_categoria"),
        ("POST", r"/api/papelera/vaciar", "_vaciar"),
        ("GET", r"/api/copia", "_copia"),
        ("GET", r"/adjuntos/(\d{1,15})", "_adjunto"),
        ("GET", r"/adjuntos/(\d{1,15})/miniatura", "_miniatura"),
    ]

    def log_message(self, formato, *args):      # sin una línea por cada petición
        pass

    # --- despacho y seguridad ---

    def do_GET(self):
        self._despachar("GET")

    def do_POST(self):
        self._despachar("POST")

    def do_PATCH(self):
        self._despachar("PATCH")

    def do_DELETE(self):
        self._despachar("DELETE")

    def _despachar(self, metodo: str):
        try:
            longitud = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            longitud = 0
        self.cuerpo = _Cuerpo(self.rfile, max(0, longitud))
        self.remoto = self._poner_cookie = False     # la conexión puede traer varias peticiones
        try:
            url = urlsplit(self.path)
            self.consulta = parse_qs(url.query)
            self._comprobar(metodo, url.path)
            for metodo_ruta, patron, nombre in self.RUTAS:
                m = re.fullmatch(patron, url.path) if metodo_ruta == metodo else None
                if m and self.remoto and nombre in SOLO_EN_ESTE_EQUIPO:
                    raise PeticionNoValida(HTTPStatus.FORBIDDEN, "Esto solo se puede hacer en "
                                           "el equipo de las notas", "remoto")
                if m:
                    return getattr(self, nombre)(*m.groups())
            raise PeticionNoValida(HTTPStatus.NOT_FOUND, "No existe")
        except PeticionNoValida as exc:
            self._error(exc.estado, str(exc), exc.codigo)
        except Conflicto as exc:
            self._json({"error": str(exc), "nota": exc.nota}, HTTPStatus.CONFLICT)
        except NoEncontrada as exc:
            self._error(HTTPStatus.NOT_FOUND, str(exc))
        except AdjuntoNoValido as exc:
            self._error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, str(exc))
        except ErrorNotas as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
        except (ConnectionError, TimeoutError):
            raise                    # el navegador ha cortado: no hay a quién responder
        except (OSError, sqlite3.Error) as exc:
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"No se ha podido guardar: {exc}")

    def _comprobar(self, metodo: str, ruta: str):
        host = self.headers.get("Host", "")
        nombre = re.sub(r":\d+$", "", host).strip("[]").lower()
        tailscale = getattr(self.server, "tailscale", None)
        if tailscale and nombre == tailscale and es_local(self.client_address[0]):
            self.remoto = True                 # por tailscale serve, desde otro equipo
            if not self._clave_valida(metodo):
                raise PeticionNoValida(HTTPStatus.FORBIDDEN, "Falta la clave: abre la "
                                       "dirección completa que muestra Notas", "clave")
        elif not es_local(nombre):
            raise PeticionNoValida(HTTPStatus.FORBIDDEN, "Host no permitido")
        elif any(self.headers.get(cabecera) is not None for cabecera in CABECERAS_PROXY):
            raise PeticionNoValida(HTTPStatus.FORBIDDEN, "Petición reenviada desde otro "
                                   "equipo: abre la dirección que muestra Notas")
        sitio = self.headers.get("Sec-Fetch-Site", "same-origin")
        if ruta.startswith(("/api/", "/adjuntos/")) and sitio not in ("same-origin", "none"):
            raise PeticionNoValida(HTTPStatus.FORBIDDEN, "Petición de otra web")
        if metodo == "GET":
            return
        origen = self.headers.get("Origin")
        if (not origen or urlsplit(origen).netloc.lower() != host.lower()
                or sitio != "same-origin"):
            raise PeticionNoValida(HTTPStatus.FORBIDDEN, "Petición de otra web")
        if not hmac.compare_digest(self.headers.get(CABECERA_TOKEN, "").encode(), TOKEN.encode()):
            # La página se abrió con una ejecución anterior: pide el token y reintenta
            raise PeticionNoValida(HTTPStatus.FORBIDDEN, "Token caducado", "token")

    def _clave_valida(self, metodo: str) -> bool:
        """La clave en la cookie o en `?clave=` al abrir la página (y entonces se guarda en
        la cookie, para lo demás)."""
        clave = getattr(self.server, "clave", None)
        if not clave:
            return False
        try:
            galletas = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            galletas = SimpleCookie()
        galleta = galletas.get(COOKIE_CLAVE)
        if galleta is not None and _iguales(galleta.value, clave):
            return True
        en_url = self.consulta.get("clave", [""])[0]
        if metodo == "GET" and en_url and _iguales(en_url, clave):
            self._poner_cookie = True
            self.server.anotar_equipo(self._quien())
            return True
        return False

    def _quien(self) -> str:
        """Desde dónde llega por Tailscale, para el aviso de la consola: la IP y el usuario
        que pone tailscale serve (que quita los que mande el cliente)."""
        ip = re.sub(r"[^\w.:]", "", (self.headers.get("X-Forwarded-For") or "").split(",")[-1])
        usuario = re.sub(r"[^\w.@+-]", "", self.headers.get("Tailscale-User-Login") or "")
        return f"{ip[:64] or '?'} ({usuario[:120]})" if usuario else (ip[:64] or "?")

    # --- entrada y salida ---

    def _longitud(self, maximo: int) -> int:
        longitud = self.cuerpo.pendiente
        if not longitud:
            raise PeticionNoValida(HTTPStatus.LENGTH_REQUIRED, "La petición está vacía")
        if longitud > maximo:
            raise PeticionNoValida(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                                   f"Demasiado grande (máximo {maximo // 1024 // 1024} MB)")
        return longitud

    def _cuerpo(self) -> dict:
        if "application/json" not in self.headers.get("Content-Type", ""):
            raise PeticionNoValida(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Se esperaba JSON")
        try:
            datos = json.loads(self.cuerpo.read(self._longitud(MAX_JSON)))
        except ValueError:
            raise PeticionNoValida(HTTPStatus.BAD_REQUEST, "JSON no válido") from None
        if not isinstance(datos, dict):
            raise PeticionNoValida(HTTPStatus.BAD_REQUEST, "Se esperaba un objeto JSON")
        return datos

    def _cabeceras(self, tipo: str, tamano: int, estado=HTTPStatus.OK, **otras):
        self.send_response(estado)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(tamano))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        otras.setdefault("Cache_Control", "no-cache")
        for nombre, valor in otras.items():
            self.send_header(nombre.replace("_", "-"), valor)
        if self._poner_cookie:             # por Tailscale siempre va cifrada: Secure
            self._poner_cookie = False
            self.send_header("Set-Cookie", f"{COOKIE_CLAVE}={self.server.clave}; "
                             f"Max-Age={DURACION_COOKIE}; Path=/; HttpOnly; Secure; "
                             "SameSite=Strict")
        self.end_headers()

    def _json(self, datos, estado=HTTPStatus.OK):
        cuerpo = json.dumps(datos, ensure_ascii=False).encode("utf-8", "replace")
        self._cabeceras("application/json; charset=utf-8", len(cuerpo), estado,
                        Cache_Control="no-store")
        self.wfile.write(cuerpo)

    def _error(self, estado, texto: str, codigo: str = None):
        # Si se cierra la conexión con cuerpo sin leer, el navegador ve «conexión cortada»
        # en vez del mensaje: se descarta lo que quede, con un límite
        try:
            if 0 < self.cuerpo.pendiente <= MAX_DESCARTAR:
                self.connection.settimeout(5)
                while self.cuerpo.read(TAM_BLOQUE):
                    pass
        except OSError:
            pass
        self._json({"error": texto, "codigo": codigo}, estado)

    # --- página ---

    def _pagina(self):
        self._estatico("notas.html")

    def _estatico(self, nombre: str):
        if nombre not in ESTATICOS:
            raise PeticionNoValida(HTTPStatus.NOT_FOUND, "No existe")
        cuerpo = (PLANTILLAS / nombre).read_bytes()
        self._cabeceras(ESTATICOS[nombre], len(cuerpo), Content_Security_Policy=CSP)
        self.wfile.write(cuerpo)

    # --- notas ---

    def _estado(self):
        self._json({"app": "notas", "version": __version__, "token": TOKEN,
                    "cuaderno": str(self.cuaderno.carpeta), "colores": COLORES,
                    "max_adjunto": adj.MAX_BYTES, "remoto": self.remoto,
                    "tailscale": getattr(self.server, "tailscale", None) is not None,
                    **self.cuaderno.estado()})

    def _listar(self):
        def uno(nombre, defecto=None):
            return self.consulta.get(nombre, [defecto])[0]
        categoria = uno("categoria")
        if categoria is not None and not re.fullmatch("[0-9]{1,15}", categoria):
            raise ErrorNotas("Categoría no válida")
        notas = self.cuaderno.listar(
            uno("vista", "activas"), uno("buscar", ""),
            int(categoria) if categoria is not None else None,
            uno("tipo") or None, uno("orden", "modificada"))
        self._json({"notas": notas})

    def _nota(self, id_nota):
        self._json(self.cuaderno.nota(int(id_nota)))

    def _crear(self):
        campos = self._campos(self._cuerpo(), "titulo", "texto", "color", "fijada", "categorias")
        self._json(self.cuaderno.crear(**campos), HTTPStatus.CREATED)

    @staticmethod
    def _campos(datos: dict, *admitidos) -> dict:
        return {c: datos[c] for c in admitidos if c in datos}

    def _editar(self, id_nota):
        campos = self._campos(self._cuerpo(), "version", "titulo", "texto", "color", "fijada",
                              "archivada", "categorias")
        self._json(self.cuaderno.editar(int(id_nota), **campos))

    def _lote(self):
        datos = self._cuerpo()
        accion, ids = datos.get("accion"), datos.get("ids")
        if accion == "eliminar" and self.remoto and not self.cuaderno.vacias(ids):
            raise PeticionNoValida(HTTPStatus.FORBIDDEN, "Eliminar para siempre solo se puede "
                                   "en el equipo de las notas", "remoto")
        if accion == "eliminar":
            cambiadas = self.cuaderno.eliminar(ids)
        else:
            cambiadas = self.cuaderno.lote(ids, accion, datos.get("valor"))
        self._json({"cambiadas": cambiadas})

    def _vaciar(self):
        self._json({"borradas": self.cuaderno.vaciar_papelera(self._cuerpo().get("confirmar"))})

    # --- categorías ---

    def _crear_categoria(self):
        self._json(self.cuaderno.crear_categoria(self._cuerpo().get("nombre")),
                   HTTPStatus.CREATED)

    def _renombrar_categoria(self, id_categoria):
        self._json(self.cuaderno.renombrar_categoria(int(id_categoria),
                                                     self._cuerpo().get("nombre")))

    def _borrar_categoria(self, id_categoria):
        self.cuaderno.borrar_categoria(int(id_categoria))
        self._json({"ok": True})

    # --- adjuntos ---

    def _adjuntar(self, id_nota):
        """El cuerpo es el archivo; nombre y duración van en cabeceras."""
        longitud = self._longitud(adj.MAX_BYTES)
        adjunto = self.cuaderno.adjuntar(
            int(id_nota), self.cuerpo, unquote(self.headers.get("X-Nombre", "")),
            self.headers.get("Content-Type", ""), self.headers.get("X-Duracion"), longitud)
        self._json(adjunto, HTTPStatus.CREATED)

    def _quitar_adjunto(self, id_adjunto, accion):
        self._json(self.cuaderno.quitar_adjunto(int(id_adjunto), accion == "quitar"))

    def _adjunto(self, id_adjunto):
        adjunto = self.cuaderno.adjunto(int(id_adjunto))
        disposicion = "attachment" if "descargar" in self.consulta else "inline"
        self._archivo(adjunto["ruta"], adjunto["mime"],
                      f"{disposicion}; filename*=UTF-8''{quote(adjunto['nombre'])}")

    def _miniatura(self, id_adjunto):
        adjunto = self.cuaderno.adjunto(int(id_adjunto))
        if adjunto["tipo"] != adj.IMAGEN:
            raise NoEncontrada("Solo las imágenes tienen miniatura")
        mini = adj.miniatura(self.cuaderno.carpeta, adjunto["archivo"])
        self._archivo(mini or adjunto["ruta"], "image/webp" if mini else adjunto["mime"], "inline")

    def _archivo(self, ruta: Path, mime: str, disposicion: str):
        """Sirve un archivo, entero o el rango pedido (necesario para saltar en un audio)."""
        try:
            tamano = os.path.getsize(ruta)
        except OSError:
            raise NoEncontrada("El archivo ya no está en el cuaderno") from None
        comunes = {"Content_Disposition": disposicion, "Accept_Ranges": "bytes",
                   "Cache_Control": "private, max-age=31536000, immutable"}
        m = _RE_RANGO.fullmatch((self.headers.get("Range") or "").strip())
        if not m or m.groups() == ("", ""):
            inicio, fin, estado = 0, tamano - 1, HTTPStatus.OK
        else:
            desde, hasta = m.groups()
            if desde == "":                                # bytes=-N: los últimos N
                inicio, fin = max(0, tamano - int(hasta)), tamano - 1
            else:
                inicio, fin = int(desde), min(int(hasta or tamano), tamano - 1)
            if inicio > fin:
                return self._cabeceras(mime, 0, HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE,
                                       Content_Range=f"bytes */{tamano}")
            estado = HTTPStatus.PARTIAL_CONTENT
            comunes["Content_Range"] = f"bytes {inicio}-{fin}/{tamano}"
        with open(ruta, "rb") as f:
            self._cabeceras(mime, fin - inicio + 1, estado, **comunes)
            f.seek(inicio)
            restante = fin - inicio + 1
            while restante > 0 and (bloque := f.read(min(TAM_BLOQUE, restante))):
                self.wfile.write(bloque)
                restante -= len(bloque)

    # --- copia de seguridad ---

    def _copia(self):
        with tempfile.TemporaryFile() as f:
            escribir_copia(self.cuaderno, f)
            tamano = f.tell()
            f.seek(0)
            self._cabeceras("application/zip", tamano,
                            Content_Disposition=f'attachment; filename="{nombre_copia()}"')
            while bloque := f.read(TAM_BLOQUE):
                self.wfile.write(bloque)


class ServidorLocal(ThreadingHTTPServer):
    # En Windows SO_REUSEADDR permite "robar" un puerto ocupado: mejor desactivarlo
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True
    tailscale = None    # nombre del equipo en la tailnet: también por tailscale serve, con `clave`
    clave = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.equipos = set()
        self._lock_equipos = threading.Lock()

    def anotar_equipo(self, quien: str):
        """Avisa en la consola la primera vez que entra cada equipo."""
        with self._lock_equipos:
            nuevo = quien not in self.equipos
            self.equipos.add(quien)
        if nuevo:
            print(f"Notas abiertas desde otro equipo por Tailscale: {quien}")

    def handle_error(self, request, client_address):
        # El navegador corta conexiones a menudo (al saltar en un audio): no es un error
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def crear_servidor(cuaderno: Cuaderno, puerto: int = PUERTO, intentos: int = 10,
                   tailscale: str = None, nueva_clave: bool = False) -> ServidorLocal:
    """Servidor de `cuaderno` en 127.0.0.1, en el primer puerto libre desde `puerto`.

    Con `tailscale` (el nombre del equipo en la tailnet, ver tailscale.py) también lo
    pueden abrir los equipos de Tailscale a través de `tailscale serve`, con la clave del
    cuaderno (`nueva_clave=True` la cambia). Ver el docstring del módulo.
    """
    manejador = type("Manejador", (ManejadorNotas,), {"cuaderno": cuaderno})
    ultimo_error = None
    for candidato in range(puerto, puerto + max(1, intentos)):
        try:
            servidor = ServidorLocal(("127.0.0.1", candidato), manejador)
            break
        except OSError as exc:
            ultimo_error = exc
    else:
        raise ErrorNotas(f"No hay puertos libres entre {puerto} y {puerto + intentos - 1}: "
                         f"{ultimo_error}")
    if tailscale:
        servidor.tailscale = tailscale.lower()
        servidor.clave = clave_red(cuaderno.carpeta, nueva=nueva_clave)
    return servidor


def _abierto(cuaderno: Cuaderno, puerto: int):
    """El estado del programa que ya tiene abierto este cuaderno en ese puerto, o None."""
    try:
        sin_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with sin_proxy.open(f"http://127.0.0.1:{puerto}/api/estado", timeout=1) as respuesta:
            datos = json.loads(respuesta.read(MAX_JSON))
        if datos.get("app") == "notas" and datos.get("cuaderno") == str(cuaderno.carpeta):
            return datos
    except (OSError, ValueError, AttributeError):
        pass
    return None


def ya_abierto(cuaderno: Cuaderno, puerto: int) -> bool:
    """True si en ese puerto ya está este programa con el mismo cuaderno."""
    return _abierto(cuaderno, puerto) is not None


def avisar_tailscale(servidor):
    """Escribe la dirección de las notas en la tailnet y, si tailscale serve aún no las
    publica, la orden para publicarlas (una vez)."""
    from . import tailscale as ts
    local = servidor.server_address[1]
    publicado = ts.puerto_publicado(servidor.tailscale, local)
    enlace = ts.direccion(servidor.tailscale, publicado or ts.PUERTO_HTTPS)
    print("Desde tus equipos con Tailscale, estés donde estés (la dirección lleva la clave):")
    print(f"  {enlace}?clave={servidor.clave}")
    if publicado is None:
        print("Falta publicarlas en tu tailnet. Hazlo una vez en este equipo (sigue al reiniciar):")
        print(f"  {ts.orden_publicar(local)}")
        print("  La primera vez Tailscale puede pedirte que actives los certificados HTTPS.")


def servir(cuaderno: Cuaderno, puerto: int = PUERTO, abrir_navegador: bool = True,
           tailscale: str = None, nueva_clave: bool = False):
    """Sirve las notas hasta Ctrl+C. `tailscale`: el nombre del equipo en la tailnet (lo
    averigua la línea de comandos con tailscale.nombre_equipo)."""
    abierto = _abierto(cuaderno, puerto) if puerto else None
    if abierto is not None:
        url = f"http://127.0.0.1:{puerto}/"
        print(f"Las notas ya están abiertas en {url}")
        if (tailscale and not abierto.get("tailscale")) or nueva_clave:
            print("AVISO: para usar --tailscale o --nueva-clave, cierra las que están abiertas "
                  "(Ctrl+C en su ventana) y vuelve a abrirlas.")
        if abrir_navegador:
            webbrowser.open(url)
        return
    servidor = crear_servidor(cuaderno, puerto, tailscale=tailscale, nueva_clave=nueva_clave)
    url = f"http://127.0.0.1:{servidor.server_address[1]}/"
    if tailscale:
        print(f"Notas disponibles en {url}  (Ctrl+C para detener)")
        avisar_tailscale(servidor)
    else:
        print(f"Notas disponibles en {url}  (solo desde este equipo; Ctrl+C para detener)")
    print(f"Se guardan en {cuaderno.carpeta}")
    if abrir_navegador:
        webbrowser.open(url)
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nNotas detenido.")
    finally:
        servidor.server_close()
