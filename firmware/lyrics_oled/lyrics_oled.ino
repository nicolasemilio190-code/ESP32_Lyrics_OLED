/*
 * =====================================================================
 *  LETRAS OLED  -  ESP32 + pantalla SSD1306 (I2C)
 * =====================================================================
 *  Muestra por la pantalla OLED la letra de la cancion que suena en
 *  el ordenador. El PC le envia el texto por USB (puerto serie) con
 *  un protocolo de lineas de texto sencillo.
 *
 *  Protocolo (una orden por linea, terminada en '\n'):
 *    T:<texto>   Titulo de la cancion (se guarda; ya no se dibuja)
 *    A:<texto>   Artista (se guarda; ya no se dibuja)
 *    L:<texto>   Linea de letra actual (vacio = borrar)
 *    S:<0|1>     Estado: 1 sonando, 0 en pausa
 *    D:<hora>|<fecha>            Panel de hora y fecha (14 s)
 *    W:<temp>|<detalle>|<pie>    Panel del clima (14 s)
 *    V:<0-255>   Brillo de la pantalla
 *    C:          Limpiar todo y volver a la pantalla de espera
 *    PING        Responde "PONG"
 *
 *  La letra ocupa toda la pantalla. Los paneles de hora/clima la tapan unos
 *  segundos y despues vuelve sola. Sin musica se muestra un reloj grande con
 *  la ultima hora que envio el PC.
 *
 *  Al arrancar el ESP32 envia "RDY 1" por el puerto serie.
 *
 *  Botones (a GND, usan el pull-up interno):
 *    ESP32-C3 Super Mini: GPIO 4 (HORA), GPIO 5 (CLIMA), GPIO 6 (PLAY/PAUSA)
 *    ESP32 clasico:       GPIO 4 (HORA), GPIO 5 (CLIMA), GPIO 13 (PLAY/PAUSA)
 *
 *  Conexionado (modulo OLED I2C de 4 pines):
 *    ESP32-C3 Super Mini (por defecto en este sketch):
 *      OLED VCC -> 3V3
 *      OLED GND -> GND
 *      OLED SDA -> GPIO 8   (comparte pin con el LED integrado)
 *      OLED SCL -> GPIO 9   (comparte pin con el boton BOOT)
 *    ESP32 clasico:
 *      OLED SDA -> GPIO 21
 *      OLED SCL -> GPIO 22
 *  Direccion I2C habitual: 0x3C (algunos modulos usan 0x3D).
 *
 *  Librerias necesarias (Arduino IDE -> Gestor de librerias):
 *    - Adafruit SSD1306
 *    - Adafruit GFX Library
 *    - Adafruit BusIO (se instala como dependencia)
 *
 *  Placa ESP32-C3 Super Mini: selecciona "ESP32C3 Dev Module" (o
 *  "Nologo ESP32C3 Super Mini") y activa "USB CDC On Boot: Enabled".
 *  En un ESP32 clasico: "ESP32 Dev Module". Los pines se eligen solos
 *  segun la placa con la que compilas.
 * =====================================================================
 */

#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>

// ---------------------------- Ajustes -------------------------------

#define SCREEN_WIDTH   128
#define SCREEN_HEIGHT   64
#define OLED_ADDR      0x3C   // 0x3D si tu modulo no responde
#define OLED_RESET     -1

// Pines segun la placa. En el ESP32-C3 Super Mini se usan GPIO 8/9 para
// I2C (pines habituales de la placa) y GPIO 4/5/6 para los botones.
// En el ESP32 clasico se mantienen GPIO 21/22 y GPIO 4/5/13.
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

#define SERIAL_BAUD    115200
#define BOTON_DEBOUNCE_MS 40

// La letra va siempre en grande: 12x16 px por caracter, 4 renglones por
// pantalla (un cuarto de pantalla cada uno). Si una frase no entra, se
// desplaza verticalmente.
#define COLS_GRANDE    (SCREEN_WIDTH / (6 * 2))
#define TEXT_COLS      21                      // columnas maximas de cualquier texto
#define MAX_WRAP_LINES 30

#define FRAME_MS       40      // ~25 fotogramas por segundo

// Velocidades de animacion (pixeles por segundo) y pausas (ms)
#define LYRIC_SPEED    14.0f
#define PAUSE_TOP      1400
#define PAUSE_BOTTOM   1400

// Paneles de hora y clima: se muestran unos segundos y vuelven a la letra.
#define PANEL_MS       14000

#define RX_MAX         300     // longitud maxima de una orden recibida

// --------------------------- Variables ------------------------------

Adafruit_SSD1306 display(SCREEN_WIDTH, SCREEN_HEIGHT, &Wire, OLED_RESET);

char gTitle[96]   = "";
char gArtist[64]  = "";
char gLyric[260]  = "";

// Panel informativo: D:<hora>|<fecha>  o  W:<temp>|<detalle>|<pie>
#define PANEL_NINGUNO 0
#define PANEL_HORA    1
#define PANEL_CLIMA   2

char     gPanelLinea1[24] = "";   // "14:32" o "22 °C"
char     gPanelLinea2[64] = "";   // fecha o condicion
char     gPanelLinea3[64] = "";   // pie opcional
char     gFecha[48]       = "";   // ultima fecha recibida (para la espera)
uint8_t  gPanelTipo = PANEL_NINGUNO;
uint32_t gPanelHasta = 0;

// Reloj de fondo (para la pantalla de espera): ultima hora conocida.
uint8_t  gClockHour = 0;
uint8_t  gClockMin  = 0;
uint32_t gClockStamp = 0;
bool     gClockValid = false;

bool    gPlaying  = false;
bool    gHasTrack = false;
uint8_t gBrightness = 255;

char    gLines[MAX_WRAP_LINES][TEXT_COLS + 1];
uint8_t gLineCount = 0;
int16_t gTextHeight = 0;
uint8_t gLyricSize = 2;     // 2 = grande, 1 = chico
uint8_t gLyricCols = COLS_GRANDE;
int16_t gCharW = 12;
int16_t gCharH = 16;

float    gScroll = 0.0f;
int8_t   gScrollDir = 1;
uint32_t gScrollPauseUntil = 0;

uint32_t gLastFrame = 0;

char     gRx[RX_MAX + 1];
size_t   gRxLen = 0;
uint32_t gRxLastByte = 0;

// ---------------------------- Botones --------------------------------

class Boton {
 public:
  explicit Boton(uint8_t pin)
      : pin_(pin), anterior_(HIGH), ultimoCambio_(0) {}

  void begin() {
    pinMode(pin_, INPUT_PULLUP);
    anterior_ = digitalRead(pin_);
    ultimoCambio_ = millis();
  }

  // Devuelve true una sola vez por pulsacion (flanco HIGH -> LOW).
  bool pulsado() {
    bool actual = digitalRead(pin_);
    uint32_t ahora = millis();
    if (actual != anterior_ && (ahora - ultimoCambio_) >= BOTON_DEBOUNCE_MS) {
      ultimoCambio_ = ahora;
      anterior_ = actual;
      return actual == LOW;
    }
    return false;
  }

 private:
  uint8_t pin_;
  bool anterior_;
  uint32_t ultimoCambio_;
};

Boton botonHora(PIN_BOTON_HORA);
Boton botonClima(PIN_BOTON_CLIMA);
Boton botonPlay(PIN_BOTON_PLAY);

// ------------------------ Utilidades UTF-8 --------------------------

// Convierte un caracter Unicode en un caracter ASCII equivalente.
static uint8_t asciiFor(uint32_t cp) {
  switch (cp) {
    // Vocales con acento -> sin acento
    case 0x00E1: case 0x00E0: case 0x00E4: case 0x00E2: case 0x00E5:
    case 0x00E6: return 'a';
    case 0x00C1: case 0x00C0: case 0x00C4: case 0x00C2: case 0x00C5:
    case 0x00C6: return 'A';
    case 0x00E9: case 0x00E8: case 0x00EB: case 0x00EA: return 'e';
    case 0x00C9: case 0x00C8: case 0x00CB: case 0x00CA: return 'E';
    case 0x00ED: case 0x00EC: case 0x00EF: case 0x00EE: return 'i';
    case 0x00CD: case 0x00CC: case 0x00CF: case 0x00CE: return 'I';
    case 0x00F3: case 0x00F2: case 0x00F6: case 0x00F4: case 0x00F8: return 'o';
    case 0x00D3: case 0x00D2: case 0x00D6: case 0x00D4: case 0x00D8: return 'O';
    case 0x00FA: case 0x00F9: case 0x00FC: case 0x00FB: return 'u';
    case 0x00DA: case 0x00D9: case 0x00DC: case 0x00DB: return 'U';
    case 0x00F1: return 'n';
    case 0x00D1: return 'N';
    case 0x00E7: return 'c';
    case 0x00C7: return 'C';
    case 0x00FD: case 0x00FF: return 'y';
    case 0x00DD: return 'Y';

    // Signos y simbolos
    case 0x00BF: return '?';   // ¿
    case 0x00A1: return '!';   // ¡
    case 0x00AB: case 0x00BB: return '"';
    case 0x2018: case 0x2019: return '\'';
    case 0x201C: case 0x201D: return '"';
    case 0x2013: case 0x2014: return '-';
    case 0x2026: return '.';   // ... (los puntos se anaden aparte)
    case 0x20AC: return 'E';   // euro
    case 0x00B0: return 0xF8;   // grado (simbolo CP437)
    case 0x00D7: return 'x';
    case 0x00B7: return 0xFA;   // punto medio (simbolo CP437)
    case 0x266A: case 0x266B: return 0x0D;  // nota musical (CP437)
    case 0x00A0: return ' ';
    default: break;
  }
  if (cp >= 0x20 && cp < 0x7F) return (uint8_t)cp;
  if (cp < 0x20) return ' ';
  return '?';
}

// Convierte una cadena UTF-8 a ASCII simple (sin acentos ni simbolos raros).
static void utf8ToAscii(const char* src, char* dst, size_t dstSize) {
  size_t o = 0;
  const uint8_t* s = (const uint8_t*)src;
  while (*s && o + 1 < dstSize) {
    uint32_t cp = *s;
    if (cp < 0x80) {
      s++;
    } else if ((cp & 0xE0) == 0xC0 && s[1]) {
      cp = ((uint32_t)(s[0] & 0x1F) << 6) | (s[1] & 0x3F);
      s += 2;
    } else if ((cp & 0xF0) == 0xE0 && s[1] && s[2]) {
      cp = ((uint32_t)(s[0] & 0x0F) << 12) |
           ((uint32_t)(s[1] & 0x3F) << 6) | (s[2] & 0x3F);
      s += 3;
    } else if ((cp & 0xF8) == 0xF0 && s[1] && s[2] && s[3]) {
      cp = ((uint32_t)(s[0] & 0x07) << 18) |
           ((uint32_t)(s[1] & 0x3F) << 12) |
           ((uint32_t)(s[2] & 0x3F) << 6) | (s[3] & 0x3F);
      s += 4;
    } else {
      s++;  // byte invalido: se descarta
      continue;
    }

    uint8_t a = asciiFor(cp);
    if (a == ' ') {
      // Evita espacios duplicados
      if (o > 0 && dst[o - 1] == ' ') continue;
      if (o == 0) continue;
    }
    dst[o++] = (char)a;
  }
  while (o > 0 && dst[o - 1] == ' ') o--;
  dst[o] = '\0';
}

// --------------------------- Texto ----------------------------------

// Copia un texto saneando espacios y sin desbordar el destino.
// Devuelve true si el texto ha cambiado (para no reiniciar animaciones
// cuando el PC reenvia el mismo estado periodicamente).
static bool setText(char* dst, size_t size, const char* src) {
  static char tmp[260];
  if (size > sizeof(tmp)) size = sizeof(tmp);
  size_t o = 0;
  bool lastSpace = true;
  while (*src && o + 1 < size) {
    char c = *src++;
    if (c == '\r' || c == '\n' || c == '\t') c = ' ';
    if ((uint8_t)c < 0x20) continue;
    if (c == ' ') {
      if (lastSpace) continue;
      lastSpace = true;
    } else {
      lastSpace = false;
    }
    tmp[o++] = c;
  }
  while (o > 0 && tmp[o - 1] == ' ') o--;
  tmp[o] = '\0';

  if (strcmp(dst, tmp) == 0) return false;
  strcpy(dst, tmp);
  return true;
}

// Igual que setText pero convierte antes de UTF-8 a ASCII simple.
static bool setAscii(char* dst, size_t size, const char* src) {
  char ascii[128];
  utf8ToAscii(src, ascii, sizeof(ascii));
  return setText(dst, size, ascii);
}

// ------------------------- Ajuste de lineas -------------------------

static void wrapText(const char* src, uint8_t cols,
                     char out[][TEXT_COLS + 1], uint8_t maxLines, uint8_t& count) {
  count = 0;
  const char* p = src;
  while (*p && count < maxLines) {
    while (*p == ' ') p++;
    if (!*p) break;

    const char* lineStart = p;
    const char* lastSpace = nullptr;
    const char* q = p;
    uint8_t n = 0;

    while (*q && n < cols) {
      if (*q == ' ') lastSpace = q;
      q++;
      n++;
    }

    const char* lineEnd;
    if (*q == '\0') {
      lineEnd = q;
      p = q;
    } else if (lastSpace != nullptr) {
      lineEnd = lastSpace;
      p = lastSpace + 1;
    } else {
      lineEnd = q;   // palabra mas larga que la pantalla: corte duro
      p = q;
    }

    while (lineEnd > lineStart && lineEnd[-1] == ' ') lineEnd--;
    size_t len = (size_t)(lineEnd - lineStart);
    if (len == 0) { p = lineStart + 1; continue; }
    if (len > cols) len = cols;

    memcpy(out[count], lineStart, len);
    out[count][len] = '\0';
    count++;
  }
}

static void rebuildLines() {
  char ascii[sizeof(gLyric)];
  utf8ToAscii(gLyric, ascii, sizeof(ascii));

  // Siempre en grande: 12x16 px por caracter (un cuarto de pantalla por
  // renglon). Si la frase no entra en 4 renglones, se desplaza sola.
  gLyricSize = 2;
  gLyricCols = COLS_GRANDE;
  gCharW = 6 * gLyricSize;
  gCharH = 8 * gLyricSize;
  wrapText(ascii, COLS_GRANDE, gLines, MAX_WRAP_LINES, gLineCount);
  gTextHeight = (int16_t)gLineCount * gCharH;
}

static void resetScroll() {
  gScroll = 0.0f;
  gScrollDir = 1;
  gScrollPauseUntil = millis() + PAUSE_TOP;
}

// --------------------------- Pantalla -------------------------------

static void drawNote(int16_t x, int16_t y) {
  display.fillCircle(x + 2, y + 11, 3, SSD1306_WHITE);   // cabeza
  display.fillRect(x + 4, y, 2, 11, SSD1306_WHITE);      // tallo
  display.fillRect(x + 6, y, 6, 2, SSD1306_WHITE);       // bandera
  display.drawLine(x + 11, y + 1, x + 13, y + 5, SSD1306_WHITE);
}

static void drawCentered(const char* text, int16_t y, uint8_t size = 1) {
  int16_t w = (int16_t)strlen(text) * 6 * size;
  display.setTextSize(size);
  display.setCursor((SCREEN_WIDTH - w) / 2, y);
  display.print(text);
}

static void drawIdleScreen() {
  drawNote(SCREEN_WIDTH / 2 - 6, 2);
  drawCentered("Sin reproduccion", 34);
  drawCentered("Pon musica en el PC", 46);
  drawCentered("o pulsa HORA/CLIMA", 56);
}

// ---------------------------------------------------------------------
//  Paneles de hora y clima
// ---------------------------------------------------------------------

// Hora actual calculada desde la ultima sincronizacion con el PC.
static void clockNow(uint8_t& hh, uint8_t& mm) {
  uint32_t minutos = (millis() - gClockStamp) / 60000UL;
  uint32_t total = ((uint32_t)gClockHour * 60 + gClockMin + minutos) % 1440UL;
  hh = (uint8_t)(total / 60);
  mm = (uint8_t)(total % 60);
}

// Dibuja un texto corto envuelto en varias lineas, centrado horizontalmente.
static void drawCenteredBlock(const char* texto, int16_t y, uint8_t maxLineas) {
  if (!texto || !texto[0]) return;
  char lineas[3][TEXT_COLS + 1];
  uint8_t n = 0;
  wrapText(texto, TEXT_COLS, lineas, maxLineas, n);
  display.setTextSize(1);
  for (uint8_t i = 0; i < n; i++) {
    int16_t w = (int16_t)strlen(lineas[i]) * 6;
    display.setCursor((SCREEN_WIDTH - w) / 2, y + i * 9);
    display.print(lineas[i]);
  }
}

static void drawPanelHora() {
  uint8_t hh, mm;
  clockNow(hh, mm);
  char hora[8];
  snprintf(hora, sizeof(hora), "%02u:%02u", hh, mm);
  drawCentered(hora, 6, 3);
  drawCenteredBlock(gPanelLinea2, 38, 2);
}

static void drawPanelClima() {
  drawCentered(gPanelLinea1, 4, 3);
  drawCenteredBlock(gPanelLinea2, 34, 2);
  if (gPanelLinea3[0] && strlen(gPanelLinea3) <= TEXT_COLS) {
    drawCentered(gPanelLinea3, 56);
  }
}

static void drawPanel(uint32_t now) {
  if (gPanelTipo == PANEL_HORA) {
    drawPanelHora();
  } else if (gPanelTipo == PANEL_CLIMA) {
    drawPanelClima();
  }
}

static bool panelVisible(uint32_t now) {
  return gPanelTipo != PANEL_NINGUNO && (int32_t)(now - gPanelHasta) < 0;
}

// Pantalla de espera con reloj grande (si el PC ya mando la hora).
static void drawClockScreen() {
  if (!gClockValid) {
    drawIdleScreen();
    return;
  }
  uint8_t hh, mm;
  clockNow(hh, mm);
  char hora[8];
  snprintf(hora, sizeof(hora), "%02u:%02u", hh, mm);
  drawCentered(hora, 6, 3);
  if (gFecha[0]) {
    drawCenteredBlock(gFecha, 38, 2);
  } else {
    drawCentered("Sin musica", 40);
  }
}

static void drawLyrics(int16_t top, int16_t areaH) {
  if (gLineCount == 0) return;

  const int16_t x0 = (SCREEN_WIDTH - gLyricCols * gCharW) / 2;
  int16_t maxScroll = gTextHeight - areaH;

  if (maxScroll <= 0) {
    int16_t y = top + (areaH - gTextHeight) / 2;
    display.setTextSize(gLyricSize);
    for (uint8_t i = 0; i < gLineCount; i++) {
      display.setCursor(x0, y + i * gCharH);
      display.print(gLines[i]);
    }
    return;
  }

  int16_t base = top - (int16_t)(gScroll + 0.5f);
  display.setTextSize(gLyricSize);
  for (uint8_t i = 0; i < gLineCount; i++) {
    int16_t y = base + i * gCharH;
    if (y + gCharH <= top || y >= top + areaH) continue;
    display.setCursor(x0, y);
    display.print(gLines[i]);
  }
}

static void updateScroll(uint32_t now, int16_t areaH) {
  int16_t maxScroll = gTextHeight - areaH;
  if (maxScroll <= 0) {
    gScroll = 0;
    return;
  }
  if (now < gScrollPauseUntil) return;

  // La velocidad crece con el tamano de letra para que se lea igual.
  float velocidad = LYRIC_SPEED * gCharH / 8.0f;
  gScroll += gScrollDir * velocidad * (FRAME_MS / 1000.0f);
  if (gScroll >= maxScroll) {
    gScroll = maxScroll;
    gScrollDir = -1;
    gScrollPauseUntil = now + PAUSE_BOTTOM;
  } else if (gScroll <= 0) {
    gScroll = 0;
    gScrollDir = 1;
    gScrollPauseUntil = now + PAUSE_TOP;
  }
}

static void render(uint32_t now) {
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  display.cp437(true);

  // Un panel de hora/clima tapa la letra unos segundos.
  if (panelVisible(now)) {
    drawPanel(now);
    display.display();
    return;
  }

  if (!gHasTrack) {
    drawClockScreen();
    display.display();
    return;
  }

  updateScroll(now, SCREEN_HEIGHT);
  drawLyrics(0, SCREEN_HEIGHT);
  if (gLineCount == 0) {
    // Intro instrumental o linea vacia: una nota para no dejar la pantalla negra
    drawNote(SCREEN_WIDTH / 2 - 7, 24);
  }
  display.display();
}

// ---------------------------- Serie ---------------------------------

static void setBrightness(uint8_t value) {
  gBrightness = value;
  display.ssd1306_command(SSD1306_SETCONTRAST);
  display.ssd1306_command(value);
}

static void clearAll() {
  gTitle[0] = '\0';
  gArtist[0] = '\0';
  gLyric[0] = '\0';
  gLineCount = 0;
  gTextHeight = 0;
  gHasTrack = false;
  gPlaying = false;
  gPanelTipo = PANEL_NINGUNO;
  resetScroll();
}

// Copia el campo n-esimo de "a|b|c" (0, 1 o 2) a dst.
static void campoDe(const char* payload, uint8_t n, char* dst, size_t size) {
  uint8_t actual = 0;
  const char* p = payload;
  if (size == 0) return;
  dst[0] = '\0';
  while (*p) {
    const char* fin = strchr(p, '|');
    size_t len = fin ? (size_t)(fin - p) : strlen(p);
    if (actual == n) {
      if (len > size - 1) len = size - 1;
      memcpy(dst, p, len);
      dst[len] = '\0';
      return;
    }
    if (!fin) return;
    actual++;
    p = fin + 1;
  }
}

static void handleCommand(char* line) {
  if (line[0] == '\0') return;

  if (strcmp(line, "PING") == 0) {
    Serial.println("PONG");
    return;
  }
  if (strncmp(line, "HELLO", 5) == 0) {
    Serial.println("RDY 1");
    return;
  }
  if (line[1] != ':') return;

  char* payload = line + 2;
  char tmp[64];
  switch (line[0]) {
    case 'T':
      gHasTrack = true;
      setText(gTitle, sizeof(gTitle), payload);   // se guarda, no se dibuja
      break;
    case 'A':
      setText(gArtist, sizeof(gArtist), payload);
      break;
    case 'L':
      if (setText(gLyric, sizeof(gLyric), payload)) {
        rebuildLines();
        resetScroll();
      }
      break;
    case 'S':
      gPlaying = (payload[0] == '1');
      break;
    case 'D': {   // D:<hora>|<fecha>
      campoDe(payload, 0, tmp, sizeof(tmp));
      setAscii(gPanelLinea1, sizeof(gPanelLinea1), tmp);
      campoDe(payload, 1, tmp, sizeof(tmp));
      setAscii(gPanelLinea2, sizeof(gPanelLinea2), tmp);
      setAscii(gFecha, sizeof(gFecha), tmp);

      int hh = atoi(gPanelLinea1);
      const char* dosPuntos = strchr(gPanelLinea1, ':');
      int mm = dosPuntos ? atoi(dosPuntos + 1) : 0;
      if (hh >= 0 && hh < 24 && mm >= 0 && mm < 60) {
        gClockHour = (uint8_t)hh;
        gClockMin = (uint8_t)mm;
        gClockStamp = millis();
        gClockValid = true;
      }
      gPanelTipo = PANEL_HORA;
      gPanelHasta = millis() + PANEL_MS;
      break;
    }
    case 'W': {   // W:<temp>|<detalle>|<pie>
      campoDe(payload, 0, tmp, sizeof(tmp));
      setAscii(gPanelLinea1, sizeof(gPanelLinea1), tmp);
      campoDe(payload, 1, tmp, sizeof(tmp));
      setAscii(gPanelLinea2, sizeof(gPanelLinea2), tmp);
      campoDe(payload, 2, tmp, sizeof(tmp));
      setAscii(gPanelLinea3, sizeof(gPanelLinea3), tmp);
      gPanelTipo = PANEL_CLIMA;
      gPanelHasta = millis() + PANEL_MS;
      break;
    }
    case 'V': {
      int v = atoi(payload);
      if (v < 0) v = 0;
      if (v > 255) v = 255;
      setBrightness((uint8_t)v);
      break;
    }
    case 'C':
      clearAll();
      break;
    default:
      break;
  }
}

// Lee los tres botones y avisa a la PC. Se llama en cada vuelta del loop,
// asi la respuesta es inmediata aunque la pantalla se refresque aparte.
static void pollButtons() {
  if (botonHora.pulsado())  Serial.println(F("CMD:DATETIME"));
  if (botonClima.pulsado()) Serial.println(F("CMD:WEATHER"));
  if (botonPlay.pulsado())  Serial.println(F("CMD:PLAYPAUSE"));
}

static void readSerial() {
  uint32_t now = millis();
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    gRxLastByte = now;
    if (c == '\r') continue;
    if (c == '\n') {
      gRx[gRxLen] = '\0';
      handleCommand(gRx);
      gRxLen = 0;
      continue;
    }
    if (gRxLen < RX_MAX) {
      gRx[gRxLen++] = c;
    } else {
      // Linea demasiado larga: se descarta hasta el siguiente salto
      gRxLen = 0;
    }
  }
  // Si llega una linea a medias y pasa mucho tiempo, se descarta
  if (gRxLen > 0 && (now - gRxLastByte) > 1500) {
    gRxLen = 0;
  }
}

// ----------------------------- Setup --------------------------------

void setup() {
  Serial.begin(SERIAL_BAUD);
#if defined(ARDUINO_USB_CDC_ON_BOOT) && ARDUINO_USB_CDC_ON_BOOT
  Serial.setTxTimeoutMs(0);   // no bloquear si el USB no esta conectado
#endif

  Wire.begin(I2C_SDA, I2C_SCL);
  Wire.setClock(400000);

  if (!display.begin(SSD1306_SWITCHCAPVCC, OLED_ADDR)) {
    Serial.println("ERR:OLED");
#if defined(LED_BUILTIN) && !defined(CONFIG_IDF_TARGET_ESP32C3)
    pinMode(LED_BUILTIN, OUTPUT);
#endif
    while (true) {
      Serial.println("ERR:OLED (revisa SDA/SCL/direccion 0x3C)");
#if defined(LED_BUILTIN) && !defined(CONFIG_IDF_TARGET_ESP32C3)
      // En el C3 Super Mini GPIO8 es el LED integrado pero tambien SDA:
      // no se toca para no interferir con el bus I2C.
      digitalWrite(LED_BUILTIN, !digitalRead(LED_BUILTIN));
#endif
      delay(1000);
    }
  }

  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  display.cp437(true);

  // Pantalla de arranque
  display.setTextSize(2);
  display.setCursor(8, 6);
  display.print("LETRAS");
  display.setCursor(38, 28);
  display.print("OLED");
  display.setTextSize(1);
  drawCentered("ESP32 + SSD1306", 48);
  drawCentered("USB 115200", 56);
  display.display();
  delay(1200);

  display.clearDisplay();
  display.display();

  setBrightness(gBrightness);
  resetScroll();

  botonHora.begin();
  botonClima.begin();
  botonPlay.begin();

  Serial.println("RDY 1");
  gLastFrame = millis();
}

// ------------------------------ Loop --------------------------------

void loop() {
  readSerial();
  pollButtons();

  uint32_t now = millis();
  if (now - gLastFrame < FRAME_MS) return;
  gLastFrame = now;

  render(now);
}
