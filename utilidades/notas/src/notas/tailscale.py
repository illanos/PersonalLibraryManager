"""Abrir las notas desde fuera de casa con Tailscale (`abrir --tailscale`).

Tailscale une los equipos del usuario (el de las notas, el móvil…) en una red privada y
cifrada de punta a punta, su «tailnet»: el móvil llega a este equipo esté donde esté sin
abrir nada a internet. `tailscale serve` publica las notas solo dentro de esa red, con
HTTPS (sin él el navegador no deja grabar notas de voz) y un certificado de verdad para el
nombre del equipo (`equipo.tailnet.ts.net`), y las reenvía a 127.0.0.1: el servidor no
escucha en ninguna otra parte. Cómo las trata el servidor (clave, lo que no se puede hacer
desde fuera) está en servidor.py.

Aquí solo se pregunta a Tailscale cómo se llama este equipo y si ya publica las notas; la
publicación (`tailscale serve --bg …`) la hace el usuario una vez y se mantiene al reiniciar.
Es el mismo código que el de la galería de fotos, repetido a propósito: las utilidades no
se importan entre sí.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

PUERTO_HTTPS = 8443       # el de las notas en la tailnet (la galería de fotos usa el 443)
ESPERA = 15               # segundos que se espera a la orden `tailscale`
_RE_NOMBRE = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")


class ErrorTailscale(Exception):
    """Tailscale no está instalado, no responde o no está listo para publicar las notas."""


def ejecutable():
    """La ruta de la orden `tailscale` (en Windows no siempre está en el PATH), o None."""
    encontrado = shutil.which("tailscale")
    if encontrado:
        return encontrado
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432")):
        if base and (Path(base) / "Tailscale" / "tailscale.exe").is_file():
            return str(Path(base) / "Tailscale" / "tailscale.exe")
    return None


def _ejecutar(*argumentos) -> str:
    """Lo que escribe `tailscale <argumentos>`; ErrorTailscale si no se puede o falla."""
    orden = ejecutable()
    if orden is None:
        raise ErrorTailscale("no encuentro Tailscale. Instálalo en este equipo "
                             "(https://tailscale.com/download) y entra con tu cuenta.")
    try:
        resultado = subprocess.run(
            [orden, *argumentos], capture_output=True, encoding="utf-8", errors="replace",
            timeout=ESPERA, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ErrorTailscale(f"Tailscale no responde ({exc}).") from None
    if resultado.returncode != 0:
        detalle = (resultado.stderr or resultado.stdout or "").strip()
        raise ErrorTailscale(f"Tailscale ha fallado: {detalle or resultado.returncode}")
    return resultado.stdout


def nombre_equipo() -> str:
    """El nombre de este equipo en la tailnet (`equipo.tailnet.ts.net`), en minúsculas.

    Lanza ErrorTailscale si Tailscale no está instalado o conectado, o si el equipo no tiene
    nombre (hace falta MagicDNS, activado por defecto en las tailnets nuevas).
    """
    try:
        datos = json.loads(_ejecutar("status", "--json"))
    except ValueError:
        raise ErrorTailscale("Tailscale ha respondido algo que no entiendo.") from None
    if not isinstance(datos, dict) or datos.get("BackendState") != "Running":
        raise ErrorTailscale("Tailscale no está conectado: ábrelo y entra con tu cuenta.")
    propio = datos.get("Self") if isinstance(datos.get("Self"), dict) else {}
    nombre = str(propio.get("DNSName") or "").rstrip(".").lower()
    if not _RE_NOMBRE.fullmatch(nombre):
        raise ErrorTailscale("este equipo no tiene nombre en Tailscale: activa MagicDNS en la "
                             "consola de Tailscale (apartado DNS).")
    return nombre


def puerto_publicado(nombre: str, puerto_local: int):
    """El puerto HTTPS con que `tailscale serve` ya publica 127.0.0.1:`puerto_local` entero
    (en `/`), o None si no lo publica o no se sabe."""
    try:
        datos = json.loads(_ejecutar("serve", "status", "--json") or "{}")
    except (ErrorTailscale, ValueError):
        return None
    destinos = {f"http://127.0.0.1:{puerto_local}", f"http://localhost:{puerto_local}"}
    web = datos.get("Web") if isinstance(datos, dict) else None
    for direccion, sitio in (web if isinstance(web, dict) else {}).items():
        host, _, puerto = str(direccion).rpartition(":")
        manejadores = sitio.get("Handlers") if isinstance(sitio, dict) else None
        if host.lower() != nombre or not puerto.isdigit() or not isinstance(manejadores, dict):
            continue
        raiz = manejadores.get("/")
        if isinstance(raiz, dict) and str(raiz.get("Proxy", "")).rstrip("/") in destinos:
            return int(puerto)
    return None


def orden_publicar(puerto_local: int, puerto_https: int = PUERTO_HTTPS) -> str:
    """La orden que publica las notas en la tailnet (una vez; sigue al reiniciar)."""
    return f"tailscale serve --bg --https={puerto_https} http://127.0.0.1:{puerto_local}"


def direccion(nombre: str, puerto_https: int = PUERTO_HTTPS, ruta: str = "") -> str:
    """`https://nombre[:puerto]/ruta`, sin el puerto si es el 443."""
    puerto = "" if puerto_https == 443 else f":{puerto_https}"
    return f"https://{nombre}{puerto}/{ruta.lstrip('/')}"
