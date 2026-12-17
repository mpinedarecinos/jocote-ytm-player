<p align="center">
  <img src="assets/logo.svg" alt="jocote-ytm-player logo" width="220" />
</p>

<h1 align="center">jocote-ytm-player</h1>

<p align="center">
  Reproductor CLI y TUI de YouTube Music de extremo a extremo para la terminal.<br/>
  Construido con Python, Textual, <code>ytmusicapi</code>, <code>yt-dlp</code>, <code>ffmpeg</code>, <code>sounddevice</code> y Pillow.
</p>

---

## Características

- **TUI interactiva en pantalla completa (`ytm`)** — Interfaz limpia de 6 vistas (*Search*, *Queue*, *Now Playing*, *Favorites*, *Playlists*, *History*), pestañas subrayadas (`Songs`, `Albums`, `Playlists`, `Artists`), controles táctiles con mouse en la barra inferior y navegación total por teclado.
- **Motor de audio aislado sin cortes** — Decodificación con `ffmpeg` y salida PortAudio en un proceso dedicado independiente (`ytm_cli._audio_worker`) para que cambiar de tema o mover/redimensionar la ventana de la terminal nunca interrumpa la música.
- **Portadas pixeladas en TrueColor** — Renderizado de carátulas en alta definición pixelada de 24 bits con realce de nitidez y vinilo geométrico de respaldo.
- **Ecualizador FFT de 16 bandas en vivo** — Visualizador logarítmico en tiempo real en ASCII puro calculado fuera del callback de audio.
- **7 temas de estudio** — Cambia en cualquier momento con `t`, `T`, `7` o `ytm theme`:
  - `crimson` (Crimson Studio)
  - `cyber` (Cyber Neon)
  - `emerald` (Emerald Vinyl)
  - `amber` (Amber Tape)
  - `lavender` (Midnight Lavender)
  - `nord` (Nord Frost)
  - `miku` (Hatsune Miku — incluye arte pixelado de Miku sentada y detalles `01 // CV01`)
- **Mini-reproductor directo en consola (`ytm play "<búsqueda>"`)** — Reproduce al instante desde la terminal con carátula, espectro FFT en vivo, radio automático y atajos de una sola tecla.
- **Funciona sin cuenta + sincronización opcional** — Búsqueda, reproducción, radio automático, favoritos, playlists locales en SQLite e historial listos desde el primer uso; ejecuta `ytm auth login` si deseas conectar tus *Me gusta* y playlists de YouTube Music.

## Requisitos

- `ffmpeg` instalado y disponible en el `PATH`
- `uv` (instala Python 3.12+ y todas las dependencias automáticamente)

## Instalación

### Windows (PowerShell)
```powershell
winget install Gyan.FFmpeg astral-sh.uv
```
Abre una **nueva** ventana de PowerShell y ejecuta:
```powershell
uv tool install git+https://github.com/mpinedarecinos/jocote-ytm-player
uv tool update-shell
```
Si es tu primera vez usando `uv`, cierra y vuelve a abrir PowerShell para que el comando `ytm` quede disponible en tu `PATH`.

### macOS / Linux
```bash
brew install ffmpeg uv
uv tool install git+https://github.com/mpinedarecinos/jocote-ytm-player
```

### Actualizar a la última versión
```bash
uv tool upgrade ytm-cli
```

## Uso rápido

```bash
# Abrir la TUI interactiva en pantalla completa
ytm

# Buscar y reproducir directamente en el mini-reproductor
ytm play "lofi hip hop"

# Abrir la TUI reproduciendo una canción o búsqueda inicial
ytm play "daft punk" --tui
ytm tui --query "synthwave" --theme miku

# Abrir directamente el buscador en la TUI (con o sin búsqueda inicial)
ytm search
ytm search "synthwave" --tui

# Buscar desde la línea de comandos
ytm search "miles davis" --type albums --limit 5

# Ver o cambiar el tema visual
ytm theme
ytm theme miku

# Opcional: vincular tu cuenta de YouTube Music
ytm auth login
ytm auth status

# Gestionar playlists locales e historial
ytm playlists list
ytm playlists create "Focus Nocturno"
ytm history

# Diagnóstico del entorno y dispositivo de audio
ytm doctor
```

## Controles y atajos en la TUI

| Tecla / Acción | Función |
| --- | --- |
| `Ctrl+F` / `Ctrl+K` / `/` | Ir directo a la barra de búsqueda (`Esc` sale del input, `Ctrl+Backspace` borra palabra) |
| `1` – `6` | Cambiar de vista (Buscar, Cola, Reproduciendo, Favoritos, Playlists, Historial) |
| `7` | Abrir selector visual de temas |
| `Backspace` | Volver a la pestaña / sección anterior (como botón de regresar) |
| `Enter` | Reproducir canción (abre la Cola automáticamente) / abrir álbum, artista o playlist |
| `Space` | Reproducir / Pausar (o iniciar la canción seleccionada si está detenido) |
| `n` / `p` | Siguiente / Anterior canción |
| `<-` / `->` | Adelantar / Retroceder `5s` (o haz clic directo en la barra de progreso) |
| `+` / `-` / `m` | Subir volumen / Bajar volumen / Silenciar |
| `s` / `r` / `g` | Activar Aleatorio (*Shuffle*) / Repetir (`OFF`/`ALL`/`ONE`) / Radio automático |
| `a` / `e` | Reproducir a continuación / Añadir a la cola |
| `l` / `Ctrl+S` | Marcar Favorito / Guardar en playlist local |
| `P` (`Shift+p`) | Reproducir todas las canciones de la vista actual |
| `t` / `T` | Rotar tema / Abrir selector de temas |
| `?` / `q` | Ayuda / Salir |
