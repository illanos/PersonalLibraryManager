"""Servidor HTTP local de la galería.

Sobre el servidor estático de Python añade lo que una galería necesita:
  - Peticiones parciales (Range / 206): sin ellas no se puede saltar a un punto
    del vídeo y Safari ni siquiera lo reproduce.
  - API mínima de favoritos (GET/POST /api/favoritos -> _galeria/favoritos.json).
  - Solo escucha en 127.0.0.1 y rechaza cabeceras Host que no sean locales, lo que
    impide que una web maliciosa lea tus fotos mediante "DNS rebinding".
  - Si el puerto está ocupado prueba los siguientes.
  - «Limpiar repetidas» (limpiar.html + /api/limpieza/..., ver limpieza.py). Las
    peticiones que mueven o borran archivos exigen, además, el mismo origen (Origin y
    Sec-Fetch-Site) y un token secreto de esta ejecución que solo puede leer la propia
    página: otra web no puede provocarlas (CSRF).
  - Modo red (`red=True`, `galeria --servir --red`): para verla desde otros equipos de
    casa. Escucha también en la red local (solo IPv4) y a los demás equipos les exige:
    una IP de red privada (10/8, 172.16/12, 192.168/16: nunca de internet), un Host que
    sea una de esas IP, y la clave de la biblioteca (`?clave=` en la dirección, que se
    guarda en una cookie). Desde fuera no se puede limpiar repetidas ni leer carpetas
    internas (las que empiezan por punto, como `.exportador`) ni bases de datos.
  - HTTPS (`https=True`, `--red --https`), con la CA propia de certificados.py: HTTP y
    HTTPS por el mismo puerto (una conexión TLS empieza por 0x16). A los demás equipos se
    les manda a https://, salvo la página que explica cómo instalar el certificado.
  - Tailscale (`tailscale="equipo.tailnet.ts.net"`, `--servir --tailscale`): para verla
    desde fuera de casa. Sigue escuchando solo en 127.0.0.1; `tailscale serve` la publica
    en la tailnet del usuario con HTTPS y reenvía aquí cada petición con ese nombre en el
    Host. Esas peticiones se tratan como de otro equipo: clave y los mismos permisos que el
    modo red. Una petición reenviada por un proxy (cabeceras X-Forwarded-…) que no llegue
    con ese nombre no se atiende nunca como si fuera de este equipo.
  - Descargar de una vez lo seleccionado en la galería: `POST /api/descarga` con las rutas
    da una dirección secreta (`/api/descarga/<id>`, vale una hora) que manda un ZIP escrito
    al vuelo (zip_seleccion.py). Solo entra lo que se podría abrir suelto: lo mismo desde
    este equipo que desde los demás.
"""

import functools
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .media_utils import CARPETA_GALERIA, CARPETA_INTERNA

RUTA_API_FAVORITOS = "/api/favoritos"
RUTA_API_CARAS = "/api/caras"        # nombres de los grupos de caras: {grupo: nombre}
RUTA_API_LIMPIEZA = "/api/limpieza/"
RUTA_API_DESCARGA = "/api/descarga"  # POST {srcs, nombre} -> {url}; GET <url>: el ZIP
MAX_ARCHIVOS_DESCARGA = 20000
DURACION_DESCARGA = 3600             # segundos que vale la dirección de una descarga
MAX_DESCARGAS = 20                   # pendientes a la vez (se olvidan las más antiguas)
RUTA_LIMPIAR = "/limpiar.html"
PLANTILLA_LIMPIAR = Path(__file__).with_name("plantillas") / "limpiar.html"
# Con HTTPS: cómo instalar el certificado de casa, y el certificado (se pueden abrir sin cifrar)
RUTA_CERTIFICADO = "/certificado.html"
RUTA_CA = "/exportador-ca.crt"
PLANTILLA_CERTIFICADO = Path(__file__).with_name("plantillas") / "certificado.html"
A_HTTPS = "a https"          # motivo especial: no es un rechazo, se manda a https://
CABECERA_TOKEN = "X-Exportador-Token"
# Secreto de esta ejecución del servidor para las acciones de limpieza (anti-CSRF)
TOKEN_LIMPIEZA = secrets.token_urlsafe(24)
ACCIONES_LIMPIEZA = {"decidir", "no-repetidas", "deshacer", "restaurar", "vaciar"}
MAX_CUERPO = 5 * 1024 * 1024
TAM_BLOQUE = 256 * 1024
_RE_RANGO = re.compile(r"bytes=(\d*)-(\d*)")

# Modo red: solo redes privadas IPv4 (las de casa), nunca direcciones de internet
REDES_DE_CASA = tuple(ipaddress.ip_network(r)
                      for r in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
# Todas las interfaces IPv4 (incluida 127.0.0.1); IPv6 no, que puede llegar desde internet
DIRECCION_RED = "0.0.0.0"
ARCHIVO_CLAVE_RED = "clave-red.txt"          # dentro de .exportador/
_RE_CLAVE = re.compile(r"[A-Za-z0-9_-]{16,64}")
# Lo que otro equipo no puede descargar aunque tenga la clave (caras.sqlite, a medias…)
EXTENSIONES_PRIVADAS = (".sqlite", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal", ".db",
                        ".part")
DURACION_COOKIE = 365 * 24 * 3600
# Las pone un proxy (tailscale serve, cloudflared, nginx…): la petición viene de otro equipo
# aunque llegue desde 127.0.0.1. Un navegador no las manda nunca por su cuenta.
CABECERAS_PROXY = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "Forwarded",
                   "X-Real-IP", "Tailscale-User-Login", "Cf-Connecting-IP")


def _es_local(nombre_host: str) -> bool:
    nombre = (nombre_host or "").strip("[]").lower()
    if nombre == "localhost":
        return True
    try:
        return ipaddress.ip_address(nombre).is_loopback
    except ValueError:
        return False


def _nombre_host(cabecera_host: str) -> str:
    """El nombre de una cabecera Host, sin el puerto ni los corchetes de IPv6."""
    return re.sub(r":\d+$", "", cabecera_host or "").strip("[]").lower()


def _iguales(a: str, b: str) -> bool:
    """Compara secretos en tiempo constante (admite texto no ASCII sin fallar)."""
    return hmac.compare_digest(a.encode("utf-8", "replace"), b.encode("utf-8", "replace"))


def en_red_de_casa(direccion: str) -> bool:
    """True si `direccion` es una IPv4 privada (10/8, 172.16/12 o 192.168/16)."""
    try:
        ip = ipaddress.ip_address((direccion or "").strip("[]"))
    except ValueError:
        return False
    return ip.version == 4 and any(ip in red for red in REDES_DE_CASA)


def ips_de_casa() -> list:
    """Las IP de este equipo en la red de casa, para los enlaces que se muestran."""
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    return sorted({info[4][0] for info in infos if en_red_de_casa(info[4][0])},
                  key=ipaddress.ip_address)


def clave_red(carpeta: Path, nueva: bool = False) -> str:
    """La clave para entrar a la galería de `carpeta` desde otros equipos.

    Se guarda en `.exportador/clave-red.txt` para que el enlace guardado en el móvil siga
    valiendo; `nueva=True` la cambia y los equipos que tenían la anterior dejan de entrar.
    Si no se puede guardar, vale solo hasta cerrar la galería.
    """
    ruta = Path(carpeta) / CARPETA_INTERNA / ARCHIVO_CLAVE_RED
    if not nueva:
        try:
            clave = ruta.read_text(encoding="utf-8").strip()
            if _RE_CLAVE.fullmatch(clave):
                return clave
        except OSError:
            pass
    clave = secrets.token_urlsafe(12)
    try:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        tmp = ruta.with_name(ruta.name + ".part")
        tmp.write_text(clave + "\n", encoding="utf-8")
        os.replace(tmp, ruta)
    except OSError as exc:
        print(f"Aviso: no se pudo guardar la clave de red ({exc}); "
              "vale solo hasta cerrar la galería.")
    return clave


def enlaces_red(servidor, pagina: str = "galeria.html") -> list:
    """Direcciones, con la clave, para abrir `pagina` desde otros equipos de casa.

    Con HTTPS, https:// (la galería); la página del certificado va siempre por http:// para
    poder abrirla antes de instalarlo.
    """
    if not getattr(servidor, "red", False):
        return []
    esquema = "https" if servidor.tls and pagina != RUTA_CERTIFICADO.lstrip("/") else "http"
    puerto = servidor.server_address[1]
    return [f"{esquema}://{ip}:{puerto}/{pagina}?clave={servidor.clave}" for ip in ips_de_casa()]


def enlaces_certificado(servidor) -> list:
    """Con HTTPS, dónde se explica (desde cada equipo) cómo instalar el certificado de casa."""
    return enlaces_red(servidor, RUTA_CERTIFICADO.lstrip("/")) if servidor.tls else []


class SoloLocal:
    """Comprobaciones comunes a los servidores locales (galería y panel)."""

    def _host_valido(self) -> bool:
        """Host local y sin cabeceras de proxy (lo reenviado viene de otro equipo)."""
        return _es_local(_nombre_host(self.headers.get("Host", ""))) and not self._reenviada()

    def _reenviada(self) -> bool:
        """La ha reenviado un proxy: viene de otro equipo aunque llegue desde 127.0.0.1."""
        return any(self.headers.get(cabecera) is not None for cabecera in CABECERAS_PROXY)

    def _origen_valido(self) -> bool:
        origen = self.headers.get("Origin")
        return origen is None or _es_local(urlsplit(origen).hostname)

    def _ruta_peticion(self) -> str:
        return urlsplit(getattr(self, "path", "")).path


class ManejadorGaleria(SoloLocal, SimpleHTTPRequestHandler):
    _lock_favoritos = threading.Lock()
    # El registro de Windows a veces trae tipos MIME raros; .mov (H.264 de iPhone)
    # se anuncia como MP4 para que Chrome y Firefox también lo reproduzcan.
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/mp4",
        ".webm": "video/webm", ".webp": "image/webp", ".avif": "image/avif",
        ".json": "application/json", ".js": "text/javascript",
        # Notas de voz de WhatsApp: Opus en contenedor Ogg
        ".opus": "audio/ogg", ".ogg": "audio/ogg", ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4", ".aac": "audio/aac", ".wav": "audio/wav",
    }

    _poner_cookie = False

    def log_message(self, formato, *args):   # sin una línea por cada miniatura
        pass

    def end_headers(self):
        if not self._es_descarga():                # el ZIP se manda siempre entero
            self.send_header("Accept-Ranges", "bytes")
        # En modo red la clave va en la dirección: que no salga hacia otras webs
        self.send_header("Referrer-Policy", "same-origin")
        if self._ruta_peticion().endswith((".html", ".json")):
            self.send_header("Cache-Control", "no-cache")
        if self._poner_cookie:
            self._poner_cookie = False
            segura = "; Secure" if self._cifrada() or self._por_tailscale() else ""
            self.send_header("Set-Cookie", f"{self._nombre_cookie()}={self.server.clave}; "
                             f"Max-Age={DURACION_COOKIE}; Path=/; HttpOnly; SameSite=Strict"
                             f"{segura}")
        super().end_headers()

    # --- quién puede entrar ---

    def _remoto(self) -> bool:
        """La petición viene de otro equipo: de la red de casa (modo red) o por Tailscale."""
        if self._por_tailscale():
            return True
        return getattr(self.server, "red", False) and not _es_local(self.client_address[0])

    def _por_tailscale(self) -> bool:
        """Llega por `tailscale serve`: a 127.0.0.1 y con el nombre del equipo en la tailnet."""
        nombre = getattr(self.server, "tailscale", None)
        return bool(nombre) and _es_local(self.client_address[0]) \
            and _nombre_host(self.headers.get("Host", "")) == nombre

    def _quien(self) -> str:
        """Desde dónde llega, para el aviso de la consola (por Tailscale, la IP y el usuario
        que pone tailscale serve, que quita los que mande el cliente)."""
        if not self._por_tailscale():
            return self.client_address[0]
        limpio = functools.partial(re.sub, r"[^\w.@:+-]", "")
        ip = limpio((self.headers.get("X-Forwarded-For") or "").split(",")[-1])[:64] or "?"
        usuario = limpio(self.headers.get("Tailscale-User-Login") or "")[:120]
        return f"{ip} ({usuario}, por Tailscale)" if usuario else f"{ip} (por Tailscale)"

    def _cifrada(self) -> bool:
        return isinstance(self.connection, ssl.SSLSocket)

    def _puede_pasar(self) -> bool:
        """Si la petición no se puede atender, responde (403, o a https://) y devuelve False."""
        if self._remoto():
            motivo = self._motivo_rechazo_remoto()
        elif self._reenviada():
            motivo = ("Petición reenviada desde otro equipo: abre la dirección que muestra el "
                      "exportador")
        else:
            motivo = None if self._host_valido() else "Host no permitido"
        if motivo == A_HTTPS:
            self._a_https()
            return False
        if motivo:
            self.send_error(HTTPStatus.FORBIDDEN, motivo)
            return False
        return True

    def _motivo_rechazo_remoto(self):
        """Por qué no se atiende a otro equipo de la red o de Tailscale (None si se puede,
        A_HTTPS si tiene que repetirla cifrada)."""
        # Por Tailscale ya está comprobado quién es (este equipo y el Host de la tailnet), y
        # llega cifrada por tailscale serve: ni IP de casa ni certificado de casa
        por_tailscale = self._por_tailscale()
        if not por_tailscale and not en_red_de_casa(self.client_address[0]):
            return "Solo desde la red de casa"
        if not por_tailscale and not en_red_de_casa(_nombre_host(self.headers.get("Host", ""))):
            return "Host no permitido"
        ruta = self._ruta_peticion()
        certificado = (ruta in (RUTA_CERTIFICADO, RUTA_CA) and self.server.tls is not None
                       and not por_tailscale)
        if self.server.tls is not None and not self._cifrada() and not certificado \
                and not por_tailscale:
            return A_HTTPS
        if not self._clave_valida():
            return "Falta la clave: abre la dirección completa que muestra el exportador"
        if ruta == RUTA_LIMPIAR or ruta.startswith(RUTA_API_LIMPIEZA):
            return "Limpiar repetidas solo se puede usar en el equipo de la biblioteca"
        if not certificado and ruta not in (RUTA_API_FAVORITOS, RUTA_API_CARAS) \
                and not self._es_descarga() and not self._archivo_compartible():
            return "No disponible desde otros equipos"
        return None

    def _es_descarga(self) -> bool:
        ruta = self._ruta_peticion()
        return ruta == RUTA_API_DESCARGA or ruta.startswith(RUTA_API_DESCARGA + "/")

    def _a_https(self):
        """La misma dirección, cifrada (el Host ya se ha comprobado: es una IP de casa)."""
        if self.command not in ("GET", "HEAD"):
            return self.send_error(HTTPStatus.FORBIDDEN, "Usa la dirección https://")
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", f"https://{self.headers['Host']}{self.path}")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _nombre_cookie(self) -> str:
        return f"exportador_clave_{self.server.server_address[1]}"   # una por galería

    def _clave_valida(self) -> bool:
        """La clave en la cookie o en `?clave=` (y entonces se guarda en la cookie)."""
        clave = getattr(self.server, "clave", None)
        if not clave:
            return False
        try:
            galletas = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            galletas = SimpleCookie()
        galleta = galletas.get(self._nombre_cookie())
        if galleta is not None and _iguales(galleta.value, clave):
            return True
        en_url = parse_qs(urlsplit(self.path).query).get("clave", [""])[0]
        if self.command in ("GET", "HEAD") and _iguales(en_url, clave):
            self._poner_cookie = True
            self.server.anotar_equipo(self._quien())
            return True
        return False

    def _archivo_compartible(self, ruta_url: str = None) -> bool:
        """Lo que puede leer otro equipo: nada oculto (`.exportador`…), ni bases de datos,
        ni listados de carpetas, ni nada fuera de la biblioteca (enlaces, nombres cortos).
        `ruta_url`: otra ruta que la de la petición (los archivos de una descarga)."""
        ruta_url = self.path if ruta_url is None else ruta_url
        decodificada = unquote(urlsplit(ruta_url).path)
        if any(c in decodificada for c in ":\\\0"):   # flujos NTFS, rutas de Windows
            return False
        raiz = os.path.realpath(self.directory)
        ruta = os.path.realpath(self.translate_path(ruta_url))   # deshace enlaces y 8.3
        try:
            relativa = os.path.relpath(ruta, raiz)
        except ValueError:                                         # otra unidad
            return False
        partes = Path(relativa).parts
        if not partes or relativa == os.curdir or any(p.startswith(".") for p in partes):
            return False
        if os.path.isdir(ruta):
            return False
        return not ruta.rstrip(". ").lower().endswith(EXTENSIONES_PRIVADAS)

    # --- GET / HEAD ---

    def do_HEAD(self):
        if not self._puede_pasar():
            return
        super().do_HEAD()

    def do_GET(self):
        if not self._puede_pasar():
            return
        if self._ruta_peticion() == RUTA_API_FAVORITOS:
            return self._responder_json(HTTPStatus.OK, self._leer_favoritos())
        if self._ruta_peticion() == RUTA_API_CARAS:
            from .caras import leer_nombres
            return self._responder_json(HTTPStatus.OK, leer_nombres(Path(self.directory)))
        if self._ruta_peticion() == RUTA_LIMPIAR:
            return self._servir_texto(PLANTILLA_LIMPIAR.read_bytes(), "text/html; charset=utf-8")
        if self._ruta_peticion().startswith(RUTA_API_LIMPIEZA):
            return self._limpieza_get(self._ruta_peticion()[len(RUTA_API_LIMPIEZA):])
        if self._ruta_peticion().startswith(RUTA_API_DESCARGA + "/"):
            return self._servir_descarga(self._ruta_peticion()[len(RUTA_API_DESCARGA) + 1:])
        if self.server.ca_der and self._ruta_peticion() == RUTA_CA:
            return self._servir_texto(self.server.ca_der, "application/x-x509-ca-cert",
                                      'attachment; filename="exportador-ca.crt"')
        if self.server.ca_der and self._ruta_peticion() == RUTA_CERTIFICADO:
            from .certificados import huella
            pagina = PLANTILLA_CERTIFICADO.read_text(encoding="utf-8")
            pagina = pagina.replace("{{HUELLA}}", huella(self.server.ca_der))
            return self._servir_texto(pagina.encode("utf-8"), "text/html; charset=utf-8")
        rango = self.headers.get("Range")
        if rango and self._servir_rango(rango):
            return
        super().do_GET()

    def _servir_rango(self, cabecera: str) -> bool:
        """Responde 206/416. Devuelve False si no aplica (se sirve el archivo entero)."""
        ruta = self.translate_path(self.path)
        m = _RE_RANGO.fullmatch(cabecera.strip())
        if not os.path.isfile(ruta) or not m or m.groups() == ("", ""):
            return False
        tamano = os.path.getsize(ruta)
        inicio, fin = m.groups()
        if inicio == "":                       # bytes=-N  (los últimos N)
            inicio, fin = max(0, tamano - int(fin)), tamano - 1
        else:
            inicio = int(inicio)
            fin = min(int(fin), tamano - 1) if fin else tamano - 1
        if inicio >= tamano or inicio > fin:
            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
            self.send_header("Content-Range", f"bytes */{tamano}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True

        with open(ruta, "rb") as f:
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Type", self.guess_type(ruta))
            self.send_header("Content-Range", f"bytes {inicio}-{fin}/{tamano}")
            self.send_header("Content-Length", str(fin - inicio + 1))
            self.send_header("Last-Modified", self.date_time_string(os.path.getmtime(ruta)))
            self.end_headers()
            f.seek(inicio)
            restante = fin - inicio + 1
            while restante > 0:
                bloque = f.read(min(TAM_BLOQUE, restante))
                if not bloque:
                    break
                self.wfile.write(bloque)
                restante -= len(bloque)
        return True

    # --- favoritos ---

    def _ruta_favoritos(self) -> Path:
        return Path(self.directory) / CARPETA_GALERIA / "favoritos.json"

    def _leer_favoritos(self) -> list:
        try:
            datos = json.loads(self._ruta_favoritos().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [x for x in datos if isinstance(x, str)] if isinstance(datos, list) else []

    def _origen_valido(self) -> bool:
        if not self._remoto():
            return super()._origen_valido()
        origen = self.headers.get("Origin")   # desde otro equipo: el de la propia página
        return origen is None or urlsplit(origen).netloc.lower() == \
            self.headers.get("Host", "").lower()

    def do_POST(self):
        if not self._puede_pasar():
            return
        if not self._origen_valido():
            return self.send_error(HTTPStatus.FORBIDDEN, "Origen no permitido")
        accion = None
        if self._ruta_peticion().startswith(RUTA_API_LIMPIEZA):
            accion = self._ruta_peticion()[len(RUTA_API_LIMPIEZA):]
            if accion not in ACCIONES_LIMPIEZA:
                return self.send_error(HTTPStatus.NOT_FOUND)
            if not self._mismo_origen_estricto():
                return self._error_json(HTTPStatus.FORBIDDEN, "Petición de otro origen o sin token")
        elif self._ruta_peticion() not in (RUTA_API_FAVORITOS, RUTA_API_CARAS, RUTA_API_DESCARGA):
            return self.send_error(HTTPStatus.NOT_FOUND)
        # Exigir JSON obliga al navegador a pedir permiso (CORS) a otras webs
        if "application/json" not in self.headers.get("Content-Type", ""):
            return self.send_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        try:
            longitud = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            longitud = -1
        if not 0 < longitud <= MAX_CUERPO:
            return self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        try:
            datos = json.loads(self.rfile.read(longitud))
        except ValueError:
            return self.send_error(HTTPStatus.BAD_REQUEST, "JSON no válido")
        if accion:
            return self._limpieza_post(accion, datos)
        if self._ruta_peticion() == RUTA_API_CARAS:
            return self._guardar_nombre_cara(datos)
        if self._ruta_peticion() == RUTA_API_DESCARGA:
            return self._preparar_descarga(datos)
        if not isinstance(datos, list) or not all(isinstance(x, str) for x in datos):
            return self.send_error(HTTPStatus.BAD_REQUEST, "Se esperaba una lista de rutas")

        favoritos = sorted(set(datos))
        ruta = self._ruta_favoritos()
        with self._lock_favoritos:
            ruta.parent.mkdir(parents=True, exist_ok=True)
            tmp = ruta.with_name(ruta.name + ".part")
            tmp.write_text(json.dumps(favoritos, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            os.replace(tmp, ruta)
        self._responder_json(HTTPStatus.OK, {"ok": True, "total": len(favoritos)})

    def _guardar_nombre_cara(self, datos):
        """{"grupo": "12", "nombre": "Ana"}; nombre vacío = quitar el nombre."""
        from .caras import leer_nombres, ruta_nombres
        grupo = str(datos.get("grupo", "")) if isinstance(datos, dict) else ""
        nombre = datos.get("nombre") if isinstance(datos, dict) else None
        if not grupo.isdigit() or not isinstance(nombre, str) or len(nombre) > 120:
            return self.send_error(HTTPStatus.BAD_REQUEST, "Se esperaba {grupo, nombre}")
        carpeta = Path(self.directory)
        with self._lock_favoritos:
            nombres = leer_nombres(carpeta)
            if nombre.strip():
                nombres[grupo] = nombre.strip()
            else:
                nombres.pop(grupo, None)
            ruta = ruta_nombres(carpeta)
            ruta.parent.mkdir(parents=True, exist_ok=True)
            tmp = ruta.with_name(ruta.name + ".part")
            tmp.write_text(json.dumps(nombres, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, ruta)
        self._responder_json(HTTPStatus.OK, nombres)

    # --- descargar lo seleccionado (un ZIP) ---

    def _preparar_descarga(self, datos):
        """{"srcs": [rutas de la galería], "nombre": "…"} -> {"url": dirección del ZIP, …}.

        Solo lo que se podría abrir suelto desde otro equipo (`_archivo_compartible`); lo que
        ya no está (se borró después de generar la galería) se salta y se dice cuánto falta."""
        from .zip_seleccion import Zip, nombre_descarga
        srcs = datos.get("srcs") if isinstance(datos, dict) else None
        if not isinstance(srcs, list) or not 0 < len(srcs) <= MAX_ARCHIVOS_DESCARGA \
                or not all(isinstance(s, str) and s for s in srcs):
            return self._error_json(HTTPStatus.BAD_REQUEST, "Se esperaba {srcs: [rutas]} con "
                                    f"1 a {MAX_ARCHIVOS_DESCARGA} rutas")
        rutas, faltan = [], 0
        for src in dict.fromkeys(srcs):                  # sin repetir, en el mismo orden
            url = "/" + quote(src)
            if src.startswith("/") or not self._archivo_compartible(url):
                return self._error_json(HTTPStatus.BAD_REQUEST, f"Ruta no permitida: {src}")
            ruta = self.translate_path(url)
            if os.path.isfile(ruta):
                rutas.append(ruta)
            else:
                faltan += 1
        if not rutas:
            return self._error_json(HTTPStatus.NOT_FOUND,
                                    "Ninguno de esos archivos sigue en la biblioteca")
        nombre = datos.get("nombre")
        try:
            zip_ = Zip(rutas, nombre_descarga(nombre if isinstance(nombre, str) else ""))
        except OSError as exc:
            return self._error_json(HTTPStatus.INTERNAL_SERVER_ERROR, f"Error de disco: {exc}")
        ident = self.server.guardar_descarga(zip_)
        self._responder_json(HTTPStatus.OK, {
            "ok": True, "url": f"{RUTA_API_DESCARGA.lstrip('/')}/{ident}", "nombre": zip_.nombre,
            "archivos": len(rutas), "faltan": faltan, "bytes": zip_.tamano})

    def _servir_descarga(self, ident: str):
        from .zip_seleccion import cabecera_disposicion
        zip_ = self.server.descarga(ident)
        if zip_ is None:
            return self.send_error(HTTPStatus.NOT_FOUND, "Esta descarga ha caducado: vuelve a "
                                   "pedirla desde la galería")
        if not zip_.vigente():
            return self.send_error(HTTPStatus.CONFLICT, "Algún archivo ha cambiado desde que se "
                                   "pidió la descarga: vuelve a pedirla")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(zip_.tamano))
        self.send_header("Content-Disposition", cabecera_disposicion(zip_.nombre))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.close_connection = True       # si se corta a medias, que no se reutilice
        try:
            zip_.escribir(self.wfile)
        except (ConnectionError, TimeoutError, ssl.SSLError):
            pass                           # descarga cancelada en el navegador
        except OSError as exc:
            print(f"Descarga cortada: {exc}")

    # --- limpiar repetidas ---

    def _mismo_origen_estricto(self) -> bool:
        """Origin presente y con el mismo host:puerto, Sec-Fetch-Site same-origin y token."""
        origen = self.headers.get("Origin")
        if not origen or urlsplit(origen).netloc.lower() != self.headers.get("Host", "").lower():
            return False
        if self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            return False
        return _iguales(self.headers.get(CABECERA_TOKEN, ""), TOKEN_LIMPIEZA)

    def _limpieza(self):
        from .limpieza import Limpieza
        return Limpieza(Path(self.directory))

    def _limpieza_get(self, accion: str):
        from .limpieza import UMBRAL
        if accion == "grupos":
            try:
                umbral = int(parse_qs(urlsplit(self.path).query).get("umbral", [UMBRAL])[0])
            except ValueError:
                umbral = UMBRAL
            datos = self._limpieza().grupos(umbral)
            datos["token"] = TOKEN_LIMPIEZA   # una web ajena no puede leerlo (sin CORS)
            return self._responder_json(HTTPStatus.OK, datos)
        if accion == "papelera":
            return self._responder_json(HTTPStatus.OK, self._limpieza().contenido_papelera())
        self.send_error(HTTPStatus.NOT_FOUND)

    def _limpieza_post(self, accion: str, datos):
        from .limpieza import ErrorLimpieza, RutaNoValida
        if not isinstance(datos, dict):
            return self._error_json(HTTPStatus.BAD_REQUEST, "Se esperaba un objeto JSON")
        limpieza = self._limpieza()
        try:
            if accion == "decidir":
                resultado = limpieza.decidir(datos.get("grupo"), datos.get("quitar", []))
            elif accion == "no-repetidas":
                resultado = limpieza.no_repetidas(datos.get("grupo"))
            elif accion == "deshacer":
                resultado = limpieza.deshacer()
            elif accion == "restaurar":
                resultado = limpieza.restaurar(datos.get("srcs"))
            else:
                resultado = limpieza.vaciar(datos.get("confirmar"))
        except RutaNoValida as exc:
            return self._error_json(HTTPStatus.BAD_REQUEST, f"Ruta no permitida: {exc}")
        except ErrorLimpieza as exc:
            return self._error_json(HTTPStatus.CONFLICT, str(exc))
        except OSError as exc:
            return self._error_json(HTTPStatus.INTERNAL_SERVER_ERROR, f"Error de disco: {exc}")
        self._responder_json(HTTPStatus.OK, resultado)

    def _error_json(self, estado, texto: str):
        self._responder_json(estado, {"ok": False, "error": texto})

    def _servir_texto(self, cuerpo: bytes, tipo: str, disposicion: str = None):
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", tipo)
        if disposicion:
            self.send_header("Content-Disposition", disposicion)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def _responder_json(self, estado, datos):
        cuerpo = json.dumps(datos, ensure_ascii=False).encode("utf-8")
        self.send_response(estado)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)


class ServidorLocal(ThreadingHTTPServer):
    # En Windows SO_REUSEADDR permite "robar" un puerto ocupado: mejor desactivarlo
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True
    red = False       # True: también otros equipos de casa, con `clave`
    tailscale = None  # nombre del equipo en la tailnet: también por tailscale serve, con `clave`
    clave = None
    tls = None        # ssl.SSLContext: también HTTPS, por el mismo puerto
    ca_der = None     # el certificado de casa que se instala en los demás equipos
    ESPERA_TLS = 15   # segundos para empezar a hablar y para el saludo TLS

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.equipos = set()
        self._lock_equipos = threading.Lock()
        self._descargas = {}          # id -> (caduca, Zip): descargas de la galería pendientes
        self._lock_descargas = threading.Lock()

    def guardar_descarga(self, zip_) -> str:
        """Guarda un ZIP por mandar y devuelve su identificador (secreto; caduca)."""
        ident = secrets.token_urlsafe(18)
        ahora = time.monotonic()
        with self._lock_descargas:
            for clave in [c for c, (caduca, _) in self._descargas.items() if caduca < ahora]:
                del self._descargas[clave]
            while len(self._descargas) >= MAX_DESCARGAS:
                del self._descargas[next(iter(self._descargas))]   # la más antigua
            self._descargas[ident] = (ahora + DURACION_DESCARGA, zip_)
        return ident

    def descarga(self, ident: str):
        """El ZIP guardado con ese identificador, o None si no existe o ha caducado."""
        with self._lock_descargas:
            caduca, zip_ = self._descargas.get(ident, (0, None))
        return zip_ if caduca >= time.monotonic() else None

    def anotar_equipo(self, ip: str):
        """Avisa en la consola la primera vez que entra cada equipo de la red."""
        with self._lock_equipos:
            nuevo = ip not in self.equipos
            self.equipos.add(ip)
        if nuevo:
            print(f"Galería abierta desde otro equipo: {ip}")

    def finish_request(self, request, client_address):
        """Con `tls`, cifra la conexión si empieza como TLS (0x16) y la deja tal cual si es
        HTTP. Se hace en el hilo de cada conexión, así que una lenta no frena a las demás."""
        if self.tls is None:
            return super().finish_request(request, client_address)
        try:
            request.settimeout(self.ESPERA_TLS)
            if request.recv(1, socket.MSG_PEEK) == b"\x16":
                request = self.tls.wrap_socket(request, server_side=True)
            request.settimeout(None)
        except (OSError, ValueError):   # corte, espera agotada o certificado no aceptado
            return
        try:
            super().finish_request(request, client_address)
        finally:
            if isinstance(request, ssl.SSLSocket):
                self.shutdown_request(request)

    def handle_error(self, request, client_address):
        # El navegador corta conexiones a menudo (al saltar en un vídeo): no es un error
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError, ssl.SSLError)):
            return
        super().handle_error(request, client_address)


ServidorGaleria = ServidorLocal   # nombre anterior


def ligar_local(manejador, puerto: int, intentos: int = 10,
                direccion: str = "127.0.0.1") -> ServidorLocal:
    """Servidor ligado a `direccion` (127.0.0.1) en el primer puerto libre desde `puerto`."""
    ultimo_error = None
    for candidato in range(puerto, puerto + max(1, intentos)):
        try:
            return ServidorLocal((direccion, candidato), manejador)
        except OSError as exc:
            ultimo_error = exc
    raise OSError(f"No hay puertos libres entre {puerto} y {puerto + intentos - 1}: "
                  f"{ultimo_error}")


def crear_servidor(carpeta: Path, puerto: int = 8080, intentos: int = 10, red: bool = False,
                   nueva_clave: bool = False, https: bool = False, tailscale: str = None):
    """Servidor de la galería de `carpeta` en el primer puerto libre desde `puerto`.

    Con `red=True` también lo pueden abrir otros equipos de casa con la clave de la
    biblioteca (`nueva_clave=True` la cambia), y con `https=True` además cifrado con la CA
    de casa (si falta cryptography, avisa y sigue por HTTP). Con `tailscale` (el nombre del
    equipo en la tailnet, ver tailscale.py) también los equipos de Tailscale, con la misma
    clave, a través de `tailscale serve`. Ver el docstring del módulo.
    """
    manejador = functools.partial(ManejadorGaleria, directory=str(carpeta))
    if not red and not tailscale:
        return ligar_local(manejador, puerto, intentos)
    clave = clave_red(carpeta, nueva=nueva_clave)
    if not red:                        # solo Tailscale: tailscale serve llega por 127.0.0.1
        servidor = ligar_local(manejador, puerto, intentos)
        servidor.tailscale, servidor.clave = tailscale.lower(), clave
        return servidor
    tls = ca_der = None
    if https:
        from . import certificados
        if certificados.disponible():
            tls = certificados.contexto_tls(ips_de_casa())
            ca_der = certificados.certificado_ca()
        else:
            print(certificados.MENSAJE_SIN_CRYPTOGRAPHY)
    servidor = ligar_local(manejador, puerto, intentos, direccion=DIRECCION_RED)
    servidor.red, servidor.clave, servidor.tls, servidor.ca_der = True, clave, tls, ca_der
    servidor.tailscale = tailscale.lower() if tailscale else None
    return servidor


def avisar_tailscale(servidor, pagina: str = "galeria.html"):
    """Escribe la dirección de la galería en la tailnet y, si tailscale serve aún no la
    publica, la orden para publicarla (una vez)."""
    from . import tailscale as ts
    local = servidor.server_address[1]
    publicado = ts.puerto_publicado(servidor.tailscale, local)
    enlace = ts.direccion(servidor.tailscale, publicado or ts.PUERTO_HTTPS, pagina)
    print("Desde tus equipos con Tailscale, estés donde estés (la dirección lleva la clave):")
    print(f"  {enlace}?clave={servidor.clave}")
    if publicado is None:
        print("Falta publicarla en tu tailnet. Hazlo una vez en este equipo (sigue al reiniciar):")
        print(f"  {ts.orden_publicar(local)}")
        print("  La primera vez Tailscale puede pedirte que actives los certificados HTTPS.")


def servir(carpeta: Path, puerto: int = 8080, abrir_navegador: bool = True, red: bool = False,
           nueva_clave: bool = False, https: bool = False, tailscale: str = None):
    """Sirve la galería hasta Ctrl+C. `tailscale`: el nombre del equipo en la tailnet (lo
    averigua la línea de comandos con tailscale.nombre_equipo antes de generar la galería)."""
    if https and not red:
        print("AVISO: --https solo se usa con --red (en este equipo no hace falta); se ignora.")
    servidor = crear_servidor(carpeta, puerto, red=red, nueva_clave=nueva_clave,
                              https=https and red, tailscale=tailscale)
    url = f"http://127.0.0.1:{servidor.server_address[1]}/galeria.html"
    if red or tailscale:
        print(f"Galería disponible en {url}  (Ctrl+C para detener)")
    else:
        print(f"Galería disponible en {url}  (solo desde este equipo; Ctrl+C para detener)")
    if tailscale:
        avisar_tailscale(servidor)
    if red:
        enlaces = enlaces_red(servidor)
        if enlaces:
            print("Desde otros equipos de casa (solo la red local; la dirección lleva la clave):")
            for enlace in enlaces:
                print(f"  {enlace}")
        else:
            print("No encuentro la IP de este equipo en la red de casa (mírala con ipconfig). "
                  f"Añade ?clave={servidor.clave} a la dirección.")
        if servidor.tls is not None:
            from .certificados import huella
            print("Para que salga el candado, en cada equipo instala una vez el certificado de "
                  "casa; aquí se explica cómo:")
            for enlace in enlaces_certificado(servidor):
                print(f"  {enlace}")
            print(f"  Huella SHA-256 del certificado: {huella(servidor.ca_der)}")
        print("Si en el otro equipo no carga, permite Python en el Firewall de Windows "
              "solo para redes privadas.")
    if abrir_navegador:
        webbrowser.open(url)
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor detenido.")
    finally:
        servidor.server_close()
