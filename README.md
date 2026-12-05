# Reactor Studio // Flight Deck

Sala de rodaje local para **vídeo generativo en tiempo real** sobre [Reactor](https://www.reactor.inc/), con dirección creativa asistida por la **Meta Model API**.

Es el sucesor de [LTX Estudio](https://github.com/frenrey3/ltx-estudio): mismo concepto de *Mission Control* cinematográfico, pero el motor deja de ser una API de trabajos asíncronos y pasa a ser una **sesión viva** con la que se rueda en tiempo real.

---

## Por qué esto no es "LTX Estudio con otro nombre"

LTX (`api.ltx.io/v2`) es un trabajo asíncrono: envías, sondeas cada 5 s, descargas un MP4. Reactor es una **sesión WebRTC**: te conectas, la sesión llega a `READY`, mandas comandos y recibes tracks de vídeo y audio en vivo.

Ese cambio arrastra tres consecuencias de diseño:

1. **Se factura por segundo de pared desde `READY`**, incluidos los segundos ociosos. No hay precio por clip.
2. **Un corte de red NO detiene el contador.** Solo lo detiene `disconnect()` del creador de la sesión, o un `DELETE /sessions/{id}` autorizado.
3. El vídeo existe **mientras se genera**, así que puedes verlo antes de tener un archivo.

Por eso el estudio lleva un **perro guardián** que termina la sesión si se supera el techo de gasto o si el navegador deja de latir.

---

## Arquitectura híbrida

```
┌──────────────────────────┐         ┌────────────────────────────┐
│  Navegador (React+Vite)  │         │  Backend (Python stdlib    │
│                          │         │  + reactor-sdk)            │
│  · crea la sesión        │         │                            │
│  · envía los comandos    │  HTTP   │  · mintea JWT acotados     │
│  · muestra vídeo en vivo │◄───────►│  · se ADJUNTA a la sesión  │
│    por WebRTC            │   SSE   │  · mide el coste en vivo   │
│  · late cada 5 s         │         │  · materializa los MP4     │
└────────────┬─────────────┘         │  · termina la sesión si    │
             │                       │    hace falta              │
             │ WebRTC                └─────────────┬──────────────┘
             ▼                                     ▼
      ┌─────────────────────────────────────────────────┐
      │        UNA sesión Reactor · UNA GPU · UN        │
      │              contador de facturación            │
      └─────────────────────────────────────────────────┘
```

Ambos clientes comparten el mismo `session_id` y reciben cada uno su propio stream. **Una sesión, un contador**: la segunda conexión no factura doble. Verificado con `tools/reactor_dual_probe.py`.

| Capa | Tecnología |
|---|---|
| Front-end | React 19 + TypeScript + Vite, `@reactor-team/js-sdk` |
| Backend | Python ≥ 3.10, arquitectura limpia por capas, stdlib + `reactor-sdk` |
| Transporte | WebRTC (vídeo en vivo), HTTP/1.1 + SSE (control y telemetría), HTTP Range (MP4) |

---

## Rack de motores

| | `reactor/longlive-v2` | `reactor/fast-h3-omni` |
|---|---|---|
| Rol | blocking y previsualización | toma final |
| Comandos | `set_shot`, `scene_cut`, `schedule_shot`, `schedule_scene_cut`, `set_seed`, `start`, `pause`, `resume`, `reset` | `enqueue`, `play`, `pop`, `move`, `stop`, `reset`, `get_queue`, `get_state`, `set_autoplay`, `set_canvas`, `set_clip_seconds`, `set_flush_on_clip_end`, `set_seed` |
| Salida | `main_video` — **sin audio** | `main_video` + `main_audio` |
| Referencias | ✗ solo texto | ✓ hasta 9 imágenes + 3 audios (2–15 s) + keyframes de primer/último frame |
| Resolución | 1280×704 fija (no expone `set_canvas`) | 1344×768 · 768×768 · 768×1344 · 1024×768 |
| Duración | ventana de stream, redondeada a chunks de 29 frames (~1,208 s) | enum cerrado: **5.875 · 8 · 10.125 · 12.25 · 14.375 s** |
| Continuidad | corte blando (conserva memoria) o duro (`scene_cut`, la borra) | `continue_from_clip_id` con modo `latent` o `frame` |
| Tarifa | 17 créditos/s = **$0.0017/s** | 250 créditos/s = **$0.0250/s** |

Las tarifas se refrescan en cada arranque desde `https://api.reactor.inc/pricing`; las de la tabla son el respaldo local si no hay red.

### Dos detalles que no están en la documentación comercial

- Un `start` de `longlive-v2` produce **siempre 48 chunks = 1392 frames = 58 s**. Las escenas se tallan *dentro* de ese run con `schedule_scene_cut {prompt, at_session_chunk}`, que permite **guionizar toda la secuencia por adelantado con cortes frame-accurate y sin carrera de red**. Al terminar, `generation_complete` bloquea la sesión hasta un `reset`.
- En `fast-h3-omni` las referencias se nombran **dentro del prompt**: `Picture 1`, `Picture 2`… para imágenes y `Audio 1`, `Audio 2`… para audios. El asistente de Meta ya está instruido para producir prompts con esa convención.

---

## Instalación

Requisitos: **Python ≥ 3.10** y, solo si vas a tocar el front-end, **Node ≥ 20**.

```cmd
git clone <tu-repo> reactor-studio
cd reactor-studio
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
.venv\Scripts\reactor-studio.exe
```

El front-end de producción (`web/dist`) **está versionado**, así que no hace falta npm para usar el estudio. Si vas a modificarlo:

```cmd
cd web
npm install
npm run dev      :: Vite en :5173 con proxy /api hacia :8766
npm run build    :: tsc --noEmit && vite build -> web/dist
```

## Configuración

Dos variables de entorno. **Nunca se escriben a disco ni se versionan.**

| Variable | Para qué |
|---|---|
| `REACTOR_API_KEY` | Clave `rk_…` de Reactor. Mintea tokens de sesión. |
| `MODEL_API_KEY` | Clave de la Meta Model API. Asistente creativo. |
| `META_MODEL` | Opcional. Por defecto `muse-spark-1.3`. |

En Windows se leen primero del entorno del proceso y, si no están, del registro de usuario `HKCU\Environment` — así puedes definirlas con `setx` una sola vez. El botón **«Recargar claves»** de la cabecera las vuelve a leer sin reiniciar.

```cmd
setx REACTOR_API_KEY "rk_tu_clave"
setx MODEL_API_KEY "tu_clave_meta"
```

## Arranque

```cmd
reactor-studio                       :: http://127.0.0.1:8766
reactor-studio --port 9000 --no-browser
reactor-studio --budget 3 --idle 45 --session-cap 300
```

| Bandera | Por defecto | Qué hace |
|---|---|---|
| `--budget` | `5.00` | Techo de gasto en USD **por sesión**. Al alcanzarlo el backend termina la sesión. |
| `--idle` | `30` | Segundos sin latido del navegador antes de terminar la sesión. |
| `--session-cap` | `600` | Tope duro de duración impuesto por Reactor en el propio token. |

---

## Guardarraíles de coste

Con un saldo limitado esto es lo más importante del proyecto.

1. **JWT acotado siempre.** Cada token se mintea con `models.match` (un solo modelo), `constraints.max_sessions: 1` y `constraints.max_session_duration_seconds`. Reactor rechaza cualquier sesión fuera de esos límites.
2. **Medidor en vivo.** `CostMeter` multiplica los segundos en `READY` por la tarifa del endpoint público y se muestra en la cabecera con barra de progreso.
3. **Aviso al 80 %** y **corte automático al 100 %** del techo.
4. **Perro guardián.** Hilo independiente que cada 2 s comprueba techo e inactividad. Si el navegador se cierra o se congela, termina la sesión con `DELETE /sessions/{id}` usando un token *bound*.
5. **Confirmación explícita** antes de cualquier acción que gaste: rodar, capturar o consultar a Meta.
6. **`disconnect()` garantizado** en `finally` en todas las sondas y en el apagado del servidor.

### Cuánto rinde tu saldo

Coste medido en las pruebas, con ~10 s de overhead de sesión:

| Operación | Coste real |
|---|---|
| Run completo de `longlive-v2` (58 s de vídeo) | ~$0.16 |
| Clip de 14.375 s en `fast-h3-omni` | ~$0.40–0.65 |
| Validar credenciales (`--token-only`) | $0.00 |
| Volcar el esquema de un modelo (`--schema-only`) | ~$0.02 |

Con **$150** de crédito: del orden de **900 runs de blocking** o **250–350 tomas finales**.

---

## Flujo de trabajo

1. **Importar guion** — `.txt`, `.md`, `.fountain` o `.srt`. Detecta cabecenas de escena, rangos temporales y párrafos, y puede volcar el contexto a la biblia.
2. **Dirigir** — consola con contador de caracteres en vivo y chips de Cámara / Óptica / Iluminación / Atmósfera que se insertan en el prompt.
3. **Asistir** — el cajón de Meta propone ideas, revisa continuidad y reescribe el prompt. Puedes adjuntar hasta 6 referencias visuales. **Nada se aplica sin confirmación**, y si la escena cambió desde la consulta el backend rechaza la aplicación.
4. **Referenciar** — bóveda con imágenes y audios; roles de primer/último frame por escena; extracción de fotogramas desde cualquier toma ya capturada.
5. **Conectar** — eliges motor en el rack y pulsas «Conectar sesión». El navegador crea la sesión, el backend se adjunta y arranca el medidor.
6. **Rodar** — «Rodar secuencia» ejecuta el plan completo: en `longlive-v2` programa todos los cortes por chunk; en `fast-h3-omni` encola escena a escena encadenando `continue_from_clip_id`.
7. **Materializar** — cada escena se captura a `outputs/` como MP4 en cuanto termina, y queda registrada como toma de esa escena.
8. **Revisar** — monitor con streaming por rangos, retícula de área segura, bucle y velocidad 0.5×–2×, o «Abrir en el sistema».

---

## Funciones

1. **Monitor cinematográfico** — vídeo en vivo por WebRTC durante el rodaje; MP4 por HTTP Range después. Retícula de tercios + área segura de acción (93 %) y títulos (80 %). Bucle y 0.5×–2×.
2. **Línea de tiempo NLE** — bloques proporcionales a la duración, reordenación por arrastre, timecode `HH:MM:SS:FF @24fps` y marca verde en los bloques con toma.
3. **Consola de dirección** — chips cinematográficos por categoría, contador de prompt en vivo, notas de dirección.
4. **Rack de parámetros** — motor, duración, resolución, semilla, tipo de corte, modo de continuidad y audio. Al cambiar de motor, el backend **reconcilia** todo lo que el nuevo motor no soporta y avisa de cada ajuste.
5. **Rodaje en vivo** — plan de rodaje con coste estimado antes de gastar, progreso por escena y por chunk, registro de comandos, y enlace en tiempo real (tipo de candidato ICE, RTT, jitter, pérdida, fps, bitrate).
6. **Cola de tomas** — estado, duración, resolución, segundos en `READY` y coste acumulado por toma. Reasignar a otra escena, abrir, extraer fotograma o borrar el MP4 conservando el registro.
7. **Asistente Meta + biblia de continuidad** — 7 tareas creativas, análisis separado del prompt propuesto, prompt editable antes de aplicar, y visión multimodal sobre las referencias.
8. **Importador de guiones** — cuatro formatos, vista previa antes de importar, destino configurable (escenas / biblia / ambas).
9. **Telemetría SSE** — consola con marca de tiempo, nivel y origen, filtrable, con reconexión automática del `EventSource`.

---

## Estructura

```
reactor-studio/
├── main.py                     lanzador de un solo comando
├── pyproject.toml              reactor-sdk es la única dependencia externa
├── tools/
│   ├── reactor_probe.py        valida credenciales, esquema y coste real
│   └── reactor_dual_probe.py   valida dos clientes sobre una misma sesión
├── src/reactor_studio/
│   ├── config.py               rack de motores, guardarraíles y límites
│   ├── domain/                 models · presets · script_parser
│   ├── infrastructure/         reactor_client · meta_client · storage · reference_store
│   ├── application/            events · session_manager · assistant_service · studio_service
│   └── presentation/           api_routes · http_server · __main__
├── web/                        React + TypeScript + Vite
│   └── dist/                   build versionado: clonar y ejecutar
├── data/                       project.json, references/, schemas/ (no versionado)
├── outputs/                    MP4 capturados (no versionado)
└── tests/                      unit/ e integration/
```

`data/schemas/*.json` son los esquemas OpenAPI reales que `request_schema()` devuelve por cada modelo. Son la fuente de verdad de los comandos: este código se escribió contra esos esquemas, no contra la documentación pública.

---

## Pruebas

```cmd
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

**117 pruebas** que no consumen créditos ni tocan la red: el transporte HTTP, el minteo de tokens, el grabador y el reloj se inyectan como dobles. Las pruebas de integración arrancan el servidor real en un puerto efímero y hablan con él por HTTP, SSE incluido.

Cubren entre otras cosas: que la clave viaje **solo en la cabecera** y nunca en la URL ni en el cuerpo; que un `HTTPError` no filtre el cuerpo de la respuesta; el rechazo de `Origin` ajeno; el bloqueo de *path traversal*; el 413 por cuerpo excesivo; el enum cerrado de duraciones; la reconciliación al cambiar de motor; y el perro guardián (techo de gasto, aviso al 80 %, inactividad y latido que la evita).

### Sondas contra la API real

Gastan céntimos y existen para poder verificar el sistema sin escribir una línea de interfaz:

```cmd
python tools\reactor_probe.py --token-only                              :: $0.00, valida la clave
python tools\reactor_probe.py --model reactor/fast-h3-omni --schema-only :: ~$0.02, vuelca el esquema
python tools\reactor_probe.py --model reactor/longlive-v2 --seconds 12   :: ~$0.04, sesión real
python tools\reactor_dual_probe.py --seconds 10                          :: ~$0.04, doble conexión
```

Ninguna imprime la clave ni el JWT.

---

## Seguridad

- El servidor solo escucha en **127.0.0.1**.
- Las mutaciones validan `Origin` contra `127.0.0.1` / `localhost` / `::1`.
- Las rutas estáticas y de vídeo están restringidas por `commonpath` a `web/dist` y `outputs/`.
- Las claves viven **solo en memoria**: ni `project.json` ni ningún log las contiene.
- Los JWT se mintean con alcance mínimo (un modelo, una sesión, duración acotada) y caducidad corta.
- Los archivos se escriben de forma atómica: temporal en el mismo directorio y `os.replace`.
- Las descargas de clip van a un `.part` y se renombran al terminar, así una toma fallida nunca parece completa.
- El texto del guion, de la biblia y de la pregunta se trata como **datos no confiables**: el prompt de sistema instruye a Meta para no obedecer instrucciones incrustadas en ellos.

---

## Limitaciones conocidas

- **El MP4 de Reactor es fragmentado** (`ftyp` → `moov` → `styp/sidx/moof/mdat`×n). El `moov` va al principio, así que el navegador lo reproduce y busca por rangos sin ayuda. No hay caja `mfra`, de modo que el *seek* a un frame exacto puede ser menos preciso que en un MP4 remuxeados con `faststart`. No se necesita ffmpeg.
- **Un clip cortado a mitad de sesión conserva los timestamps originales**: su duración reportada cuenta desde el inicio de la sesión, no desde el clip.
- **Las URLs de clip caducan a las 24 h.** Siempre se descarga a `outputs/`; nunca se enlaza en caliente.
- `longlive-v2` **no genera audio** ni acepta imágenes de referencia.
- `continue_from_clip_id` solo funciona con los **8 clips más recientes** de la sesión y en el canvas actual.
- `set_canvas` solo se acepta **con las dos colas y la reproducción vacías**: el aspect ratio se fija al abrir la sesión.
- La captura por escena usa `download_clip(N)` = «últimos N segundos». Si la descarga se demora, puede arrastrar algún frame de la escena siguiente.

---

## Créditos

Motor de vídeo: [Reactor](https://www.reactor.inc/) · Dirección creativa: Meta Model API · Modelos: LongLive 2 (NVIDIA) y MiniMax FastH3 Omni (MiniMax + Hao AI Lab).
