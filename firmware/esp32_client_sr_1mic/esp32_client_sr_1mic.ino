/*
  Устройство на столе, версия 2: два микрофона и обработка звука ESP-SR (Espressif).

  Что изменилось по сравнению с esp32_client:
    - два микрофона INMP441 на одной шине I2S (левый и правый канал);
    - звук проходит через блок обработки ESP-SR (AFE):
        * BSS — разделение источников по двум микрофонам: голос гостя отделяется от фона и соседних разговоров;
        * VADNet — нейросетевой детектор голоса: устройство само понимает, когда гость начал и закончил говорить;
        * AGC — автоматическая громкость: тихий и громкий гость звучат одинаково;
        * AEC — подавление эха (настройка BARGE_IN): гость может перебить ответ голосом;
        * WakeNet «Hi ESP» (настройка USE_WAKEWORD, по умолчанию выключено: русских слов нет);
    - ПОКА ГОСТЬ МОЛЧИТ, НА СЕРВЕР НИЧЕГО НЕ ОТПРАВЛЯЕТСЯ. Звук уходит только во время речи
      (с запасом в начале, чтобы не обрезать первое слово). Сервер включает платное распознавание Яндекса
      только когда пришла речь, поэтому ожидание в тишине бесплатно.
  Вся остальная логика как раньше: кнопка, разговор, остановка кнопкой, приветствие при посадке гостей,
  вопрос текстом из Serial Monitor.

  ОДИН ИЛИ ДВА МИКРОФОНА: настройка MIC_COUNT. Пока второй микрофон не пришёл, MIC_COUNT = 1:
  вместо разделения источников работает шумоподавление, детектор голоса и громкость — как обычно.

  ТЕСТОВЫЕ КОМАНДЫ в Serial Monitor (115200, «Новая строка»):
    /tone     тестовый сигнал: проверить громкость и хрип динамика
    /vol 90   громкость ответа в процентах (5...200, по умолчанию 70)
    /mic      10 секунд показывать уровень микрофона (подобрать MIC_SHIFT)
    /say      сервер озвучит фразу — проверить громкость речи
    любой другой текст — вопрос помощнику текстом

  ПЛАТА: ESP32-S3 N16R8 (16 МБ флеш, 8 МБ PSRAM).
  Настройки Arduino IDE (Tools):
    Board:              ESP32S3 Dev Module
    Flash Size:         16MB (128Mb)
    PSRAM:              OPI PSRAM
    Partition Scheme:   ESP SR 16M (3MB APP/6MB SPIFFS/3.9MB MODEL)     <- обязательно, здесь хранятся модели
    USB CDC On Boot:    как раньше (Disabled для порта COM/UART, Enabled для порта USB)
  Ядро: esp32 by Espressif 3.x (проверено на 3.3.12). Библиотека: WebSockets (Markus Sattler).
  Модели ESP-SR (файл srmodels.bin) Arduino IDE зальёт в плату сама вместе с прошивкой.

  ПОДКЛЮЧЕНИЕ (два микрофона на одних проводах):
    INMP441 №1: VDD->3V3, GND->GND, SCK->GPIO4, WS->GPIO5, SD->GPIO6, L/R->GND   (левый канал)
    INMP441 №2: VDD->3V3, GND->GND, SCK->GPIO4, WS->GPIO5, SD->GPIO6, L/R->3V3   (правый канал)
    Микрофоны лучше разнести на 4-7 см друг от друга, отверстиями в одну сторону.
    Усилитель MAX98357A и кнопка — как раньше (BCLK 15, LRC 16, DIN 17, кнопка GPIO7 на GND).

  ВАЖНО: нужен обновлённый сервер (server.py с поддержкой "vad"), иначе Яндекс оборвёт распознавание,
  пока гость молчит.
*/

#include <WiFi.h>
#include <Preferences.h>
#include "esp_system.h"
#include <WebSocketsClient.h>
#include <ESP_I2S.h>
#include <ESP_SR.h>            // подключаем, чтобы Arduino IDE залила модели ESP-SR (srmodels.bin) в плату

extern "C" {
#include "esp_afe_sr_models.h"
#include "esp_afe_config.h"
#include "model_path.h"
}

// ======================= НАСТРОЙКИ: ЗАПОЛНИТЕ =======================
const char *WIFI_SSID     = "ИМЯ_ВАШЕЙ_СЕТИ";     // сеть 2,4 ГГц
const char *WIFI_PASSWORD = "ПАРОЛЬ_СЕТИ";

const char *SERVER_HOST   = "81-26-176-15.sslip.io";   // адрес сервера без https://
const uint16_t SERVER_PORT = 443;
const bool USE_SSL        = true;                 // true для облака, false для сервера на своём компьютере
const char *DEVICE_TOKEN  = "ПАРОЛЬ_УСТРОЙСТВА";   // пароль устройств (sudo bash deploy/show-links.sh)

const int TABLE_NUMBER    = 5;
const bool CONVERSATION   = true;                 // после ответа слушать снова

// Возможности ESP-SR
const bool BARGE_IN       = false;   // true: гость может перебить ответ голосом (включается AEC). Экспериментально:
                                     //       проверьте в зале, не срабатывает ли от музыки и соседей
const bool USE_WAKEWORD   = false;   // true: разговор начинается и по фразе «Hi ESP» (английская, русских нет)
const bool AFE_HIGH_PERF  = false;   // true: более качественная, но более тяжёлая обработка звука
const int  MIC_COUNT      = 1;       // сколько микрофонов подключено: 1 или 2
                                     //   1: шумоподавление + детектор голоса (L/R микрофона на GND)
                                     //   2: разделение источников BSS + детектор голоса (второй микрофон L/R на 3V3)

// Кнопка на GPIO7. Какая у вас:
//   0 — обычная механическая кнопка (между GPIO7 и GND)
//   1 — сенсорный модуль TTP223 (VCC→3V3, GND→GND, I/O→GPIO7)            ← рекомендую
//   2 — встроенный сенсор ESP32-S3: к GPIO7 провод и медная/фольговая площадка под крышкой, без модуля
const int  BUTTON_TYPE    = 0;   // сейчас: обычная кнопка между GPIO7 и GND
const float TOUCH_SENS    = 1.15;    // только для типа 2: во сколько раз должно вырасти показание при касании.
                                     // Срабатывает само — увеличьте (1.25); не срабатывает — уменьшите (1.08).
                                     // Подобрать: команда /touch в Serial Monitor
// =====================================================================

// ---------- Пины ----------
const int MIC_SCK = 4, MIC_WS = 5, MIC_SD = 6;        // оба INMP441
const int SPK_BCLK = 15, SPK_LRC = 16, SPK_DIN = 17;  // MAX98357A
const int BTN_PIN = 7;                                // GPIO7 = сенсорный канал T7 у ESP32-S3

// ---------- Звук ----------
const uint32_t SAMPLE_RATE = 16000;
const int MIC_SHIFT = 15;                 // 32-битный отсчёт микрофона -> 16 бит (меньше = громче). 14 давало перегруз
int playVolume = 70;                      // громкость ответа, %. Команда /vol N в Serial Monitor меняет и запоминает её
const uint32_t NO_SPEECH_MS = 6000;       // если гость так и не заговорил: ход окончен (бесплатно)
const uint32_t END_SILENCE_MS = 800;      // столько тишины после речи = гость договорил
const uint32_t MAX_SPEECH_MS = 15000;     // самая длинная фраза
const uint32_t BARGE_IN_MS = 400;         // столько речи гостя во время ответа = перебил
const uint32_t REPLY_TIMEOUT_MS = 25000;  // ждём ответ сервера; отсчёт заново после каждого проигрывания
const uint32_t READY_TIMEOUT_MS = 15000;
const size_t RX_BUF_BYTES = 16000 * 2 * 40;   // буфер ответа: до 40 секунд (приветствие длинное)

Preferences prefs;                        // память платы: здесь хранится громкость
I2SClass micI2S;
I2SClass spkI2S;
WebSocketsClient ws;

// ---------- ESP-SR ----------
const esp_afe_sr_iface_t *afe = nullptr;
esp_afe_sr_data_t *afeData = nullptr;
int feedChunk = 0, feedChannels = 0;
volatile bool gMicRun = false;        // кормим ли AFE звуком с микрофонов
volatile bool gFeedIdle = true;
volatile int32_t gMicPeak = 0;        // самый громкий отсчёт микрофона с прошлого замера (для настройки MIC_SHIFT)

// кольцевой буфер «что играет динамик» — опорный сигнал для подавления эха
const int REF_LEN = 16384;
int16_t *refBuf = nullptr;
volatile uint32_t refW = 0, refR = 0;

// ---------- Состояние ----------
enum State { IDLE, WAIT_READY, STREAMING, WAIT_REPLY };
enum PlayResult { PLAY_DONE = 0, PLAY_BUTTON = 1, PLAY_VOICE = 2 };
State state = IDLE;
uint32_t stateSince = 0;
bool convoActive = false;

volatile bool gReady = false, gFinal = false, gReplyGot = false, gDone = false, gPlayReady = false;
volatile bool gTurnEnd = false, gNextListen = false, gError = false;

uint8_t *rxBuf = nullptr;
size_t rxLen = 0;

// ---------- Разбор JSON без библиотек ----------
static const char *findIn(const char *p, size_t len, const char *needle) {
  size_t n = strlen(needle);
  if (n == 0 || len < n) return nullptr;
  for (size_t i = 0; i + n <= len; i++)
    if (memcmp(p + i, needle, n) == 0) return p + i;
  return nullptr;
}

static bool msgIs(const char *p, size_t len, const char *type) {
  const char *t = findIn(p, len < 80 ? len : 80, "\"type\"");
  if (!t) return false;
  t += 6;
  while (*t == ' ' || *t == ':') t++;
  char key[40];
  snprintf(key, sizeof(key), "\"%s\"", type);
  return strncmp(t, key, strlen(key)) == 0;
}

inline int16_t clamp16(int32_t v) {
  if (v > 32767) return 32767;
  if (v < -32768) return -32768;
  return (int16_t)v;
}

// ---------- Кнопка: механическая, TTP223 или встроенный сенсор ----------
uint32_t touchBase = 0;

void btnSetup() {
  if (BUTTON_TYPE == 0) pinMode(BTN_PIN, INPUT_PULLUP);
  else if (BUTTON_TYPE == 1) pinMode(BTN_PIN, INPUT_PULLDOWN);
  else {
    // запоминаем показание без касания (в этот момент кнопку не трогать)
    uint64_t sum = 0;
    for (int i = 0; i < 32; i++) { sum += touchRead(BTN_PIN); delay(5); }
    touchBase = sum / 32;
    Serial.printf("Сенсор: показание без касания %u, порог %u\n", (unsigned)touchBase, (unsigned)(touchBase * TOUCH_SENS));
  }
}

bool btnDown() {
  if (BUTTON_TYPE == 0) return digitalRead(BTN_PIN) == LOW;
  if (BUTTON_TYPE == 1) return digitalRead(BTN_PIN) == HIGH;      // TTP223: при касании на выходе 1
  static uint32_t lastT = 0;
  static bool last = false;
  if (millis() - lastT < 10) return last;   // не опрашиваем чаще 100 раз в секунду
  lastT = millis();
  uint32_t v = touchRead(BTN_PIN);
  last = v > touchBase * TOUCH_SENS;        // у ESP32-S3 при касании показание растёт
  if (!last) touchBase = (touchBase * 63 + v) / 64;   // медленно подстраиваемся под влажность и температуру
  return last;
}

// /touch: 10 секунд показывать показания сенсора, чтобы подобрать TOUCH_SENS
void touchMeter() {
  if (BUTTON_TYPE != 2) {
    Serial.printf("Кнопка типа %d: %s\n", BUTTON_TYPE, btnDown() ? "нажата" : "отпущена");
    return;
  }
  Serial.println("Касайтесь сенсора 10 секунд...");
  uint32_t t0 = millis();
  while (millis() - t0 < 10000) {
    uint32_t v = touchRead(BTN_PIN);
    Serial.printf("  сенсор %7u  (без касания %u, порог %u) %s\n", (unsigned)v, (unsigned)touchBase,
                  (unsigned)(touchBase * TOUCH_SENS), v > touchBase * TOUCH_SENS ? "КАСАНИЕ" : "");
    delay(300);
  }
}

// ---------- Опорный сигнал для AEC ----------
void refPush(const int16_t *s, size_t n) {
  if (!refBuf) return;
  for (size_t i = 0; i < n; i++) {
    refBuf[refW % REF_LEN] = s[i];
    refW++;
  }
  if (refW - refR > (uint32_t)REF_LEN) refR = refW - REF_LEN;   // переполнение: догоняем
}

inline int16_t refPop() {
  if (!refBuf || refR == refW) return 0;
  int16_t v = refBuf[refR % REF_LEN];
  refR++;
  return v;
}

// ---------- Микрофоны и AFE ----------
// Задача на ядре 0: читает оба микрофона и кормит AFE
void feedTask(void *) {
  const int n = feedChunk;
  int32_t *raw = (int32_t *)heap_caps_malloc(n * 2 * sizeof(int32_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
  int16_t *buf = (int16_t *)heap_caps_malloc(n * feedChannels * sizeof(int16_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
  if (!raw || !buf) {
    Serial.println("Нет памяти для задачи микрофонов");
    vTaskDelete(NULL);
  }
  for (;;) {
    if (!gMicRun) {
      gFeedIdle = true;
      vTaskDelay(pdMS_TO_TICKS(5));
      continue;
    }
    gFeedIdle = false;
    size_t need = n * 2 * sizeof(int32_t), got = 0;
    while (got < need && gMicRun) {
      size_t r = micI2S.readBytes((char *)raw + got, need - got);
      if (r == 0) vTaskDelay(1);
      got += r;
    }
    if (!gMicRun) continue;
    int32_t pk = 0;
    for (int i = 0; i < n; i++) {
      int16_t l = clamp16(raw[2 * i] >> MIC_SHIFT);         // левый микрофон (L/R на GND)
      int16_t r = clamp16(raw[2 * i + 1] >> MIC_SHIFT);     // правый микрофон (L/R на 3V3)
      int c = 0;
      buf[i * feedChannels + c++] = l;
      if (MIC_COUNT >= 2) buf[i * feedChannels + c++] = r;
      if (BARGE_IN) buf[i * feedChannels + c++] = refPop(); // что играет динамик
      int32_t a = abs((int32_t)l);
      if (a > pk) pk = a;
    }
    if (pk > gMicPeak) gMicPeak = pk;
    afe->feed(afeData, buf);
  }
}

void micStart() {
  if (gMicRun) return;
  afe->reset_buffer(afeData);
  refR = refW;
  gMicRun = true;
}

void micStop() {
  if (!gMicRun) return;
  gMicRun = false;
  uint32_t t = millis();
  while (!gFeedIdle && millis() - t < 200) delay(1);
}

// Выбрасываем накопленный звук (например, наш собственный сигнал «говорите»)
void afeFlush() {
  afe->reset_buffer(afeData);
  afe->reset_vad(afeData);
}

bool setupAfe() {
  // два микрофона на одной шине: стерео, 32 бита в слоте (INMP441 отдаёт 24 бита)
  micI2S.setPins(MIC_SCK, MIC_WS, -1, MIC_SD, -1);
  if (!micI2S.begin(I2S_MODE_STD, SAMPLE_RATE, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO, I2S_STD_SLOT_BOTH)) {
    Serial.println("Ошибка: не запустился I2S микрофонов");
    return false;
  }
  micI2S.setTimeout(50);

  srmodel_list_t *models = esp_srmodel_init("model");
  if (!models || models->num == 0) {
    Serial.println("ВНИМАНИЕ: модели ESP-SR не найдены. Проверьте Partition Scheme = ESP SR 16M. "
                   "Работаю на простом детекторе голоса WebRTC.");
  } else {
    for (int i = 0; i < models->num; i++) Serial.printf("Модель ESP-SR: %s\n", models->model_name[i]);
  }

  // M = микрофон, R = опорный сигнал динамика (для подавления эха)
  const char *format = MIC_COUNT >= 2 ? (BARGE_IN ? "MMR" : "MM") : (BARGE_IN ? "MR" : "M");
  afe_config_t *cfg = afe_config_init(format, models, AFE_TYPE_SR, AFE_HIGH_PERF ? AFE_MODE_HIGH_PERF : AFE_MODE_LOW_COST);
  if (!cfg) {
    Serial.println("Ошибка: не удалось создать настройки ESP-SR");
    return false;
  }
  cfg->aec_init = BARGE_IN;
  cfg->se_init = (MIC_COUNT >= 2);          // BSS: разделение источников, нужно два микрофона
  cfg->ns_init = (MIC_COUNT < 2);           // с одним микрофоном: подавление шума
  cfg->vad_init = true;
  cfg->vad_min_speech_ms = 128;
  cfg->vad_min_noise_ms = END_SILENCE_MS;
  cfg->vad_delay_ms = 256;                  // запас звука до начала речи, чтобы не обрезать первое слово
  cfg->agc_init = true;
  cfg->wakenet_init = USE_WAKEWORD && cfg->wakenet_model_name != nullptr;
  cfg->memory_alloc_mode = AFE_MEMORY_ALLOC_MORE_PSRAM;
  cfg->afe_perferred_core = 1;
  cfg->afe_perferred_priority = 5;
  cfg = afe_config_check(cfg);

  afe = esp_afe_handle_from_config(cfg);
  afeData = afe ? afe->create_from_config(cfg) : nullptr;
  afe_config_free(cfg);
  if (!afeData) {
    Serial.println("Ошибка: ESP-SR не запустился");
    return false;
  }
  feedChunk = afe->get_feed_chunksize(afeData);
  feedChannels = afe->get_feed_channel_num(afeData);
  Serial.printf("ESP-SR готов: микрофонов %d, кусок %d отсчётов, каналов %d\n", MIC_COUNT, feedChunk, feedChannels);
  afe->print_pipeline(afeData);

  if (BARGE_IN) refBuf = (int16_t *)heap_caps_malloc(REF_LEN * sizeof(int16_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
  xTaskCreatePinnedToCore(feedTask, "mic_feed", 6 * 1024, NULL, 6, NULL, 0);
  return true;
}

// ---------- Динамик ----------
void spkOpen() {
  spkI2S.setPins(SPK_BCLK, SPK_LRC, SPK_DIN);
  if (!spkI2S.begin(I2S_MODE_STD, SAMPLE_RATE, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO, I2S_STD_SLOT_BOTH))
    Serial.println("Ошибка: не запустился I2S динамика");
}

void beep(uint16_t freqHz, uint16_t durationMs) {
  spkOpen();
  const size_t total = (size_t)SAMPLE_RATE * durationMs / 1000;
  const int period = SAMPLE_RATE / freqHz;
  int16_t frame[2];
  for (size_t i = 0; i < total; i++) {
    int16_t s = ((i % period) < (size_t)(period / 2)) ? 5000 : -5000;
    frame[0] = frame[1] = s;
    spkI2S.write((uint8_t *)frame, sizeof(frame));
  }
  frame[0] = frame[1] = 0;
  for (int i = 0; i < 800; i++) spkI2S.write((uint8_t *)frame, sizeof(frame));
  spkI2S.end();
}

// Проигрывает звук ответа. Останавливается по кнопке, а при BARGE_IN — и когда гость заговорил
PlayResult playRx(bool allowVoice) {
  size_t samples = rxLen / 2;
  if (samples == 0) return PLAY_DONE;
  PlayResult result = PLAY_DONE;
  bool listen = BARGE_IN && allowVoice;
  Serial.printf("Проигрываю: %.1f с\n", (float)samples / SAMPLE_RATE);
  if (listen) micStart();
  spkOpen();
  const int16_t *pcm = (const int16_t *)rxBuf;
  static int16_t mono[256];
  static int16_t stereo[512];
  uint32_t speechMs = 0;
  size_t i = 0;
  while (i < samples) {
    size_t c = samples - i;
    if (c > 256) c = 256;
    for (size_t j = 0; j < c; j++) {
      mono[j] = clamp16(((int32_t)pcm[i + j] * playVolume) / 100);
      stereo[2 * j] = stereo[2 * j + 1] = mono[j];
    }
    if (listen) refPush(mono, c);
    spkI2S.write((uint8_t *)stereo, c * 2 * sizeof(int16_t));
    i += c;
    if (btnDown()) { result = PLAY_BUTTON; break; }
    if (listen) {
      afe_fetch_result_t *res;
      while ((res = afe->fetch_with_delay(afeData, 0)) != nullptr && res->ret_value != ESP_FAIL) {
        uint32_t frameMs = res->data_size / 2 * 1000 / SAMPLE_RATE;
        speechMs = (res->vad_state == VAD_SPEECH) ? speechMs + frameMs : 0;
      }
      if (speechMs >= BARGE_IN_MS) { result = PLAY_VOICE; break; }
    }
  }
  memset(stereo, 0, sizeof(stereo));
  for (int k = 0; k < 4; k++) spkI2S.write((uint8_t *)stereo, sizeof(stereo));
  spkI2S.end();
  if (listen && result != PLAY_VOICE) micStop();
  rxLen = 0;
  return result;
}

// ---------- События WebSocket ----------
void onWsEvent(WStype_t type, uint8_t *payload, size_t length) {
  switch (type) {
    case WStype_DISCONNECTED:
      Serial.println("Нет связи с сервером, переподключаюсь...");
      break;
    case WStype_CONNECTED: {
      Serial.println("Подключено к серверу");
      String hello = String("{\"type\":\"hello\",\"role\":\"device\",\"table\":") + TABLE_NUMBER + ",\"vad\":true}";
      ws.sendTXT(hello);
      break;
    }
    case WStype_BIN:
      if (rxBuf && rxLen + length <= RX_BUF_BYTES) {
        memcpy(rxBuf + rxLen, payload, length);
        rxLen += length;
      }
      break;
    case WStype_TEXT: {
      const char *p = (const char *)payload;
      if (msgIs(p, length, "ready")) {
        gReady = true;
      } else if (msgIs(p, length, "turn_end")) {
        gTurnEnd = true;
        gNextListen = findIn(p, length, "\"listen\"") != nullptr;
      } else if (msgIs(p, length, "silence")) {
        gFinal = true;
      } else if (msgIs(p, length, "announce")) {
        Serial.println("Официант посадил гостей: приветствие");
      } else if (msgIs(p, length, "say")) {
        Serial.printf("Помощник: %.*s\n", (int)(length > 200 ? 200 : length), p);
      } else if (msgIs(p, length, "final")) {
        gFinal = true;
        Serial.printf("Распознано: %.*s\n", (int)(length > 200 ? 200 : length), p);
      } else if (msgIs(p, length, "reply")) {
        gFinal = true;
        gReplyGot = true;
        Serial.printf("Ответ: %.*s\n", (int)(length > 400 ? 400 : length), p);
        if (findIn(p, length, "\"audio\": false")) gDone = true;
      } else if (msgIs(p, length, "audio_start")) {
        rxLen = 0;
      } else if (msgIs(p, length, "audio_end")) {
        if (rxLen > 0) gPlayReady = true;
        if (gReplyGot) gDone = true;
      } else if (msgIs(p, length, "error")) {
        Serial.printf("Ошибка сервера: %.*s\n", (int)(length > 300 ? 300 : length), p);
        gFinal = true;
        gDone = true;
        if (!findIn(p, length, "\"tts\"")) gError = true;
        gReplyGot = true;
      }
      break;
    }
    default:
      break;
  }
}

// ---------- Диалог ----------
void setState(State s) {
  state = s;
  stateSince = millis();
}

void resetFlags() {
  gReady = gFinal = gReplyGot = gDone = gPlayReady = false;
  gTurnEnd = gNextListen = gError = false;
  rxLen = 0;
}

void sendStart() {
  String m = String("{\"type\":\"start\",\"table\":") + TABLE_NUMBER + ",\"rate\":" + SAMPLE_RATE +
             ",\"greet\":true,\"vad\":true,\"conversation\":" + (CONVERSATION ? "true" : "false") + "}";
  ws.sendTXT(m);
}

void sendFollowup() {
  resetFlags();
  String m = String("{\"type\":\"start\",\"followup\":true,\"vad\":true,\"table\":") + TABLE_NUMBER +
             ",\"rate\":" + SAMPLE_RATE + "}";
  ws.sendTXT(m);
  setState(WAIT_READY);
}

void startDialog() {
  if (!ws.isConnected()) {
    Serial.println("Нет связи с сервером");
    beep(300, 250);
    return;
  }
  Serial.println("Начинаю разговор");
  micStop();
  resetFlags();
  convoActive = true;
  sendStart();
  setState(WAIT_READY);
}

void waitRelease() {
  while (btnDown()) { ws.loop(); delay(10); }
  delay(30);
}

bool buttonPressed() {
  if (!btnDown()) return false;
  delay(20);
  return btnDown();
}

void endConversationByButton() {
  Serial.println("Разговор завершён кнопкой");
  micStop();
  ws.sendTXT("{\"type\":\"cancel\",\"end\":true}");
  convoActive = false;
  beep(440, 60);
  waitRelease();
  resetFlags();
  setState(IDLE);
}

// Слушает гостя: на сервер уходит только речь. Возвращает true, если гость нажал кнопку (закончить разговор).
bool listenTurn(bool skipBeep) {
  if (!skipBeep) {
    beep(880, 80);                          // сигнал «говорите»
  }
  bool wasRunning = gMicRun;
  micStart();
  if (!skipBeep || !wasRunning) {
    delay(60);
    afeFlush();                             // наш сигнал «говорите» в запись не попадает
  }                                         // а если гость перебил голосом, его речь уже в буфере: не трогаем
  Serial.println("Слушаю...");
  uint32_t lastLevel = millis();
  gMicPeak = 0;

  static int16_t out[3200];                 // копим ~0,2 с перед отправкой
  size_t n = 0;
  bool speaking = false, userEnd = false;
  uint32_t t0 = millis(), speechStart = 0, sent = 0;

  auto push = [&](const int16_t *d, size_t cnt) {
    while (cnt > 0) {
      size_t c = cnt;
      if (c > sizeof(out) / 2 - n) c = sizeof(out) / 2 - n;
      memcpy(out + n, d, c * 2);
      n += c; d += c; cnt -= c;
      if (n == sizeof(out) / 2) {
        ws.sendBIN((uint8_t *)out, n * 2);
        sent += n;
        n = 0;
      }
    }
  };

  while (!gFinal && !gDone) {
    ws.loop();
    if (convoActive && btnDown()) { userEnd = true; break; }
    afe_fetch_result_t *res = afe->fetch_with_delay(afeData, pdMS_TO_TICKS(30));
    if (!res || res->ret_value == ESP_FAIL) continue;
    uint32_t now = millis();
    if (now - lastLevel >= 500) {           // уровень микрофона раз в полсекунды: помогает подобрать MIC_SHIFT
      printLevel(speaking ? "речь  " : "ожидаю");
      lastLevel = now;
    }

    if (!speaking) {
      if (res->vad_state == VAD_SPEECH) {
        speaking = true;
        speechStart = now;
        Serial.println("Гость говорит, передаю звук");
        if (res->vad_cache_size > 0) push(res->vad_cache, res->vad_cache_size / 2);   // начало фразы
        push(res->data, res->data_size / 2);
      } else if (now - t0 > NO_SPEECH_MS) {
        Serial.println("Гость молчит: ничего не отправлено");
        break;
      }
    } else {
      push(res->data, res->data_size / 2);
      if (res->vad_state == VAD_SILENCE) {     // AFE уже выждал END_SILENCE_MS тишины
        Serial.println("Гость договорил");
        break;
      }
      if (now - speechStart > MAX_SPEECH_MS) break;
    }
  }
  micStop();
  if (n > 0 && !userEnd) { ws.sendBIN((uint8_t *)out, n * 2); sent += n; }
  if (userEnd) return true;
  ws.sendTXT("{\"type\":\"end\"}");
  Serial.printf("Отправлено звука: %.1f с, жду ответ...\n", (float)sent / SAMPLE_RATE);
  return false;
}

// Вопрос текстом из Serial Monitor
void sendTextQuestion(String q) {
  q.trim();
  if (q.length() == 0) return;
  if (state != IDLE) { Serial.println("Подождите, идёт диалог"); return; }
  if (!ws.isConnected()) { Serial.println("Нет связи с сервером"); return; }
  q.replace("\"", "'");
  q.replace("\\", " ");
  resetFlags();
  convoActive = false;
  String m = String("{\"type\":\"text\",\"table\":") + TABLE_NUMBER + ",\"text\":\"" + q + "\"}";
  ws.sendTXT(m);
  setState(WAIT_REPLY);
  Serial.println("Отправил вопрос текстом: " + q);
}

// Уровень микрофона: пик в дБ от максимума. Тишина в комнате ~ -60..-45, обычная речь в 30-50 см ~ -30..-12.
void printLevel(const char *label) {
  int32_t pk = gMicPeak;
  gMicPeak = 0;
  float db = pk > 0 ? 20.0f * log10f(pk / 32768.0f) : -90.0f;
  int bars = (int)((db + 60) / 3);
  if (bars < 0) bars = 0;
  if (bars > 20) bars = 20;
  char meter[21];
  for (int i = 0; i < 20; i++) meter[i] = i < bars ? '#' : '.';
  meter[20] = 0;
  Serial.printf("  микрофон [%s] %s %5.1f дБ%s\n", label, meter, db, pk >= 32000 ? "  ПЕРЕГРУЗ: увеличьте MIC_SHIFT" : "");
}

// Тестовый сигнал для проверки громкости: 1 кГц, затем «гамма» 300-3000 Гц
void toneTest() {
  Serial.printf("Тест динамика, громкость %d%%\n", playVolume);
  spkOpen();
  int16_t frame[2];
  const float base = 12000.0f * playVolume / 100.0f;
  for (int part = 0; part < 2; part++) {
    for (uint32_t i = 0; i < SAMPLE_RATE * 2; i++) {
      float f = part == 0 ? 1000.0f : 300.0f + 2700.0f * i / (SAMPLE_RATE * 2.0f);
      static float ph = 0;
      ph += 2.0f * PI * f / SAMPLE_RATE;
      if (ph > 2.0f * PI) ph -= 2.0f * PI;
      frame[0] = frame[1] = clamp16((int32_t)(base * sinf(ph)));
      spkI2S.write((uint8_t *)frame, sizeof(frame));
    }
  }
  frame[0] = frame[1] = 0;
  for (int i = 0; i < 800; i++) spkI2S.write((uint8_t *)frame, sizeof(frame));
  spkI2S.end();
  Serial.println("Тест динамика окончен");
}

// Измеритель уровня микрофона на 10 секунд (говорите с разного расстояния)
void micMeter() {
  Serial.println("Уровень микрофона 10 секунд: говорите с того места, где будет сидеть гость");
  micStart();
  gMicPeak = 0;
  uint32_t t0 = millis(), last = millis();
  while (millis() - t0 < 10000) {
    afe_fetch_result_t *res;
    while ((res = afe->fetch_with_delay(afeData, 0)) != nullptr && res->ret_value != ESP_FAIL) {}
    if (millis() - last >= 500) {
      printLevel("тест  ");
      last = millis();
    }
    delay(10);
  }
  micStop();
  Serial.println("Тест микрофона окончен. Нажмите кнопку или напишите вопрос.");
}

// Команды в Serial Monitor:
//   /vol 90   — громкость ответа 90% (по умолчанию 70, больше 100 — с искажениями)
//   /tone     — тестовый сигнал (проверить громкость и хрип динамика)
//   /mic      — 10 секунд показывать уровень микрофона
//   /touch    — показания сенсорной кнопки (подобрать TOUCH_SENS)
//   /say      — сервер озвучит длинную фразу (приветствие гостей) — проверка громкости речи
//   любой другой текст — вопрос помощнику текстом
bool handleCommand(String line) {
  line.trim();
  if (!line.startsWith("/")) return false;
  if (state != IDLE) { Serial.println("Подождите окончания разговора"); return true; }
  if (line.startsWith("/vol")) {
    int v = line.substring(4).toInt();
    if (v < 5 || v > 100) { Serial.println("Громкость: /vol 5...100. Громче: вывод GAIN усилителя на 3V3"); return true; }
    playVolume = v;
    prefs.putInt("vol", v);                 // запоминаем: после перезагрузки останется
    Serial.printf("Громкость ответа: %d%%%s\n", playVolume, v > 100 ? " (выше 100 возможны искажения)" : "");
  } else if (line.startsWith("/tone")) {
    toneTest();
  } else if (line.startsWith("/mic")) {
    micMeter();
  } else if (line.startsWith("/touch")) {
    touchMeter();
  } else if (line.startsWith("/say")) {
    sendTextQuestion("Расскажи историю про борщ");
  } else {
    Serial.println("Команды: /vol N, /tone, /mic, /touch, /say");
  }
  return true;
}

void handleSerial() {
  static String line;
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      if (line.length() && !handleCommand(line)) sendTextQuestion(line);
      line = "";
    } else if (line.length() < 200) {
      line += c;
    }
  }
}

// Слово-пробуждение в покое (если включено)
void idleWakeword() {
  if (!USE_WAKEWORD) return;
  micStart();
  afe_fetch_result_t *res;
  while ((res = afe->fetch_with_delay(afeData, 0)) != nullptr && res->ret_value != ESP_FAIL) {
    if (res->wakeup_state == WAKENET_DETECTED) {
      Serial.println("Услышал «Hi ESP»");
      startDialog();
      return;
    }
  }
}

// ---------- Arduino ----------
// Почему плата запустилась: по этой строке видно, была ли просадка питания или сбой программы
void printResetReason() {
  esp_reset_reason_t r = esp_reset_reason();
  const char *why;
  switch (r) {
    case ESP_RST_POWERON:  why = "включение питания"; break;
    case ESP_RST_EXT:      why = "кнопка RESET"; break;
    case ESP_RST_SW:       why = "перезапуск программой (или загрузка прошивки)"; break;
    case ESP_RST_PANIC:    why = "СБОЙ ПРОГРАММЫ"; break;
    case ESP_RST_INT_WDT:
    case ESP_RST_TASK_WDT:
    case ESP_RST_WDT:      why = "ЗАВИСАНИЕ (сторожевой таймер)"; break;
    case ESP_RST_BROWNOUT: why = "ПРОСАДКА ПИТАНИЯ"; break;
    case ESP_RST_USB:      why = "USB"; break;
    default:               why = "другая"; break;
  }
  Serial.printf("Причина запуска: %s (код %d)\n", why, (int)r);
}

bool skipNextBeep = false;

void setup() {
  Serial.begin(115200);
  delay(500);
  printResetReason();
  btnSetup();
  prefs.begin("waiter", false);
  playVolume = prefs.getInt("vol", playVolume);
  if (playVolume > 100) playVolume = 100;   // выше 100% звук обрезается и усилитель берёт лишний ток (была перезагрузка)
  Serial.printf("Громкость ответа: %d%% (сменить: /vol N)\n", playVolume);

  rxBuf = (uint8_t *)ps_malloc(RX_BUF_BYTES);
  if (!rxBuf) {
    Serial.println("Нет PSRAM: выберите PSRAM = OPI PSRAM в меню Tools");
    while (true) delay(1000);
  }
  if (!setupAfe()) {
    Serial.println("Обработка звука не запустилась, проверьте настройки платы (см. начало файла)");
    while (true) delay(1000);
  }

  Serial.printf("Подключаюсь к Wi-Fi «%s»", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED) {
    delay(300);
    Serial.print(".");
    if (millis() - t0 > 30000) {
      Serial.println("\nНе удаётся подключиться к Wi-Fi: проверьте имя сети, пароль и что сеть 2,4 ГГц.");
      t0 = millis();
    }
  }
  Serial.print("\nWi-Fi подключён: ");
  Serial.println(WiFi.localIP());

  String path = "/";
  if (strlen(DEVICE_TOKEN) > 0) path = String("/?token=") + DEVICE_TOKEN;
  if (USE_SSL) ws.beginSSL(SERVER_HOST, SERVER_PORT, path.c_str());
  else ws.begin(SERVER_HOST, SERVER_PORT, path.c_str());
  ws.onEvent(onWsEvent);
  ws.setReconnectInterval(3000);
  ws.enableHeartbeat(15000, 3000, 2);
  Serial.println("Готово. Нажмите кнопку или напишите вопрос в Serial Monitor.");
}

void loop() {
  ws.loop();
  handleSerial();

  if (gPlayReady) {
    gPlayReady = false;
    bool inReply = (state == WAIT_REPLY && convoActive);
    bool inGreeting = (state == WAIT_READY && convoActive);
    PlayResult r = playRx(inReply || inGreeting);
    stateSince = millis();   // время проигрывания не считаем ожиданием ответа: иначе длинный ответ = «не пришёл вовремя»
    if (r == PLAY_BUTTON || r == PLAY_VOICE) {
      if (inReply) {
        Serial.println(r == PLAY_VOICE ? "Гость перебил голосом, слушаю" : "Ответ прерван кнопкой, слушаю");
        if (r == PLAY_BUTTON) waitRelease();
        ws.sendTXT("{\"type\":\"cancel\"}");
        uint32_t t = millis();
        while (millis() - t < 300) { ws.loop(); delay(5); }
        gPlayReady = false;
        skipNextBeep = (r == PLAY_VOICE);       // гость уже говорит: без сигнала, чтобы не перебивать его
        sendFollowup();
        return;
      } else if (inGreeting) {
        if (r == PLAY_BUTTON) { endConversationByButton(); return; }
        skipNextBeep = true;                   // гость заговорил поверх «Чем вам помочь?»: сразу слушаем
      }
    }
  }

  switch (state) {
    case IDLE:
      if (btnDown()) {
        delay(20);
        if (btnDown()) {
          startDialog();
          while (btnDown()) { ws.loop(); delay(10); }
        }
      } else {
        idleWakeword();
      }
      break;

    case WAIT_READY:
      if (convoActive && buttonPressed()) { endConversationByButton(); break; }
      if (gReady && !gPlayReady) {
        setState(STREAMING);
      } else if (gError || gDone || millis() - stateSince > READY_TIMEOUT_MS) {
        Serial.println("Сервер не ответил на начало разговора");
        beep(300, 250);
        convoActive = false;
        setState(IDLE);
      }
      break;

    case STREAMING: {
      bool skip = skipNextBeep;
      skipNextBeep = false;
      if (listenTurn(skip)) endConversationByButton();
      else setState(WAIT_REPLY);
      break;
    }

    case WAIT_REPLY:
      if (gPlayReady) break;
      if (convoActive && buttonPressed()) { endConversationByButton(); break; }
      if (gError) {
        beep(300, 250);
        convoActive = false;
        setState(IDLE);
      } else if (convoActive && gTurnEnd) {
        if (gNextListen) sendFollowup();
        else {
          Serial.println("Разговор завершён, жду нажатия кнопки");
          convoActive = false;
          setState(IDLE);
        }
      } else if (!convoActive && gDone) {
        Serial.println("Ответ получен");
        setState(IDLE);
      } else if (millis() - stateSince > REPLY_TIMEOUT_MS) {
        Serial.println("Ответ не пришёл вовремя");
        beep(300, 250);
        convoActive = false;
        setState(IDLE);
      }
      break;
  }
}
