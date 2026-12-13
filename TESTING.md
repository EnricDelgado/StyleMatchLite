# Pruebas de StyleMatch Lite

Cómo instalar el entorno de pruebas, ejecutar cada nivel y dónde quedan las evidencias. El porqué de cada prueba (prioridades, riesgos, técnicas, trazabilidad y bugs) está en [tests/TEST_PLAN.md](tests/TEST_PLAN.md).

## Requisitos

- Python 3.12 o posterior (probado con 3.14).
- macOS o Linux. En Linux, Playwright instala con `--with-deps` las librerías de sistema de Chromium.
- Opcional: **Blender 5.x**, solo para los tests `blender`. Se busca en `/Applications/Blender.app/Contents/MacOS/Blender` o en la variable `BLENDER_BIN`.
- No hacen falta claves de API ni conexión a Internet: los tests no `live` bloquean la red y usan dobles de prueba.

## Instalación

```bash
scripts/setup_tests.sh            # crea o reutiliza .venv, instala requirements-dev.txt y el Chromium de Playwright
scripts/setup_tests.sh --check    # lo mismo y además ejecuta la suite por defecto
```

`requirements-dev.txt` incluye `requirements.txt` (la app) más pytest, pytest-cov, pytest-timeout y pytest-playwright.

## Ejecutar

| Qué | Comando | Tiempo aprox. |
|---|---|---|
| Suite por defecto: unit + integration + ui | `.venv/bin/python -m pytest` | 1 min |
| Solo un nivel | `.venv/bin/python -m pytest -m unit` (o `integration`, `ui`) | 2-60 s |
| Con Blender (personajes de la demo) | `.venv/bin/python -m pytest --blender` | +30 s |
| Solo Blender | `.venv/bin/python -m pytest --blender -m blender` | 30 s |
| Contrato de las APIs reales | `.venv/bin/python -m pytest --live -m live` | segundos, **gasta peticiones reales** |
| Con cobertura | añadir `--cov` (la configuración está en `tests/.coveragerc`) | |
| UI viendo el navegador | `.venv/bin/python -m pytest -m ui --headed --slowmo 300` | |

Sin `--blender` o `--live`, esos tests salen como *skipped* con el motivo. Con `--blender` pero sin Blender instalado, también se saltan y lo indican.

Los tests `live` son la única excepción al aislamiento: usan las claves del entorno (`POLYPIZZA_API_KEY`, `ANTHROPIC_API_KEY` o la CLI `claude`) y se saltan individualmente si falta alguna. Están pensados para ejecutarse a mano y una sola vez, cuando se sospecha que una API ha cambiado de formato.

### Guardar la evidencia de una ejecución

```bash
scripts/run_tests.sh <etiqueta> [argumentos de pytest]
scripts/run_tests.sh final --cov --blender
```

En `entregas/actividad2/evidencias/` deja `<fecha_hora>_<etiqueta>_pytest.txt` (salida completa con `-rA`), `_junit.xml` y, con `--cov`, `_cobertura.txt` y `_cobertura_html/`. Las rutas personales se anonimizan. Las capturas de la UI se guardan siempre en `entregas/actividad2/evidencias/capturas_ui/`.

## Estructura

```
pytest.ini                 markers estrictos, xfail_strict, timeout de 120 s
requirements-dev.txt
scripts/setup_tests.sh     instalación del entorno
scripts/run_tests.sh       ejecución con evidencias fechadas
tests/
  TEST_PLAN.md             plan de pruebas
  conftest.py              opciones --blender/--live, marker por carpeta, aislamiento autouse, fixtures
  qa_support.py            dobles de prueba y utilidades compartidas (Claude y HTTP falsos, cliente de la API, servidor en subproceso)
  .coveragerc
  data/                    respuestas grabadas: Claude (brief, reglas de puntuación, stream de la CLI) y las tres APIs de modelos
  unit/                    un módulo cada vez
  integration/             pipeline completo y servidor HTTP real en el puerto 8780
  ui/                      Playwright + Chromium contra `server.py --demo`
  blender/                 Blender headless con los personajes CC0 de la demo
  blender_scripts/         scripts que corren dentro de Blender para medir el GLB animado
  live/                    contrato de las APIs reales (solo con --live)
```

## Niveles y markers

El marker de nivel (`unit`, `integration`, `ui`, `blender`, `live`) se asigna por carpeta. Un test de otra carpeta puede añadir `blender`; por ejemplo, el test de UI que anima un personaje y lo reproduce en el visor 3D. Otros markers:

- `bug("BUG-xx")`: el test cubre un bug del tablero, abierto o cerrado.
- `allow_hosts("host")`: un test de UI que puede salir a ese host. Por defecto, la UI solo habla con el servidor local; las miniaturas externas se sustituyen por una imagen local y el resto se aborta y se registra.

## Aislamiento y dobles de prueba

En todos los tests salvo los `live`:

- **Red**: los sockets solo pueden conectar a `127.0.0.1`, `::1` o `localhost`. Cualquier otra conexión hace fallar el test.
- **Claude**: el cliente de Anthropic y la CLI `claude` están bloqueados. `fake_claude` responde según el esquema JSON pedido: un *brief* grabado o puntuaciones por reglas sobre el nombre del modelo, con fallos inyectables.
- **APIs de modelos**: `fake_http` sirve las respuestas grabadas de `tests/data/http/`, que mezclan a propósito licencias prohibidas, entradas sin id y modelos sin miniatura.
- **Datos**: `favourites.json`, `judgments/`, `.cache/`, `work/` y la caché de rigs se redirigen a `tmp_path`. Las variables de credenciales se borran.
- **Servidor**: `http_server` arranca `server.Handler` en un hilo en el puerto 8780 (`QA_PORT` para cambiarlo). La UI y dos tests de integración arrancan `server.py --demo` como subproceso con `PORT` y `STYLEMATCH_DATA_DIR`.

## Bugs y xfail

Cuando un test destapa un bug de la app:

1. No se toca el código de la app.
2. Se publica en `.coord/BOARD.md` como «BUG para DEV», con los pasos para reproducirlo.
3. El test queda marcado `xfail(strict=True)` con el motivo y `@pytest.mark.bug("BUG-xx")`.

Como `xfail_strict` está activo, cuando DEV arregla el bug el test pasa (XPASS) y la suite falla hasta que se quita la marca. Así cada cierre queda verificado. Los bugs (todos cerrados al final de la ronda 2) están en la sección 8 de `tests/TEST_PLAN.md`.

## Integración continua

`.github/workflows/tests.yml` ejecuta la suite por defecto (unit + integration + ui con cobertura) en Ubuntu con Python 3.12 y 3.14, en cada push y pull request. Guarda como artefactos el JUnit XML, la cobertura (HTML y XML), las trazas de Playwright de los tests fallidos y las capturas. Blender no está en el runner y los tests `live` necesitan `--live`, así que ambos se saltan solos.
