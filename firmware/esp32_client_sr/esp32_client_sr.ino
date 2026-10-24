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
    /mic      минуту показывать уровни обоих микрофонов рядом (/mic 120 — две минуты)
    /say      сервер озвучит фразу — проверить громкость речи
    /fw       версия прошивки;  /ota  спросить сервер о новой прошивке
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

  ОБНОВЛЕНИЕ ПО WI-FI (плата внутри светильника, USB не нужен). Два способа:
    1) Из Arduino IDE по сети: компьютер в той же Wi-Fi сети, Tools → Port → «waiter-stol5 at 192.168...»,
       обычная кнопка «Загрузить», IDE спросит пароль OTA_PASSWORD.
    2) С сервера: файл прошивки кладётся на сервер (firmware/firmware.bin), сервер сам предлагает его
       платам со старой версией, плата скачивает его, когда за столом минуту никого нет.
  Оба способа с откатом: новая прошивка 5 минут «на проверке». Если за это время она не вышла на связь
  с сервером, зависла или перезагрузилась, плата сама возвращается к прежней прошивке.
  Номер стола, Wi-Fi и пароли плата запоминает: прошивка с сервера (одна на все столы) их не меняет.
  Первый раз эту прошивку нужно залить по USB, дальше можно по воздуху.
*/

#include <WiFi.h>
#include <Preferences.h>
#include "esp_system.h"
#include <WebSocketsClient.h>
#include <ESP_I2S.h>
#include <ESP_SR.h>            // подключаем, чтобы Arduino IDE залила модели ESP-SR (srmodels.bin) в плату
#include <ArduinoOTA.h>        // обновление из Arduino IDE по сети
#include <HTTPUpdate.h>        // обновление с сервера
#include <NetworkClientSecure.h>
#include "esp_ota_ops.h"
#include "esp_app_desc.h"
#include "esp_timer.h"

extern "C" {
#include "esp_afe_sr_models.h"
#include "esp_afe_config.h"
#include "model_path.h"
}

// Версия прошивки. УВЕЛИЧЬТЕ НА 1 при каждом изменении: плата берёт с сервера только более новую версию.
#define FW_VERSION 2

// ======================= НАСТРОЙКИ: ЗАПОЛНИТЕ =======================
// Wi-Fi, пароли и номер стола запоминаются в плате. При прошивке по USB или из Arduino IDE берутся отсюда,
// при прошивке с сервера остаются те, что плата уже помнит.
const char *WIFI_SSID     = "ИМЯ_ВАШЕЙ_СЕТИ";     // сеть 2,4 ГГц
const char *WIFI_PASSWORD = "ПАРОЛЬ_СЕТИ";
const char *OTA_PASSWORD  = "";                   // пароль обновления из Arduino IDE по сети (латиница и цифры,
                                                  // от 8 символов). Пустой = обновление из IDE выключено

const char *SERVER_HOST   = "81-26-176-15.sslip.io";   // адрес сервера без https://
const uint16_t SERVER_PORT = 443;
const bool USE_SSL        = true;                 // true для облака, false для сервера на своём компьютере
const char *DEVICE_TOKEN  = "ПАРОЛЬ_УСТРОЙСТВА";   // пароль устройств (sudo bash deploy/show-links.sh)

int TABLE_NUMBER          = 5;
const bool CONVERSATION   = true;                 // после ответа слушать снова

// Возможности ESP-SR
const bool BARGE_IN       = false;   // true: гость может перебить ответ голосом (включается AEC). Экспериментально:
                                     //       проверьте в зале, не срабатывает ли от музыки и соседей
const bool USE_WAKEWORD   = false;   // true: разговор начинается и по фразе «Hi ESP» (английская, русских нет)
const bool AFE_HIGH_PERF  = false;   // true: более качественная, но более тяжёлая обработка звука
const int  MIC_COUNT      = 2;       // сколько микрофонов подключено: 1 или 2
                                     //   1: шумоподавление + детектор голоса (L/R микрофона на GND)
                                     //   2: разделение источников BSS + детектор голоса (второй микрофон L/R на 3V3)

// Кнопка на GPIO7. Какая у вас:
//   0 — обычная механическая кнопка (между GPIO7 и GND)
//   1 — сенсорный модуль TTP223 (VCC→3V3, GND→GND, I/O→GPIO7)            ← рекомендую
//   2 — встроенный сенсор ESP32-S3: к GPIO7 провод и медная/фольговая площадка под крышкой, без модуля
const int  BUTTON_TYPE    = 2;   // сейчас: встроенный сенсор (0 — обычная кнопка между GPIO7 и GND)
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
volatile int32_t gMicPeakR = 0;       // то же для второго (правого) микрофона: виден в тесте /mic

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

// ---------- Обновление по Wi-Fi: общие переменные ----------
#define STR_(x) #x
#define STR(x) STR_(x)
// метка в файле прошивки: по ней сервер узнаёт версию файла
const char FW_MARK[] = "WAITER_FW_VERSION=" STR(FW_VERSION) ";";
volatile int otaOfferVer = 0;          // сервер предложил эту версию
char otaOfferMd5[33] = "";             // контрольная сумма файла от сервера
bool otaTrial = false;                 // эта прошивка только что установлена и ещё на проверке
bool otaLanOn = false;                 // обновление из Arduino IDE включено
int otaFailedVer = 0;                  // версия, которая не прижилась (сообщаем серверу)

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
volatile bool spkOn = false;          // динамик играет: показания сенсора искажаются, не подстраиваемся
volatile uint32_t spkOffAt = 0;

void btnSetup() {
  if (BUTTON_TYPE == 0) pinMode(BTN_PIN, INPUT_PULLUP);
  else if (BUTTON_TYPE == 1) pinMode(BTN_PIN, INPUT_PULLDOWN);
  else {
    // запоминаем показание без касания (в этот момент кнопку не трогать)
    // первые замеры после включения врут (в логе было 150-800 тысяч при настоящих ~20 тысячах): пропускаем их
    for (int i = 0; i < 40; i++) { touchRead(BTN_PIN); delay(10); }
    uint64_t sum = 0;
    for (int i = 0; i < 32; i++) { sum += touchRead(BTN_PIN); delay(5); }
    touchBase = sum / 32;
    Serial.printf("Сенсор: показание без касания %u, порог %u\n", (unsigned)touchBase, (unsigned)(touchBase * TOUCH_SENS));
  }
}

bool btnDown() {
  if (BUTTON_TYPE == 0) return digitalRead(BTN_PIN) == LOW;
  if (BUTTON_TYPE == 1) return digitalRead(BTN_PIN) == HIGH;      // TTP223: при касании на выходе 1
  static uint32_t lastT = 0, touchedSince = 0;
  static bool last = false;
  if (millis() - lastT < 10) return last;   // не опрашиваем чаще 100 раз в секунду
  lastT = millis();
  uint32_t v = touchRead(BTN_PIN);
  static uint8_t streak = 0;
  // касание засчитываем, только если показание выше порога 3 раза подряд (30 мс): одиночные всплески помех не в счёт
  bool above = v > touchBase * TOUCH_SENS;  // у ESP32-S3 при касании показание растёт
  streak = above ? (streak < 3 ? streak + 1 : 3) : 0;
  bool now = streak >= 3 || (last && above);
  if (now && !last) touchedSince = millis();
  if (now && millis() - touchedSince > 4000) {
    // «касание» дольше 4 секунд — это не палец, а залипание (сдвинулся провод, вода, другое заземление):
    // принимаем текущее показание за новое «без касания», иначе плата ждёт отпускания вечно и кажется зависшей
    Serial.printf("Сенсор залип (%u при пороге %u): перенастроился\n", (unsigned)v, (unsigned)(touchBase * TOUCH_SENS));
    touchBase = v;
    streak = 0;
    now = false;
  }
  last = now;
  // медленно подстраиваемся под влажность и температуру, но не во время звука и не сразу после него:
  // усилитель сбивает показания, и раньше «ноль» сенсора уползал вниз, а потом срабатывало ложное касание
  if (!above && !spkOn && millis() - spkOffAt > 1000) touchBase = (touchBase * 63 + v) / 64;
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
    int32_t pk = 0, pkR = 0;
    for (int i = 0; i < n; i++) {
      int16_t l = clamp16(raw[2 * i] >> MIC_SHIFT);         // левый микрофон (L/R на GND)
      int16_t r = clamp16(raw[2 * i + 1] >> MIC_SHIFT);     // правый микрофон (L/R на 3V3)
      int c = 0;
      buf[i * feedChannels + c++] = l;
      if (MIC_COUNT >= 2) buf[i * feedChannels + c++] = r;
      if (BARGE_IN) buf[i * feedChannels + c++] = refPop(); // что играет динамик
      int32_t a = abs((int32_t)l);
      if (a > pk) pk = a;
      a = abs((int32_t)r);
      if (a > pkR) pkR = a;
    }
    if (pk > gMicPeak) gMicPeak = pk;
    if (pkR > gMicPeakR) gMicPeakR = pkR;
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
  cfg->ns_init = true;                      // подавление шума: и с одним, и с двумя микрофонами (после BSS)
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
  spkOn = true;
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
  spkOn = false;
  spkOffAt = millis();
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
  spkOn = false;
  spkOffAt = millis();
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
      String hello = String("{\"type\":\"hello\",\"role\":\"device\",\"table\":") + TABLE_NUMBER +
                     ",\"vad\":true,\"fw\":" + FW_VERSION + (otaTrial ? ",\"fw_trial\":true" : "") +
                     (otaFailedVer ? String(",\"fw_failed\":") + otaFailedVer : String("")) + "}";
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
      } else if (msgIs(p, length, "ota")) {
        otaOffer(p, length);
      } else if (msgIs(p, length, "ota_none")) {
        Serial.printf("На сервере нет прошивки новее версии %d\n", FW_VERSION);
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
  spkOn = false;
  spkOffAt = millis();
  Serial.println("Тест динамика окончен");
}

// уровень одного микрофона в дБ от максимума
static float peakDb(int32_t pk) { return pk > 0 ? 20.0f * log10f(pk / 32768.0f) : -90.0f; }

// полоска уровня: 20 делений от -60 до 0 дБ
static void meterBar(float db, char *out) {
  int bars = (int)((db + 60) / 3);
  if (bars < 0) bars = 0;
  if (bars > 20) bars = 20;
  for (int i = 0; i < 20; i++) out[i] = i < bars ? '#' : '.';
  out[20] = 0;
}

// /mic [секунды]: уровни микрофонов рядом, две колонки, раз в полсекунды. По умолчанию 60 секунд.
// Говорите по очереди в каждый микрофон: громче должен становиться тот, в который говорите.
// Микрофон, который всё время около -90 дБ, не даёт сигнала (провода, питание, L/R).
void micMeter(int seconds) {
  if (seconds < 5) seconds = 5;
  if (seconds > 600) seconds = 600;
  Serial.printf("Тест микрофонов %d с. Говорите по очереди в каждый. Остановить раньше: нажмите кнопку.\n", seconds);
  Serial.println(MIC_COUNT >= 2 ? "   время   микрофон 1 (L/R на GND)          микрофон 2 (L/R на 3V3)"
                                : "   время   микрофон 1 (L/R на GND)");
  micStart();
  gMicPeak = 0;
  gMicPeakR = 0;
  uint32_t t0 = millis(), last = millis();
  int dead1 = 0, dead2 = 0, lines = 0, louder1 = 0, louder2 = 0;
  while (millis() - t0 < (uint32_t)seconds * 1000) {
    afe_fetch_result_t *res;
    while ((res = afe->fetch_with_delay(afeData, 0)) != nullptr && res->ret_value != ESP_FAIL) {}
    if (btnDown()) { waitRelease(); break; }
    if (millis() - last >= 500) {
      last = millis();
      float d1 = peakDb(gMicPeak), d2 = peakDb(gMicPeakR);
      gMicPeak = 0;
      gMicPeakR = 0;
      char b1[21], b2[21];
      meterBar(d1, b1);
      meterBar(d2, b2);
      lines++;
      if (d1 < -80) dead1++;
      if (d2 < -80) dead2++;
      const char *who = "";
      if (MIC_COUNT >= 2 && d1 - d2 >= 6) { who = "  <- громче 1"; louder1++; }
      if (MIC_COUNT >= 2 && d2 - d1 >= 6) { who = "  <- громче 2"; louder2++; }
      float t = (millis() - t0) / 1000.0f;
      if (MIC_COUNT >= 2)
        Serial.printf("  %5.1f с  %s %5.1f дБ   %s %5.1f дБ%s\n", t, b1, d1, b2, d2, who);
      else
        Serial.printf("  %5.1f с  %s %5.1f дБ\n", t, b1, d1);
    }
    delay(10);
  }
  micStop();
  // итог простыми словами
  Serial.println("Итог теста:");
  if (lines == 0) return;
  Serial.printf("  микрофон 1: %s\n", dead1 > lines / 2 ? "НЕТ СИГНАЛА (проверьте VDD, GND, SCK, WS, SD и L/R на GND)" : "даёт сигнал");
  if (MIC_COUNT >= 2) {
    Serial.printf("  микрофон 2: %s\n", dead2 > lines / 2 ? "НЕТ СИГНАЛА (проверьте VDD, GND, SCK, WS, SD и L/R на 3V3)" : "даёт сигнал");
    Serial.printf("  громче был микрофон 1: %d раз, микрофон 2: %d раз\n", louder1, louder2);
    if (louder1 == 0 || louder2 == 0)
      Serial.println("  Если вы говорили в оба по очереди, а «громче» был только один: возможно, у обоих L/R подключён одинаково");
  }
  Serial.println("Тест окончен. Нажмите кнопку или напишите вопрос.");
}

// Команды в Serial Monitor:
//   /vol 90   — громкость ответа 90% (по умолчанию 70, больше 100 — с искажениями)
//   /tone     — тестовый сигнал (проверить громкость и хрип динамика)
//   /mic      — минуту показывать уровни обоих микрофонов рядом (/mic 120 — две минуты)
//   /touch    — показания сенсорной кнопки (подобрать TOUCH_SENS)
//   /say      — сервер озвучит длинную фразу (приветствие гостей) — проверка громкости речи
//   /fw       — версия прошивки и состояние обновления
//   /ota      — спросить сервер, нет ли новой прошивки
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
    int sec = line.substring(4).toInt();     // «/mic 120» — две минуты; просто «/mic» — минута
    micMeter(sec > 0 ? sec : 60);
  } else if (line.startsWith("/touch")) {
    touchMeter();
  } else if (line.startsWith("/say")) {
    sendTextQuestion("Расскажи историю про борщ");
  } else if (line.startsWith("/fw")) {
    Serial.printf("Прошивка версии %d, место %s%s. Обновление из Arduino IDE: %s\n", FW_VERSION,
                  esp_ota_get_running_partition()->label, otaTrial ? ", НА ПРОВЕРКЕ" : "",
                  otaLanOn ? "включено" : "выключено (нет OTA_PASSWORD)");
  } else if (line.startsWith("/ota")) {
    if (!ws.isConnected()) Serial.println("Нет связи с сервером");
    else {
      ws.sendTXT(String("{\"type\":\"ota_check\",\"fw\":") + FW_VERSION + "}");
      Serial.println("Спросил сервер о новой прошивке");
    }
  } else {
    Serial.println("Команды: /vol N, /tone, /mic, /touch, /say, /fw, /ota");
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

// ---------- Обновление по Wi-Fi ----------
// Как устроено:
//   - во флеше два места под прошивку (app0 и app1). Новая прошивка пишется в свободное место, рабочая не трогается.
//     Модели ESP-SR лежат в отдельном разделе и при обновлении не меняются;
//   - после перезагрузки новая прошивка «на проверке» (OTA_TRIAL_MS). Она считается рабочей, только если
//     подключилась к Wi-Fi и к серверу и проработала OTA_CONFIRM_MS. Иначе (сбой, зависание, нет связи,
//     пропало питание) загрузчик платы сам возвращает прежнюю прошивку.
const uint32_t OTA_TRIAL_MS = 5 * 60 * 1000;    // сколько ждём, что новая прошивка выйдет на связь
const uint32_t OTA_CONFIRM_MS = 60 * 1000;      // столько она должна проработать со связью
const uint32_t OTA_IDLE_MS = 60 * 1000;         // обновление с сервера только после минуты без разговора
const uint32_t OTA_RETRY_MS = 30 * 60 * 1000;   // не скачалось: попробовать снова через полчаса

// встроенный в ядро набор корневых сертификатов: плата проверяет, что скачивает с настоящего сервера
extern const uint8_t crtBundleStart[] asm("_binary_x509_crt_bundle_start");
extern const uint8_t crtBundleEnd[] asm("_binary_x509_crt_bundle_end");

// Arduino сам подтверждает новую прошивку сразу при запуске. Нам так не надо: подтверждаем сами, когда есть связь
extern "C" bool verifyRollbackLater() { return true; }

static char cfgSsid[33], cfgPass[65], cfgToken[65], cfgOtaPw[65];
esp_timer_handle_t otaTrialTimer = nullptr;
uint32_t otaConnectedSince = 0;
uint32_t otaRetryAt = 0;

// короткий отпечаток прошивки (по нему плата узнаёт «свою» прошивку с сервера)
static String elfId(const esp_app_desc_t *d) {
  char hex[17];
  for (int i = 0; i < 8; i++) sprintf(hex + 2 * i, "%02x", d->app_elf_sha256[i]);
  return String(hex);
}

static void putIfChanged(const char *key, const char *val) {
  if (prefs.getString(key, "") != val) prefs.putString(key, val);
}

// Номер стола, Wi-Fi и пароли. Прошивка, пришедшая с сервера, одна на все столы: для неё берём то, что плата помнит.
void loadSettings() {
  const esp_partition_t *run = esp_ota_get_running_partition();
  String key = String("srv_") + run->label;
  bool fromServer = prefs.isKey("table") && prefs.getString(key.c_str(), "") == elfId(esp_app_get_description());
  if (fromServer) {
    TABLE_NUMBER = prefs.getInt("table", TABLE_NUMBER);
    prefs.getString("ssid", cfgSsid, sizeof(cfgSsid));
    prefs.getString("pass", cfgPass, sizeof(cfgPass));
    prefs.getString("token", cfgToken, sizeof(cfgToken));
    prefs.getString("otapw", cfgOtaPw, sizeof(cfgOtaPw));
    WIFI_SSID = cfgSsid;
    WIFI_PASSWORD = cfgPass;
    DEVICE_TOKEN = cfgToken;
    OTA_PASSWORD = cfgOtaPw;
  } else {
    if (prefs.getInt("table", -1) != TABLE_NUMBER) prefs.putInt("table", TABLE_NUMBER);
    putIfChanged("ssid", WIFI_SSID);
    putIfChanged("pass", WIFI_PASSWORD);
    putIfChanged("token", DEVICE_TOKEN);
    putIfChanged("otapw", OTA_PASSWORD);
  }
  Serial.printf("Прошивка версии %d (%s), место %s. Стол %d, настройки %s\n", FW_VERSION, FW_MARK, run->label,
                TABLE_NUMBER, fromServer ? "из памяти платы (прошивка с сервера)" : "из скетча");
}

static void otaTrialTimeout(void *) {
  // новая прошивка так и не подтвердилась (например, программа зависла): перезагрузка = возврат прежней
  esp_restart();
}

// Самое начало setup: прошивка на проверке? не вернулись ли мы к старой после неудачного обновления?
void otaBootCheck() {
  esp_ota_img_states_t st;
  otaTrial = esp_ota_get_state_partition(esp_ota_get_running_partition(), &st) == ESP_OK &&
             st == ESP_OTA_IMG_PENDING_VERIFY;
  int tried = prefs.getInt("ota_try", 0);          // какую версию ставили (-1 = из Arduino IDE)
  if (otaTrial) {
    Serial.printf("НОВАЯ ПРОШИВКА на проверке: если за %d мин не выйдет на связь с сервером, вернётся прежняя\n",
                  (int)(OTA_TRIAL_MS / 60000));
    esp_timer_create_args_t a = {};
    a.callback = otaTrialTimeout;
    a.name = "ota_trial";
    if (esp_timer_create(&a, &otaTrialTimer) == ESP_OK) esp_timer_start_once(otaTrialTimer, (uint64_t)OTA_TRIAL_MS * 1000);
  } else if (tried != 0) {
    prefs.remove("ota_try");
    if (esp_ota_get_last_invalid_partition() != nullptr) {
      Serial.printf("ВНИМАНИЕ: новая прошивка%s не прижилась, плата вернулась к версии %d\n",
                    tried > 0 ? (String(" версии ") + tried).c_str() : "", FW_VERSION);
      if (tried > 0) {
        otaFailedVer = tried;
        // одна попытка могла сорваться случайно (выключили свет). Вторая неудача = больше эту версию не берём
        int n = prefs.getInt("bad_ver", 0) == tried ? prefs.getInt("bad_n", 0) + 1 : 1;
        prefs.putInt("bad_ver", tried);
        prefs.putInt("bad_n", n);
      }
    }
  }
}

// Проверка закончилась неудачей: сразу назад к прежней прошивке
void otaRollbackNow(const char *why) {
  Serial.printf("Новая прошивка не работает (%s): возвращаю прежнюю\n", why);
  delay(200);
  esp_ota_mark_app_invalid_rollback_and_reboot();
}

// Каждый проход loop: подтверждение новой прошивки
void otaConfirmLoop() {
  if (!otaTrial) return;
  bool online = WiFi.status() == WL_CONNECTED && ws.isConnected();
  if (!online) { otaConnectedSince = 0; return; }
  if (otaConnectedSince == 0) otaConnectedSince = millis();
  if (millis() - otaConnectedSince < OTA_CONFIRM_MS) return;
  if (esp_ota_mark_app_valid_cancel_rollback() == ESP_OK) {
    otaTrial = false;
    if (otaTrialTimer) esp_timer_stop(otaTrialTimer);
    prefs.remove("ota_try");
    prefs.remove("bad_ver");
    prefs.remove("bad_n");
    Serial.printf("Новая прошивка версии %d проверена и оставлена\n", FW_VERSION);
    ws.sendTXT(String("{\"type\":\"fw_ok\",\"fw\":") + FW_VERSION + "}");
  }
}

// Обновление из Arduino IDE по сети
void otaLanSetup() {
  if (strlen(OTA_PASSWORD) < 8) {
    Serial.println("Обновление из Arduino IDE выключено: задайте OTA_PASSWORD (от 8 символов) и прошейте по USB");
    return;
  }
  String host = String("waiter-stol") + TABLE_NUMBER;
  ArduinoOTA.setHostname(host.c_str());
  ArduinoOTA.setPassword(OTA_PASSWORD);
  ArduinoOTA.setMdnsEnabled(true);
  ArduinoOTA.onStart([]() {
    micStop();
    ws.disconnect();
    prefs.putInt("ota_try", -1);
    Serial.println("Обновление из Arduino IDE: принимаю прошивку...");
  });
  ArduinoOTA.onEnd([]() { Serial.println("Прошивка принята, перезагружаюсь"); });
  ArduinoOTA.onError([](ota_error_t e) {
    prefs.remove("ota_try");
    Serial.printf("Обновление из Arduino IDE не удалось (ошибка %d%s), работаю на прежней\n", (int)e,
                  e == OTA_AUTH_ERROR ? ": неверный пароль" : "");
  });
  ArduinoOTA.begin();
  otaLanOn = true;
  Serial.printf("Обновление из Arduino IDE: порт «%s» (%s), с паролем\n", host.c_str(), WiFi.localIP().toString().c_str());
}

// Сервер прислал {"type":"ota","version":N,"md5":"..."}
static int jsonInt(const char *p, size_t len, const char *key) {
  const char *k = findIn(p, len, key);
  if (!k) return 0;
  k += strlen(key);
  while (k < p + len && (*k == ' ' || *k == ':' || *k == '"')) k++;
  return atoi(k);
}

void otaOffer(const char *p, size_t len) {
  int v = jsonInt(p, len, "\"version\"");
  const char *m = findIn(p, len, "\"md5\"");
  if (v <= FW_VERSION || !m) return;
  if (v == prefs.getInt("bad_ver", 0) && prefs.getInt("bad_n", 0) >= 2) {
    Serial.printf("Сервер предлагает версию %d, но она уже дважды не прижилась: пропускаю\n", v);
    return;
  }
  m += 5;
  while (m < p + len && (*m == ' ' || *m == ':' || *m == '"')) m++;
  if (m + 32 > p + len) return;
  memcpy(otaOfferMd5, m, 32);
  otaOfferMd5[32] = 0;
  otaOfferVer = v;
  otaRetryAt = 0;
  Serial.printf("На сервере новая прошивка версии %d (у меня %d): поставлю, когда за столом будет тихо\n", v, FW_VERSION);
}

// Скачивает прошивку с сервера и перезагружается в неё. При неудаче остаёмся на текущей.
void otaFromServer() {
  int ver = otaOfferVer;
  Serial.printf("Обновление с сервера: версия %d -> %d, скачиваю...\n", FW_VERSION, ver);
  micStop();
  ws.disconnect();                       // освобождаем память под второе защищённое соединение
  delay(100);
  String url = String(USE_SSL ? "https://" : "http://") + SERVER_HOST + ":" + SERVER_PORT +
               "/firmware/firmware.bin?token=" + DEVICE_TOKEN + "&table=" + TABLE_NUMBER + "&fw=" + FW_VERSION;
  NetworkClientSecure tls;
  NetworkClient plain;
  if (USE_SSL) tls.setCACertBundle(crtBundleStart, crtBundleEnd - crtBundleStart);
  httpUpdate.rebootOnUpdate(false);
  httpUpdate.setLedPin(-1);
  static int lastPct = -1;
  lastPct = -1;
  httpUpdate.onProgress([](int done, int total) {
    int pct = total > 0 ? done * 100 / total : 0;
    if (pct / 10 != lastPct / 10) Serial.printf("  скачано %d%%\n", pct);
    lastPct = pct;
  });
  // контрольную сумму сервер отдаёт в заголовке x-MD5: битый файл не запишется
  t_httpUpdate_return r = USE_SSL ? httpUpdate.update(tls, url) : httpUpdate.update(plain, url);
  if (r != HTTP_UPDATE_OK) {
    Serial.printf("Обновление не удалось: %s. Работаю на прежней, попробую через %d мин\n",
                  httpUpdate.getLastErrorString().c_str(), (int)(OTA_RETRY_MS / 60000));
    otaRetryAt = millis() + OTA_RETRY_MS;
    if (otaRetryAt == 0) otaRetryAt = 1;
    return;                              // WebSocket переподключится сам
  }
  // запоминаем: в этом месте флеша лежит прошивка с сервера, ей брать настройки из памяти платы
  const esp_partition_t *next = esp_ota_get_boot_partition();
  esp_app_desc_t d;
  if (next && esp_ota_get_partition_description(next, &d) == ESP_OK)
    prefs.putString((String("srv_") + next->label).c_str(), elfId(&d));
  prefs.putInt("ota_try", ver);
  Serial.println("Прошивка записана и проверена, перезагружаюсь в новую");
  delay(300);
  ESP.restart();
}

// Каждый проход loop
void otaLoop() {
  otaConfirmLoop();
  if (state != IDLE) return;
  if (otaLanOn) ArduinoOTA.handle();
  if (otaOfferVer > FW_VERSION && !otaTrial && !convoActive && millis() - stateSince > OTA_IDLE_MS &&
      (otaRetryAt == 0 || (int32_t)(millis() - otaRetryAt) >= 0) && WiFi.status() == WL_CONNECTED)
    otaFromServer();
}

// Серьёзная ошибка при запуске. Новая прошивка — сразу назад к прежней.
// Иначе остаёмся на связи, чтобы плату можно было перепрошить по воздуху, не разбирая светильник.
void serviceMode(const char *why) {
  if (otaTrial) otaRollbackNow(why);
  Serial.printf("Аварийный режим (%s): жду обновления прошивки по Wi-Fi\n", why);
  if (WiFi.status() != WL_CONNECTED) wifiConnect();
  if (!otaLanOn) otaLanSetup();
  if (!ws.isConnected()) wsConnect();
  for (;;) {
    ws.loop();
    if (otaLanOn) ArduinoOTA.handle();
    if (otaOfferVer > FW_VERSION && (otaRetryAt == 0 || (int32_t)(millis() - otaRetryAt) >= 0)) otaFromServer();
    delay(10);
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

// Подключение к Wi-Fi: ждём, пока не подключимся
void wifiConnect() {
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
}

void wsConnect() {
  String path = "/";
  if (strlen(DEVICE_TOKEN) > 0) path = String("/?token=") + DEVICE_TOKEN;
  if (USE_SSL) ws.beginSSL(SERVER_HOST, SERVER_PORT, path.c_str());
  else ws.begin(SERVER_HOST, SERVER_PORT, path.c_str());
  ws.onEvent(onWsEvent);
  ws.setReconnectInterval(3000);
  ws.enableHeartbeat(15000, 3000, 2);
}

void setup() {
  Serial.begin(115200);
  delay(500);
  printResetReason();
  prefs.begin("waiter", false);
  otaBootCheck();
  loadSettings();
  btnSetup();
  playVolume = prefs.getInt("vol", playVolume);
  if (playVolume > 100) playVolume = 100;   // выше 100% звук обрезается и усилитель берёт лишний ток (была перезагрузка)
  Serial.printf("Громкость ответа: %d%% (сменить: /vol N)\n", playVolume);

  rxBuf = (uint8_t *)ps_malloc(RX_BUF_BYTES);
  if (!rxBuf) {
    Serial.println("Нет PSRAM: выберите PSRAM = OPI PSRAM в меню Tools");
    serviceMode("нет PSRAM");
  }
  if (!setupAfe()) {
    Serial.println("Обработка звука не запустилась, проверьте настройки платы (см. начало файла)");
    serviceMode("не запустилась обработка звука");
  }

  wifiConnect();
  otaLanSetup();
  wsConnect();
  Serial.println("Готово. Нажмите кнопку или напишите вопрос в Serial Monitor.");
}

void loop() {
  ws.loop();
  handleSerial();
  otaLoop();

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
