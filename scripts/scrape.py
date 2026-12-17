#!/usr/bin/env python3
import json
import time
import requests
import os
import hashlib
import re
import unicodedata
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright
from PIL import Image, ImageChops, ImageFilter
from io import BytesIO
from concurrent.futures import ThreadPoolExecutor, as_completed
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

URL = "https://precios.cecosesola.coop/"
OUTPUT_JSON = "precios.json"
IMAGES_DIR = "images"
MANIFEST_FILE = "images_manifest.json"
MIN_PRODUCTOS = 400
IMAGE_MAX_SIDE = 480
IMAGE_QUALITY = 80
IMAGE_VERSION = "v4"

# NUEVO: User-Agent global para consistencia
USER_AGENT = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36"

def cargar_manifest():
    if os.path.exists(MANIFEST_FILE):
        with open(MANIFEST_FILE, 'r') as f:
            return json.load(f)
    return {}

def guardar_manifest(manifest):
    with open(MANIFEST_FILE, 'w') as f:
        json.dump(manifest, f)

def limpiar_imagenes(manifest, productos, images_dir=IMAGES_DIR):
    """Borra imágenes que ya no usa el catálogo y poda el manifiesto."""
    referenciadas = set()
    for producto in productos:
        url = producto.get("imagen") or ""
        if "/images/" in url:
            referenciadas.add(url.rsplit("/", 1)[-1])
    if os.path.isdir(images_dir):
        for nombre in os.listdir(images_dir):
            if nombre in referenciadas:
                continue
            ruta = os.path.join(images_dir, nombre)
            if os.path.isfile(ruta):
                os.remove(ruta)
    return {k: v for k, v in manifest.items() if v in referenciadas}

def es_fondo_blanco(rgb):
    """True si el borde de la foto es casi todo blanco (foto de producto limpia)."""
    w, h = rgb.size
    pix = rgb.load()
    total = 0
    blancos = 0
    def contar(x, y):
        nonlocal total, blancos
        r, g, b = pix[x, y]
        total += 1
        if r >= 232 and g >= 232 and b >= 232:
            blancos += 1
    for x in range(w):
        contar(x, 0)
        contar(x, h - 1)
    for y in range(1, h - 1):
        contar(0, y)
        contar(w - 1, y)
    return total > 0 and blancos / total >= 0.75

def cubrir_cuadrado(rgb, max_side):
    w, h = rgb.size
    lado = min(w, h)
    left = (w - lado) // 2
    top = (h - lado) // 2
    cuadrado = rgb.crop((left, top, left + lado, top + lado))
    if cuadrado.size != (max_side, max_side):
        cuadrado = cuadrado.resize((max_side, max_side), Image.Resampling.LANCZOS)
    return cuadrado

def fondo_desenfocado(rgb, max_side):
    cover = cubrir_cuadrado(rgb, max_side)
    return cover.filter(ImageFilter.GaussianBlur(radius=max(8, max_side // 24)))

def recortar_y_centrar(img, max_side=IMAGE_MAX_SIDE):
    """Quita el blanco exterior y adapta el contenido a un cuadrado.

    Fondo blanco: recorta, centra y rellena con blanco. Fondo de color: mantiene
    toda la imagen centrada sobre una versión desenfocada de sí misma para no
    recortar el producto ni dejar franjas blancas.
    """
    rgb = img.convert("RGB")
    fondo = Image.new("RGB", rgb.size, (255, 255, 255))
    diff = ImageChops.difference(rgb, fondo).convert("L")
    bbox = diff.point(lambda p: 255 if p > 8 else 0).getbbox()
    if not bbox:
        return Image.new("RGB", (max_side, max_side), (255, 255, 255))
    left, top, right, bottom = bbox
    tight = rgb.crop(bbox)
    if not es_fondo_blanco(tight):
        lienzo = fondo_desenfocado(tight, max_side)
        limite = int(max_side * 0.94)
        escala = min(limite / tight.width, limite / tight.height)
        ancho = max(1, round(tight.width * escala))
        alto = max(1, round(tight.height * escala))
        primer_plano = tight.resize((ancho, alto), Image.Resampling.LANCZOS)
        lienzo.paste(primer_plano, ((max_side - ancho) // 2, (max_side - alto) // 2))
        return lienzo
    pad_x = int((right - left) * 0.08)
    pad_y = int((bottom - top) * 0.08)
    rgb = rgb.crop((
        max(0, left - pad_x),
        max(0, top - pad_y),
        min(rgb.width, right + pad_x),
        min(rgb.height, bottom + pad_y),
    ))
    lado = max(rgb.size)
    margen = max(2, int(lado * 0.03))
    cuadrado = lado + margen * 2
    lienzo = Image.new("RGB", (cuadrado, cuadrado), (255, 255, 255))
    lienzo.paste(rgb, ((cuadrado - rgb.width) // 2, (cuadrado - rgb.height) // 2))
    if cuadrado != max_side:
        lienzo = lienzo.resize((max_side, max_side), Image.Resampling.LANCZOS)
    return lienzo

def validar_salida(output, min_productos=MIN_PRODUCTOS):
    prods = output.get("productos") or []
    if len(prods) < min_productos:
        raise RuntimeError(f"el mirror trae solo {len(prods)} productos (mínimo {min_productos})")
    if output.get("total_productos") != len(prods):
        raise RuntimeError("total_productos no coincide con la lista")
    if output.get("id_scheme") != "api-v1":
        raise RuntimeError("id_scheme inválido")
    ids = [p.get("id") for p in prods]
    if any(not i for i in ids) or len(ids) != len(set(ids)):
        raise RuntimeError("ids vacíos o duplicados")
    if any(not (p.get("nombre") or "").strip() for p in prods):
        raise RuntimeError("hay productos con nombre vacío")
    return len(prods)

def configurar_sesion_robusta():
    """NUEVO: Configura una sesión HTTP con reintentos automáticos y User-Agent"""
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    
    # Si hay un fallo de red o el servidor devuelve error 500+, reintenta 3 veces
    retry_strategy = Retry(
        total=3,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504]
    )
    adapter = HTTPAdapter(max_retries=retry_strategy)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    
    return session

API_URL = "https://kana.imk.cecosesola.coop/graphql"

def normalizar_nombre(valor):
    valor = unicodedata.normalize('NFD', valor or '')
    valor = ''.join(c for c in valor if unicodedata.category(c) != 'Mn')
    return re.sub(r'\s+', ' ', valor).strip().lower()

def cargar_productos_api(session):
    """Productos activos de la API oficial, con su _id estable y el Bs calculado.

    El id del mirror era posicional (`i + 1`); al cambiar el orden de la PWA se
    reutilizaba para otro producto y la app mezclaba filas. La API entrega un
    `_id` estable por producto; lo usamos como id del mirror.
    """
    response = session.post(
        API_URL,
        json={"query": "query { downloadFile }"},
        timeout=180,
    )
    response.raise_for_status()
    envelope = response.json()
    inner = (envelope.get("data") or {}).get("downloadFile")
    if not inner:
        raise RuntimeError("la API no devolvió data.downloadFile")
    payload = json.loads(inner)

    rate = None
    for target in ((payload.get("officialRate") or {}).get("model") or {}).get("forSales", []):
        if target.get("destination") == "VED":
            raw = (target.get("value") or {}).get("$numberDecimal")
            if raw:
                rate = float(raw)
                break

    productos = []
    for wrapper in payload.get("products") or []:
        model = wrapper.get("model") or {}
        status = model.get("status")
        if status and str(status).upper() != "ACTIVE":
            continue
        nombre = (model.get("name") or "").strip()
        api_id = model.get("_id")
        if not nombre or api_id is None:
            continue
        amount = ((((model.get("pricePublished") or {}).get("priceBase") or {})
                   .get("amount") or {}).get("$numberDecimal"))
        cec = float(amount) if amount is not None else None
        bs = cec * rate if (cec is not None and rate is not None) else None
        productos.append({
            "id": str(api_id),
            "norm": normalizar_nombre(nombre),
            "bs": bs,
        })
    if not productos:
        raise RuntimeError("la API no devolvió productos activos")
    print(f"  API: {len(productos)} productos activos, tasa {rate}")
    return productos

def asignar_ids_estables(productos, api_products):
    """Asigna a cada producto de la PWA el _id de la API oficial.

    Si un nombre aparece varias veces, se empareja por precio en Bs (la API da
    CEC * tasa; la PWA muestra Bs). Si no hay match, se usa un hash estable de
    nombre + URL de imagen, nunca la posición en el DOM.
    """
    por_nombre = {}
    for p in api_products:
        por_nombre.setdefault(p["norm"], []).append(p)

    usados = set()
    con_api = 0
    for producto in productos:
        norm = normalizar_nombre(producto.get("nombre"))
        candidatos = por_nombre.get(norm, [])
        base = None
        if candidatos:
            objetivo = producto.get("precio") or 0
            elegido = min(
                candidatos,
                key=lambda c: abs((c["bs"] if c["bs"] is not None else 0) - objetivo),
            )
            candidatos.remove(elegido)
            base = elegido["id"]
            con_api += 1
        if not base:
            raw = norm + "|" + str(producto.get("imagen") or "")
            base = "name-" + hashlib.sha1(raw.encode()).hexdigest()[:20]
        uid = base
        sufijo = 2
        while uid in usados:
            uid = f"{base}-{sufijo}"
            sufijo += 1
        usados.add(uid)
        producto["id"] = uid
    if productos and con_api < len(productos) * 0.5:
        raise RuntimeError(
            f"la API oficial solo matcheó {con_api}/{len(productos)} productos; "
            "no se publica el mirror para no cambiar los ids"
        )

def descargar_y_optimizar_imagen(producto, manifest, session):
    url = producto.get('imagen')
    producto_id = producto['id']
    es_nueva = False
    
    if not url or not url.startswith("http"):
        producto['imagen'] = ""
        return producto, es_nueva

    url_hash = hashlib.md5(url.encode()).hexdigest()
    manifest_key = f"{url_hash}:{IMAGE_MAX_SIDE}:{IMAGE_VERSION}"

    if manifest_key in manifest:
        filename = manifest[manifest_key]
        if os.path.exists(os.path.join(IMAGES_DIR, filename)):
            producto['imagen'] = f"https://raw.githubusercontent.com/dusk0382/cecosesola-data/main/images/{filename}"
            return producto, es_nueva

    try:
        response = session.get(url, timeout=15) # Aumentado un poco para CI
        if response.status_code == 200:
            img = Image.open(BytesIO(response.content))

            if img.mode in ('RGBA', 'LA', 'P'):
                bg = Image.new('RGB', img.size, (255, 255, 255))
                if img.mode == 'P':
                    img = img.convert('RGBA')
                bg.paste(img, mask=img.split()[-1] if img.mode == 'RGBA' else None)
                img = bg

            img = recortar_y_centrar(img, IMAGE_MAX_SIDE)

            # Nombre por contenido/URL, sin el id del producto: el id viejo era
            # posicional y hacía que la URL de la misma foto cambiara en cada
            # reordenamiento del mirror.
            filename = f"{url_hash[:16]}_{IMAGE_MAX_SIDE}_{IMAGE_VERSION}.jpg"
            filepath = os.path.join(IMAGES_DIR, filename)
            img.save(filepath, "JPEG", quality=IMAGE_QUALITY, optimize=True)

            producto['imagen'] = f"https://raw.githubusercontent.com/dusk0382/cecosesola-data/main/images/{filename}"
            producto['_manifest_key'] = manifest_key
            producto['_filename_nuevo'] = filename
            es_nueva = True
        else:
            producto['imagen'] = ""
            
    except Exception as e:
        print(f"    ⚠️ Error en ID {producto_id}: {e}")
        producto['imagen'] = ""

    return producto, es_nueva

def main():
    print("🔍 Iniciando scraping...")
    start_time = time.time()

    os.makedirs(IMAGES_DIR, exist_ok=True)
    manifest = cargar_manifest()

    with sync_playwright() as p:
        # NUEVO: Argumentos extra para evitar ser detectados como bot en CI
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"]
        )
        
        # NUEVO: Sincronizar el User-Agent y emular pantalla móvil (Viewport)
        context = browser.new_context(
            user_agent=USER_AGENT,
            viewport={'width': 412, 'height': 915},
            is_mobile=True
        )
        
        page = context.new_page()
        page.goto(URL, wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(5000)

        print("📜 Cargando productos...")

        productos_antes = 0
        sin_cambios = 0

        while sin_cambios < 3:
            try:
                ver_mas = page.locator('button:has-text("Ver más")').first
                if ver_mas.is_visible(timeout=1000):
                    ver_mas.click()
                    page.wait_for_timeout(2000)
            except Exception:
                pass

            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(1000)

            productos_actuales = page.evaluate("document.querySelectorAll('product-card').length")

            if productos_actuales == productos_antes:
                sin_cambios += 1
            else:
                sin_cambios = 0
                print(f"  📦 {productos_actuales} productos detectados")

            productos_antes = productos_actuales

        print(f"\n🔍 Extrayendo datos de {productos_antes} productos...")

        productos_crudos = page.evaluate("""
            () => {
                const prods = [];
                const cards = document.querySelectorAll('product-card');

                cards.forEach((card, i) => {
                    const titleElem = card.querySelector('.title');
                    const descElem = card.querySelector('.description');
                    const imgElem = card.querySelector('img.image');

                    const nombre = titleElem ? titleElem.innerText.trim() : '';
                    let precio = 0;

                    if (descElem) {
                        const match = descElem.innerText.match(/(\\d+(?:[.,]\\d+)?)/);
                        if (match) precio = parseFloat(match[1].replace(',', '.'));
                    }

                    if (nombre && precio > 0) {
                        prods.push({
                            nombre: nombre,
                            precio: precio,
                            imagen: imgElem ? imgElem.src : ''
                        });
                    }
                });
                return prods;
            }
        """)
        context.close()
        browser.close()

    print(f"\n🖼️ Procesando imágenes concurrentemente...")
    imagenes_validas = 0
    imagenes_nuevas = 0
    productos_finales = []

    # Inicializamos la sesión robusta
    session = configurar_sesion_robusta()

    print("\n🔗 Resolviendo ids estables con la API oficial...")
    api_products = cargar_productos_api(session)
    asignar_ids_estables(productos_crudos, api_products)
    print(f"  ✅ {len(productos_crudos)} productos de la PWA mapeados")
    
    # En GitHub Actions (2 cores), ThreadPool tomará unos 6 workers. Ideal para no saturar.
    max_workers = min(10, os.cpu_count() + 4) 
    
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futuros = {executor.submit(descargar_y_optimizar_imagen, p, manifest, session): p for p in productos_crudos}
        
        for futuro in as_completed(futuros):
            prod_procesado, es_nueva = futuro.result()
            
            if es_nueva:
                imagenes_nuevas += 1
                manifest[prod_procesado['_manifest_key']] = prod_procesado['_filename_nuevo']
                print(f"    🆕 Descargada: {prod_procesado['_filename_nuevo']}")
                del prod_procesado['_manifest_key']
                del prod_procesado['_filename_nuevo']
                
            if prod_procesado['imagen']:
                imagenes_validas += 1
                
            productos_finales.append(prod_procesado)

    # Orden estable y legible; el id ya no es numérico.
    productos_finales.sort(key=lambda x: (normalizar_nombre(x['nombre']), x['id']))

    manifest = limpiar_imagenes(manifest, productos_finales)
    guardar_manifest(manifest)

    output = {
        "fecha_actualizacion": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "id_scheme": "api-v1",
        "total_productos": len(productos_finales),
        "productos": productos_finales
    }
    validar_salida(output)

    with open(OUTPUT_JSON, 'w', encoding='utf-8') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    elapsed = time.time() - start_time
    print(f"\n✅ {len(productos_finales)} productos guardados")
    print(f"🖼️ {imagenes_validas} imágenes enlazadas ({imagenes_nuevas} descargas nuevas)")
    print(f"⏱️ Tiempo total: {elapsed:.1f} segundos")

if __name__ == "__main__":
    main()
