import http.client
import io
import json
import socket
import ssl
import sys
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from exportador import certificados, clasificacion, galeria, servidor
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

    def pedir_descarga(self, srcs, **cabeceras):
        cuerpo = json.dumps({"srcs": srcs, "nombre": "Galería 2024-05-12 (3)"}).encode()
        r, datos = self.pedir("POST", "/api/descarga", cuerpo,
                              {"Content-Type": "application/json", **cabeceras})
        return r, json.loads(datos) if r.getheader("Content-Type", "").startswith(
            "application/json") else datos

    def test_descargar_varias_en_un_zip(self):
        crear_foto(self.dir / "2024" / "05-Mayo" / "IMG_0001.jpg")
        crear_foto(self.dir / "2023" / "01-Enero" / "IMG_0001.jpg", color=(10, 20, 30))
        srcs = ["2024/05-Mayo/IMG_0001.jpg", "2023/01-Enero/IMG_0001.jpg", "video.mp4",
                "2024/05-Mayo/IMG_0001.jpg", "2024/05-Mayo/borrada.jpg"]
        r, datos = self.pedir_descarga(srcs)
        self.assertEqual(r.status, 200, datos)
        self.assertEqual((datos["archivos"], datos["faltan"]), (3, 1))   # sin repetir
        self.assertEqual(datos["nombre"], "Galería 2024-05-12 (3).zip")
        self.assertTrue(datos["url"].startswith("api/descarga/"))
        r, cuerpo = self.pedir("GET", "/" + datos["url"])
        self.assertEqual((r.status, r.getheader("Content-Type")), (200, "application/zip"))
        self.assertEqual(int(r.getheader("Content-Length")), len(cuerpo), datos["bytes"])
        self.assertIn("filename*=UTF-8''Galer%C3%ADa", r.getheader("Content-Disposition"))
        self.assertIsNone(r.getheader("Accept-Ranges"))
        with zipfile.ZipFile(io.BytesIO(cuerpo)) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(z.namelist(), ["IMG_0001.jpg", "IMG_0001 (2).jpg", "video.mp4"])
            self.assertEqual(z.read("video.mp4"), (self.dir / "video.mp4").read_bytes())
        # La dirección vale más de una vez, hasta que cambia algo o caduca
        r, _ = self.pedir("GET", "/" + datos["url"])
        self.assertEqual(r.status, 200)
        (self.dir / "video.mp4").write_bytes(b"otro")
        r, _ = self.pedir("GET", "/" + datos["url"])
        self.assertEqual(r.status, 409)
        r, _ = self.pedir("GET", "/api/descarga/inventada")
        self.assertEqual(r.status, 404)

    def test_descarga_solo_de_la_biblioteca(self):
        (self.dir / ".exportador").mkdir()
        (self.dir / ".exportador" / "catalogo.sqlite").write_bytes(b"SQLite")
        (self.dir / "_galeria").mkdir()
        (self.dir / "_galeria" / "caras.sqlite").write_bytes(b"SQLite")
        for src in (".exportador/catalogo.sqlite", "_galeria/caras.sqlite", "_galeria",
                    "/video.mp4", "C:/Windows/win.ini", "video.mp4::$DATA", "..\\video.mp4"):
            with self.subTest(src=src):
                r, datos = self.pedir_descarga(["video.mp4", src])
                self.assertEqual(r.status, 400, datos)
        for srcs in ([], "video.mp4", [1], [""]):
            with self.subTest(srcs=srcs):
                r, _ = self.pedir_descarga(srcs)
                self.assertEqual(r.status, 400)
        r, datos = self.pedir_descarga(["no-esta.jpg"])
        self.assertEqual(r.status, 404)
        r, _ = self.pedir_descarga(["video.mp4"], Origin="https://evil.example")
        self.assertEqual(r.status, 403)
        r, _ = self.pedir("POST", "/api/descarga", b'{"srcs": ["video.mp4"]}',
                          {"Content-Type": "text/plain"})
        self.assertEqual(r.status, 415)

    def test_la_pagina_pide_el_zip_donde_lo_da_el_servidor(self):
        pagina = galeria.PLANTILLA.read_text(encoding="utf-8")
        self.assertIn(f"fetch('{servidor.RUTA_API_DESCARGA.lstrip('/')}'", pagina)
        self.assertIn("COMPARTIR_MAX = 10, COMPARTIR_BYTES = 50 * 1024 * 1024", pagina)   # Chrome

    def test_las_descargas_caducan(self):
        r, datos = self.pedir_descarga(["video.mp4"])
        with mock.patch.object(servidor.time, "monotonic",
                               return_value=servidor.time.monotonic() + servidor.DURACION_DESCARGA + 1):
            r, _ = self.pedir("GET", "/" + datos["url"])
        self.assertEqual(r.status, 404)
        primeras = [self.pedir_descarga(["video.mp4"])[1]["url"]
                    for _ in range(servidor.MAX_DESCARGAS + 1)]
        self.assertEqual(self.pedir("GET", "/" + primeras[0])[0].status, 404)   # la más antigua
        self.assertEqual(self.pedir("GET", "/" + primeras[-1])[0].status, 200)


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

    def test_descarga_desde_otro_equipo(self):
        json_ = {"Content-Type": "application/json", "Origin": f"http://{self.host}"}
        cuerpo = b'{"srcs": ["video.mp4", "_galeria/thumbs/a.webp"]}'
        r, datos = self.pedir("POST", "/api/descarga", cuerpo, json_, con_clave=False)
        self.assertEqual(r.status, 403)
        r, datos = self.pedir("POST", "/api/descarga", cuerpo, json_)
        self.assertEqual(r.status, 200, datos)
        url = "/" + json.loads(datos)["url"]
        r, _ = self.pedir("GET", url, con_clave=False)
        self.assertEqual(r.status, 403)                   # la dirección sola no basta
        r, datos = self.pedir("GET", url)
        self.assertEqual(r.status, 200)
        with zipfile.ZipFile(io.BytesIO(datos)) as z:
            self.assertEqual(z.namelist(), ["video.mp4", "a.webp"])
        for src in ("_galeria/caras.sqlite", ".exportador/catalogo.sqlite", "2024"):
            with self.subTest(src=src):
                r, _ = self.pedir("POST", "/api/descarga",
                                  json.dumps({"srcs": [src]}).encode(), json_)
                self.assertEqual(r.status, 400)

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


TIENE_CRYPTOGRAPHY = certificados.disponible()


def saludo_tls(contexto_servidor, cafile, nombre):
    """Saludo TLS entre un servidor y un cliente que solo confía en `cafile`.
    Devuelve None si el cliente acepta el certificado, o su error si no."""
    lado_servidor, lado_cliente = socket.socketpair()

    def servidor_():
        try:
            with contexto_servidor.wrap_socket(lado_servidor, server_side=True):
                pass
        except OSError:
            pass
    hilo = threading.Thread(target=servidor_, daemon=True)
    hilo.start()
    cliente = ssl.create_default_context(cafile=str(cafile))
    try:
        with cliente.wrap_socket(lado_cliente, server_hostname=nombre):
            return None
    except ssl.SSLCertVerificationError as exc:
        return exc
    finally:
        hilo.join(5)
        lado_servidor.close()


class Huella(unittest.TestCase):
    def test_como_la_ensenan_los_moviles(self):
        h = certificados.huella(b"x")
        self.assertTrue(h.startswith("2D:71:16:42"))
        self.assertEqual(len(h.split(":")), 32)


@unittest.skipUnless(TIENE_CRYPTOGRAPHY, "requiere cryptography")
class CertificadosDeCasa(CasoConCarpeta):
    def test_ca_restringida_a_ip_privadas(self):
        from cryptography import x509
        ca, _ = certificados.asegurar_ca(self.dir)
        restricciones = ca.extensions.get_extension_for_class(x509.NameConstraints)
        self.assertTrue(restricciones.critical)
        self.assertEqual({str(n.value) for n in restricciones.value.permitted_subtrees},
                         {"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
                          "invalid"})
        basicas = ca.extensions.get_extension_for_class(x509.BasicConstraints)
        self.assertEqual((basicas.critical, basicas.value.ca, basicas.value.path_length),
                         (True, True, 0))
        self.assertEqual(certificados.asegurar_ca(self.dir)[0], ca)     # se reutiliza
        self.assertFalse(list(self.dir.glob("*.part")))

    def test_certificado_del_servidor(self):
        from cryptography import x509
        crt, _ = certificados.asegurar_certificado_servidor(["192.168.1.140", "8.8.8.8"],
                                                            self.dir)
        cert = x509.load_pem_x509_certificate(crt.read_bytes())
        nombres = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        self.assertEqual({str(ip) for ip in nombres.get_values_for_type(x509.IPAddress)},
                         {"127.0.0.1", "192.168.1.140"})              # la pública, fuera
        ca, _ = certificados.asegurar_ca(self.dir)
        cert.verify_directly_issued_by(ca)
        antes = crt.read_bytes()
        certificados.asegurar_certificado_servidor(["192.168.1.140"], self.dir)
        self.assertEqual(crt.read_bytes(), antes)                       # mismas IP: el mismo
        certificados.asegurar_certificado_servidor(["192.168.1.141"], self.dir)
        self.assertNotEqual(crt.read_bytes(), antes)                    # otra IP: uno nuevo…
        self.assertEqual(certificados.asegurar_ca(self.dir)[0], ca)     # …con la misma CA

    def test_un_cliente_que_confia_en_la_ca_acepta_la_galeria(self):
        contexto = certificados.contexto_tls(["192.168.1.140"], self.dir)
        self.assertIsNone(saludo_tls(contexto, self.dir / "ca.crt", "127.0.0.1"))
        self.assertIsNotNone(saludo_tls(contexto, self.dir / "ca.crt", "192.168.1.99"))

    def test_la_ca_no_vale_para_webs_de_internet(self):
        """Aunque alguien robara la clave de la CA, lo que firmara para un dominio o una IP
        pública no lo aceptaría un equipo que confía en ella (restricciones de nombre)."""
        import datetime
        import ipaddress
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
        ca, clave_ca = certificados.asegurar_ca(self.dir)
        for nombre, san in (("banco.example", x509.DNSName("banco.example")),
                            ("8.8.8.8", x509.IPAddress(ipaddress.ip_address("8.8.8.8")))):
            with self.subTest(nombre=nombre):
                clave = ec.generate_private_key(ec.SECP256R1())
                ahora = datetime.datetime.now(datetime.timezone.utc)
                falso = (x509.CertificateBuilder()
                         .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "x")]))
                         .issuer_name(ca.subject).public_key(clave.public_key())
                         .serial_number(x509.random_serial_number())
                         .not_valid_before(ahora - datetime.timedelta(hours=1))
                         .not_valid_after(ahora + datetime.timedelta(days=30))
                         .add_extension(x509.SubjectAlternativeName([san]), critical=False)
                         .add_extension(x509.BasicConstraints(ca=False, path_length=None),
                                        critical=True)
                         .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
                                        critical=False)
                         .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
                             ca.public_key()), critical=False)
                         .sign(clave_ca, hashes.SHA256()))
                certificados._escribir(self.dir / "falso.crt", certificados._pem_certificado(falso))
                certificados._escribir(self.dir / "falso.key", certificados._pem_clave(clave))
                contexto = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                contexto.load_cert_chain(self.dir / "falso.crt", self.dir / "falso.key")
                error = saludo_tls(contexto, self.dir / "ca.crt", nombre)
                self.assertIsNotNone(error)
                self.assertIn("subtree", str(error).lower())


class ServidorConHttps(CasoConCarpeta):
    """`--red --https`: HTTP y HTTPS por el mismo puerto; a los demás equipos, a https://."""

    def setUp(self):
        super().setUp()
        if not TIENE_CRYPTOGRAPHY:
            self.skipTest("requiere cryptography")
        (self.dir / "bib").mkdir()
        self.bib = self.dir / "bib"
        (self.bib / "galeria.html").write_text("<p>galería</p>", encoding="utf-8")
        parches = (mock.patch.object(servidor, "DIRECCION_RED", "127.0.0.1"),
                   mock.patch.object(certificados, "CARPETA_HTTPS", self.dir / "https"),
                   mock.patch.object(servidor, "ips_de_casa", return_value=["192.168.1.158"]),
                   mock.patch("builtins.print"))
        for parche in parches:
            parche.start()
            self.addCleanup(parche.stop)
        self.servidor = crear_servidor(self.bib, puerto=0, intentos=1, red=True, https=True)
        self.puerto = self.servidor.server_address[1]
        self.host = f"192.168.1.158:{self.puerto}"
        self.ip_cliente = "192.168.1.20"
        real = self.servidor.finish_request
        self.servidor.finish_request = lambda peticion, _direccion: real(
            peticion, (self.ip_cliente, 50000))
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()
        self.addCleanup(self.servidor.server_close)
        self.addCleanup(self.servidor.shutdown)

    def pedir(self, metodo, ruta, cifrada=True, cabeceras=None, con_clave=True, cuerpo=None):
        base = {"Host": self.host}
        if con_clave:
            base["Cookie"] = f"exportador_clave_{self.puerto}={self.servidor.clave}"
        if cifrada:
            contexto = ssl.create_default_context(cafile=str(self.dir / "https" / "ca.crt"))
            conexion = http.client.HTTPSConnection("127.0.0.1", self.puerto, timeout=5,
                                                   context=contexto)
        else:
            conexion = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=5)
        conexion.request(metodo, ruta, body=cuerpo, headers={**base, **(cabeceras or {})})
        respuesta = conexion.getresponse()
        datos = respuesta.read()
        conexion.close()
        return respuesta, datos

    def test_sin_cifrar_se_manda_a_https(self):
        ruta = f"/galeria.html?clave={self.servidor.clave}"
        r, _ = self.pedir("GET", ruta, cifrada=False, con_clave=False)
        self.assertEqual(r.status, 302)
        self.assertEqual(r.getheader("Location"), f"https://{self.host}{ruta}")
        r, _ = self.pedir("POST", "/api/favoritos", cifrada=False, cuerpo=b"[]",
                          cabeceras={"Content-Type": "application/json"})
        self.assertEqual(r.status, 403)
        self.ip_cliente = "8.8.8.8"                    # de fuera: ni siquiera la redirección
        r, _ = self.pedir("GET", ruta, cifrada=False, con_clave=False)
        self.assertEqual(r.status, 403)

    def test_cifrada_con_cookie_segura(self):
        r, datos = self.pedir("GET", f"/galeria.html?clave={self.servidor.clave}",
                              con_clave=False)
        self.assertEqual((r.status, datos), (200, "<p>galería</p>".encode()))
        self.assertIn("Secure", r.getheader("Set-Cookie"))
        r, _ = self.pedir("GET", "/galeria.html", con_clave=False)
        self.assertEqual(r.status, 403)                 # cifrada, pero sin clave

    def test_pagina_del_certificado_sin_cifrar(self):
        r, datos = self.pedir("GET", f"/certificado.html?clave={self.servidor.clave}",
                              cifrada=False, con_clave=False)
        self.assertEqual(r.status, 200)
        self.assertIn(certificados.huella(self.servidor.ca_der).encode(), datos)
        self.assertNotIn(b"{{HUELLA}}", datos)
        r, datos = self.pedir("GET", "/exportador-ca.crt", cifrada=False)
        self.assertEqual((r.status, r.getheader("Content-Type")),
                         (200, "application/x-x509-ca-cert"))
        self.assertEqual(datos, self.servidor.ca_der)
        r, _ = self.pedir("GET", "/certificado.html", cifrada=False, con_clave=False)
        self.assertEqual(r.status, 403)

    def test_este_equipo_sigue_sin_cifrar(self):
        self.ip_cliente = "127.0.0.1"
        r, _ = self.pedir("GET", "/galeria.html", cifrada=False, con_clave=False,
                          cabeceras={"Host": f"127.0.0.1:{self.puerto}"})
        self.assertEqual(r.status, 200)

    def test_una_conexion_callada_no_frena_a_las_demas(self):
        callada = socket.create_connection(("127.0.0.1", self.puerto))
        self.addCleanup(callada.close)
        r, _ = self.pedir("GET", "/galeria.html")
        self.assertEqual(r.status, 200)

    def test_enlaces(self):
        base = f"192.168.1.158:{self.puerto}"
        self.assertEqual(servidor.enlaces_red(self.servidor),
                         [f"https://{base}/galeria.html?clave={self.servidor.clave}"])
        self.assertEqual(servidor.enlaces_certificado(self.servidor),
                         [f"http://{base}/certificado.html?clave={self.servidor.clave}"])


class HttpsSinCryptography(CasoConCarpeta):
    def test_avisa_y_sigue_por_http(self):
        with mock.patch.object(servidor, "DIRECCION_RED", "127.0.0.1"), \
                mock.patch.object(certificados, "disponible", return_value=False), \
                mock.patch("builtins.print") as imprimir:
            s = crear_servidor(self.dir, puerto=0, intentos=1, red=True, https=True)
        s.server_close()
        self.assertTrue(s.red)
        self.assertIsNone(s.tls)
        self.assertIn("pip install cryptography", imprimir.call_args[0][0])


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


TS = "equipo.tailnet-1234.ts.net"
# Lo que añade tailscale serve al reenviar una petición de otro equipo de la tailnet
DE_TAILSCALE = {"Host": TS, "X-Forwarded-For": "100.101.102.103", "X-Forwarded-Host": TS,
                "X-Forwarded-Proto": "https", "Tailscale-User-Login": "ana@example.com"}


class ServidorPorTailscale(CasoConCarpeta):
    """`tailscale serve` llega a 127.0.0.1 con el nombre de la tailnet en el Host y sus
    cabeceras de proxy: se simula pidiendo así a un servidor de verdad."""

    def setUp(self):
        super().setUp()
        (self.dir / "galeria.html").write_text("<p>galería</p>", encoding="utf-8")
        (self.dir / "video.mp4").write_bytes(bytes(range(256)))
        (self.dir / ".exportador").mkdir()
        (self.dir / ".exportador" / "catalogo.sqlite").write_bytes(b"SQLite")
        self.servidor = self.arrancar(tailscale=TS.upper())
        self.puerto = self.servidor.server_address[1]

    def arrancar(self, **opciones):
        s = crear_servidor(self.dir, puerto=0, intentos=1, **opciones)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        return s

    def pedir(self, metodo, ruta, cuerpo=None, cabeceras=None, con_clave=True, puerto=None):
        base = dict(DE_TAILSCALE)
        puerto = puerto or self.puerto
        if con_clave:
            base["Cookie"] = f"exportador_clave_{puerto}={self.servidor.clave}"
        base.update(cabeceras or {})
        conexion = http.client.HTTPConnection("127.0.0.1", puerto, timeout=5)
        conexion.request(metodo, ruta, body=cuerpo,
                         headers={k: v for k, v in base.items() if v is not None})
        respuesta = conexion.getresponse()
        datos = respuesta.read()
        conexion.close()
        return respuesta, datos

    def test_escucha_solo_en_este_equipo(self):
        self.assertEqual(self.servidor.server_address[0], "127.0.0.1")
        self.assertFalse(self.servidor.red)
        self.assertEqual(self.servidor.tailscale, TS)
        self.assertEqual(self.servidor.clave, servidor.clave_red(self.dir))

    def test_sin_clave_no_entra(self):
        for ruta in ("/galeria.html", "/galeria.html?clave=otra", "/video.mp4"):
            with self.subTest(ruta=ruta):
                r, _ = self.pedir("GET", ruta, con_clave=False)
                self.assertEqual(r.status, 403)

    def test_la_clave_queda_en_una_cookie_segura(self):
        with mock.patch("builtins.print") as imprimir:
            r, datos = self.pedir("GET", f"/galeria.html?clave={self.servidor.clave}",
                                  con_clave=False)
        self.assertEqual((r.status, datos), (200, "<p>galería</p>".encode()))
        galleta = r.getheader("Set-Cookie")
        for trozo in (f"={self.servidor.clave}", "HttpOnly", "SameSite=Strict", "Secure"):
            self.assertIn(trozo, galleta)
        self.assertIn("100.101.102.103 (ana@example.com, por Tailscale)",
                      imprimir.call_args[0][0])
        r, datos = self.pedir("GET", "/video.mp4", cabeceras={"Range": "bytes=10-19"})
        self.assertEqual((r.status, datos), (206, bytes(range(10, 20))))

    def test_permisos_de_otro_equipo(self):
        for ruta in ("/", "/limpiar.html", "/api/limpieza/grupos", "/.exportador/clave-red.txt",
                     "/.exportador/catalogo.sqlite"):
            with self.subTest(ruta=ruta):
                r, _ = self.pedir("GET", ruta)
                self.assertEqual(r.status, 403)
        json_ = {"Content-Type": "application/json", "Origin": f"https://{TS}"}
        r, _ = self.pedir("POST", "/api/favoritos", b'["video.mp4"]', json_)
        self.assertEqual(r.status, 200)
        r, _ = self.pedir("POST", "/api/favoritos", b'["x"]',
                          {**json_, "Origin": "https://evil.example"})
        self.assertEqual(r.status, 403)

    def test_solo_con_el_nombre_de_la_tailnet(self):
        for host in ("otro.tailnet-1234.ts.net", f"{TS}.evil.example", "evil.example", ""):
            with self.subTest(host=host):
                r, _ = self.pedir("GET", "/galeria.html", cabeceras={"Host": host})
                self.assertEqual(r.status, 403)
        r, _ = self.pedir("GET", "/galeria.html", cabeceras={"Host": f"{TS}:8443"})
        self.assertEqual(r.status, 200)

    def test_lo_reenviado_nunca_cuenta_como_este_equipo(self):
        local = {nombre: None for nombre in DE_TAILSCALE}
        local["Host"] = f"127.0.0.1:{self.puerto}"
        r, _ = self.pedir("GET", "/limpiar.html", cabeceras=local, con_clave=False)
        self.assertEqual(r.status, 200)                  # este equipo, como siempre
        for cabecera in servidor.CABECERAS_PROXY:
            with self.subTest(cabecera=cabecera):
                r, _ = self.pedir("GET", "/limpiar.html", cabeceras={**local, cabecera: "1"})
                self.assertEqual(r.status, 403)
        otro = self.arrancar().server_address[1]         # sin --tailscale: cloudflared, nginx…
        local["Host"] = f"127.0.0.1:{otro}"
        r, _ = self.pedir("GET", "/galeria.html", con_clave=False, puerto=otro,
                          cabeceras={**local, "X-Forwarded-For": "203.0.113.9"})
        self.assertEqual(r.status, 403)
        r, _ = self.pedir("GET", "/galeria.html", con_clave=False, puerto=otro)
        self.assertEqual(r.status, 403)                  # Host de la tailnet sin --tailscale

    def test_con_https_de_casa_no_la_manda_a_https(self):
        self.servidor.tls = object()        # tailscale serve ya la cifra y habla HTTP aquí
        r, _ = self.pedir("GET", "/galeria.html")
        self.assertEqual(r.status, 200)

    def test_junto_al_modo_red(self):
        with mock.patch.object(servidor, "DIRECCION_RED", "127.0.0.1"):
            s = self.arrancar(red=True, tailscale=TS)
        self.assertTrue(s.red)
        self.assertEqual((s.tailscale, s.clave), (TS, self.servidor.clave))
        r, _ = self.pedir("GET", "/galeria.html", puerto=s.server_address[1])
        self.assertEqual(r.status, 200)

    def test_avisa_de_la_direccion_y_de_como_publicarla(self):
        from exportador import tailscale
        for publicado, esperado in ((None, f"https://{TS}/galeria.html?clave="),
                                    (8443, f"https://{TS}:8443/galeria.html?clave=")):
            with self.subTest(publicado=publicado), \
                    mock.patch.object(tailscale, "puerto_publicado", return_value=publicado), \
                    mock.patch("builtins.print") as imprimir:
                servidor.avisar_tailscale(self.servidor)
            salida = "\n".join(str(c.args[0]) for c in imprimir.call_args_list)
            self.assertIn(esperado + self.servidor.clave, salida)
            orden = f"tailscale serve --bg --https=443 http://127.0.0.1:{self.puerto}"
            self.assertEqual(orden in salida, publicado is None)


class OrdenTailscale(unittest.TestCase):
    """tailscale.py, sin Tailscale instalado: se sustituye la orden por otra."""

    def setUp(self):
        from exportador import tailscale
        self.ts = tailscale

    def responde(self, salida):
        return mock.patch.object(self.ts, "_ejecutar", return_value=salida)

    def test_nombre_del_equipo(self):
        estado = {"BackendState": "Running", "Self": {"DNSName": "Equipo.tailnet-1234.ts.net."}}
        with self.responde(json.dumps(estado)):
            self.assertEqual(self.ts.nombre_equipo(), TS)
        for malo in ({"BackendState": "NeedsLogin", "Self": {"DNSName": TS + "."}},
                     {"BackendState": "Running", "Self": {"DNSName": ""}},
                     {"BackendState": "Running"}, []):
            with self.subTest(malo=malo), self.responde(json.dumps(malo)):
                self.assertRaises(self.ts.ErrorTailscale, self.ts.nombre_equipo)
        with self.responde("no es JSON"):
            self.assertRaises(self.ts.ErrorTailscale, self.ts.nombre_equipo)

    def test_sin_tailscale_o_si_falla(self):
        with mock.patch.object(self.ts, "ejecutable", return_value=None):
            with self.assertRaisesRegex(self.ts.ErrorTailscale, "tailscale.com/download"):
                self.ts.nombre_equipo()
            self.assertIsNone(self.ts.puerto_publicado(TS, 8080))
        with mock.patch.object(self.ts, "ejecutable", return_value=sys.executable):
            self.assertEqual(self.ts._ejecutar("-c", "print('hola')").strip(), "hola")
            with self.assertRaisesRegex(self.ts.ErrorTailscale, "fallado: mal"):
                self.ts._ejecutar("-c", "import sys; sys.exit('mal')")

    def test_si_ya_esta_publicada(self):
        config = {"TCP": {"8443": {"HTTPS": True}},
                  "Web": {f"{TS}:8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8080"}}},
                          f"{TS}:443": {"Handlers": {"/fotos": {"Proxy": "http://127.0.0.1:8081"}}},
                          "otro.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8082"}}}}}
        with self.responde(json.dumps(config)):
            self.assertEqual(self.ts.puerto_publicado(TS, 8080), 8443)
            for puerto in (8081, 8082, 9000):      # en una subcarpeta, de otro nombre o no está
                self.assertIsNone(self.ts.puerto_publicado(TS, puerto))
        for salida in ("", "{}", "no es JSON", '{"Web": []}'):
            with self.subTest(salida=salida), self.responde(salida):
                self.assertIsNone(self.ts.puerto_publicado(TS, 8080))

    def test_orden_y_direccion(self):
        self.assertEqual(self.ts.orden_publicar(8081),
                         "tailscale serve --bg --https=443 http://127.0.0.1:8081")
        self.assertEqual(self.ts.direccion(TS, 443, "galeria.html"), f"https://{TS}/galeria.html")
        self.assertEqual(self.ts.direccion(TS, 8443), f"https://{TS}:8443/")


if __name__ == "__main__":
    unittest.main()
