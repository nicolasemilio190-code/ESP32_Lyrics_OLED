# Letras OLED — ESP32 + SSD1306

Dispositivo que muestra en una pantalla OLED la **letra de la canción que está
sonando en tu ordenador**, sincronizada con la música y actualizada por USB.
Además tiene **tres botones**: hora, clima y play/pausa.

```
   PC (Spotify, VLC, YouTube...)          ESP32                 OLED 128x64
   ┌──────────────────────────┐          ┌────────┐           ┌────────────┐
   │ lyrics_bridge.py         │  USB     │        │   I2C     │  SSD1306   │
   │  · detecta la canción    ├─────────►│ ESP32  ├──────────►│  letra     │
   │  · descarga la letra     │ 115200   │        │  SDA/SCL  │  sincronizada│
   │  · envía la línea actual │          └────────┘           └────────────┘
   └──────────────────────────┘
```

- **Sin WiFi y sin nube en el ESP32**: todo llega por el cable USB.
- **Letras de LRCLIB** (`lrclib.net`), gratis y sin API key.
- **Funciona con cualquier reproductor MPRIS en Linux** (Spotify, VLC,
  Rhythmbox, Firefox, mpv…), con Spotify/Music en macOS y con las sesiones
  multimedia de Windows.
- Si la línea es larga, se **ajusta en varias filas y se desplaza sola**.
- La letra va **siempre en grande**: 12×16 px por carácter (un cuarto de
  pantalla por renglón). Si la frase no entra en 4 renglones, se desplaza sola.
- La letra ocupa **toda la pantalla** (sin título ni cabecera), centrada.
- Botones **HORA** y **CLIMA** (panel en la propia OLED) y **PLAY/PAUSA**
  (controla la música con `playerctl`), reutilizando la lógica de
  `asistente-esp32c3-botones`.
- Sin música, la OLED muestra un **reloj grande** con la fecha.

---

## Inicio rápido

1. Cablea la OLED y los 3 botones al ESP32 (ver sección 3).
2. Sube el firmware con un solo comando:
   ```bash
   cd ~/ESP32_Lyrics_OLED
   ./upload.sh
   ```
   (o ábrelo con el Arduino IDE; ver sección 4)
3. Ejecuta el programa del PC:
   ```bash
   ./host/run.sh
   ```
4. Pon música.

¿Aún no tienes el hardware a mano? Prueba el programa sin nada conectado:
```bash
./host/run.sh --simulate --demo
```

---

## 1. Estructura del proyecto

```
ESP32_Lyrics_OLED/
├── firmware/
│   ├── lyrics_oled/
│   │   └── lyrics_oled.ino      ← sketch para el Arduino IDE
│   └── i2c_scan/
│       └── i2c_scan.ino         ← para comprobar la pantalla
├── host/
│   ├── lyrics_bridge.py         ← programa del PC (letras + botones)
│   ├── assistant.py             ← hora, clima y paneles
│   ├── run.sh                   ← arranca el programa (crea el entorno si falta)
│   ├── requirements.txt
│   └── letras-oled.service      ← arranque automático (Linux)
├── tools/
│   └── demo.lrc                 ← letra de prueba (inventada)
├── upload.sh                    ← compila y sube el firmware
└── README.md
```

---

## 2. Materiales

| Elemento | Detalle |
|---|---|
| ESP32 | **ESP32-C3 Super Mini** (configuración por defecto), o DevKit V1 / WROOM-32 / S3 (sirve cualquiera con USB) |
| Pantalla | OLED SSD1306 128×64 I2C, 4 pines |
| Pulsadores | 3 botones (2 o 4 patas), sin resistencias |
| Cables | 4 dupont para la OLED + 3 para los botones |
| PC | Linux, Windows o macOS con Python 3.9+ |

La mayoría de módulos SSD1306 llevan regulador y aceptan 3,3–5 V, pero
aliméntalo a **3,3 V**: así el bus I2C queda al nivel correcto del ESP32.

---

## 3. Cableado

Por defecto el sketch está preparado para la **ESP32-C3 Super Mini**:

```
   ESP32-C3 Super Mini              OLED SSD1306 (I2C)
  ┌─────────────────┐               ┌──────────────────┐
  │             3V3 ├───────────────┤ VCC              │
  │             GND ├───────────────┤ GND              │
  │          GPIO 8 ├───────────────┤ SDA              │
  │          GPIO 9 ├───────────────┤ SCL              │
  └─────────────────┘               └──────────────────┘
```

| OLED | ESP32-C3 Super Mini | ESP32 clásico | ESP32-S3 |
|---|---|---|---|
| VCC | 3V3 | 3V3 | 3V3 |
| GND | GND | GND | GND |
| SDA | GPIO 8 | GPIO 21 | GPIO 8 |
| SCL | GPIO 9 | GPIO 22 | GPIO 9 |

> En la Super Mini, **GPIO 8** también va al LED integrado y **GPIO 9** al
> pulsador **BOOT**. El módulo OLED lleva pull-ups en SDA/SCL, así que el
> arranque normal no se ve afectado. Alimentá siempre la OLED desde **3V3**.

Si tu placa usa otros pines, cámbialos al principio del sketch. El bloque de
la Super Mini es:

```cpp
#if defined(CONFIG_IDF_TARGET_ESP32C3)
  #define I2C_SDA        8
  #define I2C_SCL        9
  #define PIN_BOTON_HORA 4
  #define PIN_BOTON_CLIMA 5
  #define PIN_BOTON_PLAY 6
#else
  #define I2C_SDA        21
  #define I2C_SCL        22
  #define PIN_BOTON_HORA 4
  #define PIN_BOTON_CLIMA 5
  #define PIN_BOTON_PLAY 13
#endif
#define OLED_ADDR 0x3C   // algunos módulos usan 0x3D
```

Los pines se eligen solos según la placa con la que compilás, así que el mismo
sketch sigue funcionando en un ESP32 clásico.

**Dirección I2C:** casi todos los módulos son `0x3C`. Si la pantalla no
arranca, abre `firmware/i2c_scan/i2c_scan.ino`, súbelo y mira el Monitor Serie:
te dirá la dirección real (ese sketch también detecta los pines según la placa).

### Botones

Los tres pulsadores van entre el GPIO y **GND** (sin resistencias: se usa el
pull-up interno). Si el pulsador tiene 4 patas, usa dos patas **diagonales**.

```
        ESP32-C3 Super Mini
       ┌─────────────────┐
       │          GPIO 4 ●──────┐
       │                 │   [HORA]
       │           GND   ●──────┘
       │                 │
       │          GPIO 5 ●──────┐
       │                 │   [CLIMA]
       │           GND   ●──────┘
       │                 │
       │          GPIO 6 ●──────┐
       │                 │ [PLAY/PAUSA]
       │           GND   ●──────┘
       └─────────────────┘
```

| Botón | ESP32-C3 Super Mini | ESP32 clásico | Para qué |
|---|---|---|---|
| HORA | GPIO 4 | GPIO 4 | Popup con la hora y la fecha |
| CLIMA | GPIO 5 | GPIO 5 | Popup con el clima (Open-Meteo) |
| PLAY/PAUSA | GPIO 6 | GPIO 13 | Pausa o reanuda la música |

En la Super Mini, GPIO 13 no existe: por eso PLAY/PAUSA pasa a **GPIO 6**.
Evitá GPIO 2, 8 y 9 para botones (pines de arranque/BOOT/LED) y usá 3, 4, 5,
6, 7 o 10. En un ESP32 clásico evitá GPIO 0, 2, 12 y 15 (arranque) y GPIO 6–11
(memoria flash).

---

## 4. Programar el ESP32 (Arduino IDE)

1. **Instala el soporte de ESP32** (una sola vez):
   *Archivo → Preferencias → URLs adicionales para el gestor de placas*:
   ```
   https://espressif.github.io/arduino-esp32/package_esp32_index.json
   ```
   Luego *Herramientas → Placa → Gestor de placas* → busca **esp32** →
   instala *esp32 by Espressif Systems*.

2. **Instala las librerías** (*Herramientas → Gestionar bibliotecas*):
   - `Adafruit SSD1306`
   - `Adafruit GFX Library`
   - (`Adafruit BusIO` se instala sola como dependencia)

3. Abre `firmware/lyrics_oled/lyrics_oled.ino`.

4. Selecciona tu placa y el puerto USB:
   - Placa (C3 Super Mini): *ESP32C3 Dev Module* (o *Nologo ESP32C3 Super Mini*).
   - Placa (clásico): *ESP32 Dev Module*.
   - **Importante en S3/C3/C6:** *Herramientas → USB CDC On Boot → **Enabled***.
   - En Linux con la C3 Super Mini el puerto suele ser `/dev/ttyACM0`; con un
     ESP32 clásico con chip CH340/CP210x suele ser `/dev/ttyUSB0`.
   - En Linux, si el puerto no aparece o no tienes permiso:
     ```bash
     sudo usermod -aG dialout $USER   # cierra sesión y vuelve a entrar
     ```

5. Pulsa **Subir** (→). Al terminar, la pantalla muestra `LETRAS / OLED` y
   después la pantalla de espera.

6. **Prueba rápida sin el programa del PC**: abre el *Monitor Serie* a
   **115200 baudios**, pon "Nueva línea" y envía:
   ```
   T:Mi cancion de prueba
   A:Artista
   L:Esta es la primera linea de la letra
   ```
   Deberías ver el título arriba y la letra en el centro.

### Alternativa por línea de comandos (sin abrir el IDE)

El proyecto incluye `upload.sh`, que detecta el puerto, compila y sube:

```bash
cd ~/ESP32_Lyrics_OLED
./upload.sh                          # ESP32-C3 Super Mini (por defecto)
./upload.sh /dev/ttyACM0             # puerto concreto
FQBN=esp32:esp32:esp32 ./upload.sh   # ESP32 clásico
FQBN=esp32:esp32:esp32s3:CDCOnBoot=cdc ./upload.sh   # ESP32-S3
```

Para ver el puerto que se está usando:

```bash
arduino-cli board list
```

---

## 5. Instalar el programa del PC

### Linux (recomendado, es tu caso)

```bash
# 1. playerctl: lee lo que suena en cualquier reproductor
sudo apt install playerctl

# 2. entorno de Python del proyecto
cd ~/ESP32_Lyrics_OLED/host
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Comprueba que `playerctl` ve tu reproductor:

```bash
playerctl -l                                  # lista reproductores
playerctl metadata --format '{{artist}} - {{title}}'
```

### Windows

```powershell
cd host
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
pip install winsdk        # acceso a las sesiones multimedia del sistema
```

### macOS

```bash
cd host
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

La primera vez macOS pedirá permiso de **Automatización** para controlar
Spotify/Música; acéptalo.

---

## 6. Uso

Lo más cómodo es usar el script incluido, que crea el entorno la primera vez:

```bash
cd ~/ESP32_Lyrics_OLED
./host/run.sh
```

Opciones:

```bash
./host/run.sh --list-ports           # ver puertos USB
./host/run.sh --port /dev/ttyUSB0
./host/run.sh --demo                 # prueba SIN reproductor (letra de ejemplo)
./host/run.sh --simulate             # prueba SIN ESP32 (imprime las órdenes)
./host/run.sh --simulate --demo      # todo simulado
```

Si prefieres lanzarlo a mano:

```bash
cd ~/ESP32_Lyrics_OLED/host
source .venv/bin/activate
python3 lyrics_bridge.py
```

Opciones útiles:

| Opción | Para qué |
|---|---|
| `--offset 400` | Adelanta la letra 400 ms (negativo la retrasa) |
| `--player spotify` | Fuerza un reproductor concreto (si `playerctl` elige otro) |
| `--lrc tools/demo.lrc` | Usa un `.lrc` local en vez de LRCLIB |
| `--no-plain` | Ignora letras sin tiempos (solo sincronizadas) |
| `--display auto` | Solo si la placa no está: `auto`, `popup`, `notification` o `console` |
| `--duration 15` | Segundos que permanece el popup (por defecto 10) |
| `--lat`, `--lon`, `--place` | Ubicación fija para el clima |
| `--test-buttons` | Muestra hora y clima sin la placa (para probar) |
| `--verbose` | Muestra cada orden enviada al ESP32 |
| `--baud 115200` | Velocidad serie (debe coincidir con el sketch) |

### Botones

| Botón | Qué hace |
|---|---|
| **HORA** (GPIO4) | Muestra la hora y la fecha en la OLED durante 14 s |
| **CLIMA** (GPIO5) | Muestra el clima actual en la OLED durante 14 s |
| **PLAY/PAUSA** (GPIO13) | Pausa o reanuda la música con `playerctl` |

Los paneles aparecen **en la propia pantalla**: la letra se aparta unos segundos
y vuelve sola. Si la placa no está conectada, el programa cae en los popups del
PC (zenity/notificación):

```bash
./host/run.sh --display auto           # ventana zenity si existe; si no, notificación
./host/run.sh --display notification   # notificación de escritorio
./host/run.sh --display console        # solo en la terminal
./host/run.sh --display popup --duration 15
./host/run.sh --lat -34.60 --lon -58.38 --place "Buenos Aires"
./host/run.sh --test-buttons           # prueba los paneles sin tocar la placa
```

La primera vez, el clima detecta la ciudad por IP; si no es correcta, fijala
con `--lat/--lon/--place` (o las variables `WEATHER_LAT`, `WEATHER_LON`,
`WEATHER_PLACE`). La consulta se cachea 5 minutos.

Al arrancar verás algo así:

```
[USB] Conectado a /dev/ttyUSB0 (115200 baudios)
Escuchando el reproductor... (Ctrl+C para salir)
Botones: [HORA] [CLIMA] [PLAY/PAUSA]
Reproduciendo: Coldplay - Yellow
[letra] 49 lineas, sincronizada (LRCLIB (sincronizada))
   ♪ Look at the stars
   ♪ Look how they shine for you
```

Mientras no haya nada sonando, la pantalla muestra un **reloj grande** con la
fecha (el PC le manda la hora cada 30 s). Cuando arranca sin haber recibido la
hora todavía, muestra la pantalla de espera con la nota musical.

---

## 7. Arranque automático en Linux (opcional)

Para que se lance solo al iniciar sesión y se reconecte si el ESP32 se
desenchufa:

```bash
mkdir -p ~/.config/systemd/user
cp ~/ESP32_Lyrics_OLED/host/letras-oled.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now letras-oled.service

# ver registros
journalctl --user -u letras-oled -f
```

El servicio usa `~/.config/systemd/user/letras-oled.service` con el Python del
`venv` y `Restart=on-failure`. Incluye `DISPLAY=:0` para que zenity pueda abrir
la ventana; si usás Wayland puro, descomentá `WAYLAND_DISPLAY`.

> Si todavía tenés habilitado el servicio del proyecto viejo
> (`asistente-botones`), desactivalo: ese programa también abre el puerto serie
> y compite con este.
> ```bash
> systemctl --user disable --now asistente-botones
> ```

---

## 8. Cómo funciona (protocolo)

El PC envía **líneas de texto UTF-8 terminadas en `\n`** a 115200 baudios.
El ESP32 empieza enviando `RDY 1` para que el programa sepa que está listo.

| Orden | Significado |
|---|---|
| `T:Título` | Título de la canción (se guarda, ya no se dibuja) |
| `A:Artista` | Artista (se guarda, ya no se dibuja) |
| `L:texto` | Línea de letra actual (`L:` vacío = borrar) |
| `S:1` / `S:0` | Sonando / en pausa |
| `D:14:32\|martes 15 de diciembre de 2026` | Panel de hora y fecha (14 s) |
| `W:22 °C\|Cielo nublado · Jardín América\|` | Panel del clima (14 s) |
| `V:0..255` | Brillo de la pantalla |
| `C:` | Limpiar todo y volver a la pantalla de espera |
| `PING` | El ESP32 responde `PONG` |

Y el ESP32 envía estas órdenes cuando pulsás un botón:

| Orden | Botón |
|---|---|
| `CMD:DATETIME` | HORA |
| `CMD:WEATHER` | CLIMA |
| `CMD:PLAYPAUSE` | PLAY/PAUSA |

El firmware:

1. Convierte UTF-8 a ASCII aproximado (á→a, ñ→n, ¿→?, comillas tipográficas…),
   porque la fuente de Adafruit solo dibuja ASCII/CP437.
2. Parte el texto en filas de 21 caracteres respetando palabras.
3. Si todo cabe, lo centra; si no, **lo desplaza verticalmente** con pausas
   arriba y abajo.
4. Mueve el título en horizontal si es más ancho que la pantalla.
5. Ignora textos idénticos, así los reenvíos periódicos no reinician el
   desplazamiento.

El programa del PC reenvía el estado completo cada 12 s: si el ESP32 se
reinicia (por ejemplo al abrir el puerto serie), se recupera solo.

---

## 9. Personalización

En `firmware/lyrics_oled/lyrics_oled.ino`:

| Define | Valor por defecto | Efecto |
|---|---|---|
| `COLS_GRANDE` | `10` | Columnas de la letra (tamaño 12×16 px) |
| `MAX_WRAP_LINES` | `30` | Renglones máximos por frase |
| `LYRIC_SPEED` | `14.0f` | Velocidad del desplazamiento vertical (px/s) |
| `PANEL_MS` | `14000` | Duración del panel de hora/clima antes de volver a la letra |
| `PAUSE_TOP` / `PAUSE_BOTTOM` | `1400` | Pausa en los extremos (ms) |
| `FRAME_MS` | `40` | Refresco (~25 fps) |
| `I2C_SDA`, `I2C_SCL`, `OLED_ADDR` | 8, 9, 0x3C (C3 Super Mini) / 21, 22, 0x3C (clásico) | Conexionado |
| `PIN_BOTON_HORA` | `4` | GPIO del botón de hora |
| `PIN_BOTON_CLIMA` | `5` | GPIO del botón de clima |
| `PIN_BOTON_PLAY` | `6` (C3 Super Mini) / `13` (clásico) | GPIO del botón play/pausa |
| `BOTON_DEBOUNCE_MS` | `40` | Antirrebote de los pulsadores |

En `host/lyrics_bridge.py`: `MAX_TITLE_CHARS`, `MAX_ARTIST_CHARS`,
`MAX_LYRIC_CHARS` y el intervalo de sondeo (`--interval`).

El brillo se puede bajar desde el PC enviando `V:40` (por ejemplo con el
Monitor Serie o añadiendo una orden al script).

---

## 10. Solución de problemas

| Síntoma | Causa / solución |
|---|---|
| Pantalla negra y el Monitor Serie dice `ERR:OLED` | Mal cableado, falta alimentación o dirección distinta. Usa `i2c_scan.ino`; prueba `0x3D`. |
| La pantalla se queda en "Sin reproduccion" | El PC no envía datos: ¿está abierto `lyrics_bridge.py`? ¿Ves "Conectado" en la consola? |
| La hora o el clima no cambian la pantalla | El panel dura 14 s (`PANEL_MS`) y vuelve a la letra. Si nunca aparece, mirá la consola: debe salir `D:...` o `W:...`. |
| La fecha/hora del reloj se atrasa | La hora se resincroniza cada 30 s mientras no hay música; con música no se refresca, pero al pulsar HORA vuelve a quedar exacta. |
| El puerto no aparece | Cable solo de carga, permisos (`dialout`), o placa sin drivers CH340. Prueba `--list-ports`. |
| No aparece `/dev/ttyACM` en la C3 Super Mini | Usá cable de datos y, si no entra en modo descarga, mantené pulsado **BOOT** (GPIO 9) mientras conectás el USB; luego soltalo y reintentá `./upload.sh`. |
| `ERR:OLED` en la C3 Super Mini | Verificá SDA=GPIO 8, SCL=GPIO 9, VCC a 3V3 y la dirección (`0x3C`/`0x3D`) con `i2c_scan.ino`. |
| Se reinicia al abrir el puerto | Es normal en ESP32 clásico (auto-reset); el programa espera `RDY` y reenvía todo. |
| La letra va adelantada o atrasada | Ajusta `--offset` en ms: positivo adelanta, negativo retrasa. |
| Sale una canción equivocada | `playerctl` elige el reproductor activo. Usa `--player spotify` (o el nombre que salga en `playerctl -l`). |
| No encuentra la letra | LRCLIB no tiene ese tema (instrumentales, versiones raras). Con `--no-plain` solo usa sincronizadas. Si añaden la letra más tarde, borra la caché: `rm -rf ~/.cache/letras-oled`. |
| Acentos raros | El firmware los convierte a ASCII; si ves `?`, el carácter no está en la tabla de `asciiFor()`. |
| Todo va lento o a tirones | Baja `--interval` a `0.5` o sube `FRAME_MS`; revisa que el cable USB sea bueno. |
| Se queda congelado tras desconectar | El script reintenta la conexión cada 2 s; al reconectar reenvía el estado. |
| Un botón no hace nada | Revisa GPIO → GND y el Monitor Serie: debe aparecer `CMD:DATETIME`, `CMD:WEATHER` o `CMD:PLAYPAUSE`. Pruébalo sin placa con `--test-buttons`. |
| El popup de hora/clima no aparece | Prueba `./host/run.sh --display console --test-buttons`. Si `zenity` no está, usá `--display notification` o instalá `zenity`. |
| Play/pausa no responde | `playerctl -l` para ver reproductores; forzá uno con `--player spotify`. Algunos reproductores (navegadores) no aceptan `play-pause`. |
| No aparece la letra con YouTube/Firefox | El navegador manda metadatos raros (`CanalVEVO`, `Tema (Official Video)`). El programa los limpia solo y prueba varias combinaciones; si aun así no hay letra, esa canción no está en LRCLIB: usá un `.lrc` local con `--lrc`. |
| "Port busy" al subir el firmware | Cerrá el Monitor Serie, `run.sh` y el servicio `asistente-botones`; después reintentá. |
| El clima da otra ciudad | Fijá `--lat`, `--lon` y `--place` (o `WEATHER_LAT/LON/PLACE`). |

---

## 11. Ideas para ampliarlo

- **Pulsación larga** en PLAY/PAUSA para pasar de canción (`playerctl next`).
- **Más botones**: anterior/siguiente, subir/bajar volumen.
- **Barra de progreso** de la canción en la parte inferior.
- **Reloj permanente** en la OLED cuando no hay música (NTP por WiFi).
- **Carcasa** impresa en 3D con ventana para la OLED, botones y salida USB.
- **Vúmetro** con un micrófono I2S o con los datos de volumen de MPRIS.

---

## Notas

- Las letras se obtienen de **LRCLIB**, que es una base de datos pública y
  gratuita. Úsala de forma razonable (el script cachea las respuestas en
  `~/.cache/letras-oled/` para no repetir peticiones).
- La letra de `tools/demo.lrc` es inventada para este proyecto.
- Licencia del código: **MIT**. Haz con él lo que quieras.
