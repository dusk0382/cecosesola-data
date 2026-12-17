import os
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import scrape  # noqa: E402


class ScrapeTest(unittest.TestCase):
    def test_normalizar_nombre(self):
        self.assertEqual("jabon de bano", scrape.normalizar_nombre("  Jabón  de Baño "))
        self.assertEqual("harina pan normal 1kg", scrape.normalizar_nombre("HARINA PAN NORMAL 1KG"))

    def test_asignar_ids_estables_por_precio_y_fallback(self):
        productos = [
            {"nombre": "Jabon", "precio": 100, "imagen": "a.jpg"},
            {"nombre": "Jabon", "precio": 200, "imagen": "b.jpg"},
            {"nombre": "Solo PWA", "precio": 50, "imagen": ""},
        ]
        api = [
            {"id": "10", "norm": "jabon", "bs": 100},
            {"id": "11", "norm": "jabon", "bs": 200},
        ]
        scrape.asignar_ids_estables(productos, api)
        self.assertEqual("10", productos[0]["id"])
        self.assertEqual("11", productos[1]["id"])
        self.assertTrue(productos[2]["id"].startswith("name-"))

    def test_asignar_ids_falla_si_la_api_no_matchea(self):
        productos = [
            {"nombre": "Jabon", "precio": 100, "imagen": "a.jpg"},
            {"nombre": "Arroz", "precio": 200, "imagen": "b.jpg"},
        ]
        api = [{"id": "10", "norm": "otra cosa", "bs": 100}]
        with self.assertRaises(RuntimeError):
            scrape.asignar_ids_estables(productos, api)

    def test_validar_salida_rechaza_vacio_y_total_inconsistente(self):
        with self.assertRaises(RuntimeError):
            scrape.validar_salida(
                {"total_productos": 0, "id_scheme": "api-v1", "productos": []}
            )
        productos = [{"id": "1", "nombre": "Arroz"}] * 400
        productos = [dict(p, id=str(i)) for i, p in enumerate(productos)]
        with self.assertRaises(RuntimeError):
            scrape.validar_salida(
                {"total_productos": 399, "id_scheme": "api-v1", "productos": productos}
            )
        self.assertEqual(
            400,
            scrape.validar_salida(
                {"total_productos": 400, "id_scheme": "api-v1", "productos": productos}
            ),
        )

    def test_fondo_blanco_recorta_y_centra_producto_no_rectangular(self):
        img = Image.new("RGB", (300, 300), (255, 255, 255))
        ImageDraw.Draw(img).ellipse((120, 80, 180, 220), fill=(40, 90, 160))
        salida = scrape.recortar_y_centrar(img, 200)
        self.assertEqual((200, 200), salida.size)
        self.assertEqual((255, 255, 255), salida.getpixel((0, 0)))
        diff = ImageChops.difference(
            salida, Image.new("RGB", salida.size, (255, 255, 255))
        ).convert("L")
        bbox = diff.point(lambda p: 255 if p > 8 else 0).getbbox()
        self.assertIsNotNone(bbox)
        left, top, right, bottom = bbox
        self.assertLessEqual(abs((left + right) / 2 - 100), 3)
        self.assertLessEqual(abs((top + bottom) / 2 - 100), 3)
        self.assertGreater(bottom - top, 150)

    def test_fondo_de_color_casi_cuadrado_se_estira_sin_barras(self):
        img = Image.new("RGB", (300, 200), (255, 255, 255))
        ImageDraw.Draw(img).rectangle((75, 0, 225, 199), fill=(230, 120, 30))
        salida = scrape.recortar_y_centrar(img, 200)
        self.assertEqual((200, 200), salida.size)
        self.assertEqual((230, 120, 30), salida.getpixel((0, 0)))
        self.assertEqual((230, 120, 30), salida.getpixel((199, 199)))

    def test_fondo_de_color_alargado_no_deforma_el_producto(self):
        img = Image.new("RGB", (300, 200), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle((100, 0, 200, 199), fill=(20, 80, 180))
        draw.rectangle((145, 0, 155, 199), fill=(230, 30, 30))
        salida = scrape.recortar_y_centrar(img, 200)
        self.assertEqual((200, 200), salida.size)
        borde = salida.getpixel((0, 0))
        self.assertGreater(borde[2], borde[0])
        # La línea roja central sigue siendo estrecha: no se estiró con la imagen.
        rojos = sum(
            1
            for x in range(200)
            if salida.getpixel((x, 100))[0] > 180 and salida.getpixel((x, 100))[2] < 90
        )
        self.assertLess(rojos, 30)

    def test_fondo_blanco_con_adornos_en_el_borde_se_trata_como_grafico(self):
        img = Image.new("RGB", (300, 200), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle((0, 0, 80, 80), fill=(240, 120, 20))
        draw.rectangle((220, 120, 299, 199), fill=(40, 160, 80))
        self.assertFalse(scrape.es_fondo_blanco(img))

    def test_limpiar_imagenes_borra_no_referenciadas_y_poda_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "usada.jpg").write_bytes(b"x")
            Path(tmp, "vieja.jpg").write_bytes(b"y")
            manifest = {"u1": "usada.jpg", "u2": "vieja.jpg"}
            productos = [{"imagen": "https://raw.github.com/x/images/usada.jpg"}]
            limpio = scrape.limpiar_imagenes(manifest, productos, images_dir=tmp)
            self.assertTrue(Path(tmp, "usada.jpg").exists())
            self.assertFalse(Path(tmp, "vieja.jpg").exists())
            self.assertEqual({"u1": "usada.jpg"}, limpio)


if __name__ == "__main__":
    unittest.main()
