import http.client
import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

from exportador import clasificacion, galeria, servidor
from exportador.catalogo import Catalogo
from exportador.clasificacion import es_foto_en_movimiento
from exportador.fotos import OpcionesFotos, procesar_fotos
from exportador.servidor import crear_servidor
from tests.ayudas import CasoConCarpeta, crear_foto


class Indice(CasoConCarpeta):
    def setUp(self):
        super().setUp()
        crear_foto(self.dir / "movil" / "IMG_0001.jpg", completa=True)
        crear_foto(self.dir / "movil" / "Screenshot_20240305-101112.jpg", tam=(300, 650),
                   fecha=None)
        self.bib = self.dir / "bib"
        procesar_fotos(self.dir / "movil", self.bib, False,
                       OpcionesFotos(hilos=1, conservar_originales=True))

    def test_genera_indice_con_metadatos_y_miniaturas(self):
        self.assertTrue(galeria.generar_galeria(self.bib))
        datos = json.loads((self.bib / "galeria.json").read_text(encoding="utf-8"))
        por_nombre = {e["nombre_original"]: e for e in datos["elementos"]}
        foto = por_nombre["IMG_0001.jpg"]
        self.assertEqual(foto["etiquetas"][:2], ["playa", "vacaciones"])
        self.assertEqual(foto["personas"], ["Ana"])
        self.assertEqual(foto["original"], "originales/2023/08-Agosto/IMG_0001.jpg")
        self.assertIn("Selfies", foto["auto"])
        self.assertIn("Con ubicación", foto["auto"])
        captura = por_nombre["Screenshot_20240305-101112.jpg"]
        self.assertEqual(set(captura["auto"]), {"Capturas", "Verticales"})
        for e in datos["elementos"]:
            self.assertTrue((self.bib / e["thumb"]).exists())
        self.assertTrue((self.bib / "galeria.html").exists())

    def test_regeneracion_incremental_y_limpieza(self):
        galeria.generar_galeria(self.bib)
        huerfana = self.bib / "_galeria" / "thumbs" / "huerfana.jpg"
        huerfana.write_bytes(b"x")
        with mock.patch("exportador.metadatos.leer_metadatos") as leer:
            _, stats = galeria.construir_indice(self.bib)
        leer.assert_not_called()
        self.assertEqual(stats["reutilizados"], 2)
        self.assertFalse(huerfana.exists())

    def test_foto_y_video_con_el_mismo_nombre_no_comparten_miniatura(self):
        self.assertNotEqual(galeria._clave("2024/05/a.jpg"), galeria._clave("2024/05/a.mp4"))

    def test_etiquetas_automaticas(self):
        auto = galeria.etiquetas_automaticas
        self.assertEqual(auto({"nombre_original": "IMG-20250402-WA0007.jpg"}), ["WhatsApp"])
        self.assertEqual(auto({"ancho": 8000, "alto": 2000}), ["Panorámicas"])
        self.assertEqual(auto({"ancho": 1080, "alto": 2400}), ["Verticales"])
        self.assertEqual(auto({"fuente_fecha": "archivo", "valoracion": 3}),
                         ["Con estrellas", "Fecha dudosa"])


class FotosEnMovimiento(CasoConCarpeta):
    """Los vídeos de menos de 5 s, en su propia categoría (FFmpeg simulado)."""

    # Los vídeos falsos llevan escrita su duración, que es lo que «lee» el ffprobe simulado
    DURACIONES = {"2024/05-Mayo/20240512_100000.mp4": 3.0,
                  "2024/05-Mayo/20240512_110000.mp4": 5.0,
                  "2023/01-Enero/20230101_120000.mp4": 10.0,
                  "2023/01-Enero/20230101_130000.mp4": 4.94,
                  "2023/01-Enero/20230101_140000.mp4": 0,        # duración desconocida
                  "WhatsApp/2024/05-Mayo/20240512_120000.mp4": 2.0,
                  "2022/02-Febrero/VID-20220202-WA0001.mp4": 2.0}   # biblioteca antigua
    CORTOS = {"2024/05-Mayo/20240512_100000.mp4", "2023/01-Enero/20230101_130000.mp4"}

    def setUp(self):
        super().setUp()
        self.bib = self.dir / "bib"
        for rel, segundos in self.DURACIONES.items():
            (self.bib / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.bib / rel).write_text(str(segundos))
        crear_foto(self.bib / "2024/05-Mayo/20240512_100000.jpg")
        self.sondear = self.simular("exportador.videos.sondear", side_effect=lambda ruta: {
            "duracion": float(ruta.read_text()), "ancho": 640, "alto": 480})
        self.simular("exportador.galeria.shutil.which", return_value="ffmpeg")
        self.simular("exportador.galeria._miniatura_video",
                     side_effect=lambda ruta, destino, duracion: destino.write_bytes(b"jpg"))

    def simular(self, que, **kwargs):
        parche = mock.patch(que, **kwargs)
        self.addCleanup(parche.stop)
        return parche.start()

    def generar(self) -> dict:
        self.assertTrue(galeria.generar_galeria(self.bib))
        return json.loads((self.bib / "galeria.json").read_text(encoding="utf-8"))

    def en_movimiento(self, datos) -> set:
        return {e["src"] for e in datos["elementos"]
                if galeria.ETIQUETA_MOVIMIENTO in e.get("auto", [])}

    def test_regla(self):
        for segundos in (0.1, 3, 4.9):
            self.assertTrue(es_foto_en_movimiento("video", segundos), segundos)
        for segundos in (5, 5.0, 10, 0, None):   # 5 s justos no; sin duración, tampoco
            self.assertFalse(es_foto_en_movimiento("video", segundos), segundos)
        self.assertFalse(es_foto_en_movimiento("audio", 3))
        self.assertFalse(es_foto_en_movimiento("foto", 3))
        self.assertFalse(es_foto_en_movimiento("video", 3, whatsapp=True))

    def test_marca_los_cortos_sin_moverlos(self):
        datos = self.generar()
        self.assertEqual(self.en_movimiento(datos), self.CORTOS)
        por = {e["src"]: e for e in datos["elementos"]}
        self.assertEqual({e["tipo"] for s, e in por.items() if s.endswith(".mp4")}, {"video"})
        for rel in self.DURACIONES:
            self.assertTrue((self.bib / rel).is_file())
        # Los de WhatsApp siguen en su vista, estén en su carpeta o no
        for rel in ("WhatsApp/2024/05-Mayo/20240512_120000.mp4",
                    "2022/02-Febrero/VID-20220202-WA0001.mp4"):
            self.assertEqual((por[rel]["ambito"], por[rel]["auto"]), ("whatsapp", ["WhatsApp"]))
        self.assertIn("Fotos en movimiento: 2 de los vídeos", self.consola.getvalue())

    def test_whatsapp_por_su_origen(self):
        rel = "2024/05-Mayo/20240512_100000.mp4"
        with Catalogo(self.bib) as cat:
            cat.registrar(hash="h", tipo="video", origen=r"C:\movil\WhatsApp Video\clip.mp4",
                          tamano=1, mtime_ns=1, destino=rel)
        self.assertEqual(self.en_movimiento(self.generar()), self.CORTOS - {rel})

    def test_regenerar_reutiliza_y_mantiene_la_categoria(self):
        primera = self.generar()
        self.sondear.reset_mock()
        self.assertEqual(self.generar(), primera)
        _, stats = galeria.construir_indice(self.bib)
        self.sondear.assert_not_called()
        self.assertEqual((stats["reutilizados"], stats["movimiento"], stats["videos"]), (8, 2, 7))

    def test_biblioteca_con_la_galeria_de_antes(self):
        # Una galeria.json sin la categoría la recibe al regenerar, sin releer ningún vídeo
        datos = self.generar()
        for e in datos["elementos"]:
            e["auto"] = [a for a in e.get("auto", []) if a != galeria.ETIQUETA_MOVIMIENTO]
        del datos["segundos_movimiento"]
        (self.bib / "galeria.json").write_text(json.dumps(datos), encoding="utf-8")
        self.sondear.reset_mock()
        nuevos = self.generar()
        self.sondear.assert_not_called()
        self.assertEqual(self.en_movimiento(nuevos), self.CORTOS)

    def test_el_umbral_se_cambia_en_un_solo_sitio(self):
        self.generar()
        self.sondear.reset_mock()
        with mock.patch.object(clasificacion, "SEGUNDOS_MOVIMIENTO", 4):
            datos = self.generar()
        self.sondear.assert_not_called()
        self.assertEqual(self.en_movimiento(datos), {"2024/05-Mayo/20240512_100000.mp4"})

    def test_la_pagina_usa_la_etiqueta_y_el_umbral_del_indice(self):
        self.assertEqual(self.generar()["segundos_movimiento"], clasificacion.SEGUNDOS_MOVIMIENTO)
        pagina = (self.bib / "galeria.html").read_text(encoding="utf-8")
        self.assertIn(f"const MOVIMIENTO = '{galeria.ETIQUETA_MOVIMIENTO}';", pagina)
        self.assertIn('data-tipo="movimiento"', pagina)
        self.assertIn("datos.segundos_movimiento", pagina)


class Servidor(CasoConCarpeta):
    def setUp(self):
        super().setUp()
        (self.dir / "video.mp4").write_bytes(bytes(range(256)) * 4)
        self.servidor = crear_servidor(self.dir, puerto=0, intentos=1)
        self.puerto = self.servidor.server_address[1]
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()

    def tearDown(self):
        self.servidor.shutdown()
        self.servidor.server_close()
        super().tearDown()

    def pedir(self, metodo, ruta, cuerpo=None, cabeceras=None):
        conexion = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=5)
        conexion.request(metodo, ruta, body=cuerpo, headers=cabeceras or {})
        respuesta = conexion.getresponse()
        datos = respuesta.read()
        conexion.close()
        return respuesta, datos

    def test_peticiones_parciales(self):
        r, datos = self.pedir("GET", "/video.mp4", cabeceras={"Range": "bytes=10-19"})
        self.assertEqual(r.status, 206)
        self.assertEqual(r.getheader("Content-Range"), "bytes 10-19/1024")
        self.assertEqual(datos, bytes(range(10, 20)))
        r, datos = self.pedir("GET", "/video.mp4", cabeceras={"Range": "bytes=-4"})
        self.assertEqual(datos, bytes(range(252, 256)))
        r, _ = self.pedir("GET", "/video.mp4", cabeceras={"Range": "bytes=5000-"})
        self.assertEqual(r.status, 416)
        r, datos = self.pedir("GET", "/video.mp4")
        self.assertEqual((r.status, len(datos), r.getheader("Accept-Ranges")), (200, 1024, "bytes"))

    def test_rechaza_host_ajeno(self):
        r, _ = self.pedir("GET", "/video.mp4", cabeceras={"Host": "evil.example"})
        self.assertEqual(r.status, 403)

    def test_favoritos(self):
        json_ = {"Content-Type": "application/json"}
        r, _ = self.pedir("POST", "/api/favoritos", b'["b.jpg", "a.jpg", "a.jpg"]', json_)
        self.assertEqual(r.status, 200)
        _, datos = self.pedir("GET", "/api/favoritos")
        self.assertEqual(json.loads(datos), ["a.jpg", "b.jpg"])
        r, _ = self.pedir("POST", "/api/favoritos", b"[]", {"Content-Type": "text/plain"})
        self.assertEqual(r.status, 415)
        r, _ = self.pedir("POST", "/api/favoritos", b"[]",
                          {**json_, "Origin": "https://evil.example"})
        self.assertEqual(r.status, 403)
        r, _ = self.pedir("POST", "/api/favoritos", b'{"no": "lista"}', json_)
        self.assertEqual(r.status, 400)


class ServidorEnRed(CasoConCarpeta):
    """Modo red: otros equipos de casa, con clave. Se liga a 127.0.0.1 (sin avisos del
    cortafuegos) y se cambia la IP del cliente para simular que llegan de otro equipo."""

    def setUp(self):
        super().setUp()
        (self.dir / "galeria.html").write_text("<p>galería</p>", encoding="utf-8")
        (self.dir / "video.mp4").write_bytes(bytes(range(256)) * 4)
        (self.dir / "2024").mkdir()
        (self.dir / "_galeria" / "thumbs").mkdir(parents=True)
        (self.dir / "_galeria" / "thumbs" / "a.webp").write_bytes(b"RIFF")
        (self.dir / "_galeria" / "caras.sqlite").write_bytes(b"SQLite")
        (self.dir / ".exportador").mkdir()
        (self.dir / ".exportador" / "catalogo.sqlite").write_bytes(b"SQLite")
        with mock.patch.object(servidor, "DIRECCION_RED", "127.0.0.1"), \
                mock.patch("builtins.print"):
            self.servidor = crear_servidor(self.dir, puerto=0, intentos=1, red=True)
        self.puerto = self.servidor.server_address[1]
        self.host = f"192.168.1.158:{self.puerto}"
        self.ip_cliente = "192.168.1.20"
        real = self.servidor.finish_request
        self.servidor.finish_request = lambda peticion, _direccion: real(
            peticion, (self.ip_cliente, 50000))
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()

    def tearDown(self):
        self.servidor.shutdown()
        self.servidor.server_close()
        super().tearDown()

    def pedir(self, metodo, ruta, cuerpo=None, cabeceras=None, con_clave=True):
        base = {"Host": self.host}
        if con_clave:
            base["Cookie"] = f"exportador_clave_{self.puerto}={self.servidor.clave}"
        conexion = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=5)
        conexion.request(metodo, ruta, body=cuerpo, headers={**base, **(cabeceras or {})})
        respuesta = conexion.getresponse()
        datos = respuesta.read()
        conexion.close()
        return respuesta, datos

    def test_escucha_solo_en_ipv4(self):
        self.assertEqual(servidor.DIRECCION_RED, "0.0.0.0")
        self.assertTrue(self.servidor.red)

    def test_sin_clave_no_entra(self):
        r, _ = self.pedir("GET", "/galeria.html", con_clave=False)
        self.assertEqual(r.status, 403)
        r, _ = self.pedir("GET", "/galeria.html?clave=otra", con_clave=False)
        self.assertEqual(r.status, 403)
        r, _ = self.pedir("GET", "/video.mp4", con_clave=False,
                          cabeceras={"Cookie": f"exportador_clave_{self.puerto}=otra"})
        self.assertEqual(r.status, 403)
        r, _ = self.pedir("GET", "/galeria.html?clave=%C3%B1", con_clave=False)
        self.assertEqual(r.status, 403)              # sin fallar con texto no ASCII

    def test_la_clave_de_la_direccion_queda_en_una_cookie(self):
        with mock.patch("builtins.print") as imprimir:
            r, datos = self.pedir("GET", f"/galeria.html?clave={self.servidor.clave}",
                                  con_clave=False)
        self.assertEqual((r.status, datos), (200, "<p>galería</p>".encode()))
        galleta = r.getheader("Set-Cookie")
        self.assertIn(f"exportador_clave_{self.puerto}={self.servidor.clave}", galleta)
        self.assertIn("HttpOnly", galleta)
        self.assertIn("SameSite=Strict", galleta)
        self.assertEqual(r.getheader("Referrer-Policy"), "same-origin")
        self.assertIn("192.168.1.20", imprimir.call_args[0][0])
        r, datos = self.pedir("GET", "/video.mp4", cabeceras={"Range": "bytes=10-19"})
        self.assertEqual((r.status, datos), (206, bytes(range(10, 20))))
        r, _ = self.pedir("GET", "/_galeria/thumbs/a.webp")
        self.assertEqual(r.status, 200)

    def test_solo_desde_la_red_de_casa(self):
        for ip in ("8.8.8.8", "100.64.0.1", "169.254.1.1"):
            with self.subTest(ip=ip):
                self.ip_cliente = ip
                r, _ = self.pedir("GET", "/galeria.html")
                self.assertEqual(r.status, 403)
        self.ip_cliente = "192.168.1.20"
        for host in ("evil.example", f"evil.example:{self.puerto}", f"8.8.8.8:{self.puerto}", ""):
            with self.subTest(host=host):     # DNS rebinding: el Host sería un nombre
                r, _ = self.pedir("GET", "/galeria.html", cabeceras={"Host": host})
                self.assertEqual(r.status, 403)
        self.assertTrue(servidor.en_red_de_casa("10.1.2.3"))
        self.assertTrue(servidor.en_red_de_casa("172.31.0.1"))
        self.assertFalse(servidor.en_red_de_casa("172.32.0.1"))

    def test_lo_privado_no_se_comparte(self):
        for ruta in ("/.exportador/clave-red.txt", "/.exportador/catalogo.sqlite",
                     "/%2Eexportador/clave-red.txt", "/_galeria/caras.sqlite",
                     "/_galeria/CARAS.SQLITE", "/_galeria/caras.sqlite.",
                     "/_galeria/caras.sqlite::$DATA", "/_galeria%5Ccaras.sqlite",
                     "/", "/2024/", "/2024", "/_galeria/", "/limpiar.html",
                     "/api/limpieza/grupos", "/api/limpieza/papelera"):
            with self.subTest(ruta=ruta):
                r, _ = self.pedir("GET", ruta)
                self.assertEqual(r.status, 403)
        cuerpo = b'{"confirmar": "VACIAR"}'
        r, _ = self.pedir("POST", "/api/limpieza/vaciar", cuerpo,
                          {"Content-Type": "application/json", "Origin": f"http://{self.host}",
                           "X-Exportador-Token": servidor.TOKEN_LIMPIEZA})
        self.assertEqual(r.status, 403)

    @unittest.skipUnless(sys.platform == "win32", "nombres cortos 8.3: solo Windows")
    def test_nombres_cortos_no_destapan_lo_oculto(self):
        import ctypes
        largo = str(self.dir / ".exportador")
        bufer = ctypes.create_unicode_buffer(512)
        if not ctypes.windll.kernel32.GetShortPathNameW(largo, bufer, 512) \
                or Path(bufer.value).name == ".exportador":
            self.skipTest("este disco no crea nombres cortos")
        r, _ = self.pedir("GET", f"/{Path(bufer.value).name}/catalogo.sqlite")
        self.assertEqual(r.status, 403)

    def test_favoritos_desde_otro_equipo(self):
        json_ = {"Content-Type": "application/json", "Origin": f"http://{self.host}"}
        r, _ = self.pedir("POST", "/api/favoritos", b'["a.jpg"]', json_)
        self.assertEqual(r.status, 200)
        r, datos = self.pedir("GET", "/api/favoritos")
        self.assertEqual(json.loads(datos), ["a.jpg"])
        r, _ = self.pedir("POST", "/api/favoritos", b'["b.jpg"]',
                          {**json_, "Origin": "http://evil.example"})
        self.assertEqual(r.status, 403)
        r, _ = self.pedir("POST", "/api/favoritos", b'["b.jpg"]', json_, con_clave=False)
        self.assertEqual(r.status, 403)
        r, _ = self.pedir("POST", f"/api/favoritos?clave={self.servidor.clave}", b'["b.jpg"]',
                          json_, con_clave=False)
        self.assertEqual(r.status, 403)            # la clave en la dirección, solo al abrirla

    def test_este_equipo_sigue_como_siempre(self):
        self.ip_cliente = "127.0.0.1"
        local = {"Host": f"127.0.0.1:{self.puerto}"}
        r, _ = self.pedir("GET", "/limpiar.html", cabeceras=local, con_clave=False)
        self.assertEqual(r.status, 200)
        r, _ = self.pedir("GET", "/galeria.html", con_clave=False)   # Host de la red
        self.assertEqual(r.status, 403)

    def test_enlaces_con_la_clave(self):
        with mock.patch.object(servidor, "ips_de_casa", return_value=["192.168.1.158"]):
            self.assertEqual(servidor.enlaces_red(self.servidor),
                             [f"http://192.168.1.158:{self.puerto}/galeria.html"
                              f"?clave={self.servidor.clave}"])
        self.assertTrue(all(servidor.en_red_de_casa(ip) for ip in servidor.ips_de_casa()))


class ClaveRed(CasoConCarpeta):
    def test_se_guarda_y_se_puede_cambiar(self):
        clave = servidor.clave_red(self.dir)
        self.assertGreaterEqual(len(clave), 16)
        self.assertEqual(servidor.clave_red(self.dir), clave)
        ruta = self.dir / ".exportador" / "clave-red.txt"
        self.assertEqual(ruta.read_text(encoding="utf-8").strip(), clave)
        nueva = servidor.clave_red(self.dir, nueva=True)
        self.assertNotEqual(nueva, clave)
        self.assertEqual(servidor.clave_red(self.dir), nueva)
        ruta.write_text("corta", encoding="utf-8")       # estropeada: se rehace
        self.assertNotIn(servidor.clave_red(self.dir), ("corta", nueva))
        self.assertFalse(ruta.with_name(ruta.name + ".part").exists())


if __name__ == "__main__":
    unittest.main()
