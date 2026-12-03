\/*
  Server Room Monitor: Level 2 firmware (Wi-Fi + HTTPS to the Render server)

  - Reads temperature and humidity (DHT22 or SHT31) every SEND_INTERVAL_MS
  - Keeps the LOCAL alarm (LEDs + buzzer) working with or without Wi-Fi
  - Sends JSON to  <SERVER_URL>/api/ingest  with an X-API-Key header
  - Reconnects to Wi-Fi automatically, restarts itself if the network stays down

  Libraries (Arduino Library Manager):
    DHT22 : "DHT sensor library" (Adafruit) + "Adafruit Unified Sensor"
    SHT31 : "Adafruit SHT31 Library" + "Adafruit BusIO"
  Board: ESP32 Dev Module
*/
#include <WiFi.h>
#include <HTTPClient.h>
#include <WiFiClientSecure.h>
#include "config.h"

#include <Wire.h>
#include <hd44780.h>
#include <hd44780ioClass/hd44780_I2Cexp.h>
#include "DHT.h"

#define DHTPIN 4
#define DHTTYPE DHT11

DHT dht(DHTPIN, DHTTYPE);
hd44780_I2Cexp lcd;

unsigned long lastSend = 0;
unsigned long wifiDownSince = 0;
const unsigned long WIFI_RESTART_AFTER_MS = 5UL * 60UL * 1000UL;   // reboot if offline for 5 minutes

// ------------------------------------------------------------------ sensor
bool readSensor(float &t, float &h) {
  for (int attempt = 0; attempt < 3; attempt++) {
#if defined(SENSOR_DHT22)
    h = dht.readHumidity();
    t = dht.readTemperature();
#else
    t = sht31.readTemperature();
    h = sht31.readHumidity();
#endif
    if (!isnan(t) && !isnan(h) && t > -40 && t < 85 && h >= 0 && h <= 100) {
      t += TEMP_OFFSET_C;
      h += RH_OFFSET_PCT;
      if (h > 100) h = 100;
      if (h < 0) h = 0;
      return true;
    }
    delay(2100);   // the DHT22 needs about 2 s between reads
  }
  return false;
}

// ------------------------------------------------------------------ local alarm
void setLeds(bool ok, bool warn, bool crit) {
  digitalWrite(PIN_LED_OK, ok);
  digitalWrite(PIN_LED_WARN, warn);
  digitalWrite(PIN_LED_CRIT, crit);
}

void localAlarm(float t, float h) {
  bool crit = (t > T_CRIT_HIGH);
  bool warn = (t > T_WARN_HIGH) || (t < T_WARN_LOW) || (h < RH_WARN_LOW) || (h > RH_WARN_HIGH);
  if (crit) {
    setLeds(false, false, true);
    digitalWrite(PIN_BUZZER, HIGH);
  } else if (warn) {
    setLeds(false, true, false);
    digitalWrite(PIN_BUZZER, LOW);
  } else {
    setLeds(true, false, false);
    digitalWrite(PIN_BUZZER, LOW);
  }
}

// ------------------------------------------------------------------ Wi-Fi
bool connectWifi(unsigned long timeoutMs) {
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.print("Connecting to Wi-Fi");
  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < timeoutMs) {
    delay(500);
    Serial.print(".");
  }
  Serial.println();
  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("Connected, IP ");
    Serial.println(WiFi.localIP());
    return true;
  }
  Serial.println("Wi-Fi connect failed");
  return false;
}

void keepWifiAlive() {
  if (WiFi.status() == WL_CONNECTED) {
    wifiDownSince = 0;
    return;
  }
  if (wifiDownSince == 0) wifiDownSince = millis();
  static unsigned long lastTry = 0;
  if (millis() - lastTry > 15000) {
    lastTry = millis();
    Serial.println("Wi-Fi lost, reconnecting...");
    WiFi.disconnect();
    WiFi.begin(WIFI_SSID, WIFI_PASS);
  }
  if (millis() - wifiDownSince > WIFI_RESTART_AFTER_MS) {
    Serial.println("Wi-Fi down too long, restarting");
    ESP.restart();
  }
}

// ------------------------------------------------------------------ server
bool postReading(float t, float h) {
  if (WiFi.status() != WL_CONNECTED) return false;

  char body[160];
  snprintf(body, sizeof(body),
           "{\"node_id\":\"%s\",\"temp\":%.2f,\"rh\":%.1f,\"rssi\":%d}",
           NODE_ID, t, h, WiFi.RSSI());

  // NOTE: setInsecure() skips certificate checking. Fine for a student project; for production,
  // load the server's root CA with client.setCACert(...) instead.
  WiFiClientSecure client;
  client.setInsecure();
  HTTPClient http;
  String url = String(SERVER_URL) + "/api/ingest";
  if (!http.begin(client, url)) {
    Serial.println("http.begin failed");
    return false;
  }
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-API-Key", API_KEY);
  http.setTimeout(25000);   // a sleeping Render free instance can take 30-60 s to wake up

  int code = http.POST((uint8_t *)body, strlen(body));
  Serial.printf("POST %s -> %d\n", body, code);
  http.end();
  return code == 200;
}

// ------------------------------------------------------------------ Arduino
void setup() {
  Serial.begin(115200);
  delay(500);
  pinMode(PIN_LED_OK, OUTPUT);
  pinMode(PIN_LED_CRIT, OUTPUT);
  pinMode(PIN_BUZZER, OUTPUT);
 

#if defined(SENSOR_DHT22)
  dht.begin();
#else
  Wire.begin(21, 22);
  if (!sht31.begin(0x44)) Serial.println("SHT31 not found, check wiring");
#endif

  connectWifi(20000);
  lastSend = millis() - SEND_INTERVAL_MS;   // send the first reading right away
}

void loop() {
  keepWifiAlive();

  if (millis() - lastSend >= SEND_INTERVAL_MS) {
    lastSend = millis();
    float t, h;
    if (readSensor(t, h)) {
      Serial.printf("T=%.2f C  RH=%.1f %%\n", t, h);
      localAlarm(t, h);          // always runs, independent of the network
      if (!postReading(t, h)) {
        Serial.println("upload failed (will try again next cycle)");
      }
    } else {
      Serial.println("sensor read failed");
      setLeds(false, true, false);
    }
  }
  delay(50);
  lcd.setCursor(0, 0);
  lcd.print("Temp: ");
  lcd.print(t, 0);
  lcd.print((char)223);
  lcd.print("C   ");

  lcd.setCursor(0, 1);
  lcd.print("Humidity: ");
  lcd.print(h, 0);
  lcd.print("%  ");

  delay(2000);
}
}