"""Lógica de vídeo sin FFmpeg: se simulan ffprobe y la codificación."""

import json
import subprocess
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from exportador import videos
from tests.ayudas import CasoConCarpeta

CONTENIDO = b"\x00\x00\x00\x14ftypqt  " + b"v" * 984   # cabecera MOV válida, 1000 bytes

PROBE_IPHONE = {
    "format": {"duration": "12.5", "tags": {
        "creation_time": "2024-05-12T08:20:30.000000Z",
        "com.apple.quicktime.creationdate": "2024-05-12T10:20:30+0200",
        "com.apple.quicktime.make": "Apple", "com.apple.quicktime.model": "iPhone 13",
        "com.apple.quicktime.location.ISO6709": "+40.4168-003.7038+650.000/"}},
    "streams": [{"codec_type": "video", "codec_name": "hevc", "width": 1920, "height": 1080,
                 "side_data_list": [{"rotation": -90}]},
                {"codec_type": "audio"}],
}


def hora_local(*utc) -> datetime:
    """Una hora UTC en la hora local de este equipo, sin zona (como las del catálogo)."""
    return datetime(*utc, tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


class Sondeo(unittest.TestCase):
    def test_vertical_fecha_local_camara_y_gps(self):
        salida = subprocess.CompletedProcess([], 0, json.dumps(PROBE_IPHONE), "")
        with mock.patch("exportador.videos.subprocess.run", return_value=salida):
            info = videos.sondear(Path("x.mov"))
        self.assertEqual((info["ancho"], info["alto"]), (1080, 1920))   # se ve en vertical
        self.assertEqual(info["fecha"], datetime(2024, 5, 12, 10, 20, 30))
        self.assertEqual(info["camara"], "Apple iPhone 13")
        self.assertEqual(info["gps"], [40.4168, -3.7038])
        self.assertEqual(info["duracion"], 12.5)

    def test_ffprobe_falla(self):
        with mock.patch("exportador.videos.subprocess.run", side_effect=OSError):
            self.assertIsNone(videos.sondear(Path("x.mov")))


class Comando(unittest.TestCase):
    def test_escala_no_usa_dimensiones_fijas(self):
        # Error anterior: scale=1920:1080 deformaba los vídeos verticales de móvil
        filtro = videos.filtro_escala(1920)
        self.assertIn("if(gte(iw,ih)", filtro)
        self.assertIn("-2", filtro)
        self.assertNotIn("1080", filtro)

    def test_nunca_amplia_un_video_pequeno(self):
        # El filtro limita con min(iw, máximo): un vídeo de 640x360 se queda en 640x360
        self.assertIn("min(iw,1920)", videos.filtro_escala(1920))
        self.assertIn("min(ih,1920)", videos.filtro_escala(1920))
        self.assertEqual(videos.dimensiones_objetivo(640, 360, 1920), (640, 360))

    def test_comando(self):
        cmd = videos.comando_codificacion(Path("a.mov"), Path("b.mp4.part"),
                                          videos.OpcionesVideos(codec="h265", crf=26))
        for esperado in ("-nostdin", "libx265", "hvc1", "-map_metadata"):
            self.assertIn(esperado, cmd)
        self.assertEqual(cmd[cmd.index("-crf") + 1], "26")
        self.assertEqual(cmd[-3:], ["-f", "mp4", "b.mp4.part"])

    def test_dimensiones_previstas(self):
        self.assertEqual(videos.dimensiones_objetivo(3840, 2160, 1920), (1920, 1080))
        self.assertEqual(videos.dimensiones_objetivo(1080, 1920, 1280), (720, 1280))
        self.assertEqual(videos.dimensiones_objetivo(1279, 721, 1920), (1278, 720))


class Procesamiento(CasoConCarpeta):
    def setUp(self):
        super().setUp()
        self.origen, self.destino = self.dir / "videos", self.dir / "biblioteca"
        self.origen.mkdir()
        self.video = self.origen / "VID_20240512_102030.mov"
        self.video.write_bytes(CONTENIDO)

    def procesar(self, bytes_salida=None, ok=True, **opciones):
        def codificar(cmd, duracion=0, etiqueta="", video=""):
            if bytes_salida is not None:
                Path(cmd[-1]).write_bytes(b"x" * bytes_salida)
            return ok, "" if ok else "Conversion failed!"
        with mock.patch("exportador.videos.sondear", return_value=None), \
                mock.patch("exportador.videos.ejecutar_ffmpeg", side_effect=codificar):
            return videos.procesar_videos(self.origen, self.destino, False,
                                          videos.OpcionesVideos(**opciones))

    def test_correcto_no_toca_el_original(self):
        stats = self.procesar(bytes_salida=100)
        self.assertEqual(stats["procesados"], 1)
        self.assertEqual(self.video.read_bytes(), CONTENIDO)
        archivos = self.archivos(self.destino)
        self.assertIn("2024/05-Mayo/20240512_102030.mp4", archivos)
        self.assertFalse(any(a.startswith("originales/") for a in archivos))
        self.assertFalse([a for a in archivos if a.endswith(".part")])

    def test_con_originales_copia_el_original(self):
        self.procesar(bytes_salida=100, conservar_originales=True)
        self.assertTrue(self.video.exists())
        self.assertIn("originales/2024/05-Mayo/VID_20240512_102030.mov",
                      self.archivos(self.destino))

    def test_segunda_ejecucion_no_reimporta(self):
        self.procesar(bytes_salida=100)
        stats = self.procesar(bytes_salida=100)
        self.assertEqual((stats["procesados"], stats["ya_importados"]), (0, 1))

    def test_si_no_reduce_peso_entra_el_original(self):
        stats = self.procesar(bytes_salida=5000)
        self.assertEqual(stats["sin_cambios"], 1)
        self.assertIn("2024/05-Mayo/20240512_102030.mov", self.archivos(self.destino))
        self.assertNotIn("2024/05-Mayo/20240512_102030.mp4", self.archivos(self.destino))
        self.assertTrue(self.video.exists())

    def test_error_no_toca_el_original(self):
        stats = self.procesar(bytes_salida=100, ok=False)
        self.assertEqual(stats["errores"], 1)
        self.assertTrue(self.video.exists())
        self.assertFalse([a for a in self.archivos(self.destino)
                          if a.endswith((".mp4", ".part"))])

    def test_segunda_ejecucion_no_repite(self):
        self.procesar(bytes_salida=100)
        self.video.write_bytes(CONTENIDO)   # mismo contenido vuelve a aparecer
        stats = self.procesar(bytes_salida=100)
        self.assertEqual((stats["procesados"], stats["ya_importados"]), (0, 1))


    def test_lo_que_esta_en_la_papelera_no_vuelve(self):
        # Quitado con «Limpiar repetidas» o al fusionar (sustituido por una copia mejor):
        # no se reimporta, y su fila del catálogo queda para cuando se restaure
        from exportador.catalogo import info_por_destino
        from exportador.limpieza import Limpieza
        self.procesar(bytes_salida=100)
        rel = "2024/05-Mayo/20240512_102030.mp4"
        Limpieza(self.destino).mover_a_papelera(rel, "prueba")
        stats = self.procesar(bytes_salida=100)
        self.assertEqual((stats["procesados"], stats.get("descartadas")), (0, 1))
        self.assertNotIn(rel, self.archivos(self.destino))
        Limpieza(self.destino).restaurar()
        self.assertEqual(Path(info_por_destino(self.destino)[rel]["origen"]).name, self.video.name)


class FechaDelNombre(CasoConCarpeta):
    """Datos reales: los metadatos de 105 de 400 vídeos eran de un reprocesado posterior."""

    def test_nombre_de_camara_corrige_metadatos_de_un_reprocesado(self):
        info = {"fecha": datetime(2016, 8, 16, 3, 33, 54)}
        self.assertEqual(videos.fecha_video(Path("VID_20160812_203028.mp4"), info),
                         (datetime(2016, 8, 12, 20, 30, 28), "nombre"))

    def test_pocos_minutos_de_diferencia_mandan_los_metadatos(self):
        info = {"fecha": datetime(2016, 8, 12, 20, 36, 2)}   # p. ej. hora de fin de grabación
        self.assertEqual(videos.fecha_video(Path("VID_20160812_203028.mp4"), info),
                         (info["fecha"], "metadatos"))

    def test_sin_hora_en_el_nombre_mandan_los_metadatos(self):
        info = {"fecha": datetime(2025, 3, 2, 12, 19, 37)}
        self.assertEqual(videos.fecha_video(Path("VID-20250301-WA0001.mp4"), info),
                         (info["fecha"], "metadatos"))

    # El Pixel nombra en UTC; lo que estaba en la papelera del móvil lleva .trashed- delante
    PIXEL = ("PXL_20250302_112109734.mp4", "PXL_20250302_112109734.VB-01.COVER.mp4",
             ".trashed-1770811117-PXL_20250302_112109734.mp4", "copia_pxl_20250302_112109734.mp4")

    def test_nombre_de_pixel_en_utc_no_desplaza_la_hora(self):
        info = {"fecha": hora_local(2025, 3, 2, 11, 24, 50)}   # fin de la grabación
        for nombre in self.PIXEL:
            self.assertEqual(videos.fecha_video(Path(nombre), info),
                             (info["fecha"], "metadatos"), nombre)

    def test_nombre_de_pixel_tambien_corrige_metadatos_que_no_cuadran(self):
        info = {"fecha": hora_local(2025, 3, 2, 11, 50, 58)}   # 29 min después de empezar
        for nombre in self.PIXEL:
            self.assertEqual(videos.fecha_video(Path(nombre), info),
                             (hora_local(2025, 3, 2, 11, 21, 9), "nombre"), nombre)

    def test_nombre_de_pixel_sin_metadatos_pasa_a_hora_local(self):
        for nombre in self.PIXEL:
            self.assertEqual(videos.fecha_video(Path(nombre)),
                             (hora_local(2025, 3, 2, 11, 21, 9), "nombre"), nombre)

    def test_el_video_exportado_lleva_la_fecha_corregida(self):
        from datetime import timezone
        origen = self.dir / "movil"
        origen.mkdir()
        (origen / "VID_20160812_203028.mp4").write_bytes(CONTENIDO)
        comandos = []

        def codificar(cmd, duracion=0, etiqueta="", video=""):
            comandos.append(cmd)
            Path(cmd[-1]).write_bytes(b"x" * 100)
            return True, ""
        info = {"fecha": datetime(2016, 8, 16, 3, 33, 54), "duracion": 5.0}
        with mock.patch("exportador.videos.sondear", return_value=info), \
                mock.patch("exportador.videos.ejecutar_ffmpeg", side_effect=codificar):
            videos.procesar_videos(origen, self.dir / "bib", False, videos.OpcionesVideos())
        self.assertTrue((self.dir / "bib/2016/08-Agosto/20160812_203028.mp4").exists())
        utc = datetime(2016, 8, 12, 20, 30, 28).astimezone(timezone.utc)
        self.assertIn(f"creation_time={utc:%Y-%m-%dT%H:%M:%S}Z", comandos[0])


if __name__ == "__main__":
    unittest.main()
