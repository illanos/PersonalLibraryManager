"""Certificados para servir la galería por HTTPS en la red de casa (`galeria --red --https`).

Ninguna autoridad pública firma certificados para una IP privada como 192.168.1.140, así que
el programa crea una autoridad de certificados (CA) propia de este equipo, una sola vez, y con
ella firma el certificado del servidor para las IP que tenga el equipo. Cada móvil u ordenador
de casa instala una vez el certificado de la CA (lo explica la página /certificado.html de la
galería) y a partir de ahí el navegador muestra el candado.

- La CA solo puede firmar para IP privadas y 127.0.0.1 (restricciones de nombre, críticas):
  aunque su clave se filtrara, no serviría para hacerse pasar por ninguna web de internet.
- Su clave privada no sale de este equipo: `<datos>/https/ca.key` (fuera del repositorio).
- Si cambian las IP o el certificado del servidor va a caducar, se rehace solo con la misma
  CA: no hay que volver a instalar nada en el móvil.
- Requiere `cryptography` (opcional: pip install cryptography); sin él, la galería sigue por
  HTTP con un aviso. Se importa dentro de las funciones.
"""

import datetime
import hashlib
import ipaddress
import os
import ssl
from pathlib import Path

from .descargas import CARPETA_DATOS

CARPETA_HTTPS = CARPETA_DATOS / "https"
NOMBRE_CA = "Exportador: galería de casa"
NOMBRE_SERVIDOR = "Galería del Exportador"
# Lo único para lo que puede firmar la CA. Un permitido DNS que no existe («invalid») deja
# fuera todos los nombres de dominio: sin él, los nombres no tendrían restricción.
REDES_PERMITIDAS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")
DOMINIO_IMPOSIBLE = "invalid"
DIAS_CA = 3650
DIAS_SERVIDOR = 397          # los navegadores no admiten más de 398; Apple, 825
RENOVAR_ANTES = datetime.timedelta(days=30)
MENSAJE_SIN_CRYPTOGRAPHY = ("AVISO: HTTPS necesita cryptography; la galería sigue por HTTP. "
                            "Para activarlo:\n    pip install cryptography")


def disponible() -> bool:
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return False
    return True


def huella(der: bytes) -> str:
    """SHA-256 de un certificado (DER), como lo enseñan los móviles: AB:CD:…"""
    return ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())


def _carpeta(carpeta) -> Path:
    return Path(carpeta) if carpeta else CARPETA_HTTPS


def _ahora() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _escribir(ruta: Path, datos: bytes, privado: bool = False):
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tmp = ruta.with_name(ruta.name + ".part")
    tmp.write_bytes(datos)
    if privado:
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    os.replace(tmp, ruta)


def _nueva_clave():
    from cryptography.hazmat.primitives.asymmetric import ec
    return ec.generate_private_key(ec.SECP256R1())


def _pem_clave(clave) -> bytes:
    from cryptography.hazmat.primitives import serialization
    return clave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                               serialization.NoEncryption())


def _pem_certificado(certificado) -> bytes:
    from cryptography.hazmat.primitives import serialization
    return certificado.public_bytes(serialization.Encoding.PEM)


def _leer(ruta_crt: Path, ruta_key: Path):
    """(certificado, clave) guardados y que se corresponden, o (None, None)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    try:
        certificado = x509.load_pem_x509_certificate(ruta_crt.read_bytes())
        clave = serialization.load_pem_private_key(ruta_key.read_bytes(), password=None)
    except (OSError, ValueError, TypeError):
        return None, None
    formato = (serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if certificado.public_key().public_bytes(*formato) != clave.public_key().public_bytes(*formato):
        return None, None
    return certificado, clave


def _vigente(certificado) -> bool:
    return certificado.not_valid_after_utc - RENOVAR_ANTES > _ahora()


def _uso_de_clave(firma_certificados: bool):
    from cryptography import x509
    return x509.KeyUsage(digital_signature=not firma_certificados, content_commitment=False,
                         key_encipherment=False, data_encipherment=False, key_agreement=False,
                         key_cert_sign=firma_certificados, crl_sign=firma_certificados,
                         encipher_only=False, decipher_only=False)


def asegurar_ca(carpeta: Path = None):
    """(certificado, clave) de la CA de este equipo: la guardada si sigue valiendo, o una nueva."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.x509.oid import NameOID
    carpeta = _carpeta(carpeta)
    certificado, clave = _leer(carpeta / "ca.crt", carpeta / "ca.key")
    if certificado is not None and _vigente(certificado):
        return certificado, clave
    clave = _nueva_clave()
    nombre = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, NOMBRE_CA),
                        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Exportador (local)")])
    permitidos = [x509.IPAddress(ipaddress.ip_network(red)) for red in REDES_PERMITIDAS]
    permitidos.append(x509.DNSName(DOMINIO_IMPOSIBLE))
    ahora = _ahora()
    certificado = (
        x509.CertificateBuilder()
        .subject_name(nombre).issuer_name(nombre).public_key(clave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(ahora - datetime.timedelta(hours=1))
        .not_valid_after(ahora + datetime.timedelta(days=DIAS_CA))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(_uso_de_clave(firma_certificados=True), critical=True)
        .add_extension(x509.NameConstraints(permitted_subtrees=permitidos,
                                            excluded_subtrees=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(clave.public_key()),
                       critical=False)
        .sign(clave, hashes.SHA256()))
    _escribir(carpeta / "ca.key", _pem_clave(clave), privado=True)
    _escribir(carpeta / "ca.crt", _pem_certificado(certificado))
    return certificado, clave


def _ips_permitidas(ips) -> list:
    redes = [ipaddress.ip_network(red) for red in REDES_PERMITIDAS]
    todas = {ipaddress.ip_address(ip) for ip in [*ips, "127.0.0.1"]}
    return sorted(ip for ip in todas if ip.version == 4 and any(ip in red for red in redes))


def asegurar_certificado_servidor(ips, carpeta: Path = None) -> tuple:
    """(ruta del .crt, ruta del .key) del servidor para `ips` (y 127.0.0.1).

    Reutiliza el guardado si lo firmó la CA actual, cubre esas IP y no va a caducar; si no, lo
    rehace con la misma CA, así que los equipos que ya la tienen instalada no notan nada.
    """
    from cryptography import x509
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    carpeta = _carpeta(carpeta)
    ca, clave_ca = asegurar_ca(carpeta)
    ips = _ips_permitidas(ips)
    ruta_crt, ruta_key = carpeta / "servidor.crt", carpeta / "servidor.key"
    certificado, clave = _leer(ruta_crt, ruta_key)
    if certificado is not None and _vigente(certificado):
        try:
            certificado.verify_directly_issued_by(ca)
            nombres = certificado.extensions.get_extension_for_class(
                x509.SubjectAlternativeName).value
            if set(ips) <= set(nombres.get_values_for_type(x509.IPAddress)):
                return ruta_crt, ruta_key
        except (InvalidSignature, ValueError, TypeError, x509.ExtensionNotFound):
            pass                       # de una CA anterior, o sin las IP: se rehace
    clave = _nueva_clave()
    ahora = _ahora()
    caduca = min(ahora + datetime.timedelta(days=DIAS_SERVIDOR), ca.not_valid_after_utc)
    certificado = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, NOMBRE_SERVIDOR)]))
        .issuer_name(ca.subject).public_key(clave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(ahora - datetime.timedelta(hours=1))
        .not_valid_after(caduca)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip) for ip in ips]),
                       critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(_uso_de_clave(firma_certificados=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(clave.public_key()),
                       critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.public_key()),
                       critical=False)
        .sign(clave_ca, hashes.SHA256()))
    _escribir(ruta_key, _pem_clave(clave), privado=True)
    _escribir(ruta_crt, _pem_certificado(certificado))
    return ruta_crt, ruta_key


def certificado_ca(carpeta: Path = None) -> bytes:
    """El certificado de la CA en DER, el que se instala en los demás equipos."""
    from cryptography.hazmat.primitives import serialization
    ca, _ = asegurar_ca(carpeta)
    return ca.public_bytes(serialization.Encoding.DER)


def contexto_tls(ips, carpeta: Path = None) -> ssl.SSLContext:
    """Contexto TLS de servidor con el certificado para `ips` (TLS 1.2 o posterior)."""
    ruta_crt, ruta_key = asegurar_certificado_servidor(ips, carpeta)
    contexto = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    contexto.minimum_version = ssl.TLSVersion.TLSv1_2
    contexto.load_cert_chain(ruta_crt, ruta_key)
    return contexto
