import os
import sys
import tempfile
import unittest
from pathlib import Path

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
