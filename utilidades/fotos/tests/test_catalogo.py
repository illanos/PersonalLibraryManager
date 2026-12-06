import importlib.util
import os
import sqlite3
import unittest
from pathlib import Path

from exportador.catalogo import Catalogo, info_por_destino, ruta_catalogo, uri_solo_lectura
from exportador.fusionar import _leer_papelera
from tests.ayudas import CasoConCarpeta

RAIZ = Path(__file__).resolve().parents[3]


def ruta_de_red(ruta: Path):
    r"""La misma carpeta vista como carpeta de red (`\\localhost\C$\…`), o None si este equipo no la da."""
    if os.name != "nt" or not ruta.drive.endswith(":"):
        return None
    red = Path(rf"\\localhost\{ruta.drive[0]}$") / ruta.relative_to(ruta.anchor)
    try:
        return red if red.exists() else None
    except OSError:
        return None


class Registrar(CasoConCarpeta):
    """La clave es el MD5 del origen: una fila nueva no pisa la de otro archivo con el mismo
    contenido que sigue en la biblioteca o en su papelera (perdería su origen y su fecha)."""

    FILA = dict(hash="h1", tipo="video", tamano=1, mtime_ns=1, fecha="2008-06-25T21:35:02")

    def setUp(self):
        super().setUp()
        self.bib = self.dir / "bib"
        (self.bib / "2008").mkdir(parents=True)
        (self.bib / "2008" / "a.mp4").write_bytes(b"a")

    def filas(self, cat):
        return [(f["destino"], f["origen"], f["fuente_fecha"]) for f in cat.filas()]

    def test_no_pisa_la_fila_de_otra_copia_que_sigue_en_la_biblioteca(self):
        with Catalogo(self.bib) as cat:
            self.assertTrue(cat.registrar(origen="takeout/a.mpg", destino="2008/a.mp4",
                                          fuente_fecha="google", **self.FILA))
            self.assertFalse(cat.registrar(origen="VideoLog/a.mpg", destino="2011/a.mp4",
                                           fuente_fecha="archivo", **self.FILA))
            self.assertEqual(self.filas(cat), [("2008/a.mp4", "takeout/a.mpg", "google")])
            # El mismo archivo sí se puede volver a anotar
            self.assertTrue(cat.registrar(origen="takeout/a.mpg", destino="2008/a.mp4",
                                          fuente_fecha="google", **self.FILA))
            # Si se borró a mano, la fila pasa a quien lo vuelva a traer
            (self.bib / "2008" / "a.mp4").unlink()
            self.assertTrue(cat.registrar(origen="VideoLog/a.mpg", destino="2011/a.mp4",
                                          fuente_fecha="archivo", **self.FILA))
            self.assertEqual(self.filas(cat), [("2011/a.mp4", "VideoLog/a.mpg", "archivo")])

    def test_ni_la_de_una_que_esta_en_la_papelera(self):
        from exportador.limpieza import Limpieza
        with Catalogo(self.bib) as cat:
            cat.registrar(origen="takeout/a.mpg", destino="2008/a.mp4", fuente_fecha="google",
                          **self.FILA)
        Limpieza(self.bib).mover_a_papelera("2008/a.mp4", "prueba")
        with Catalogo(self.bib) as cat:
            self.assertFalse(cat.registrar(origen="VideoLog/a.mpg", destino="2011/a.mp4",
                                           fuente_fecha="archivo", **self.FILA))
            self.assertEqual(self.filas(cat), [("2008/a.mp4", "takeout/a.mpg", "google")])


class UriSoloLectura(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "las rutas de red \\\\equipo\\carpeta son de Windows")
    def test_carpeta_de_red_sin_equipo_como_autoridad(self):
        self.assertEqual(uri_solo_lectura(Path(r"\\servidor\datos\Mis fotos #1\catalogo.sqlite")),
                         "file:////servidor/datos/Mis%20fotos%20%231/catalogo.sqlite?mode=ro")

    @unittest.skipUnless(os.name == "nt", "unidad con letra: solo en Windows")
    def test_unidad_local_sin_cambios(self):
        self.assertEqual(uri_solo_lectura(Path(r"D:\Biblioteca\.exportador\catalogo.sqlite")),
                         "file:///D:/Biblioteca/.exportador/catalogo.sqlite?mode=ro")


class CatalogoEnCarpetaDeRed(CasoConCarpeta):
    """El catálogo de una biblioteca abierta por su ruta de red se lee igual que por la local."""

    DESTINO = "2008/07-Julio/20080707_051304.mov"

    def setUp(self):
        super().setUp()
        self.bib = self.dir.resolve() / "Biblioteca"
        with Catalogo(self.bib) as cat:
            cat.registrar(hash="h1", tipo="video", origen=r"E:\VideoLog\2008\dscn0100.mov", tamano=1,
                          mtime_ns=1, destino=self.DESTINO, fuente_fecha="archivo")
        db = sqlite3.connect(ruta_catalogo(self.bib))
        db.execute("INSERT INTO descartadas (hash, destino, fecha) VALUES ('h2', 'x.jpg', '2024-01-01')")
        db.commit()
        db.close()
        self.red = ruta_de_red(self.bib)
        if self.red is None:
            self.skipTest("este equipo no da acceso a \\\\localhost\\<unidad>$")

    def test_simular_abre_el_catalogo(self):
        with Catalogo(self.red, simular=True) as cat:
            self.assertEqual(cat.filas()[0]["destino"], self.DESTINO)

    def test_info_por_destino_no_queda_vacio(self):
        info = info_por_destino(self.red)
        self.assertEqual(info, info_por_destino(self.bib))
        self.assertEqual(info[self.DESTINO]["fuente_fecha"], "archivo")

    def test_fusionar_lee_lo_descartado(self):
        self.assertEqual(_leer_papelera(self.red)[1], {"h2"})

    def test_solo_lectura(self):
        with Catalogo(self.red, simular=True) as cat, self.assertRaises(sqlite3.OperationalError):
            cat._db.execute("DELETE FROM archivos")

    def test_estado_biblioteca_de_la_skill(self):
        ruta = RAIZ / ".claude" / "skills" / "exportador" / "scripts" / "estado_biblioteca.py"
        spec = importlib.util.spec_from_file_location("estado_biblioteca", ruta)
        modulo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(modulo)
        db = modulo._catalogo(self.red)
        try:
            self.assertEqual(db.execute("SELECT destino FROM archivos").fetchone()[0], self.DESTINO)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
