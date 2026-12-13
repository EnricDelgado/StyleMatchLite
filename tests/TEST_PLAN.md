# Plan de pruebas de StyleMatch Lite

Versión 1 (ronda 1, 13-12-2026). Autor: agente QA. Se actualiza al cerrar cada ronda.

## 1. Objeto

StyleMatch Lite es una web local (Python `server.py` + una sola página `index.html`) que:

1. convierte una descripción de estilo y/o imágenes de referencia en un *brief* con Claude;
2. busca en Sketchfab, Poly Pizza y Poly Haven modelos 3D gratuitos con licencia comercial;
3. pide a Claude que puntúe de 0 a 10 cómo encaja cada miniatura con el estilo y que señale posibles fan arts de propiedad intelectual ajena (IP);
4. deja guardar favoritos y exportar a CSV la selección con sus créditos;
5. riggea y anima personajes humanoides con Blender + Rigify y una biblioteca de animaciones CC0;
6. tiene un **modo demo** (búsquedas grabadas y personajes CC0 incluidos, sin claves ni Claude).

La promesa central es legal: **lo que la herramienta muestra se puede usar en un juego comercial**. Un fallo ahí (una licencia NC que se cuela, un crédito que falta, un fan art sin marcar) se paga más caro que cualquier fallo funcional, y eso guía la priorización.

## 2. Funcionalidades y prioridad

Riesgo = impacto × probabilidad, con valores de 1 a 3. P1 se prueba a fondo en varios niveles, P2 con unitarios e integración y P3 con casos representativos.

| # | Funcionalidad | Impacto | Prob. | Riesgo | Prioridad | Por qué | Niveles |
|---|---|---|---|---|---|---|---|
| F1 | Filtrado de licencias (`sources.classify_license`, mapa de Sketchfab, adaptadores) | 3 | 3 | 9 | **P1** | Es la promesa legal. El texto libre de licencias (Poly Pizza) tiene muchas variantes, así que la probabilidad de error es alta. | unit, integration, ui (filtros) |
| F2 | Señalado de IP / fan art (`ip_risk`, orden, “Hide IP-risk”) | 3 | 2 | 6 | **P1** | Un fan art con licencia CC BY sigue sin poder publicarse. Depende de Claude y de cómo se ordena y oculta. | unit, integration, ui |
| F3 | Parseo de las respuestas de Claude (API y CLI) y puntuación (lotes, reintento, límites 0-10) | 3 | 2 | 6 | **P1** | Una respuesta mal parseada deja la búsqueda vacía o con datos falsos. Es la parte no determinista, que aislamos con un Claude falso. | unit, integration |
| F4 | Créditos y export CSV (`credit_line`, `attribution_required`, `exportCSV`) | 3 | 2 | 6 | **P1** | Sin crédito, CC BY no se cumple. El CSV es lo que el equipo se lleva fuera de la herramienta. | unit, ui |
| F5 | Pipeline de búsqueda completo (`pipeline.run`, `more`, `judge`) | 2 | 2 | 4 | P2 | Une F1-F3: fuentes que fallan, fuentes sin clave, miniaturas que faltan y búsquedas que caducan. | integration |
| F6 | Endpoints HTTP (`/api/*`, validación de entrada, 400/404/413) | 2 | 2 | 4 | P2 | Es la frontera con el navegador: JSON inválido, tipos erróneos, rutas fuera de `work/`. | integration (ronda 2) |
| F7 | Estado de trabajos (`start_job`, sondeo `/api/jobs/<id>`) | 2 | 1 | 2 | P2 | Todo lo largo va por trabajos. Un trabajo que no pasa a `error` deja la página colgada. | unit, integration |
| F8 | Favoritos (`favourites.json`) | 2 | 2 | 4 | P2 | Son datos del usuario que persisten entre reinicios: corrupción, concurrencia y campos que se pierden. | unit, integration, ui |
| F9 | Modo demo (`--demo` / `STYLEMATCH_DEMO`) | 2 | 2 | 4 | P2 | Es la base de las pruebas de UI y de la demostración. No debe llamar a Claude ni a las APIs. | integration, ui (ronda 2) |
| F10 | Rig y animación con Blender (marcadores, orientación, caché de rig, clips) | 2 | 2 | 4 | P3 | Su lógica pura se prueba en unitarios. Blender solo con personajes CC0 de la demo. | unit, blender (ronda 2) |
| F11 | UI: búsqueda, filtros, pestañas, diálogo Animate, indicador de demo | 2 | 2 | 4 | P2 | Es lo que ve el usuario. Los filtros y el export solo existen en JavaScript. | ui (ronda 2) |
| F12 | Fuentes externas reales (contrato de las APIs) | 2 | 1 | 2 | P3 | Las APIs pueden cambiar de formato. Un único test `live`, ejecutado a mano. | live |

## 3. Niveles y entorno

| Nivel | Marker | Carpeta | Qué usa | Por defecto |
|---|---|---|---|---|
| Unitario | `unit` | `tests/unit` | Un módulo, Claude y HTTP falsos, directorios temporales | Sí |
| Integración | `integration` | `tests/integration` | Varios módulos juntos (`pipeline.run`) y, en la ronda 2, el servidor HTTP real en el puerto 8780 | Sí |
| Interfaz | `ui` | `tests/ui` | Chromium headless (Playwright) contra el servidor en modo demo, con capturas | Sí (ronda 2) |
| Blender | `blender` | `tests/blender` | Blender headless con los personajes CC0 de la demo | No: `--blender` |
| Live | `live` | cualquiera | Claude y APIs reales; consume créditos | No: `--live` |

El marker de nivel se asigna por carpeta en `conftest.py`. `blender` y `live` se saltan sin su opción, y también con ella si falta Blender o faltan credenciales.

**Dobles de prueba** (clases en `tests/qa_support.py`, fixtures en `tests/conftest.py`, datos en `tests/data/`):

- `fake_claude` sustituye a `pipeline.claude_json` y responde según el esquema JSON pedido: un *brief* grabado (`data/claude/brief_*.json`) o puntuaciones por reglas sobre el nombre del candidato (`data/claude/score_rules.json`). Registra cada llamada y puede simular fallos (`fail_next`).
- `fake_http` sustituye a `sources.get_json` (respuestas grabadas de las tres APIs en `data/http/`, con licencias prohibidas mezcladas a propósito) y a `pipeline._fetch` (miniaturas PNG generadas, o rotas a demanda).
- Redes de seguridad *autouse* en todos los tests no `live`: sockets solo a localhost, cliente de Anthropic y CLI `claude` bloqueados, `favourites.json`, `judgments/`, `.cache/` y `work/` redirigidos a `tmp_path`, y variables de credenciales borradas.

**Entorno instalable:** `scripts/setup_tests.sh` crea o reutiliza `.venv`, instala `requirements-dev.txt` (que incluye `requirements.txt`) y el Chromium de Playwright. `pytest.ini` fija markers estrictos y `xfail_strict` (un bug arreglado que sigue marcado como xfail hace fallar la suite para que se quite la marca), además de `timeout`.

## 4. Diseño de casos (técnicas)

- **Particiones de equivalencia y valores límite**: licencias (permitidas, prohibidas, palabras partidas, vacías), puntuaciones (−3, 0, 10, 15), límite de caras, tamaño de lote (30 = 12+12+6), favoritos (`MAX`) y estilo truncado a 120.
- **Tablas de decisión**: orientación (cara visible, pista de los pies fuerte o débil, `unclear`) y candidatos animables (personaje, riggable, humanoide, fuente descargable).
- **Fallos inyectados**: lote de Claude que falla una vez o dos, fuente que lanza excepción, HTTP 429/503/401, miniatura rota, CLI sin evento `result`, rechazo de Claude o respuesta cortada por `max_tokens`.
- **Seguridad**: zip-slip al descomprimir descargas y, en la ronda 2, rutas `/work/` y `/demo/` con `..`, cuerpo de más de 60 MB y JSON que no es un objeto.
- **Concurrencia**: 40 favoritos añadidos en paralelo.

## 5. Fuera de alcance

- La calidad estética de las puntuaciones de Claude (es subjetiva; la herramienta original tenía una evaluación manual aparte).
- El contrato exacto de las APIs externas, fuera de los tests `live` (`tests/live/`, a mano).
- La calidad visual del rig (pesos, deformaciones) más allá de las comprobaciones automáticas de Blender: sin NaN, todos los clips presentes, la malla dentro de límites.
- Rendimiento y carga: es una herramienta local de un solo usuario.
- Navegadores distintos de Chromium y pantallas móviles.
- Los tests de regresión del original sobre personajes de terceros (`replay.py`): esos modelos no se pueden redistribuir y dependían de un motor que se ha retirado. Se sustituyen por los tests `blender` sobre los personajes CC0 de la demo.

## 6. Criterios de salida

- Unit + integration + ui en verde. Los bugs abiertos van marcados como `xfail(strict)` con su id del tablero (`@pytest.mark.bug("BUG-xx")`).
- Cobertura de líneas de los módulos de la app (sin `blender/`, que se ejecuta dentro de Blender) ≥ 70 %; ≥ 90 % en `sources.py` y `favourites.py`.
- La confidencialidad se comprueba con grep, con 0 resultados.
- Evidencias de cada ejecución relevante en `entregas/actividad2/evidencias/` (salida de pytest, JUnit XML, cobertura en txt y html, capturas o trazas).

## 7. Trazabilidad

| Funcionalidad | Prioridad | Archivos de test | Ronda |
|---|---|---|---|
| F1 Licencias | P1 | `unit/test_licenses.py`, `unit/test_sources.py`, `integration/test_search_flow.py`, `integration/test_http_api.py` (filtro de la petición), `ui/test_demo_ui.py` (licencias del formulario) | 1-2 |
| F2 IP / fan art | P1 | `unit/test_scoring.py`, `integration/test_search_flow.py`, `ui/test_demo_ui.py::test_min_score_and_ip_filters` | 1-2 |
| F3 Claude | P1 | `unit/test_claude_parsing.py`, `unit/test_scoring.py`, `live/test_live_contract.py::test_claude_brief_contract` | 1-2 |
| F4 Créditos y CSV | P1 | `unit/test_licenses.py`, `unit/test_sources.py`, `unit/test_favourites.py`, `ui/test_demo_ui.py` (export, comillas, BUG-06) | 1-2 |
| F5 Pipeline | P2 | `integration/test_search_flow.py` | 1 |
| F6 Endpoints HTTP | P2 | `integration/test_http_api.py` (400/404/413, tipos erróneos, rutas con `..`, claves que no se filtran) | 2 |
| F7 Trabajos | P2 | `unit/test_jobs.py`, `integration/test_http_api.py` | 1-2 |
| F8 Favoritos | P2 | `unit/test_favourites.py`, `integration/test_http_api.py`, `ui/test_demo_ui.py` | 1-2 |
| F9 Modo demo | P2 | `integration/test_http_api.py` (config, 37 resultados, sin Claude ni red, Animate solo con los personajes incluidos, `server.py --demo` como proceso) | 2 |
| F10 Rig (lógica) | P3 | `unit/test_rig_markers.py`, `unit/test_animate_logic.py` | 1 |
| F10 Rig (Blender) | P3 | `blender/test_demo_characters.py`: GLB con los clips pedidos, esqueleto Rigify, dedos solo en el personaje que los tiene, sin NaN, pies en el suelo, articulaciones dentro de la malla, reutilización del rig, Animations…, Fix rig y Fix fingers por HTTP | 2 |
| F11 UI | P2 | `ui/test_demo_ui.py`: indicador DEMO, validación del formulario, filtros de puntuación, IP, fuente y licencia, favoritos, export, diálogo Animate, Animate desactivado fuera de la demo, sin llamadas externas, visor 3D (`--blender`) | 2 |
| F12 Fuentes reales | P3 | `live/test_live_contract.py` (Sketchfab, Poly Haven, Poly Pizza con clave, Claude) | 2 |

## 8. Bugs encontrados (resumen; el detalle está en el tablero)

Ciclo de cada bug: el test lo descubre en rojo, se diagnostica y se publica en el tablero como «BUG para DEV», el test queda `xfail(strict)` y, cuando DEV lo arregla, `xfail_strict` hace fallar la suite (XPASS) para obligar a quitar la marca y verificar el cierre.

| Id | Severidad | Resumen | Test | Estado |
|---|---|---|---|---|
| BUG-01 | Alta | Licencias con las palabras partidas (“Share Alike”, “Non-Commercial”, “No Derivatives”) se clasifican como CC BY | `unit/test_licenses.py::test_forbidden_licences_with_split_words_are_rejected` | **Cerrado** (verificado en `2026-12-13_1055_r2_1_bugs_cerrados`) |
| BUG-02 | Media | Los resultados no se comprueban contra las licencias que eligió el usuario; Poly Pizza sin texto de licencia confía en el filtro de la consulta | `unit/test_licenses.py::test_results_respect_the_licences_the_user_picked` | **Cerrado** (ídem) |
| BUG-03 | Media | La comprobación de zip-slip compara prefijos de cadena (`out` frente a `out-evil`) | `unit/test_animate_logic.py::test_zip_paths_into_a_sibling_folder_with_the_same_prefix_are_refused` | **Cerrado** (ídem) |
| BUG-04 | Baja | `remaining` contaba modelos sin miniatura, así que «Score more» se ofrecía sin nada que puntuar | `integration/test_search_flow.py::test_remaining_only_counts_models_that_can_still_be_scored`, `::test_score_more_is_offered_exactly_as_many_times_as_it_can_work` | **Cerrado** (ídem) |
| BUG-05 | Media | Un cuerpo POST con tipos erróneos (`"sources": 5`, lista en vez de objeto…) o un `Content-Length` no numérico cierra la conexión sin respuesta en vez de devolver 400 | `integration/test_http_api.py`: `test_wrongly_typed_input_gets_a_400_not_a_dropped_connection`, `test_invalid_content_length_gets_a_400`, `test_a_body_that_is_not_utf8_gets_a_400`, `test_other_routes_answer_400_to_wrongly_typed_fields` | **Cerrado** (DEV a189bfb; verificado en `r3_final_*`). Al cierre se añadieron casos para lo que DEV amplió: Content-Length negativo, `licenses`, `sources` o `images` que no son lista, `{"candidate": 5}` en `/api/animate` y cuerpo no UTF-8 |
| BUG-06 | Media (seguridad) | El export CSV no neutraliza celdas que empiezan por `= + - @` (CSV injection con nombres de modelos de terceros) | `ui/test_demo_ui.py::test_csv_neutralises_formula_cells`, `::test_csv_leaves_ordinary_cells_alone` | **Cerrado** (DEV a189bfb; verificado en `r3_final_*`). Al cierre se añadieron casos con prefijo tabulador y CR, y otro que comprueba que las celdas normales no cambian |

## 9. Resultados de la ronda 2

| Ejecución (evidencia) | Pasan | Saltados | xfail | Fallos | Cobertura (líneas + ramas) |
|---|---|---|---|---|---|
| Final con `--blender` (`2026-12-13_1125_r3_final_con_blender`) | **374** | 4 (live) | 0 | 0 | **85,2 %** |
| Final por defecto: unit + integration + ui (`2026-12-13_1127_r3_final_por_defecto`) | 358 | 20 (16 blender, 4 live) | 0 | 0 | 73,6 % |
| Antes del cierre de BUG-05/06 (`2026-12-13_1117_r2_final_con_blender`) | 349 | 4 | 8 | 0 | 85,0 % |
| Live, una sola vez (`2026-12-13_1111_r2_4_live_fuentes_unica`) | 2 (Sketchfab, Poly Haven) | 1 (Poly Pizza sin clave) | – | 0 | – |

Por nivel, con `--blender`:

| Nivel | Pasan | Saltados |
|---|---|---|
| unit | 214 | 0 |
| integration | 116 | 0 |
| ui | 29 (uno es el del visor 3D, que necesita Blender) | 0 |
| blender | 15 | 0 |
| live | 0 | 4 |

No queda ningún bug abierto: los seis encontrados (BUG-01 a BUG-06) están cerrados y verificados.

Cobertura por módulo con `--blender`: sources 98,3 %, pipeline 96,5 %, favourites 100 %, modelcheck 100 %, demo 93,0 %, server 86,9 %, rigmarkers 80,6 %, animate 70,5 % y assets 64,8 %. Se cumplen los criterios de salida (≥ 70 % en total y ≥ 90 % en sources y favourites).

Los huecos que quedan son a propósito:

- `assets.py` y parte de `animate.py`: la descarga y la conversión de modelos reales de Sketchfab o Poly Pizza, que necesitan red y modelos de terceros.
- `server.py`: el arranque desde la línea de comandos, que se ejecuta en subproceso y queda fuera de la medición.
