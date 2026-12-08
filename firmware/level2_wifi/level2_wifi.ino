/*
  ZypeXxx (Class G2D): Greenhouse Monitor with fire/smoke detection
  ESP32 + DHT11 + MQ-2 + I2C LCD + green/red LEDs + buzzer + 2 fans (via relays)

  Logic:
   - Exhaust fan (small): ON when humidity is high OR a little gas/smoke is found,
                          OFF when it settles.
   - Cooling fan (big):   ON when temperature is high, OFF when it cools down.
   - FIRE: temperature AND smoke rise rapidly (or smoke is very high and it is hot)
           -> cooling fan STOPS, exhaust ON, buzzer + red LED + LCD "FIRE ALERT".
           The alert is latched and clears after things stay calm for FIRE_CLEAR_MS.
   - Startup: project splash + a tune on the buzzer with flickering LEDs.
   - Everything works without Wi-Fi. Readings are uploaded to the server too.

  Libraries: "DHT sensor library" (Adafruit), "Adafruit Unified Sensor", "hd44780" (Bill Perry)
  Board: ESP32 Dev Module (arduino-esp32 core 2.x)
  Wiring: DHT11 data -> GPIO 4 | LCD SDA -> GPIO 21, SCL -> GPIO 22
          MQ-2 AO -> GPIO 34 (through a voltage divider!) | MQ-2 VCC -> VIN (5V), GND -> GND
          Cooling fan relay IN -> GPIO 26 | Exhaust fan relay IN -> GPIO 27
          Both relays are LOW-LEVEL TRIGGER, powered from 5V.
          Relay ON  = pin driven LOW.
          Relay OFF = pin released (INPUT), so the module's pull-up lifts it to 5V.
          Wire each fan on the relay's NO (normally open) terminal.
*/
#include <WiFi.h>
#include <HTTPClient.h>
#include <WiFiClientSecure.h>
#include <Wire.h>
#include <hd44780.h>
#include <hd44780ioClass/hd44780_I2Cexp.h>
#include "DHT.h"
#include "configure_header.h"

#define BLYNK_PRINT Serial
#include <BlynkSimpleEsp32.h>

// ================================================================== project info
const char *PROJECT_NAME = "ZypeXxx";
const char *CLASS_NAME   = "G2D";
struct Member { const char *name; const char *roll; };
const Member TEAM[] = {
  {"Aditya", "01"}, {"Harshita", "06"}, {"Himanshu", "07"}, {"Kartikey", "09"},
  {"Bharat", "23"}, {"Ishika", "26"},  {"Niti", "28"}
};
const int TEAM_N = sizeof(TEAM) / sizeof(TEAM[0]);

// ================================================================== pins
#define DHTPIN         4
#define DHTTYPE        DHT11
#define PIN_MQ2        34      // ADC1 pin (input only), works together with Wi-Fi
#define PIN_FAN_COOL   32   // big fan relay: cools when temperature is high
#define PIN_FAN_EXH    27      // small fan relay: exhaust (humidity / gas / fire)

// ================================================================== buzzer type
#define BUZZER_PASSIVE true    // true = passive buzzer (plays notes), false = active (beeps only)
#define BUZZER_CH      0       // ESP32 PWM channel used for the buzzer
const int ALARM_TONE_HZ = 2000;

// ================================================================== limits
// Alarm limits (red LED + buzzer when outside)
const float GH_TEMP_MIN = 18.0;   // deg C
const float GH_TEMP_MAX = 27.0;   // deg C
const float GH_RH_MIN   = 40.0;   // %
const float GH_RH_MAX   = 75.0;   // %

// Fan thresholds (ON/OFF gap = hysteresis, stops rapid switching)
const float FAN_COOL_TEMP_ON = 26.0;   // deg C  big fan
const float FAN_COOL_TEMP_OFF = 24.0;
const float FAN_EXH_RH_ON    = 70.0;   // %   exhaust fan
const float FAN_EXH_RH_OFF   = 65.0;

// MQ-2 gas levels are ADC counts ABOVE the clean-air baseline (0-4095). TUNE THESE.
const int GAS_LITTLE_ON  = 150;    // "a little gas/smoke" -> exhaust ON
const int GAS_LITTLE_OFF = 80;     // settled -> exhaust OFF
const int GAS_FIRE_ABS   = 1200;   // very high gas: fire if it is also hot

// Fire detection
const float FIRE_TEMP_RISE = 2.0;   // deg C rise within ~20 s counts as "rapid" (DHT11 is slow)
const int   FIRE_GAS_RISE  = 300;   // gas counts rise within ~20 s counts as "rapid"
const float FIRE_TEMP_ABS  = 40.0;  // deg C, used with GAS_FIRE_ABS
const unsigned long FIRE_CLEAR_MS = 60UL * 1000UL;  // calm for this long to clear the alert

// Timing
const unsigned long READ_INTERVAL_MS      = 2000;
const unsigned long WIFI_RESTART_AFTER_MS = 5UL * 60UL * 1000UL;
const int MQ2_WARMUP_S = 30;   // raise to 60-120 s for more stable readings

// ================================================================== globals
// ================= BLYNK PRIVATE TESTING
bool testingMode = false;

bool testCoolFan  = false;
bool testExhFan   = false;
bool testGreenLED = false;
bool testRedLED   = false;
bool testBuzzer   = false;

bool mq2Ready = false;

DHT dht(DHTPIN, DHTTYPE);
hd44780_I2Cexp lcd;
bool lcdOk = false;

unsigned long lastRead = 0, lastSend = 0, wifiDownSince = 0;

float lastT = NAN, lastH = NAN;
int   lastGas = 0;
bool  haveReading = false;

int  gasBaseline = 0;
bool gasElevated = false, tempHigh = false, humHigh = false;
bool fanCoolOn = false, fanExhOn = false;

bool fireActive = false;
unsigned long calmSince = 0;

const int HIST_N = 10;            // 10 samples x 2 s = 20 s window
float tHist[HIST_N];
int   gHist[HIST_N];
int   histPos = 0, histCount = 0;

// ================= BLYNK HANDLERS

BLYNK_WRITE(V10) {
  // Testing mode is enabled only while Blynk is connected.
  testingMode = (param.asInt() == 1);

  if (!testingMode) {
    testCoolFan = false;
    testExhFan = false;
    testGreenLED = false;
    testRedLED = false;
    testBuzzer = false;

    // Reset app switches
    Blynk.virtualWrite(V18, 0);
    Blynk.virtualWrite(V6, 0);
    Blynk.virtualWrite(V7, 0);
    Blynk.virtualWrite(V8, 0);
    Blynk.virtualWrite(V9, 0);
  }

  Serial.printf("Testing Mode: %s\n",
                testingMode ? "ON" : "OFF");
}

BLYNK_WRITE(V18) {
  testCoolFan = param.asInt() == 1;
}

BLYNK_WRITE(V6) {
  testExhFan = param.asInt() == 1;
}

BLYNK_WRITE(V7) {
  testGreenLED = param.asInt() == 1;
}

BLYNK_WRITE(V8) {
  testRedLED = param.asInt() == 1;
}

BLYNK_WRITE(V9) {
  testBuzzer = param.asInt() == 1;
}

// Every new Blynk connection starts in safe automatic mode.
BLYNK_CONNECTED() {
  testingMode = false;

  testCoolFan = false;
  testExhFan = false;
  testGreenLED = false;
  testRedLED = false;
  testBuzzer = false;

  Blynk.virtualWrite(V10, 0);
  Blynk.virtualWrite(V18, 0);
  Blynk.virtualWrite(V6, 0);
  Blynk.virtualWrite(V7, 0);
  Blynk.virtualWrite(V8, 0);
  Blynk.virtualWrite(V9, 0);

  Serial.println("Blynk connected - Automatic mode");
}

// ================================================================== LCD
void lcdShow(const char *line0, const char *line1) {
  if (!lcdOk) return;
  char buf[17];
  snprintf(buf, sizeof(buf), "%-16s", line0);
  lcd.setCursor(0, 0);
  lcd.print(buf);
  snprintf(buf, sizeof(buf), "%-16s", line1);
  lcd.setCursor(0, 1);
  lcd.print(buf);
}

// centered text
void lcdShowC(const char *a, const char *b) {
  char x[17], y[17];
  int la = strlen(a), lb = strlen(b);
  if (la > 16) la = 16;
  if (lb > 16) lb = 16;
  snprintf(x, sizeof(x), "%*s%s", (16 - la) / 2, "", a);
  snprintf(y, sizeof(y), "%*s%s", (16 - lb) / 2, "", b);
  lcdShow(x, y);
}

// Normal: 3 pages that change every 4 s. Problem: alert screen. Fire: blinking alert.
void updateDisplay(bool dhtOk, float t, float h, int gas, const char *status, bool warn) {
  char l0[24], l1[24];
  static bool blink = false;

  if (fireActive) {
    blink = !blink;
    if (blink) lcdShow("!! FIRE ALERT !!", "Cool OFF Exh ON");
    else       lcdShowC("SMOKE / HEAT", "EVACUATE !");
    return;
  }
  if (!dhtOk) {
    lcdShowC("DHT11 error", "Check wiring");
    return;
  }
  if (warn) {
    snprintf(l0, sizeof(l0), "! %s", status);
    snprintf(l1, sizeof(l1), "T%.0f%cC H%.0f%% G%d", t, 223, h, gas);
    lcdShow(l0, l1);
    return;
  }
  if (testingMode) {
    lcdShowC("PRIVATE MODE", "TESTING ACTIVE");
    return;
  }

  int page = (millis() / 4000) % 3;
  if (page == 0) {
    snprintf(l0, sizeof(l0), "Temp: %.1f%cC", t, 223);
    snprintf(l1, sizeof(l1), "Humidity: %.0f %%", h);
  } else if (page == 1) {
    snprintf(l0, sizeof(l0), "Gas level: %d", gas);
    snprintf(l1, sizeof(l1), "Fan C:%s E:%s", fanCoolOn ? "ON " : "OFF", fanExhOn ? "ON" : "OFF");
  } else {
    snprintf(l0, sizeof(l0), "Status: %s", status);
    snprintf(l1, sizeof(l1), "WiFi: %s", WiFi.status() == WL_CONNECTED ? "Online" : "Offline");
  }
  lcdShow(l0, l1);
}

// ================================================================== outputs
// Low-level-trigger relay on an ESP32 (3.3V logic, relay powered from 5V):
//   ON  = drive the pin LOW
//   OFF = release the pin (INPUT) so the module's own pull-up takes it to 5V
// Both relay boards are low-level trigger (tested), so both use this method.
// COOL_ACTIVE_HIGH is kept only in case the cooling board is ever swapped.
#define COOL_ACTIVE_HIGH false

void writeFan(int pin, bool on, bool activeHigh) {
  if (activeHigh) {
    pinMode(pin, OUTPUT);
    digitalWrite(pin, on ? HIGH : LOW);
  } else {
    if (on) {
      pinMode(pin, OUTPUT);
      digitalWrite(pin, LOW);
    } else {
      pinMode(pin, INPUT);
    }
  }
}

void setFans(bool cool, bool exh) {
  fanCoolOn = cool;
  fanExhOn = exh;
  writeFan(PIN_FAN_COOL, cool, COOL_ACTIVE_HIGH);
  writeFan(PIN_FAN_EXH,  exh,  false);
}

// ---- buzzer: passive = PWM tone, active = plain HIGH/LOW
void buzzerInit() {
  if (BUZZER_PASSIVE) {
    ledcSetup(BUZZER_CH, 2000, 8);
    ledcAttachPin(PIN_BUZZER, BUZZER_CH);
    ledcWriteTone(BUZZER_CH, 0);
  } else {
    digitalWrite(PIN_BUZZER, LOW);
  }
}

void buzzerTone(int hz) {          // hz = 0 means silent
  static int current = -1;
  if (hz == current) return;
  current = hz;
  if (BUZZER_PASSIVE) ledcWriteTone(BUZZER_CH, hz);
  else digitalWrite(PIN_BUZZER, hz > 0 ? HIGH : LOW);
}

void setAlarmOutputs(bool ok, bool alarm) {
  digitalWrite(PIN_LED_OK, ok);
  digitalWrite(PIN_LED_CRIT, alarm);
  buzzerTone(alarm ? ALARM_TONE_HZ : 0);
}

// ================================================================== sensors
bool readSensor(float &t, float &h) {
  for (int attempt = 0; attempt < 3; attempt++) {
    h = dht.readHumidity();
    t = dht.readTemperature();
    if (!isnan(t) && !isnan(h)) {
      t += TEMP_OFFSET_C;
      h += RH_OFFSET_PCT;
      if (h > 100) h = 100;
      if (h < 0) h = 0;
      return true;
    }
    delay(1000);   // DHT11 needs at least 1 s between reads
  }
  return false;
}

int readGasRaw() {
  long sum = 0;
  for (int i = 0; i < 8; i++) {
    sum += analogRead(PIN_MQ2);
    delay(2);
  }
  return (int)(sum / 8);
}

bool hyst(bool state, float v, float onAt, float offAt) {
  if (!state && v >= onAt) return true;
  if (state && v <= offAt) return false;
  return state;
}

// ================================================================== startup tune
struct Note { int hz; int ms; };
const Note TUNE[] = {            // opening of "Ode to Joy"
  {659, 180}, {659, 180}, {698, 180}, {784, 180},
  {784, 180}, {698, 180}, {659, 180}, {587, 180},
  {523, 180}, {523, 180}, {587, 180}, {659, 180},
  {659, 270}, {587,  90}, {587, 360}
};
const int TUNE_N = sizeof(TUNE) / sizeof(TUNE[0]);

void playStartupTune() {
  for (int i = 0; i < TUNE_N; i++) {
    bool even = (i % 2 == 0);
    digitalWrite(PIN_LED_OK, even);        // LEDs flicker alternately with each note
    digitalWrite(PIN_LED_CRIT, !even);
    buzzerTone(TUNE[i].hz);
    delay(TUNE[i].ms);
    buzzerTone(0);
    delay(30);
  }
  // finale: both LEDs flash together three times with a high note
  for (int k = 0; k < 3; k++) {
    digitalWrite(PIN_LED_OK, HIGH);
    digitalWrite(PIN_LED_CRIT, HIGH);
    buzzerTone(1047);
    delay(120);
    digitalWrite(PIN_LED_OK, LOW);
    digitalWrite(PIN_LED_CRIT, LOW);
    buzzerTone(0);
    delay(100);
  }
}

// ================================================================== startup screens
void showIntro() {
  lcdShowC(PROJECT_NAME, "Class G2D");
  playStartupTune();                       // tune + LED flicker while the splash is shown
  delay(500);
  lcdShowC("Team members", "name (roll no.)");
  delay(2500);
  for (int i = 0; i < TEAM_N; i += 2) {
    char l0[24], l1[24] = "";
    snprintf(l0, sizeof(l0), "%s (%s)", TEAM[i].name, TEAM[i].roll);
    if (i + 1 < TEAM_N) snprintf(l1, sizeof(l1), "%s (%s)", TEAM[i + 1].name, TEAM[i + 1].roll);
    lcdShow(l0, l1);
    delay(2000);
  }
}

void initSequence() {
  // 1. outputs self-test (LEDs + buzzer only; relays/fans stay OFF)
  lcdShow("Initializing...", "Alarm self-test");
  setAlarmOutputs(true, true);
  delay(300);
  setAlarmOutputs(false, false);
  delay(300);

  // 2. sensors
  lcdShow("Initializing...", "DHT11 + MQ-2");
  dht.begin();
  analogSetPinAttenuation(PIN_MQ2, ADC_11db);
  delay(1000);

  // 3. start Wi-Fi in the background while the MQ-2 warms up
  lcdShow("Initializing...", "Wi-Fi starting");
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Blynk.config(BLYNK_AUTH_TOKEN);
  delay(1000);

  // 4. MQ-2 warm-up countdown
  for (int s = MQ2_WARMUP_S; s > 0; s--) {
    char l1[20];
    snprintf(l1, sizeof(l1), "MQ-2 warming %2ds", s);
    lcdShow("Initializing...", l1);
    delay(1000);
  }

  // 5. calibrate clean-air baseline
  lcdShow("Calibrating MQ-2", "Keep air clean");
  long sum = 0;
  for (int i = 0; i < 20; i++) {
    sum += readGasRaw();
    delay(100);
  }
  gasBaseline = (int)(sum / 20);
  Serial.printf("MQ-2 baseline = %d\n", gasBaseline);
  mq2Ready = true;

  // 6. status
  lcdShow("Wi-Fi status", WiFi.status() == WL_CONNECTED ? "Connected" : "Offline (retry)");
  delay(1200);
  lcdShow("System ready", "Monitoring...");
  delay(1000);
}

// ================================================================== Wi-Fi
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

// ================================================================== server
bool postReading(float t, float h) {
  if (WiFi.status() != WL_CONNECTED) return false;

  char body[256];
  snprintf(body, sizeof(body),
           "{\"node_id\":\"%s\",\"temp\":%.2f,\"rh\":%.1f,\"gas\":%d,\"rssi\":%d,"
           "\"fan_cool\":%d,\"fan_exh\":%d,\"fire\":%d}",
           NODE_ID, t, h, lastGas, WiFi.RSSI(),
           fanCoolOn ? 1 : 0, fanExhOn ? 1 : 0, fireActive ? 1 : 0);

  // setInsecure() skips certificate checking: fine for a student project.
  WiFiClientSecure client;
  client.setInsecure();
  HTTPClient http;
  String url = String(SERVER_URL) + "api/ingest";
  if (!http.begin(client, url)) {
    Serial.println("http.begin failed");
    return false;
  }
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-API-Key", API_KEY);
  http.setTimeout(5000);    // short, so Blynk is not frozen for long

  int code = http.POST((uint8_t *)body, strlen(body));
  Serial.printf("POST %s -> %d\n", body, code);
  http.end();
  return code == 200;
}

void updateBlynkDashboard(bool dhtOk, float t, float h) {

  if (!Blynk.connected()) return;

  // Temperature and humidity
  if (dhtOk) {
    Blynk.virtualWrite(V11, t);
    Blynk.virtualWrite(V12, h);
  }

  // MQ-2 gas reading
  Blynk.virtualWrite(V13, lastGas);

  // Sensor status
  Blynk.virtualWrite(V14, dhtOk ? 1 : 0);
  Blynk.virtualWrite(V15, mq2Ready ? 1 : 0);

  // Actual LED output states
  Blynk.virtualWrite(V16, digitalRead(PIN_LED_OK));
  Blynk.virtualWrite(V17, digitalRead(PIN_LED_CRIT));
}

// ================================================================== main control
void controlCycle() {
  float t = NAN, h = NAN;
  bool dhtOk = readSensor(t, h);

  int gasDelta = readGasRaw() - gasBaseline;
  if (gasDelta < 0) gasDelta = 0;
  lastGas = gasDelta;

  gasElevated = hyst(gasElevated, gasDelta, GAS_LITTLE_ON, GAS_LITTLE_OFF);

  // ---- rapid-rise check: compare with the value from ~20 s ago
  bool histReady = (histCount >= HIST_N);
  float tRise = 0;
  int gRise = 0;
  if (histReady) {
    gRise = gasDelta - gHist[histPos];
    if (dhtOk && !isnan(tHist[histPos])) tRise = t - tHist[histPos];
  }
  tHist[histPos] = dhtOk ? t : NAN;
  gHist[histPos] = gasDelta;
  histPos = (histPos + 1) % HIST_N;
  if (histCount < HIST_N) histCount++;

  bool rapidTemp = dhtOk && (tRise >= FIRE_TEMP_RISE);
  bool rapidGas  = (gRise >= FIRE_GAS_RISE);
  bool fireNow = (rapidTemp && rapidGas) ||
                 (gasDelta >= GAS_FIRE_ABS && (!dhtOk || t >= FIRE_TEMP_ABS));

  // ---- fire latch
  if (fireNow) {
    if (!fireActive) {
      fireActive = true;
      lastSend = millis() - SEND_INTERVAL_MS;   // upload right away
      Serial.println("*** FIRE ALERT ***");
    }
    calmSince = 0;
  } else if (fireActive) {
    bool calm = (gasDelta < GAS_LITTLE_OFF) && (!dhtOk || t < FAN_COOL_TEMP_ON);
    if (calm) {
      if (calmSince == 0) calmSince = millis();
      if (millis() - calmSince >= FIRE_CLEAR_MS) {
        fireActive = false;
        Serial.println("Fire alert cleared");
      }
    } else {
      calmSince = 0;
    }
  }

  // ---- fans
  if (dhtOk) {
    tempHigh = hyst(tempHigh, t, FAN_COOL_TEMP_ON, FAN_COOL_TEMP_OFF);
    humHigh  = hyst(humHigh, h, FAN_EXH_RH_ON, FAN_EXH_RH_OFF);
  } else {
    tempHigh = false;
    humHigh = false;
  }

  bool wantCool;
  bool wantExh;

  if (testingMode) {
    wantCool = testCoolFan;
    wantExh = testExhFan;
  } else {
    wantCool = tempHigh;
    wantExh = humHigh || gasElevated;
  }

  // Fire safety always overrides manual controls.
  if (fireActive) {
    wantCool = false;
    wantExh = true;
  }

  setFans(wantCool, wantExh);

  // ---- alarm
  bool rangeAlarm = !dhtOk || t > GH_TEMP_MAX || t < GH_TEMP_MIN || h > GH_RH_MAX || h < GH_RH_MIN;
  bool alarm = fireActive || rangeAlarm;

  if (fireActive) {
    setAlarmOutputs(false, true);
  }
  else if (testingMode) {
    digitalWrite(PIN_LED_OK, testGreenLED);
    digitalWrite(PIN_LED_CRIT, testRedLED);

    buzzerTone(testBuzzer ? ALARM_TONE_HZ : 0);
  }
  else {
    setAlarmOutputs(!alarm, alarm);
  }

  // ---- LCD
  const char *status = "ALL OK";
  if (!dhtOk) status = "DHT ERROR";
  else if (t > GH_TEMP_MAX) status = "TEMP HIGH";
  else if (t < GH_TEMP_MIN) status = "TEMP LOW";
  else if (h > GH_RH_MAX) status = "HUMID HIGH";
  else if (h < GH_RH_MIN) status = "HUMID LOW";
  else if (gasElevated) status = "GAS FOUND";
  updateDisplay(dhtOk, t, h, gasDelta, status, rangeAlarm || gasElevated);

  if (dhtOk) {
    lastT = t;
    lastH = h;
    haveReading = true;
  } else {
    haveReading = false;
  }

  Serial.printf("T=%.1f RH=%.0f gas=%d (rise T%.1f G%d) cool=%d exh=%d fire=%d\n",
                t, h, gasDelta, tRise, gRise, fanCoolOn, fanExhOn, fireActive);
  updateBlynkDashboard(dhtOk, t, h);
}

// ================================================================== Arduino
void setup() {
  // Relays OFF before anything else (each board type has its own OFF level).
  setFans(false, false);

  Serial.begin(115200);
  delay(300);

  pinMode(PIN_LED_OK, OUTPUT);
  pinMode(PIN_LED_CRIT, OUTPUT);
  pinMode(PIN_BUZZER, OUTPUT);
  buzzerInit();
  setAlarmOutputs(false, false);

  for (int i = 0; i < HIST_N; i++) { tHist[i] = NAN; gHist[i] = 0; }

  Wire.begin(21, 22);
  int status = lcd.begin(16, 2);
  if (status) {
    Serial.printf("LCD init failed (code %d), check wiring/I2C address\n", status);
  } else {
    lcdOk = true;
    lcd.backlight();
  }

  showIntro();
  initSequence();

  lastRead = millis() - READ_INTERVAL_MS;
  lastSend = millis() - SEND_INTERVAL_MS;
}

void loop() {

  keepWifiAlive();

  // Blynk connection management
  if (WiFi.status() == WL_CONNECTED) {

    // Always call run(): it finishes the login and reconnects by itself
    Blynk.run();

    // Lost Blynk connection: disable manual mode
    if (!Blynk.connected() && testingMode) {
      testingMode = false;
      testCoolFan = false;
      testExhFan = false;
      testGreenLED = false;
      testRedLED = false;
      testBuzzer = false;
      Serial.println("Blynk disconnected - Automatic mode");
    }
  }
  else {
    // Wi-Fi unavailable: never retain manual testing mode
    testingMode = false;
    testCoolFan = false;
    testExhFan = false;
    testGreenLED = false;
    testRedLED = false;
    testBuzzer = false;
  }

  // Sensor monitoring
  if (millis() - lastRead >= READ_INTERVAL_MS) {
    lastRead = millis();
    controlCycle();
  }

  // Render uploads only in automatic mode
  if (!testingMode &&
      haveReading &&
      millis() - lastSend >= SEND_INTERVAL_MS) {

    lastSend = millis();

    if (!postReading(lastT, lastH)) {
      Serial.println("Upload failed");
    }
  }

  delay(50);

}
