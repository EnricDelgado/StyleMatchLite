# StyleMatch Lite: referencia técnica

Lo que el [README](../README.md) deja fuera: variables, API HTTP, cómo funciona cada paso, el modo demo por
dentro, la política de licencias y el mapa de archivos.

- [Variables de entorno](#variables-de-entorno)
- [API HTTP](#api-http)
- [Búsqueda](#búsqueda)
- [Animación](#animación)
- [Modo demo por dentro](#modo-demo-por-dentro)
- [Política de licencias](#política-de-licencias)
- [Archivos que no se suben](#archivos-que-no-se-suben)
- [Archivos](#archivos)

## Variables de entorno

Se leen del entorno o de `.env` (copia `.env.example`; las variables reales mandan sobre `.env`).

| Variable | Para qué |
|---|---|
| `STYLEMATCH_DEMO` | `1` activa el modo demo (lo mismo que `./run.sh --demo` o `python server.py --demo`). |
| `STYLEMATCH_DEMO_EXTRA` | Opcional, solo en modo demo: carpeta local, fuera del repositorio, con más personajes demo (`<slug>/character.json` + `model.glb`). Sirve para modelos que se pueden usar pero no redistribuir, como los de Sketchfab Free Standard. Se graban con `scripts/record_demo.py character … --dest <carpeta>`. |
| `POLYPIZZA_API_KEY` | Activa la fuente Poly Pizza (búsqueda y descarga). Gratuita. |
| `SKETCHFAB_API_TOKEN` | Permite descargar modelos de Sketchfab para animarlos. Gratuito. La búsqueda no lo necesita. |
| `ANTHROPIC_API_KEY` | Usa la API de Anthropic (de pago, modelo `claude-opus-5-5`) en lugar de la sesión de Claude Code. |
| `STYLEMATCH_BACKEND` | `cli` o `api` para forzar el backend de Claude. Por defecto: `api` si hay `ANTHROPIC_API_KEY`, si no `cli`. |
| `STYLEMATCH_MODEL` | Modelo para el backend `cli` (por ejemplo `opus`, `sonnet`). Sin definir: el de tu Claude Code. |
| `BLENDER_BIN` | Ruta del ejecutable de Blender si no está en `/Applications/Blender.app/Contents/MacOS/Blender`. |
| `PORT` | Puerto del servidor (8765 por defecto). |
| `STYLEMATCH_DATA_DIR` | Carpeta donde escribir `work/`, `.cache/`, `favourites.json` y `judgments/` (por defecto, la del proyecto). Útil para pruebas. |

Backend `cli`: cada llamada ejecuta `claude -p` con la entrada en stream-json, sin herramientas ni MCP, con
un esquema JSON de salida (`--json-schema`), así que usa tu sesión y tu plan de Claude Code. Backend `api`:
`messages.create` con salida estructurada y caché del prefijo común de los lotes de puntuación.

## API HTTP

Todas las operaciones largas son trabajos en segundo plano: el POST devuelve `{"id"}` y
`GET /api/jobs/<id>` devuelve `{"status": "running"|"done"|"error", "log": [...], "result", "error"}`.

| Método y ruta | Qué hace |
|---|---|
| `GET /` | La interfaz (`index.html`). |
| `GET /api/config` | Fuentes disponibles, backend, menú de clips, si hay token de Sketchfab, si hay Blender y, en demo, `demo: {recorded, request, characters}`. |
| `POST /api/jobs` | Búsqueda: `{description, subject, images[data URLs ≤6], licenses, sources, max_faces, max_candidates 12–150, deep}`. |
| `POST /api/more` | *Score more*: `{pool_id, n}` (en demo, error explicativo). |
| `POST /api/judge` | Good/Bad: `{pool_id, uid, verdict: "good"|"bad"|null}`. |
| `GET/POST /api/favourites` | Lista; `{model, style}` añade, `{action: "remove", uid}` quita. |
| `POST /api/animate` | `{candidate, clips[], manual_markers}`. En demo solo acepta los personajes incluidos (400 si no). |
| `POST /api/rig_manual` | Editor de marcadores: `{work_id, action: "rig"|"flip", mode: "continue"|"fix", markers, confirm}`. |
| `POST /api/clips` | *Animations…*: `{work_id, clips[], fingers: "auto"|"off"}`. |
| `POST /api/rig_fingers` | *Fix fingers*: `{work_id, none, fingers[[x,y]×4]…, thumb[[x,y]×4], thumb_view: "A"|"B"}`. |
| `GET /api/rig_markers?work_id=` | Marcadores actuales para *Fix rig*. |
| `GET /api/fingers?work_id=` | Marcas de los dedos para *Fix fingers*. |
| `GET /work/<id>/<archivo>` | Solo `animated.glb`, `front.png`, `hand.png`, `hand_front.png`. |
| `GET /demo/<slug>/thumb.webp` | Miniatura de un personaje de la demo. |

Un resultado de Animate que necesita al usuario devuelve `needs_markers: true` con la imagen frontal, los 15
marcadores y los avisos de `rigmarkers.check`; la interfaz abre el editor.

## Búsqueda

1. **Brief de estilo** (`pipeline.analyze_style`): Claude lee la descripción y las referencias y devuelve
   nombre y resumen del estilo, rasgos que comprobar, qué evitar, 8–12 consultas de 1–4 palabras, qué fuentes
   encajan y si se buscan personajes. Las consultas nunca llevan nombres de juegos, franquicias o personajes
   (solo devolverían fan art).
2. **Búsqueda** (`sources.py`): cada consulta en cada fuente elegida, en paralelo. Cada resultado se queda
   solo si su propia licencia es una de las permitidas **y** de las elegidas por el usuario (no se confía en
   el filtro de la consulta); un resultado de Poly Pizza sin texto de licencia se descarta.
3. **Lista corta** (`pipeline.shortlist`): dentro de cada fuente por coincidencias de consulta y
   popularidad, intercalando fuentes para que una biblioteca grande no tape a las demás.
4. **Puntuación** (`pipeline.score_candidates`): las miniaturas (512 px) van a Claude junto a las referencias
   (reducidas al mismo tamaño), en lotes de 12 que se lanzan a la vez; un lote que falla se reintenta una vez.
   Cada modelo recibe puntuación 0–10, motivo, `ip_risk` (posible fan art), `riggable` y `rig_kind`. Es
   *animable* si la búsqueda es de personajes, es un humanoide único según ambas comprobaciones y su fuente
   permite descargar el archivo (Sketchfab, Poly Pizza).
5. **Score more**: la búsqueda guarda en memoria (últimas 10) toda su lista; `more` puntúa los siguientes con
   miniatura sin repetir brief ni búsqueda. `remaining` cuenta solo los que todavía se pueden puntuar.
6. **Good/Bad** (`pipeline.judge`): guarda en `judgments/<pool_id>.json` el veredicto, el brief y las
   referencias, para medir después cuánto coincide la puntuación con el criterio del usuario.

## Animación

Todo en Blender sin interfaz (`blender -b --factory-startup -P <script> -- …`), sin servicios de terceros.

1. **Modelo con rig propio.** Si el glTF descargado ya trae un esqueleto con pesos, se conserva con sus
   animaciones y `clips.py --keep-own` solo añade los clips que le faltan. Si no se puede usar, se riggea desde
   cero.
2. **Preparar** (`blender/prepare.py`): quita rigs y mallas ocultas, une vértices duplicados, conserva
   texturas, escala a 1,8 m con los pies en el suelo y gira el ancho de los brazos hacia la cámara. Renderiza
   las cuatro vistas y Claude (`modelcheck.check_orientation`) dice dónde está la cabeza, qué vista es el
   frente y si es un humanoide único; si no ve cara, decide la punta de los pies.
3. **Articulaciones** (`rigmarkers.py`): Claude coloca 15 puntos en la vista frontal (barbilla, base del
   cuello, hombros, codos, muñecas, caderas, rodillas, tobillos, ingle) y, si sostiene algo, una caja
   alrededor. Una pasada geométrica los hace simétricos y los centra en cada miembro. Si Claude no puede, se
   abre el editor con posiciones aproximadas (nunca se riggea sobre articulaciones inventadas).
   `blender/fit_joints.py` calcula la profundidad de cada una: el centro del trozo de malla que cruza una
   línea de delante a atrás, en la misma pieza que la articulación anterior.
4. **Dedos** (`animate.finger_plan`): `blender/hand_view.py` renderiza dos primeros planos de la mano
   izquierda (dorso, y desde el lado del pulgar); Claude marca raíz, dos articulaciones y punta de cada dedo
   y del pulgar; las marcas se comprueban (pliegues, zigzags, cruces) y, si fallan, Claude revisa su propia
   respuesta dibujada. Una mano sin dedos separados (manopla) no lleva huesos de dedos. Se guarda en
   `fingers.json`.
5. **Rig** (`blender/rig_blender.py`): ajusta el metarig *Basic Human* de Rigify a las articulaciones (como
   esqueleto de juego: sin control rig, porque los clips están programados), con rolls coherentes; con
   `--finger-points` añade 3 huesos por dedo (`thumb.01–03.L`, `f_index.01–03.L`…, la mano derecha en
   espejo) en el centro del dedo a lo largo del rayo de cada vista. Si entre dedos vecinos no hay hueco (la
   malla es un bloque y los dedos solo están tallados o pintados: una manopla), no se añaden (`"fused"`):
   las vistas de cerca pueden confundir surcos y textura con dedos. Pesos automáticos de Blender; si el
   solver de calor deja vértices sin peso, pesa una copia remallada en vóxeles y transfiere los pesos; lo
   que quede va al hueso más cercano. Si falla con dedos, se repite sin ellos.
6. **Clips** (`blender/clips.py --library assets/animations/UAL1_Standard.glb`): retargetea la Universal
   Animation Library (CC0): brazos y piernas copian dirección y giro del hueso de la biblioteca (corrigiendo
   T-pose/A-pose), tronco y cabeza copian el cambio respecto al reposo, las piernas usan IK para que los pies
   pisen donde pisan los de la biblioteca, y las caderas se escalan por la longitud de pierna. Antes:
   `clean_weights.py` quita los pesos que las manos roban a cinturones y caderas en A-pose, ata un objeto
   sostenido a su mano y sella costuras; los dedos solo se animan si sus huesos están dentro de la malla
   (≥ 90 %). *Wave* es procedural: `arm_room.py` comprueba que el brazo no atraviese cabeza ni cuerpo y lo
   abre hasta que no lo haga. La tabla de clips es `assets/animations/clips.json` (41 clips: 40 de la
   biblioteca y *wave*).
7. **Fix rig / Turn 180° / Fix fingers / Animations…**: rehacen solo los pasos necesarios con lo que el
   usuario corrige, sin llamar a Claude.
8. **Caché de rigs**: `work/blender_rigs.json` recuerda el último rig bueno de cada modelo; animarlo otra vez
   copia el rig y solo ejecuta el paso 6. `RIG_VERSION` en `animate.py` invalida los rigs antiguos cuando
   cambian los scripts. *Place joint markers myself* se salta la caché.

A mano:

```bash
B=/Applications/Blender.app/Contents/MacOS/Blender
$B -b --factory-startup -P blender/rig_blender.py -- character.fbx rig_markers_1.json skinned.glb --finger-points finger_points.json
$B -b --factory-startup -P blender/clips.py -- skinned.glb animated.glb --clips idle,walk,run,jump \
   --library assets/animations/UAL1_Standard.glb
```

## Modo demo por dentro

`demo.py` se activa con `STYLEMATCH_DEMO=1` (o `--demo`, que el servidor convierte en esa variable antes de
importar nada).

- `demo/search.json`: `{recorded, request, summary}`; `summary` es exactamente lo que devolvió
  `pipeline.run` en una búsqueda real, más los personajes de la demo que la búsqueda no puntuó (puntuados
  aparte contra el mismo brief, con `added_for_demo: true`). `demo.search` lo devuelve filtrado por las
  licencias y fuentes marcadas, cambia las miniaturas de los personajes incluidos por las locales, marca
  `demo_character` y lo registra en `pipeline.POOLS` para que Good/Bad funcione.
- `demo/characters/<slug>/`: `model.glb` (el archivo original, sin cambios), `thumb.webp` y
  `character.json` con el candidato, la licencia, el giro (`extra_yaw`, `roll`), los 15 marcadores
  (`markers_px`), el objeto sostenido (`held_px`) y las marcas de los dedos (`fingers.px`, `kind`).
- `animate.run` en demo: copia el `.glb`, ejecuta `prepare.py` con el giro grabado, usa los marcadores
  grabados y, para los dedos, vuelve a renderizar la mano en Blender y convierte los píxeles grabados a 3D.
  No hay ninguna llamada a Claude ni descargas (se comprobó arrancando con una `ANTHROPIC_API_KEY` inválida
  y `STYLEMATCH_BACKEND=api`).
- Para regenerar los datos: `scripts/record_demo.py search …` (con un servidor real en marcha) y, tras
  animar un personaje CC0 o CC BY en modo real, `scripts/record_demo.py character <work_id> <slug>`.
  Con `--dest <carpeta>` se guarda fuera del repositorio, para `STYLEMATCH_DEMO_EXTRA`; es la única opción
  si la licencia no permite redistribuir el modelo. `--no-fingers` graba las manos como manoplas.

## Política de licencias

| Incluida | Por qué |
|---|---|
| CC0 | Sin condiciones. |
| CC BY | Uso comercial y cambios permitidos. **Hay que acreditar al autor** (el CSV trae la línea de crédito). |
| Sketchfab Free Standard | Uso comercial y obras derivadas permitidos. |

| Excluida | Por qué |
|---|---|
| CC BY-SA | Obligaría a publicar el asset modificado con la misma licencia. |
| CC BY-ND | No permite obras derivadas (optimizar o retexturizar es modificar). |
| Cualquier NC | Solo uso no comercial. |
| Standard / Editorial | De pago, o solo uso editorial. |

`sources.classify_license` rechaza NC, SA y ND se escriban como se escriban ("NC", "Non-Commercial",
"Share Alike", "No Derivative Works"). La marca de riesgo de IP ayuda con el fan art, pero hay que revisar la
página de cada modelo antes de usarlo. Las condiciones de la API de Poly Haven piden un crédito visible
"Powered by Poly Haven" donde se muestren sus resultados; la página lo incluye.

## Archivos que no se suben

`.gitignore` ya los excluye: `.env` (claves), `work/` (modelos descargados y resultados), `.cache/`,
`favourites.json`, `judgments/`, `.venv/`, `tests/fixtures/` y `tests/out/`.

## Archivos

| Ruta | Qué hace |
|---|---|
| `server.py` | Servidor HTTP local (solo 127.0.0.1), trabajos en hilos, carga de `.env`, `--demo` |
| `index.html` | Interfaz: búsqueda, resultados, favoritos, diálogo Animate, visor three.js, editores de marcadores y dedos |
| `pipeline.py` | Backends de Claude, brief, búsqueda, lista corta, puntuación, Score more, Good/Bad |
| `sources.py` | Adaptadores de Sketchfab, Poly Pizza y Poly Haven, política de licencias, `DATA_DIR` |
| `assets.py` | Descargas (con extracción segura de zip) y llamadas a Blender |
| `animate.py` | Flujo de Animate, caché de rigs, Fix rig, Fix fingers, Animations…, demo |
| `modelcheck.py` | Orientación y comprobación de humanoide sobre las cuatro vistas |
| `rigmarkers.py` | Marcadores de articulaciones y de dedos (Claude + geometría), comprobaciones |
| `favourites.py` | Favoritos en `favourites.json` |
| `demo.py`, `demo/` | Modo demo y sus datos; créditos en `demo/CREDITS.md` |
| `blender/prepare.py` | Limpieza, escala, orientación y renders |
| `blender/fit_joints.py` | Marcadores → articulaciones 3D |
| `blender/rig_blender.py` | Esqueleto Rigify, dedos y pesos |
| `blender/hand_view.py` | Primeros planos de la mano para marcar los dedos |
| `blender/clips.py`, `clean_weights.py`, `arm_room.py` | Retargeting, limpieza de pesos y espacio del brazo |
| `assets/animations/` | Universal Animation Library (CC0) y `clips.json` |
| `scripts/record_demo.py`, `scripts/take_screenshots.py`, `scripts/record_video.py` | Datos de la demo, capturas de `docs/img` y vídeo de demostración |
| `run.sh` | Crea `.venv`, instala dependencias y arranca el servidor |
