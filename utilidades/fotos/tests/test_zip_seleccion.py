import io
import os
import zipfile
from unittest import mock

from exportador import zip_seleccion
from exportador.zip_seleccion import Zip, cabecera_disposicion, nombre_descarga, nombres_unicos
from tests.ayudas import CasoConCarpeta


class ZipAlVuelo(CasoConCarpeta):
    def setUp(self):
        super().setUp()
        self.rutas = [self.dir / "2024" / "IMG_0001.jpg", self.dir / "2023" / "img_0001.JPG",
                      self.dir / "Cumpleaños.mp4", self.dir / "vacio.opus"]
        for ruta, datos in zip(self.rutas, (os.urandom(300_000), b"hola", os.urandom(5000), b"")):
            ruta.parent.mkdir(parents=True, exist_ok=True)
            ruta.write_bytes(datos)

    def escribir(self, zip_) -> bytes:
        salida = io.BytesIO()
        zip_.escribir(salida)
        return salida.getvalue()

    def comprobar(self, datos: bytes):
        with zipfile.ZipFile(io.BytesIO(datos)) as z:
            self.assertIsNone(z.testzip())                  # todos los CRC cuadran
            self.assertEqual(z.namelist(), ["IMG_0001.jpg", "img_0001 (2).JPG",
                                            "Cumpleaños.mp4", "vacio.opus"])
            for ruta, info in zip(self.rutas, z.infolist()):
                self.assertEqual(z.read(info), ruta.read_bytes())
                self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
                self.assertEqual(info.flag_bits & 0x08, 0)  # sin «data descriptor»

    def test_el_tamano_se_sabe_antes_de_escribirlo(self):
        zip_ = Zip(self.rutas)
        datos = self.escribir(zip_)
        self.assertEqual(len(datos), zip_.tamano)
        self.comprobar(datos)
        self.assertEqual(zip_.bytes_archivos, 305_004)

    def test_zip64(self):
        # Con los límites a 1 todo va en ZIP64, como un vídeo o un ZIP de más de 4 GB
        with mock.patch.multiple(zip_seleccion, LIMITE=1, LIMITE_ENTRADAS=1):
            zip_ = Zip(self.rutas)
            datos = self.escribir(zip_)
        self.assertEqual(len(datos), zip_.tamano)
        self.assertIn(b"PK\x06\x06", datos)                 # registro final ZIP64
        self.comprobar(datos)

    def test_si_un_archivo_cambia_se_corta(self):
        zip_ = Zip(self.rutas)
        self.assertTrue(zip_.vigente())
        self.rutas[1].write_bytes(b"ho")
        self.assertFalse(zip_.vigente())
        with self.assertRaises(OSError):
            self.escribir(zip_)
        self.rutas[1].unlink()
        self.assertFalse(zip_.vigente())

    def test_nombres(self):
        self.assertEqual(nombres_unicos(["a/x.jpg", "b/X.jpg", "c/x.jpg", "x (2).jpg"]),
                         ["x.jpg", "X (2).jpg", "x (3).jpg", "x (2) (2).jpg"])
        self.assertEqual(nombre_descarga('Salida 2024-05-12 a "2024/06" (12)'),
                         "Salida 2024-05-12 a 2024 06 (12).zip")
        self.assertEqual(nombre_descarga("  ..\r\n "), "fotos.zip")
        self.assertEqual(cabecera_disposicion("Galería (3).zip"),
                         "attachment; filename=\"Galeria (3).zip\"; "
                         "filename*=UTF-8''Galer%C3%ADa%20%283%29.zip")
