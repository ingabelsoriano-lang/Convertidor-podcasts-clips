# ClipViral

Aplicación local (corre en tu computadora y se abre en el navegador) que convierte podcasts y streams largos — YouTube, Kick, Twitch o un video de tu PC — en **clips verticales 9:16** listos para TikTok, Reels y Shorts. La IA (Claude) elige los momentos más virales y escribe los títulos.

> Para cambiar el nombre de la app, edita `APP_NAME` en `app/config.py`.

## Qué hace

- **Crear clips:** descarga (o solo el tramo *desde/hasta*), transcribe en local con marcas de tiempo por palabra, pide a Claude los mejores momentos, ajusta los cortes a frases completas y renderiza con subtítulos karaoke, título de intro, efectos, logo, voz narradora y encuadre automático que sigue a quien habla.
- **En vivo:** graba un directo, lo transcribe cada ~30 s, revisa lo nuevo cada pocos minutos (más los picos del chat de Kick/Twitch) y crea clips solos, con vista rápida mientras se edita el final.
- **Biblioteca, Ajustes de IA, Almacenamiento y Ayuda.**

---

## Instalación en Windows

1. **Python 3.10 o más nuevo** — descárgalo de <https://www.python.org/downloads/> y marca **"Add python.exe to PATH"** al instalar.
2. **ffmpeg** — abre PowerShell y ejecuta:
   ```powershell
   winget install Gyan.FFmpeg
   ```
   Cierra y vuelve a abrir PowerShell después.
3. *(Opcional, mejora las descargas de YouTube)* **Node.js**: `winget install OpenJS.NodeJS.LTS`
4. **Arrancar:** doble clic en **`iniciar.bat`**. La primera vez crea el entorno e instala todo (unos minutos). Después abre el navegador en <http://localhost:8765>.

## Instalación en Mac

1. Instala Homebrew si no lo tienes (<https://brew.sh>).
2. En la Terminal:
   ```bash
   brew install python ffmpeg node
   ```
3. **Arrancar:** en la carpeta de la app ejecuta
   ```bash
   chmod +x iniciar.command   # solo la primera vez
   ./iniciar.command
   ```
   (o doble clic en `iniciar.command` desde Finder). Se abre <http://localhost:8765>.

## Arranque manual (cualquier sistema)

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      Mac/Linux: source .venv/bin/activate
pip install -r requirements.txt
python run.py
```

Variables opcionales: `CLIP_PORT` (puerto, por defecto 8765) y `CLIP_HOST`.

## Elegir la IA

En **Ajustes de IA → Proveedor** hay tres opciones:

| Proveedor | Costo | Calidad | Notas |
|---|---|---|---|
| **Gemini (Google)** | Plan gratis | Buena | Clave sin tarjeta en <https://aistudio.google.com/apikey>. Límites por minuto y por día (Google los cambia a menudo). |
| **Claude (Anthropic)** | De pago | La mejor | Necesita saldo en la consola de Anthropic. |
| **Sin IA** | Gratis, sin internet | Básica | Heurística por palabras llamativas, exclamaciones y ritmo. |

**Gemini gratis:** crea la clave en AI Studio, elige "Gemini (Google) · plan gratis", pégala, y pulsa **Probar conexión** (guarda y prueba a la vez). El modelo por defecto es `gemini-3.5-flash`. Si el modelo elegido está saturado, sin cuota o retirado, la app prueba sola los otros de la lista. Si se agota la cuota, la app espera 30 s, reintenta una vez y, si sigue sin cuota, usa "Sin IA" solo en ese tramo; en "Ver detalle técnico" verás cuándo pasó. La cuota diaria se reinicia a medianoche de California. En el plan gratuito, Google puede usar lo que envías para mejorar sus modelos.

### Configurar Claude

1. Crea una clave en <https://console.anthropic.com>.
2. En la app ve a **Ajustes de IA**, pégala y pulsa **Guardar** y luego **Probar conexión**.
3. Las claves (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`) se guardan solo en el archivo `.env` de esta carpeta; nunca llegan al navegador.

Sin clave la app funciona igual con una **heurística local gratuita** (palabras llamativas, exclamaciones, ritmo), pero elige y titula peor.

Modelo por defecto: **Claude Opus 5.5**. Puedes cambiar a Sonnet 5.5 (más rápido) o Haiku 5.5 (más barato). Con Opus/Sonnet se activa el *fallback* del servidor: si un filtro de seguridad rechaza un fragmento, la API reintenta sola con otro modelo.

---

## Cómo probar cada fase

Primero crea un video de prueba (un "podcast" de 2 minutos con voces sintéticas; necesita internet):

```bash
.venv\Scripts\python scripts\crear_video_prueba.py        # Windows
.venv/bin/python scripts/crear_video_prueba.py            # Mac
```

| Fase | Comando / acción | Qué deberías ver |
|---|---|---|
| 1. Descarga y transcripción | `python scripts/probar_fase1.py data/uploads/podcast_prueba.mp4`<br>o con URL: `python scripts/probar_fase1.py "https://www.youtube.com/watch?v=..." 0:30 1:30` | Porcentaje de transcripción y las primeras palabras con su segundo. |
| 2. Momentos con IA | `python scripts/probar_fase2.py data/uploads/podcast_prueba.mp4 30 3` | Clips elegidos (inicio–fin, puntaje, título, razón) y descartados con su motivo. |
| 3. Render | `python scripts/probar_fase3.py data/uploads/podcast_prueba.mp4 30 2 narra` | Archivos `data/clips/prueba_fase3_*.mp4` con subtítulos karaoke, intro, voz y efectos. |
| 4. Crear clips (interfaz) | Arranca la app, sube `podcast_prueba.mp4`, 2 clips de 30 s, **Analizar video**. | Barra roja con "Listo: 2 de 2 · Ns", detalle técnico en vivo y tarjetas con reproductor, % viral, MB y descarga/ZIP. |
| 5. En vivo | Pega la URL de un directo de Kick/Twitch/YouTube y pulsa **Empezar**. | Reloj circular, etapas con datos en vivo, clips con vista rápida y luego el final. |
| 6. Biblioteca / Ajustes / Almacenamiento | Navega a cada pestaña. | Búsqueda y filtros, guardar clave y prompt, ver espacio y limpiar temporales. |

**Simular un directo sin internet:** con la app abierta, en otra terminal emite el video de prueba como señal en vivo y usa esa URL en la pestaña En vivo (pon "revisar cada 1 min" en Ajustes para verlo rápido):

```bash
mkdir data/live/simulado
ffmpeg -re -i data/uploads/podcast_prueba.mp4 -c copy -f hls -hls_time 4 -hls_list_size 0 -hls_playlist_type event data/live/simulado/index.m3u8
# URL para la app:  http://localhost:8765/live/simulado/index.m3u8
```

---

## Estructura

```
app/
  config.py      rutas, ajustes (data/settings.json) y clave (.env)
  download.py    yt-dlp: videos, tramos desde/hasta y directos
  transcribe.py  faster-whisper local con tiempos por palabra
  ai.py          proveedores de IA (Claude, Gemini y Sin IA). Añade otros aquí
  selector.py    ventanas → candidatos → ajuste a frases → duplicados/descartes
  facetrack.py   detección de caras (OpenCV YuNet) y plan de encuadre 9:16
  render.py      ffmpeg: recorte, zoom, efectos, subtítulos ASS karaoke, logo, voz
  tts.py         voz narradora con edge-tts
  pipeline.py    proceso "Crear clips"
  live.py        modo En vivo (grabación HLS, transcripción por tramos, chat, cola)
  jobs.py        tareas en segundo plano con progreso por SSE
  db.py          SQLite (data/app.db)
  main.py        API FastAPI
static/          interfaz (HTML + CSS + JS)
scripts/         pruebas por fase y generador del video de prueba
data/            descargas, clips, temporales, modelos y base de datos (se crea sola)
```

### Cambiar de proveedor de IA

`app/ai.py` define `AIProvider` con dos métodos: `json(system, user, schema)` y `text(system, user)`. Crea una clase nueva, regístrala en `get_provider()` y añade su entrada (etiqueta, variable de entorno y modelos) en `PROVIDERS` de `app/config.py`. El resto de la app no cambia.

## Notas y límites

- La primera ejecución descarga el modelo de transcripción (~500 MB con "small") y el detector de caras (~230 KB).
- Todo corre en la CPU. Como referencia, en un i7 de 11.ª generación: transcribir va ~4× más rápido que el tiempo real con "small" y cada clip de 30 s en 1080p tarda ~30–40 s. 4K tarda bastante más.
- **Encuadre automático:** detecta caras y elige la que más mueve la boca mientras hay voz. Si las caras salen pequeñas, acerca el plano (hasta ×1,35 en videos de 720p y ×1,7 en 1080p o más). Si no ve caras, sigue la zona con movimiento y marca **Revisar encuadre**.
- **Ajustar encuadre (manual):** en cualquier clip pulsa **Ajustar encuadre**, toca a la persona en el fotograma original, elige el acercamiento y **Aplicar**. El clip se regenera y sustituye al anterior. Necesita que el video original siga en la PC (no lo borres con "Limpiar").
- Chat en vivo: Twitch (IRC anónimo) y Kick (canal público). El chat de YouTube no está soportado.
- La voz narradora (edge-tts) necesita internet.
- Respeta los derechos de autor y las normas de cada plataforma al publicar clips de contenido ajeno.
