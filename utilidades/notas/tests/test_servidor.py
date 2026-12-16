import http.client
import io
import json
import threading
import time
import unittest
import unittest.mock
import zipfile
from urllib.parse import quote

from notas import servidor as srv
from notas.cuaderno import Cuaderno
from tests.ayudas import HTML, CasoConCuaderno, png, wav


class CasoConServidor(CasoConCuaderno):
    def setUp(self):
        super().setUp()
        self.servidor = srv.crear_servidor(self.c, 0)
        self.puerto = self.servidor.server_address[1]
        self.hilo = threading.Thread(target=self.servidor.serve_forever, args=(0.02,), daemon=True)
        self.hilo.start()

    def tearDown(self):
        self.servidor.shutdown()
        self.servidor.server_close()
        self.hilo.join()
        super().tearDown()

    def pedir(self, metodo, ruta, cuerpo=None, cabeceras=None, quitar=()):
        """(estado, cabeceras, cuerpo) como lo pediría la propia página."""
        todas = {"Host": f"127.0.0.1:{self.puerto}", "Sec-Fetch-Site": "same-origin"}
        if metodo != "GET":
            todas.update({"Origin": f"http://127.0.0.1:{self.puerto}",
                          srv.CABECERA_TOKEN: srv.TOKEN, "Content-Type": "application/json"})
        todas.update(cabeceras or {})
        for nombre in quitar:
            todas.pop(nombre, None)
        if cuerpo is not None and not isinstance(cuerpo, bytes):
            cuerpo = json.dumps(cuerpo).encode()
        con = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=10)
        try:
            con.request(metodo, ruta, cuerpo, todas)
            r = con.getresponse()
            return r.status, r.headers, r.read()
        finally:
            con.close()

    def json(self, *args, **kwargs):
        estado, _, cuerpo = self.pedir(*args, **kwargs)
        return estado, json.loads(cuerpo)

    def subir(self, id_nota, datos, nombre="x", mime="application/octet-stream", **otras):
        return self.json("POST", f"/api/notas/{id_nota}/adjuntos", datos,
                         {"Content-Type": mime, "X-Nombre": quote(nombre), **otras})


class Pagina(CasoConServidor):
    def test_pagina_y_estaticos(self):
        estado, cabeceras, cuerpo = self.pedir("GET", "/")
        self.assertEqual(estado, 200)
        self.assertIn("text/html", cabeceras["Content-Type"])
        self.assertIn("script-src 'self'", cabeceras["Content-Security-Policy"])
        self.assertIn(b"/estaticos/notas.js", cuerpo)
        for nombre in srv.ESTATICOS:
            self.assertEqual(self.pedir("GET", f"/estaticos/{nombre}")[0], 200)

    def test_nada_mas(self):
        for ruta in ("/estaticos/cuaderno.py", "/estaticos/../cuaderno.py", "/estaticos/%2e%2e/cli.py",
                     "/notas.sqlite", "/adjuntos/1", "/adjuntos/../notas.sqlite", "/api/nada"):
            with self.subTest(ruta=ruta):
                self.assertEqual(self.pedir("GET", ruta)[0], 404)
        self.assertEqual(self.pedir("DELETE", "/api/notas/1")[0], 404)


class Seguridad(CasoConServidor):
    def test_host_ajeno(self):
        for host in ("evil.example", "127.0.0.1.evil.example", "192.168.1.5:8790", ""):
            with self.subTest(host=host):
                self.assertEqual(self.pedir("GET", "/", cabeceras={"Host": host})[0], 403)
        self.assertEqual(self.pedir("GET", "/", cabeceras={"Host": "localhost:1"})[0], 200)

    def test_otra_web_no_puede_leer(self):
        n = self.c.crear("A")
        a = self.adjuntar(n, png())
        for sitio in ("cross-site", "same-site"):
            for ruta in ("/api/estado", "/api/notas", "/api/copia", f"/adjuntos/{a['id']}"):
                with self.subTest(sitio=sitio, ruta=ruta):
                    estado, cabeceras, cuerpo = self.pedir("GET", ruta, cabeceras={"Sec-Fetch-Site": sitio})
                    self.assertEqual(estado, 403)
                    self.assertNotIn(srv.TOKEN.encode(), cuerpo)
                    self.assertNotIn("Access-Control-Allow-Origin", cabeceras)

    def test_otra_web_no_puede_cambiar_nada(self):
        n = self.c.crear("A")
        origen = f"http://127.0.0.1:{self.puerto}"
        ataques = [({"Origin": "http://evil.example"}, ()), ({"Origin": "http://127.0.0.1:1"}, ()),
                   ({}, ("Origin",)), ({"Sec-Fetch-Site": "cross-site"}, ()),
                   ({srv.CABECERA_TOKEN: "otro"}, ()), ({srv.CABECERA_TOKEN: "ñ"}, ()),
                   ({"Origin": origen}, (srv.CABECERA_TOKEN,))]
        for cabeceras, quitar in ataques:
            with self.subTest(cabeceras=cabeceras, quitar=quitar):
                for metodo, ruta, cuerpo in (
                        ("POST", "/api/notas", {"titulo": "x"}),
                        ("PATCH", f"/api/notas/{n['id']}", {"titulo": "x"}),
                        ("POST", "/api/lote", {"ids": [n["id"]], "accion": "papelera"}),
                        ("DELETE", "/api/categorias/1", None)):
                    self.assertEqual(self.pedir(metodo, ruta, cuerpo, cabeceras, quitar)[0], 403)
        self.assertEqual(self.titulos(), ["A"])

    def test_token_caducado_se_distingue(self):
        _, datos = self.json("POST", "/api/notas", {"titulo": "x"}, {srv.CABECERA_TOKEN: "viejo"})
        self.assertEqual(datos["codigo"], "token")
        self.assertEqual(self.json("GET", "/api/estado")[1]["token"], srv.TOKEN)

    def test_solo_escucha_en_este_equipo(self):
        self.assertEqual(self.servidor.server_address[0], "127.0.0.1")


class Api(CasoConServidor):
    def test_crear_listar_y_editar(self):
        estado, n = self.json("POST", "/api/notas", {"titulo": "Ñu", "texto": "x", "categorias": ["Casa"]})
        self.assertEqual(estado, 201)
        estado, r = self.json("GET", f"/api/notas?vista=activas&buscar={quote('ñu casa')}&orden=titulo")
        self.assertEqual([x["id"] for x in r["notas"]], [n["id"]])
        estado, n2 = self.json("PATCH", f"/api/notas/{n['id']}", {"texto": "y", "version": n["version"]})
        self.assertEqual((estado, n2["texto"]), (200, "y"))
        self.assertEqual(self.json("GET", f"/api/notas/{n['id']}")[1], n2)
        categoria = n["categorias"][0]["id"]
        self.assertEqual(len(self.json("GET", f"/api/notas?categoria={categoria}")[1]["notas"]), 1)
        self.assertEqual(self.json("GET", "/api/notas?categoria=0")[1]["notas"], [])

    def test_conflicto(self):
        n = self.c.crear("A", "x")
        self.c.editar(n["id"], texto="otra ventana")
        estado, r = self.json("PATCH", f"/api/notas/{n['id']}", {"texto": "mío", "version": n["version"]})
        self.assertEqual((estado, r["nota"]["texto"]), (409, "otra ventana"))

    def test_errores_claros_y_rapidos(self):
        n = self.c.crear("A")
        casos = [("POST", "/api/notas", {"color": "fucsia"}, 400), ("POST", "/api/notas", [1], 400),
                 ("POST", "/api/notas", b"{", 400), ("PATCH", "/api/notas/99", {"texto": "x"}, 404),
                 ("POST", "/api/lote", {"ids": "x", "accion": "fijar"}, 400),
                 ("POST", "/api/lote", {}, 400), ("POST", "/api/notas", None, 411),
                 ("POST", "/api/papelera/vaciar", {"confirmar": "si"}, 400),
                 ("PATCH", f"/api/notas/{n['id']}", {"id_nota": 3, "self": 1}, 200)]
        for metodo, ruta, cuerpo, esperado in casos:
            with self.subTest(ruta=ruta, cuerpo=cuerpo):
                antes = time.perf_counter()
                estado, datos = self.json(metodo, ruta, cuerpo)
                self.assertEqual(estado, esperado)
                self.assertTrue(estado == 200 or datos["error"])
                self.assertLess(time.perf_counter() - antes, 1.5)
        for ruta in ("/api/notas?categoria=x", "/api/notas?categoria=%C2%B2", "/api/notas?vista=x",
                     "/api/notas?tipo=x", "/api/notas?orden=x"):
            self.assertEqual(self.pedir("GET", ruta)[0], 400)
        self.assertEqual(self.pedir("POST", "/api/notas", {"titulo": "x"}, {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.pedir("POST", "/api/notas", b"{}", {"Content-Type": "application/json"})[0], 201)

    def test_lote_y_papelera(self):
        ids = [self.c.crear(t)["id"] for t in "ABC"]
        self.assertEqual(self.json("POST", "/api/lote", {"ids": ids, "accion": "papelera"})[1], {"cambiadas": 3})
        self.assertEqual(self.json("POST", "/api/lote", {"ids": ids[:1], "accion": "eliminar"})[1], {"cambiadas": 1})
        self.json("POST", "/api/lote", {"ids": ids[1:2], "accion": "restaurar"})
        self.assertEqual(self.json("POST", "/api/papelera/vaciar", {"confirmar": "VACIAR"})[1], {"borradas": 1})
        self.assertEqual(self.titulos(vista="todas"), ["B"])

    def test_categorias(self):
        estado, c = self.json("POST", "/api/categorias", {"nombre": "Casa"})
        self.assertEqual(estado, 201)
        self.assertEqual(self.json("POST", "/api/categorias", {"nombre": "casa"})[0], 400)
        self.assertEqual(self.json("POST", "/api/categorias", {})[0], 400)
        self.assertEqual(self.json("PATCH", f"/api/categorias/{c['id']}", {"nombre": "Hogar"})[0], 200)
        self.assertEqual(self.json("GET", "/api/estado")[1]["categorias"],
                         [{"id": c["id"], "nombre": "Hogar", "total": 0}])
        self.assertEqual(self.json("DELETE", f"/api/categorias/{c['id']}")[0], 200)
        self.assertEqual(self.json("DELETE", f"/api/categorias/{c['id']}")[0], 404)

    def test_copia(self):
        n = self.c.crear("A")
        a = self.adjuntar(n, png())
        estado, cabeceras, cuerpo = self.pedir("GET", "/api/copia")
        self.assertEqual((estado, cabeceras["Content-Type"]), (200, "application/zip"))
        with zipfile.ZipFile(io.BytesIO(cuerpo)) as z:
            self.assertIn(a["archivo"], z.namelist())


class Adjuntos(CasoConServidor):
    def test_subir_y_descargar(self):
        n = self.c.crear("A")
        datos = wav(2)
        estado, a = self.subir(n["id"], datos, "Nota ñ.wav", "audio/wav", **{"X-Duracion": "2.04"})
        self.assertEqual((estado, a["nombre"], a["duracion"]), (201, "Nota ñ.wav", 2.04))
        estado, cabeceras, cuerpo = self.pedir("GET", a["url"])
        self.assertEqual((estado, cuerpo), (200, datos))
        self.assertEqual((cabeceras["Content-Type"], cabeceras["X-Content-Type-Options"]), ("audio/wav", "nosniff"))
        self.assertIn("inline", cabeceras["Content-Disposition"])
        self.assertIn("attachment", self.pedir("GET", a["url"] + "&descargar=1")[1]["Content-Disposition"])

    def test_rangos(self):
        a = self.adjuntar(self.c.crear("A"), wav(1))
        datos = wav(1)
        for rango, esperado in (("bytes=0-9", datos[:10]), ("bytes=100-", datos[100:]), ("bytes=-5", datos[-5:]),
                                ("bytes=10-99999999", datos[10:])):
            estado, cabeceras, cuerpo = self.pedir("GET", a["url"], cabeceras={"Range": rango})
            self.assertEqual((estado, cuerpo), (206, esperado))
            self.assertIn(f"/{len(datos)}", cabeceras["Content-Range"])
        for rango in (f"bytes={len(datos)}-", "bytes=9-3", "bytes=-0"):
            self.assertEqual(self.pedir("GET", a["url"], cabeceras={"Range": rango})[0], 416)
        for rango in ("bytes=-", "otra cosa", "bytes=1-2,5-6"):
            self.assertEqual(self.pedir("GET", a["url"], cabeceras={"Range": rango})[0], 200)

    def test_no_se_admite_cualquier_archivo(self):
        n = self.c.crear("A")
        estado, r = self.subir(n["id"], HTML * 3000, "foto.png", "image/png")
        self.assertEqual(estado, 415)
        self.assertIn("foto.png", r["error"])
        self.assertEqual(self.subir(n["id"], b"", "x.png")[0], 411)
        self.assertEqual(self.subir(99, png(), "x.png")[0], 404)
        with unittest.mock.patch.object(srv.adj, "MAX_BYTES", 1000):
            self.assertEqual(self.subir(n["id"], wav(), "x.wav")[0], 413)
        self.assertEqual(self.en_disco(), [])

    def test_quitar_recuperar_y_archivo_perdido(self):
        n = self.c.crear("A")
        a = self.adjuntar(n, png())
        self.assertEqual(self.json("POST", f"/api/adjuntos/{a['id']}/quitar")[1]["adjuntos"], [])
        self.assertEqual(len(self.json("POST", f"/api/adjuntos/{a['id']}/recuperar")[1]["adjuntos"]), 1)
        self.assertEqual(self.pedir("GET", a["miniatura"])[0], 200)
        (self.carpeta / a["archivo"]).unlink()
        self.assertEqual(self.pedir("GET", a["url"])[0], 404)
        self.assertEqual(self.pedir("GET", a["miniatura"])[0], 404)
        voz = self.adjuntar(n, wav())
        self.assertEqual(self.pedir("GET", f"/adjuntos/{voz['id']}/miniatura")[0], 404)


class Puertos(CasoConServidor):
    def test_puerto_ocupado_usa_el_siguiente(self):
        otro = srv.crear_servidor(self.c, self.puerto)
        self.addCleanup(otro.server_close)
        self.assertGreater(otro.server_address[1], self.puerto)

    def test_reconoce_el_mismo_cuaderno_ya_abierto(self):
        self.assertTrue(srv.ya_abierto(self.c, self.puerto))
        self.assertFalse(srv.ya_abierto(Cuaderno(self.dir / "otro"), self.puerto))
        with unittest.mock.patch("webbrowser.open") as abrir:
            srv.servir(self.c, self.puerto)
        abrir.assert_called_once_with(f"http://127.0.0.1:{self.puerto}/")
        self.assertIn("ya están abiertas", self.consola.getvalue())
        self.assertNotIn("AVISO", self.consola.getvalue())
        with unittest.mock.patch("webbrowser.open"):
            srv.servir(self.c, self.puerto, tailscale=TS)
        self.assertIn("AVISO: para usar --tailscale", self.consola.getvalue())


TS = "equipo.tailnet-1234.ts.net"
# Lo que añade tailscale serve al reenviar una petición de otro equipo de la tailnet
DE_TAILSCALE = {"Host": f"{TS}:8443", "X-Forwarded-For": "100.101.102.103",
                "X-Forwarded-Host": f"{TS}:8443", "X-Forwarded-Proto": "https",
                "Tailscale-User-Login": "ana@example.com"}


class PorTailscale(CasoConServidor):
    """`tailscale serve` llega a 127.0.0.1 con el nombre de la tailnet en el Host y sus
    cabeceras de proxy: se simula pidiendo así a un servidor de verdad."""

    def setUp(self):
        super().setUp()
        self.servidor.tailscale = TS                 # como lo deja crear_servidor
        self.servidor.clave = srv.clave_red(self.carpeta)

    def remota(self, metodo, ruta, cuerpo=None, cabeceras=None, con_clave=True):
        """(estado, cabeceras, cuerpo) como lo pediría la página abierta por Tailscale."""
        todas = dict(DE_TAILSCALE)
        if metodo != "GET":
            todas["Origin"] = f"https://{TS}:8443"
        if con_clave:
            todas["Cookie"] = f"{srv.COOKIE_CLAVE}={self.servidor.clave}"
        todas.update(cabeceras or {})
        return self.pedir(metodo, ruta, cuerpo, todas, quitar=[k for k, v in todas.items() if v is None])

    def remota_json(self, *args, **kwargs):
        estado, _, cuerpo = self.remota(*args, **kwargs)
        return estado, json.loads(cuerpo)

    def test_crear_servidor(self):
        s = srv.crear_servidor(self.c, 0, tailscale=TS.upper())
        self.addCleanup(s.server_close)
        self.assertEqual((s.server_address[0], s.tailscale, s.clave),
                         ("127.0.0.1", TS, self.servidor.clave))
        otra = srv.crear_servidor(self.c, 0, tailscale=TS, nueva_clave=True)
        self.addCleanup(otra.server_close)
        self.assertNotEqual(otra.clave, s.clave)
        self.assertEqual((self.carpeta / srv.ARCHIVO_CLAVE).read_text().strip(), otra.clave)
        sin = srv.crear_servidor(self.c, 0)
        self.addCleanup(sin.server_close)
        self.assertIsNone(sin.clave)

    def test_sin_clave_no_entra(self):
        for ruta in ("/", "/api/estado", "/api/notas", "/?clave=otra", "/?clave=%C3%B1"):
            with self.subTest(ruta=ruta):
                estado, _, cuerpo = self.remota("GET", ruta, con_clave=False)
                self.assertEqual(estado, 403)
                self.assertEqual(json.loads(cuerpo)["codigo"], "clave")
                self.assertNotIn(srv.TOKEN.encode(), cuerpo)
        estado, _ = self.remota_json("POST", f"/api/notas?clave={self.servidor.clave}",
                                     {"titulo": "x"}, con_clave=False)
        self.assertEqual(estado, 403)                # la clave en la dirección, solo al abrirla
        self.assertEqual(self.titulos(), [])

    def test_la_clave_queda_en_una_cookie_segura(self):
        estado, cabeceras, cuerpo = self.remota("GET", f"/?clave={self.servidor.clave}",
                                                con_clave=False)
        self.assertEqual(estado, 200)
        self.assertIn(b"/estaticos/notas.js", cuerpo)
        galleta = cabeceras["Set-Cookie"]
        for trozo in (f"{srv.COOKIE_CLAVE}={self.servidor.clave}", "HttpOnly", "Secure",
                      "SameSite=Strict"):
            self.assertIn(trozo, galleta)
        self.assertIn("100.101.102.103 (ana@example.com)", self.consola.getvalue())
        _, datos = self.remota_json("GET", "/api/estado")
        self.assertEqual((datos["remoto"], datos["token"]), (True, srv.TOKEN))
        self.assertFalse(self.json("GET", "/api/estado")[1]["remoto"])   # este equipo

    def test_apuntar_grabar_y_ordenar_desde_fuera(self):
        estado, n = self.remota_json("POST", "/api/notas", {"titulo": "Desde el móvil"})
        self.assertEqual(estado, 201)
        estado, _, _ = self.remota("POST", f"/api/notas/{n['id']}/adjuntos", wav(),
                                   {"Content-Type": "audio/wav", "X-Nombre": "voz.wav"})
        self.assertEqual(estado, 201)
        self.assertEqual(self.remota_json("POST", "/api/lote",
                                          {"ids": [n["id"]], "accion": "papelera"})[0], 200)
        self.assertEqual(self.remota_json("POST", "/api/lote",
                                          {"ids": [n["id"]], "accion": "restaurar"})[0], 200)
        self.assertEqual(self.titulos(), ["Desde el móvil"])

    def test_lo_que_solo_se_hace_en_este_equipo(self):
        llena = self.c.crear("Importante")
        vacia = self.c.crear("")
        self.c.lote([llena["id"], vacia["id"]], "papelera")
        for metodo, ruta, cuerpo in (("POST", "/api/papelera/vaciar", {"confirmar": "VACIAR"}),
                                     ("GET", "/api/copia", None),
                                     ("POST", "/api/lote", {"ids": [llena["id"]], "accion": "eliminar"}),
                                     ("POST", "/api/lote", {"ids": [llena["id"], vacia["id"]],
                                                            "accion": "eliminar"})):
            with self.subTest(ruta=ruta, cuerpo=cuerpo):
                estado, datos = self.remota_json(metodo, ruta, cuerpo)
                self.assertEqual((estado, datos["codigo"]), (403, "remoto"))
        self.assertEqual(len(self.c.listar("papelera")), 2)
        # La nota nueva que se queda vacía sí se descarta (la página lo hace al cerrarla)
        self.assertEqual(self.remota_json("POST", "/api/lote", {"ids": [vacia["id"]], "accion": "eliminar"}),
                         (200, {"cambiadas": 1}))
        self.assertEqual(self.titulos(vista="papelera"), ["Importante"])

    def test_misma_proteccion_que_en_este_equipo(self):
        n = self.c.crear("A")
        for cabeceras in ({"Origin": "https://evil.example"}, {"Origin": f"https://{TS}"},
                          {"Sec-Fetch-Site": "same-site"}, {srv.CABECERA_TOKEN: "otro"}):
            with self.subTest(cabeceras=cabeceras):
                estado, _, _ = self.remota("PATCH", f"/api/notas/{n['id']}", {"titulo": "x"}, cabeceras)
                self.assertEqual(estado, 403)
        self.assertEqual(self.remota("GET", "/api/notas", cabeceras={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.titulos(), ["A"])

    def test_solo_con_el_nombre_de_la_tailnet(self):
        for host in ("otro.tailnet-1234.ts.net:8443", f"{TS}.evil.example", "evil.example"):
            with self.subTest(host=host):
                self.assertEqual(self.remota("GET", "/api/estado", cabeceras={"Host": host})[0], 403)
        self.assertEqual(self.remota("GET", "/api/estado", cabeceras={"Host": TS})[0], 200)

    def test_lo_reenviado_nunca_cuenta_como_este_equipo(self):
        for cabecera in srv.CABECERAS_PROXY:
            with self.subTest(cabecera=cabecera):
                estado, _, cuerpo = self.pedir("GET", "/api/estado", cabeceras={cabecera: "1"})
                self.assertEqual(estado, 403)
                self.assertNotIn(srv.TOKEN.encode(), cuerpo)
        self.servidor.tailscale = None                # sin --tailscale: cloudflared, nginx…
        self.assertEqual(self.remota("GET", "/api/estado")[0], 403)
        self.assertEqual(self.pedir("GET", "/api/estado")[0], 200)

    def test_clave_guardada_en_el_cuaderno(self):
        ruta = self.carpeta / srv.ARCHIVO_CLAVE
        self.assertEqual(ruta.read_text(encoding="utf-8").strip(), self.servidor.clave)
        self.assertEqual(srv.clave_red(self.carpeta), self.servidor.clave)
        ruta.write_text("corta", encoding="utf-8")       # estropeada: se rehace
        self.assertNotIn(srv.clave_red(self.carpeta), ("corta", self.servidor.clave))
        self.assertFalse(ruta.with_name(ruta.name + ".part").exists())

    def test_avisa_de_la_direccion_y_de_como_publicarla(self):
        from notas import tailscale
        for publicado, esperado in ((None, f"https://{TS}:8443/?clave="),
                                    (443, f"https://{TS}/?clave=")):
            with self.subTest(publicado=publicado), \
                    unittest.mock.patch.object(tailscale, "puerto_publicado", return_value=publicado), \
                    unittest.mock.patch("builtins.print") as imprimir:
                srv.avisar_tailscale(self.servidor)
            salida = "\n".join(str(c.args[0]) for c in imprimir.call_args_list)
            self.assertIn(esperado + self.servidor.clave, salida)
            orden = f"tailscale serve --bg --https=8443 http://127.0.0.1:{self.puerto}"
            self.assertEqual(orden in salida, publicado is None)


class OrdenTailscale(unittest.TestCase):
    """tailscale.py, sin Tailscale instalado: se sustituye la orden por otra."""

    def setUp(self):
        from notas import tailscale
        self.ts = tailscale

    def responde(self, salida):
        return unittest.mock.patch.object(self.ts, "_ejecutar", return_value=salida)

    def test_nombre_del_equipo(self):
        estado = {"BackendState": "Running", "Self": {"DNSName": "Equipo.tailnet-1234.ts.net."}}
        with self.responde(json.dumps(estado)):
            self.assertEqual(self.ts.nombre_equipo(), TS)
        for malo in ({"BackendState": "Stopped", "Self": {"DNSName": TS + "."}},
                     {"BackendState": "Running", "Self": {"DNSName": "sin-punto"}}, "texto"):
            with self.subTest(malo=malo), self.responde(json.dumps(malo)):
                self.assertRaises(self.ts.ErrorTailscale, self.ts.nombre_equipo)

    def test_sin_tailscale_o_si_falla(self):
        import sys
        with unittest.mock.patch.object(self.ts, "ejecutable", return_value=None):
            with self.assertRaisesRegex(self.ts.ErrorTailscale, "tailscale.com/download"):
                self.ts.nombre_equipo()
            self.assertIsNone(self.ts.puerto_publicado(TS, 8790))
        with unittest.mock.patch.object(self.ts, "ejecutable", return_value=sys.executable):
            self.assertEqual(self.ts._ejecutar("-c", "print('hola')").strip(), "hola")
            with self.assertRaisesRegex(self.ts.ErrorTailscale, "fallado: mal"):
                self.ts._ejecutar("-c", "import sys; sys.exit('mal')")

    def test_si_ya_esta_publicada(self):
        config = {"Web": {f"{TS}:8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8790/"}}}}}
        with self.responde(json.dumps(config)):
            self.assertEqual(self.ts.puerto_publicado(TS, 8790), 8443)
            self.assertIsNone(self.ts.puerto_publicado(TS, 8791))
        self.assertEqual(self.ts.orden_publicar(8791),
                         "tailscale serve --bg --https=8443 http://127.0.0.1:8791")


if __name__ == "__main__":
    unittest.main()
