# StyleMatch Lite

Herramienta local generada para apoyar workflows de prototipaje de videojuegos. Hace dos cosas:

1. **Busca modelos 3D gratuitos con licencia comercial** (CC0, CC BY y Sketchfab Free Standard) en
   Sketchfab, Poly Pizza y Poly Haven que encajen con un estilo artístico. Describes el estilo (y, si quieres,
   añades imágenes de referencia); Claude escribe un brief de estilo, lanza las búsquedas y puntúa de 0 a 10
   cada miniatura frente a tu estilo, marcando las que parecen fan art de una propiedad intelectual ajena.
2. **Riggea y anima personajes humanoides** en Blender: Claude coloca 15 articulaciones (y las de los dedos),
   Blender construye un esqueleto basado en Rigify, pinta los pesos y retargetea hasta 40 animaciones CC0 de
   Quaternius. El resultado es un único GLB con todas las animaciones, que se ve en el navegador y se
   descarga para Unity, Godot o three.js.

Tiene un **modo demo** pensado para evaluarla sin claves, sin Claude y sin coste: solo hace falta Blender.

<img src="docs/img/search-results.png" alt="Resultados de una búsqueda en modo demo, con el brief de estilo y las puntuaciones" width="860">

## Requisitos

| Qué | Para qué | Notas |
|---|---|---|
| **macOS** | Es donde está probada | En Linux puede funcionar con `BLENDER_BIN`; Windows no está probado. |
| **Python 3.10 o superior** | Ejecuta el servidor | `run.sh` crea su propio entorno virtual en `.venv/` e instala `requirements.txt` (anthropic, pillow). |
| **Blender 5.2** | Preparar, riggear y animar | En `/Applications/Blender.app`, o indica la ruta del ejecutable con `BLENDER_BIN`. Gratuito: [blender.org](https://www.blender.org/download/). |
| **Conexión a internet** | Miniaturas, visor 3D (three.js por CDN) y, en modo real, las búsquedas | |
| **Claude** (solo modo real) | Brief, puntuación, orientación y articulaciones | O bien [Claude Code](https://claude.com/claude-code) instalado y con sesión iniciada (el comando `claude`; no hace falta clave), o bien una clave de pago en `ANTHROPIC_API_KEY`. |
| Claves gratuitas opcionales (modo real) | Más fuentes y descargas | `POLYPIZZA_API_KEY` activa Poly Pizza; `SKETCHFAB_API_TOKEN` permite descargar (y animar) modelos de Sketchfab. Sin ellas se busca en Sketchfab y Poly Haven, pero no se puede animar nada. |

## Instalación

```bash
git clone <este repositorio> StyleMatchLite    # o descomprime el .zip
cd StyleMatchLite
./run.sh --demo                                 # o ./run.sh para el modo real
```

La primera vez `run.sh` crea `.venv/` e instala las dependencias (unos segundos). Después abre
**http://localhost:8765**. Si el puerto está ocupado por otro programa, `run.sh` usa el siguiente libre y lo
dice; también puedes elegirlo con `PORT=8770 ./run.sh`. Si ya había un StyleMatch Lite de esta carpeta en
marcha, lo para antes de arrancar.

## Modo demo (sin claves, sin Claude, sin coste)

```bash
./run.sh --demo            # o: STYLEMATCH_DEMO=1 ./run.sh
```

La página muestra la etiqueta **DEMO** y una barra que explica qué es grabado:

- **Buscar** (el botón pasa a llamarse *Show demo results*) devuelve una búsqueda real grabada el 2026-12-13
  (`demo/search.json`): 37 modelos de Sketchfab y Poly Pizza con su autor, licencia, enlace y línea de
  crédito reales, y las puntuaciones y motivos que dio Claude. Respeta las licencias y fuentes que marques.
  Lo que escribas como estilo no se usa.
- **Animate** funciona con los dos personajes incluidos (insignia *Demo character*), ambos CC0:
  *Cool Bannana Guy* (manos con dedos) y *Human Dude Guy* (manos sin dedos). Su orientación, sus 15
  marcadores y las marcas de los dedos se grabaron en una ejecución real; en la demo solo trabaja Blender
  (unos segundos por personaje). Los demás resultados tienen Animate desactivado, con el motivo.
- Todo lo demás funciona igual: favoritos, exportar CSV, Good/Bad, *Fix rig*, *Fix fingers*,
  *Animations…*, la barra de trabajos. *Score more* necesita Claude y en la demo da un aviso.

Recorrido recomendado: **Show demo results** → *Animate* en *Cool Bannana Guy* → marca *wave* →
**Rig and animate** → prueba los clips en el visor → **Download GLB** → **Fix rig** y **Fix fingers**.

## Modo real

```bash
cp .env.example .env       # opcional: claves de Poly Pizza y Sketchfab
./run.sh
```

1. **Describe el estilo**, añade hasta 6 referencias (arrastrar, pegar o elegir) y, opcionalmente, qué
   tipo de assets buscas. Elige fuentes, licencias, máximo de caras y cuántos modelos puntuar (36, 72 o 120).
2. **Revisa los resultados**: filtra por puntuación o fuente, oculta los marcados como posible fan art, abre
   la vista 3D (Sketchfab), marca *Pick* y exporta un CSV con las líneas de crédito. El corazón guarda un
   modelo en *Favourites* (entre búsquedas y reinicios). *Score N more* puntúa los siguientes de la misma
   búsqueda sin repetirla. Los botones de pulgar (Good/Bad) guardan tu veredicto en `judgments/` para medir
   la puntuación.
3. **Anima un personaje**: en las búsquedas de personajes, los humanoides descargables tienen *Animate*.
   Elige las animaciones (y, si quieres, *Place joint markers myself* para revisar las articulaciones antes).

<img src="docs/img/animate-dialog.png" alt="Diálogo Animate con las animaciones agrupadas" width="440">

4. **Mira y descarga**: el panel lateral reproduce cada clip (velocidad, esqueleto). *Animations…* añade o
   quita clips reutilizando el rig (segundos, sin Claude). *Fix rig* abre el editor de marcadores y riggea de
   nuevo; *Turn model 180°* lo gira si delante y detrás se confundieron. *Fix fingers* abre las dos vistas de
   la mano para mover las marcas de los dedos. Puedes minimizar el panel: la barra inferior avisa cuando
   termina o te necesita.

| Visor (clip *Wave*) | Editor de marcadores (*Fix rig*) | Editor de dedos (*Fix fingers*) |
|---|---|---|
| <img src="docs/img/viewer.png" alt="Visor reproduciendo Wave" width="300"> | <img src="docs/img/rig-editor.png" alt="Editor de los 15 marcadores" width="200"> | <img src="docs/img/finger-editor.png" alt="Editor de las marcas de los dedos" width="200"> |

**Coste y tiempos (modo real):** una búsqueda hace 1 + (modelos ÷ 12) llamadas a Claude (4 con 36 modelos)
y tarda unos 30–60 s. Animar un personaje nuevo hace unas 3–5 llamadas (orientación, articulaciones, dedos)
y tarda alrededor de un minuto; repetir un personaje ya riggeado reutiliza su rig (sin Claude).

## Cómo funciona (resumen)

- **Búsqueda** (`pipeline.py`, `sources.py`): brief de estilo con Claude → consultas en cada fuente →
  cada licencia se vuelve a comprobar en cada resultado → lista corta intercalando fuentes → Claude puntúa
  las miniaturas en lotes de 12 en paralelo.
- **Animación** (`animate.py`, `blender/`): descarga → `prepare.py` limpia, escala a 1,8 m y lo pone de
  frente (Claude mira cuatro vistas para saber dónde está la cabeza y la cara) → Claude coloca 15
  articulaciones (`rigmarkers.py`) y marca los dedos en dos primeros planos de la mano (`hand_view.py`) →
  `rig_blender.py` ajusta el metarig *Basic Human* de Rigify a esas articulaciones (profundidad por
  ray-casting), añade los huesos de los dedos y pinta los pesos → `clips.py` retargetea las animaciones de la
  biblioteca, limpia los pesos (`clean_weights.py`) y evita que el brazo atraviese el cuerpo al saludar
  (`arm_room.py`). Un modelo que ya trae su propio rig lo conserva y solo se le añaden los clips.

Los detalles, todas las variables y el mapa de archivos están en [docs/REFERENCE.md](docs/REFERENCE.md).
Las pruebas automáticas se describen en [TESTING.md](TESTING.md).

## Licencias que puedes usar

| Incluidas | | Excluidas siempre | |
|---|---|---|---|
| CC0 | Sin condiciones | CC BY-SA | Obligaría a publicar tu asset modificado con la misma licencia |
| CC BY | Hay que **acreditar al autor** (el CSV trae la línea de crédito) | CC BY-ND | No permite modificar (optimizar o retexturizar ya es modificar) |
| Sketchfab Free Standard | Uso comercial y obras derivadas | Cualquier NC, Standard, Editorial | No comercial, de pago o solo editorial |

Hay quien sube fan art con una licencia permisiva que no tiene derecho a dar. La marca de riesgo de IP
ayuda, pero antes de usar un modelo abre su página y comprueba la licencia.

## Créditos y licencias de lo incluido

- **Animaciones:** [Universal Animation Library](https://quaternius.com/packs/universalanimationlibrary.html),
  edición Standard, de Quaternius, **CC0** (`assets/animations/`, ver `UAL1_LICENSE.txt`).
- **Personajes de la demo:** *Cool Bannana Guy* de Polygonal Mind y *Human Dude Guy* de hat_my_guy,
  ambos **CC0 1.0**, descargados de Poly Pizza; licencia comprobada con su API. Detalle en
  [demo/CREDITS.md](demo/CREDITS.md).
- **Búsqueda grabada:** solo metadatos (nombre, autor, enlace, licencia, crédito) de modelos de Sketchfab y
  Poly Pizza; las miniaturas se cargan desde sus servidores. Los resultados de Poly Haven llevan el aviso
  "Powered by Poly Haven" que piden sus condiciones.
- **Rigify** es parte de Blender (GPL); su metarig se usa como esqueleto de juego, sin el control rig.
- **three.js** (MIT) se carga desde jsDelivr para el visor.

## Estructura del proyecto

| Ruta | Qué hace |
|---|---|
| `server.py`, `index.html` | Servidor HTTP local con trabajos en segundo plano, y la interfaz web |
| `pipeline.py`, `sources.py` | Brief, búsqueda y puntuación; adaptadores de las fuentes y política de licencias |
| `animate.py`, `assets.py`, `modelcheck.py`, `rigmarkers.py` | Flujo de Animate, descargas y llamadas a Blender, comprobación de orientación, marcadores |
| `demo.py`, `demo/` | Modo demo: búsqueda grabada y personajes incluidos |
| `favourites.py` | Favoritos (`favourites.json`) |
| `blender/` | Scripts de Blender sin interfaz: preparar, articulaciones, rig, vistas de la mano, animaciones |
| `assets/animations/` | Biblioteca de animaciones y `clips.json`, la tabla de clips |
| `scripts/record_demo.py` | Regenera los datos de la demo a partir de ejecuciones reales |
| `scripts/take_screenshots.py` | Regenera las capturas de `docs/img` (modo demo, Playwright) |
| `scripts/record_video.py` | Graba el vídeo de demostración (modo demo, Playwright + ffmpeg, rótulos en español) |
| `tests/` | Pruebas automáticas (ver `TESTING.md`) |

Lo que la herramienta escribe (`work/`, `.cache/`, `favourites.json`, `judgments/`) queda en la carpeta del
proyecto, ignorado por git, o en `STYLEMATCH_DATA_DIR` si la defines. No subas `.env`: contiene tus claves.
