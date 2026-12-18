// Comprueba a que direccion I2C responde la pantalla OLED.
// Sube este sketch y abre el Monitor Serie a 115200 baudios.
//
// Si no aparece nada: revisa VCC (3V3), GND, SDA y SCL.
// Si aparece 0x3D en vez de 0x3C, cambia OLED_ADDR en lyrics_oled.ino.

#include <Wire.h>

// ESP32-C3 Super Mini / ESP32-S3 usan SDA=8, SCL=9.
// ESP32 clasico usa SDA=21, SCL=22.
#if defined(CONFIG_IDF_TARGET_ESP32C3)
  #define I2C_SDA 8
  #define I2C_SCL 9
#else
  #define I2C_SDA 21
  #define I2C_SCL 22
#endif

void setup() {
  Serial.begin(115200);
  delay(500);
  Wire.begin(I2C_SDA, I2C_SCL);

  Serial.println();
  Serial.println("=== Escaner I2C (SDA=" + String(I2C_SDA) +
                 ", SCL=" + String(I2C_SCL) + ") ===");

  uint8_t found = 0;
  for (uint8_t addr = 1; addr < 127; addr++) {
    Wire.beginTransmission(addr);
    if (Wire.endTransmission() == 0) {
      found++;
      Serial.printf("Dispositivo en 0x%02X", addr);
      if (addr == 0x3C || addr == 0x3D) {
        Serial.print("   <-- OLED SSD1306");
      }
      Serial.println();
    }
    delay(2);
  }

  if (found == 0) {
    Serial.println("No se encontro nada. Revisa el cableado y la alimentacion.");
  } else {
    Serial.printf("%u dispositivo(s) encontrados.\n", found);
  }
}

void loop() {
  delay(1000);
}
