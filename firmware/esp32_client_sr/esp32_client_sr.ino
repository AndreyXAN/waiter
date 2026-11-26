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
    /status   состояние платы;  /sens X, /micshift N  настройки;  /stop, /reboot
  Всё то же доступно без USB: на сервере страница «Платы» (https://сервер/devices) и аварийная страница
  на самой плате (http://адрес_платы/ в той же Wi-Fi сети, логин admin, пароль OTA_PASSWORD).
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
    SD на другой ножке (плата «тест 3» с микрофонами снизу: GPIO18): один раз команда /micsd 18, плата перезагрузится.
    Светодиоды: ШИМ на GPIO10 и GPIO11, яркость командой /led или ползунками на странице платы.
    Микрофоны лучше разнести на 4-7 см друг от друга, отверстиями в одну сторону.
    Усилитель MAX98357A и кнопка — как раньше (BCLK 15, LRC 16, DIN 17, кнопка GPIO7 на GND).

  ВАЖНО: нужен обновлённый сервер (server.py с поддержкой "vad"), иначе Яндекс оборвёт распознавание,
  пока гость молчит.

  ОБНОВЛЕНИЕ ПО WI-FI (плата внутри светильника, USB не нужен). Два способа:
    1) Из Arduino IDE по сети: компьютер в той же Wi-Fi сети, Tools → Port → «waiter-stol5 at 192.168...»,
       обычная кнопка «Загрузить», IDE спросит пароль OTA_PASSWORD.
    2) С сервера: файл прошивки кладётся на сервер (firmware/firmware.bin), сервер сам предлагает его
       платам со старой версией, плата скачивает его сразу, если не идёт разговор с гостем.
  Оба способа с откатом: новая прошивка 5 минут «на проверке». Если за это время она не вышла на связь
  с сервером, зависла или перезагрузилась, плата сама возвращается к прежней прошивке.
  Номер стола, Wi-Fi и пароли плата запоминает: прошивка с сервера (одна на все столы) их не меняет.
  Первый раз эту прошивку нужно залить по USB, дальше можно по воздуху.

  ПРИВЯЗКА К СТОЛУ С ТЕЛЕФОНА (вкладка lamp_setup.ino). У каждого светильника свой номер из 4 цифр
  (из заводского номера чипа). Пока светильник не привязан (нет ключа) или долго без Wi-Fi, он включает
  свою сеть Katya-НОМЕР без пароля, а при касании говорит свой номер и что делать. В кабинете ресторана:
  Столы → стол → «Привязать светильник», телефон подключают к сети Katya-НОМЕР и жмут «Отправить
  светильнику». Светильник получает Wi-Fi ресторана и одноразовый билет, меняет билет на ключ стола
  и перезапускается уже за столом. Поэтому WIFI_SSID и DEVICE_TOKEN ниже можно не заполнять.
  Настройки с телефона главнее настроек из скетча; забыть ключ стола — команда /unpair.
  ПЕРЕЕЗД В ДРУГУЮ СЕТЬ (прошивка 15): привязанный светильник без связи с сервером тоже включает Katya-НОМЕР,
  и телефон, подключившись, сам открывает страницу светильника: выбрать сеть, ввести пароль. Кабинет не нужен,
  стол остаётся тем же. Подключился — «Я подключился к новой сети»; нет — через 2 минуты прежняя сеть
  возвращается, снова Katya-НОМЕР и «Я не могу подключиться к сети, которую вы ввели».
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
#include <WebServer.h>         // аварийная страница на самой плате
#include <DNSServer.h>         // своя сеть светильника для привязки: любой адрес ведёт на его страницу
#include <HTTPClient.h>        // обмен билета привязки на ключ стола
#include "voice_ru.h"          // голосовые подсказки привязки (делает firmware/tools/make_voice.py)

// ---------- Журнал: всё, что плата пишет в Serial, копируется в память и уходит на сервер (панель «Платы») ----------
const int LOG_LINES = 300;                // столько последних строк помним
const int LOG_LINE_LEN = 200;
class LogOut : public Print {
 public:
  char (*lines)[LOG_LINE_LEN] = nullptr;  // кольцо строк в PSRAM
  volatile uint32_t head = 0;             // номер следующей строки
  uint32_t sent = 0;                      // до какой строки отправлено на сервер
  char cur[LOG_LINE_LEN];
  int curLen = 0;
  portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;

  void begin() {
    lines = (char (*)[LOG_LINE_LEN])ps_malloc(LOG_LINES * LOG_LINE_LEN);
  }
  size_t write(uint8_t c) override { return write(&c, 1); }
  size_t write(const uint8_t *b, size_t n) override {
    Serial.write(b, n);
    portENTER_CRITICAL(&mux);
    for (size_t i = 0; i < n; i++) {
      if (b[i] == '\n') endLine();
      else if (b[i] != '\r' && curLen < LOG_LINE_LEN - 1) cur[curLen++] = (char)b[i];
    }
    portEXIT_CRITICAL(&mux);
    return n;
  }
  // строка i (номер), безопасно для передачи: обрезанные русские буквы заменены
  bool get(uint32_t i, char *out) {
    portENTER_CRITICAL(&mux);
    bool ok = lines && i < head && head - i <= (uint32_t)LOG_LINES;
    if (ok) memcpy(out, lines[i % LOG_LINES], LOG_LINE_LEN);
    portEXIT_CRITICAL(&mux);
    return ok;
  }
 private:
  void endLine() {
    cur[curLen] = 0;
    fixUtf8(cur);
    if (lines) memcpy(lines[head % LOG_LINES], cur, curLen + 1);
    head++;
    curLen = 0;
  }
  // неполные или битые символы UTF-8 меняем на '?', иначе сервер закроет соединение
  static void fixUtf8(char *p) {
    uint8_t *s = (uint8_t *)p;
    while (*s) {
      int n = *s < 0x80 ? 1 : (*s & 0xE0) == 0xC0 ? 2 : (*s & 0xF0) == 0xE0 ? 3 : (*s & 0xF8) == 0xF0 ? 4 : 0;
      bool ok = n > 0;
      for (int k = 1; ok && k < n; k++) ok = (s[k] & 0xC0) == 0x80;
      if (!ok) { *s++ = '?'; continue; }
      s += n;
    }
  }
};
LogOut Log;

extern "C" {
#include "esp_afe_sr_models.h"
#include "esp_afe_config.h"
#include "model_path.h"
}

// Версия прошивки. УВЕЛИЧЬТЕ НА 1 при каждом изменении: плата берёт с сервера только более новую версию.
#define FW_VERSION 20

// ======================= НАСТРОЙКИ: ЗАПОЛНИТЕ =======================
// Wi-Fi, пароли и номер стола запоминаются в плате. При прошивке по USB или из Arduino IDE берутся отсюда,
// при прошивке с сервера остаются те, что плата уже помнит. Wi-Fi и ключ стола можно не заполнять:
// светильник получит их с телефона при привязке к столу (см. выше), и тогда они главнее этих.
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
bool USE_WAKEWORD = false;  // /wake on — разговор и по фразе «Hi ESP» без касания (по умолчанию нет: Андрей 24.11.2026 — не слушать зал постоянно)
const bool AFE_HIGH_PERF  = false;   // true: более качественная, но более тяжёлая обработка звука
const int  MIC_COUNT      = 2;       // сколько микрофонов подключено: 1 или 2
                                     //   1: шумоподавление + детектор голоса (L/R микрофона на GND)
                                     //   2: разделение источников BSS + детектор голоса (второй микрофон L/R на 3V3)

// Кнопка на GPIO7. Какая у вас:
//   0 — обычная механическая кнопка (между GPIO7 и GND)
//   1 — сенсорный модуль TTP223 (VCC→3V3, GND→GND, I/O→GPIO7)            ← рекомендую
//   2 — встроенный сенсор ESP32-S3: к GPIO7 провод и медная/фольговая площадка под крышкой, без модуля
const int  BUTTON_TYPE    = 2;   // сейчас: встроенный сенсор (0 — обычная кнопка между GPIO7 и GND)
float TOUCH_SENS          = 1.09;  // эталон 22.11.2026 (провод прямо к ножке): без касания ~52,5 тыс., касание ~59 тыс.
                                     // только для типа 2: во сколько раз должно вырасти показание при касании.
                                     // Срабатывает само — увеличьте (1.25); не срабатывает — уменьшите (1.08).
                                     // Подобрать: команда /touch в Serial Monitor или на панели (/sens 1.2 меняет)
// =====================================================================

// ---------- Пины ----------
const int MIC_SCK = 4, MIC_WS = 5;                   // оба INMP441
int MIC_SD = 18;                                      // данные микрофонов (на плате «тест 3» GPIO18). Хранится в памяти платы: команда /micsd 18 и перезагрузка.
                                                     // Плата «тест 3» с микрофонами снизу: SD проводом на GPIO18, а дорожка GPIO6
                                                     // там стала землёй микрофонов. Одна прошивка подходит всем платам: сервер
                                                     // раздаёт её всем столам, а ножку каждая плата помнит сама.
const int SPK_BCLK = 15, SPK_LRC = 16, SPK_DIN = 17;  // MAX98357A
const int BTN_PIN = 7;                                // GPIO7 = сенсорный канал T7 у ESP32-S3
const int LED_PINS[2] = {10, 11};                     // управление светодиодами (плата «тест 3»: H2-5 = GPIO10, H2-6 = GPIO11)
const bool LED_INVERT = false;                        // true, если светодиод горит при 0 на выводе (0% и 100% поменяются местами)
const uint32_t LED_FREQ = 20000;                      // ШИМ 20 кГц: не слышно и не мерцает на камеру
int ledPct[2] = {25, 25};                             // яркость, %. 50 = половина мощности. Команда /led, кнопки на странице

// ---------- Звук ----------
const uint32_t SAMPLE_RATE = 16000;
int MIC_SHIFT = 15;                       // 32-битный отсчёт микрофона -> 16 бит (меньше = громче). 12 и 14 давали перегруз (22.11.2026)
int playVolume = 100;                     // громкость ответа, %. Команда /vol N в Serial Monitor меняет и запоминает её
const uint32_t NO_SPEECH_MS = 6000;       // если гость так и не заговорил: ход окончен (бесплатно)
const uint32_t END_SILENCE_MS = 800;      // столько тишины после речи = гость договорил
// Прошивка 8: детектор голоса ESP-SR принимал за речь шум в комнате (в журнале «Гость говорит» при молчании,
// сервер ничего не распознавал, Катя прощалась). Теперь начало речи засчитываем, только если звук громче
// фона зала (noise на панели) хотя бы на SPEECH_OVER_DB. Команда /speechdb N меняет, /speechdb 0 выключает.
float SPEECH_OVER_DB = 13;      // эталон 22.11.2026: музыка рядом давала до +12 дБ, речь поверх неё +15…+33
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
// Прошивка 12: стук по корпусу меняет яркость (просьба Андрея 23.11.2026). В ожидании микрофоны слушают
// только стук (AFE не кормим): короткий громкий щелчок, намного громче фона. Настройки — команда /knock
volatile bool gKnockRun = false;      // слушаем стук (только в ожидании, без разговора)
volatile uint32_t gKnockN = 0;        // сколько стуков насчитала задача микрофонов
volatile int32_t gKnockPk = 0, gKnockBg = 0;   // пик последнего стука и фон в тот момент
bool knockOn = true;
int knockStep = 20;                   // шаг яркости, %: 0 → 20 → … → 100 → 0 (выбор Андрея 23.11.2026)
int knockMode = 2;                    // 2 = двойной стук «тук-тук» (одиночный путается со стуком по столу), 1 = каждый
int32_t KNOCK_MIN = 12000;            // стук не тише этого пика (отсчёты при MIC_SHIFT)
const int32_t KNOCK_RATIO = 6;        // и во столько раз громче фона
volatile int32_t gMicPeak = 0;        // самый громкий отсчёт микрофона с прошлого замера (для настройки MIC_SHIFT)
volatile int32_t gMicPeakR = 0;       // то же для второго (правого) микрофона: виден в тесте /mic
// шум зала: сумма квадратов отсчётов обоих микрофонов в единицах «как при MIC_SHIFT 20» (не зависит от /micshift)
volatile float gNoiseSum = 0;
volatile uint32_t gNoiseCnt = 0;
// то же для проверки «это речь, а не шум»: громкость звука в «Слушаю...» против фона зала (свои счётчики,
// чтобы не мешать замеру шума)
volatile float gLvlSum = 0;
volatile uint32_t gLvlCnt = 0;
// самопроверка: задача микрофонов копирует сюда сырые отсчёты (левый, правый, левый, ...)
int32_t *volatile gCap = nullptr;
volatile uint32_t gCapN = 0, gCapMax = 0;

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
// сервер сам спросил гостей (пречек в iiko: «Не хотите оставить отзыв?», прошивка 20): после фразы коротко слушаем
volatile bool gAnnounceListen = false;

uint8_t *rxBuf = nullptr;
volatile size_t rxLen = 0;
// Прошивка 13: ответ играем по мере прихода (раньше ждали audio_end: при слабом Wi-Fi 0,5–1,5 с тишины).
// Набралось RX_PREBUF_BYTES — начинаем; буфер опустел раньше audio_end — ждём данных тишиной.
const size_t RX_PREBUF_BYTES = 16000 * 2 * 3 / 2;     // 1,5 с звука (16 кГц, 16 бит)
volatile bool gRxOpen = false;        // audio_start пришёл, audio_end ещё нет
volatile bool gRxEarly = false;       // проигрывание уже начато до audio_end
volatile bool gRxSkip = false;        // проигрывание прервали: остаток этого ответа выбрасываем
volatile size_t gRxExpect = 0;        // сколько байт обещал сервер (audio_start)
// Прошивка 19 (просьба Андрея 26.11.2026: речь иногда прерывалась): по умолчанию снова ждём ответ целиком.
// /stream on — играть по мере прихода (тогда старт после 1,5 с звука, а не 0,35)
bool rxStream = false;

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

// ---------- Панель «Платы»: команды с сервера и с аварийной страницы ----------
char gRemoteCmd[80] = "";              // команда ждёт выполнения в loop (не в обработчике WebSocket)
volatile bool gRemoteCmdNew = false;
volatile bool gStopReq = false;        // /stop: прервать тест микрофона или сенсора
extern bool lampApOn;                  // своя сеть Katya-НОМЕР включена (lamp_setup.ino)
volatile bool gAuthBad = false;        // сервер не принял ключ (светильник отвязали в кабинете)
bool wsOn = false;                     // связь с сервером запущена (без ключа не запускаем)
const char *gResetWhy = "";
WebServer web(80);                     // аварийная страница на плате
bool webOn = false;
void logPump();
void remotePoll();                     // во время длинных тестов: связь, журнал, команда /stop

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
// Прошивка 10: гость выключил Катю касанием, а сервер уже готовил ответ — через 16 с он всё равно звучал
// (журнал 22.11.2026, 17:57). Теперь звук, пришедший после выключения касанием, не играем, пока не начнётся
// новый разговор или не придёт команда с панели (не дольше DROP_AFTER_END_MS)
const uint32_t DROP_AFTER_END_MS = 60000;
uint32_t dropAudioSince = 0;          // 0 = не выбрасываем
// режимы световых эффектов (см. «Световые эффекты»); int, а не enum: Arduino ставит объявления функций выше
const int FX_IDLE = 0, FX_START = 1, FX_LISTEN = 2, FX_THINK = 3, FX_SPEAK = 4, FX_END = 5;
volatile int fxMode = FX_IDLE;
bool fxOn = true;
uint32_t fxSince = 0, fxLastAt = 0;
float fxK = 1.0f;                         // множитель яркости сейчас
bool btnRamp = false;                 // идёт долгое касание (меняем яркость): залипанием не считать
// Прошивка 9: после «выключить» касанием сенсор 2 с не слушаем. Раньше палец, убранный не сразу, или дрожание
// показания сразу начинали новый разговор, и Катя снова говорила «Чем вам помочь?» (журнал 22.11.2026)
const uint32_t BTN_COOLDOWN_MS = 2000;
uint32_t btnFreeAt = 0;                   // раньше этого времени касание не начинает разговор
bool touchCalPending = false;         // яркость сменили во время разговора: сенсор перекалибровать, когда закончится
uint32_t touchHitV = 0;               // показание, на котором засчитали последнее касание (пишем в журнал)
const uint8_t TOUCH_HOLD = 10;        // столько замеров подряд (по 10 мс) выше порога = касание
volatile bool spkOn = false;          // динамик играет: показания сенсора искажаются, не подстраиваемся
volatile uint32_t spkOffAt = 0;

void btnSetup() {
  if (BUTTON_TYPE == 0) pinMode(BTN_PIN, INPUT_PULLUP);
  else if (BUTTON_TYPE == 1) pinMode(BTN_PIN, INPUT_PULLDOWN);
  else {
    // запоминаем показание без касания (в этот момент кнопку не трогать)
    // первые замеры после включения врут (в логе было 150-800 тысяч при настоящих ~20 тысячах): пропускаем их
    for (int i = 0; i < 40; i++) { touchRead(BTN_PIN); delay(10); }
    touchCalibrate();
  }
}

// Замер «без касания». Повторяется командой /touchcal и после смены яркости светодиодов:
// ШИМ светодиодов рядом с проводом сенсора меняет его показания
void touchCalibrate() {
  if (BUTTON_TYPE != 2) return;
  uint64_t sum = 0;
  for (int i = 0; i < 32; i++) { sum += touchRead(BTN_PIN); delay(5); }
  touchBase = sum / 32;
  Log.printf("Сенсор: показание без касания %u, порог %u\n", (unsigned)touchBase, (unsigned)(touchBase * TOUCH_SENS));
}

// ---------- Светодиоды (ШИМ на GPIO10 и GPIO11) ----------
void ledApply(int i) {
  if (fxMode != FX_IDLE) return;          // идёт эффект: он сам возьмёт новую яркость
  int pct = constrain(ledPct[i], 0, 100);
  uint32_t duty = (uint32_t)pct * 1023 / 100;
  if (LED_INVERT) duty = 1023 - duty;
  ledcWrite(LED_PINS[i], duty);
}

void ledSetup() {
  for (int i = 0; i < 2; i++) {
    ledPct[i] = constrain(prefs.getInt(i ? "led2" : "led1", ledPct[i]), 0, 100);
    if (!ledcAttach(LED_PINS[i], LED_FREQ, 10)) Log.printf("Светодиоды: GPIO%d не запустился\n", LED_PINS[i]);
    ledApply(i);
  }
  Log.printf("Светодиоды: GPIO%d %d%%, GPIO%d %d%%\n", LED_PINS[0], ledPct[0], LED_PINS[1], ledPct[1]);
}

// ---------- Световые эффекты вместо звуковых сигналов (прошивка 10, просьба Андрея 22.11.2026) ----------
// Коснулись — свет разгорается; Катя слушает — свет медленно «дышит»; думает — лёгкое мерцание;
// говорит — ровно и чуть ярче; разговор окончен — плавно к обычной яркости. /fx off — выключить эффекты
// (тогда снова звуковые сигналы). Обычная яркость — ledPct (/led, /light, долгое касание), эффекты её не меняют.

void ledOut(float k) {
  for (int i = 0; i < 2; i++) {
    float base = ledPct[i];
    if (fxMode != FX_IDLE && base < 12) base = 12;   // свет выключен: эффект всё равно виден, но мягко
    float pct = base * k;
    if (pct > 100) pct = 100;
    if (pct < 0) pct = 0;
    uint32_t duty = (uint32_t)(pct * 1023 / 100);
    if (LED_INVERT) duty = 1023 - duty;
    ledcWrite(LED_PINS[i], duty);
  }
}

void fxSet(int m) {
  if (m == fxMode) return;
  if (m == FX_END && fxMode == FX_IDLE) return;
  fxMode = m;
  fxSince = millis();
  fxLastAt = 0;
}

void fxTick() {
  uint32_t now = millis();
  if (now - fxLastAt < 20) return;        // 50 раз в секунду хватает для плавности
  fxLastAt = now;
  if (!fxOn && fxMode != FX_IDLE) { fxMode = FX_IDLE; fxK = 1; ledOut(1); return; }
  float t = (now - fxSince) / 1000.0f, k = 1;
  switch (fxMode) {
    case FX_IDLE: return;
    case FX_START: k = 0.3f + 0.9f * (t < 0.4f ? t / 0.4f : 1); break;          // разгорается до 120%
    case FX_LISTEN: k = 0.6f + 0.4f * (0.5f + 0.5f * cosf(2 * PI * t / 2.0f)); break;
    case FX_THINK: k = 0.8f + 0.2f * (0.5f + 0.5f * sinf(2 * PI * t / 0.45f)); break;
    case FX_SPEAK: k = 1.2f; break;
    case FX_END:
      k = fxK + (1 - fxK) * (t < 0.6f ? t / 0.6f : 1);
      if (t >= 0.6f) { fxMode = FX_IDLE; fxK = 1; ledOut(1); return; }
      ledOut(k);
      return;
  }
  fxK = k;
  ledOut(k);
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
  // касание засчитываем, только если показание выше порога TOUCH_HOLD раз подряд (100 мс): всплески помех не в счёт.
  // Прошивка 8: было 3 раза (30 мс) — после перепайки провода сенсора плата начинала разговор сама
  bool above = v > touchBase * TOUCH_SENS;  // у ESP32-S3 при касании показание растёт
  streak = above ? (streak < TOUCH_HOLD ? streak + 1 : TOUCH_HOLD) : 0;
  bool now = streak >= TOUCH_HOLD || (last && above);
  if (now && !last) { touchedSince = millis(); touchHitV = v; }
  if (now && !btnRamp && millis() - touchedSince > 4000) {
    // «касание» дольше 4 секунд — это не палец, а залипание (сдвинулся провод, вода, другое заземление):
    // принимаем текущее показание за новое «без касания», иначе плата ждёт отпускания вечно и кажется зависшей
    Log.printf("Сенсор залип (%u при пороге %u): перенастроился\n", (unsigned)v, (unsigned)(touchBase * TOUCH_SENS));
    touchBase = v;
    streak = 0;
    now = false;
  }
  last = now;
  // медленно подстраиваемся под влажность и температуру, но не во время звука и не сразу после него:
  // усилитель сбивает показания, и раньше «ноль» сенсора уползал вниз, а потом срабатывало ложное касание
  if (!above && !spkOn && millis() - spkOffAt > 1000 && fxMode == FX_IDLE && !btnRamp)
    touchBase = (touchBase * 63 + v) / 64;
  return last;
}

// /touch: 10 секунд показывать показания сенсора, чтобы подобрать TOUCH_SENS
void touchMeter() {
  if (BUTTON_TYPE != 2) {
    Log.printf("Кнопка типа %d: %s\n", BUTTON_TYPE, btnDown() ? "нажата" : "отпущена");
    return;
  }
  Log.println("Касайтесь сенсора 10 секунд...");
  uint32_t t0 = millis();
  gStopReq = false;
  while (millis() - t0 < 10000 && !gStopReq) {
    uint32_t v = touchRead(BTN_PIN);
    Log.printf("  сенсор %7u  (без касания %u, порог %u) %s\n", (unsigned)v, (unsigned)touchBase,
                  (unsigned)(touchBase * TOUCH_SENS), v > touchBase * TOUCH_SENS ? "КАСАНИЕ" : "");
    uint32_t t = millis();
    while (millis() - t < 300) { remotePoll(); delay(10); }
  }
  Log.println("Тест сенсора окончен");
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
    Log.println("Нет памяти для задачи микрофонов");
    vTaskDelete(NULL);
  }
  float kbg = 300;                        // фон для стука: средний пик кусочков по 8 мс
  uint32_t kLast = 0;
  for (;;) {
    bool feeding = gMicRun;
    gFeedIdle = !feeding;
    if (!feeding && !gKnockRun) {
      vTaskDelay(pdMS_TO_TICKS(5));
      continue;
    }
    size_t need = n * 2 * sizeof(int32_t), got = 0;
    while (got < need && (gMicRun || gKnockRun)) {
      size_t r = micI2S.readBytes((char *)raw + got, need - got);
      if (r == 0) vTaskDelay(1);
      got += r;
    }
    if (got < need) continue;
    if (gKnockRun && !spkOn && millis() - spkOffAt > 500) {
      for (int b = 0; b + 128 <= n; b += 128) {
        int32_t bp = 0;
        for (int i = b; i < b + 128; i++) {
          int32_t a = abs((int32_t)clamp16(raw[2 * i] >> MIC_SHIFT));
          if (a > bp) bp = a;
          a = abs((int32_t)clamp16(raw[2 * i + 1] >> MIC_SHIFT));
          if (a > bp) bp = a;
        }
        uint32_t now = millis();
        if (bp > KNOCK_MIN && bp > kbg * KNOCK_RATIO) {
          if (now - kLast > 150) { gKnockPk = bp; gKnockBg = (int32_t)kbg; gKnockN++; }
          kLast = now;                    // звон после стука — тот же стук
        } else if (now - kLast > 300) {
          kbg = kbg * 0.98f + bp * 0.02f;
        }
      }
    }
    if (!feeding || !gMicRun) continue;
    int32_t pk = 0, pkR = 0;
    float ss = 0;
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
      float fl = raw[2 * i] * (1.0f / 1048576), fr = raw[2 * i + 1] * (1.0f / 1048576);   // 2^20 = MIC_SHIFT 20
      ss += fl * fl;
      if (MIC_COUNT >= 2) ss += fr * fr;
    }
    if (pk > gMicPeak) gMicPeak = pk;
    if (pkR > gMicPeakR) gMicPeakR = pkR;
    gNoiseSum += ss;
    gNoiseCnt += n * (MIC_COUNT >= 2 ? 2 : 1);
    gLvlSum += ss;
    gLvlCnt += n * (MIC_COUNT >= 2 ? 2 : 1);
    int32_t *cap = gCap;
    if (cap) {
      uint32_t k = gCapN;
      for (int i = 0; i < n && k < gCapMax; i++, k++) { cap[2 * k] = raw[2 * i]; cap[2 * k + 1] = raw[2 * i + 1]; }
      gCapN = k;
    }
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
    Log.println("Ошибка: не запустился I2S микрофонов");
    return false;
  }
  micI2S.setTimeout(50);

  srmodel_list_t *models = esp_srmodel_init("model");
  if (!models || models->num == 0) {
    Log.println("ВНИМАНИЕ: модели ESP-SR не найдены. Проверьте Partition Scheme = ESP SR 16M. "
                   "Работаю на простом детекторе голоса WebRTC.");
  } else {
    for (int i = 0; i < models->num; i++) Log.printf("Модель ESP-SR: %s\n", models->model_name[i]);
  }

  // M = микрофон, R = опорный сигнал динамика (для подавления эха)
  const char *format = MIC_COUNT >= 2 ? (BARGE_IN ? "MMR" : "MM") : (BARGE_IN ? "MR" : "M");
  afe_config_t *cfg = afe_config_init(format, models, AFE_TYPE_SR, AFE_HIGH_PERF ? AFE_MODE_HIGH_PERF : AFE_MODE_LOW_COST);
  if (!cfg) {
    Log.println("Ошибка: не удалось создать настройки ESP-SR");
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
  if (USE_WAKEWORD && !cfg->wakenet_init) { Log.println("Модели слова «Hi ESP» нет: только касание"); USE_WAKEWORD = false; }
  cfg->memory_alloc_mode = AFE_MEMORY_ALLOC_MORE_PSRAM;
  cfg->afe_perferred_core = 1;
  cfg->afe_perferred_priority = 5;
  cfg = afe_config_check(cfg);

  afe = esp_afe_handle_from_config(cfg);
  afeData = afe ? afe->create_from_config(cfg) : nullptr;
  afe_config_free(cfg);
  if (!afeData) {
    Log.println("Ошибка: ESP-SR не запустился");
    return false;
  }
  feedChunk = afe->get_feed_chunksize(afeData);
  feedChannels = afe->get_feed_channel_num(afeData);
  Log.printf("ESP-SR готов: микрофонов %d, кусок %d отсчётов, каналов %d\n", MIC_COUNT, feedChunk, feedChannels);
  afe->print_pipeline(afeData);

  if (BARGE_IN) refBuf = (int16_t *)heap_caps_malloc(REF_LEN * sizeof(int16_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
  xTaskCreatePinnedToCore(feedTask, "mic_feed", 6 * 1024, NULL, 6, NULL, 0);
  return true;
}

// ---------- Громкость по шуму зала ----------
// Микрофоны слушают зал, пока за столом молчат: раз в 30 с по 1,5 с в ожидании гостей и в начале каждого
// «Слушаю...», пока гость не заговорил. Берём самые тихие моменты (стук посуды и голоса рядом не в счёт) — это фон.
// Чем шумнее фон, тем громче ответ: от volQuiet (тихий зал) до playVolume (шумный зал, /vol), не выше 100%.
// По своему писку громкость не подбираем: гость сидит дальше микрофонов, и ему мешает шум зала, а не динамик.
bool autoVol = true;                      // /autovol on|off
int volQuiet = 20;                        // громкость в тихом зале, % (/volmin N)
float noiseQuietDb = -75, noiseLoudDb = -55;   // эталон 22.11.2026: тихо −80, музыка рядом −66 → 40%
                                                // фон «тихо» и «шумно», дБ (/noiseq ТИХО ШУМНО). Подобрать по /noise
float noiseDb = NAN;                      // фон зала сейчас (середина последних 5 замеров)
const uint32_t NOISE_EVERY_MS = 30000, NOISE_SAMPLE_MS = 1500;
float nzWin[40];                          // уровни по 0,1 с текущего замера
int nzWinN = 0;
float nzHist[5];
int nzHistN = 0;
uint32_t nzLastAt = 0, nzIdleStart = 0, nzIdleLast = 0;
bool nzIdle = false;

int volumeNow() {
  int top = playVolume > 100 ? 100 : playVolume;
  if (!autoVol || isnan(noiseDb)) return top;
  int lo = volQuiet < top ? volQuiet : top;
  if (lo < 5) lo = 5;
  float t = (noiseDb - noiseQuietDb) / (noiseLoudDb - noiseQuietDb);
  if (t < 0) t = 0;
  if (t > 1) t = 1;
  return (int)lroundf(lo * powf((float)top / lo, t));   // ровно по децибелам между «тихо» и «шумно»
}

void noiseBegin() {
  nzWinN = 0;
  gNoiseSum = 0;
  gNoiseCnt = 0;
  nzLastAt = millis();
}

// раз в 0,1 с: уровень за прошедшие 0,1 с. ok = false: окно не в счёт (гость говорит)
void noiseTick(bool ok) {
  if (millis() - nzLastAt < 100) return;
  nzLastAt = millis();
  float s = gNoiseSum;
  uint32_t c = gNoiseCnt;
  gNoiseSum = 0;
  gNoiseCnt = 0;
  if (!ok || c < 500 || spkOn || millis() - spkOffAt < 400 || nzWinN >= 40) return;   // свой звук тоже не в счёт
  float rms = sqrtf(s / c);
  nzWin[nzWinN++] = rms > 0 ? 20.0f * log10f(rms / 32768.0f) : -120.0f;
}

static void sortF(float *a, int n) {
  for (int i = 1; i < n; i++)
    for (int j = i; j > 0 && a[j] < a[j - 1]; j--) { float t = a[j]; a[j] = a[j - 1]; a[j - 1] = t; }
}

void noiseEnd() {
  if (nzWinN < 5) { nzWinN = 0; return; }
  sortF(nzWin, nzWinN);
  float v = nzWin[nzWinN / 5];            // тише 80% окон: фон, а не всплески
  nzWinN = 0;
  if (nzHistN == 5) { memmove(nzHist, nzHist + 1, 4 * sizeof(float)); nzHistN = 4; }
  nzHist[nzHistN++] = v;
  float h[5];
  memcpy(h, nzHist, nzHistN * sizeof(float));
  sortF(h, nzHistN);
  noiseDb = h[nzHistN / 2];
}

// в ожидании гостей: раз в 30 с послушать зал 1,5 с (кнопке не мешает: loop идёт как обычно)
void noiseIdleLoop() {
  if (USE_WAKEWORD) return;               // там микрофоны и так заняты
  uint32_t now = millis();
  if (!nzIdle) {
    if (now - nzIdleLast < NOISE_EVERY_MS || now - stateSince < 3000 || spkOn || gMicRun) return;
    micStart();
    noiseBegin();
    nzIdle = true;
    nzIdleStart = now;
    return;
  }
  afe_fetch_result_t *res;
  while ((res = afe->fetch_with_delay(afeData, 0)) != nullptr && res->ret_value != ESP_FAIL) {}
  noiseTick(true);
  if (now - nzIdleStart >= NOISE_SAMPLE_MS) noiseIdleStop();
}

void noiseIdleStop() {
  if (!nzIdle) return;
  nzIdle = false;
  micStop();
  noiseEnd();
  nzIdleLast = millis();
}

void printNoise() {
  if (isnan(noiseDb)) Log.printf("Шум зала: ещё не измерен. Громкость %d%%\n", volumeNow());
  else Log.printf("Шум зала: %.1f дБ (тихо %.0f, шумно %.0f) -> громкость %d%% (от %d до %d)%s\n", noiseDb, noiseQuietDb,
                  noiseLoudDb, volumeNow(), volQuiet < playVolume ? volQuiet : playVolume, playVolume,
                  autoVol ? "" : ", по шуму ВЫКЛЮЧЕНО");
}

// ---------- Самопроверка при включении: тон 1 кГц, слушаем обоими микрофонами ----------
// Динамик внизу светильника, микрофоны вверху: тон может доходить до них слабо. Это не поломка, поэтому
// «динамик не услышан» — предупреждение, а не ошибка. Порог проверяется на живой плате: смотрите цифры на панели.
const float SELFTEST_HEARD_DB = 10;       // на столько дБ тон должен подняться над фоном на частоте 1 кГц
String selfTestText = "";

static void captureArm(int32_t *buf, uint32_t frames) {
  gCapN = 0;
  gCapMax = frames;
  gCap = buf;
}

static bool captureWait(uint32_t frames) {
  uint32_t t0 = millis();
  while (gCapN < frames && millis() - t0 < frames * 1000 / SAMPLE_RATE + 500) {
    afe_fetch_result_t *res;
    while ((res = afe->fetch_with_delay(afeData, 0)) != nullptr && res->ret_value != ESP_FAIL) {}
    delay(5);
  }
  gCap = nullptr;
  delay(40);                              // задача микрофонов могла ещё дописывать буфер
  return gCapN >= frames;
}

// уровень частоты 1 кГц в канале ch (0 — микрофон 1, 1 — микрофон 2), дБ
static float toneDb(const int32_t *x, uint32_t n, int ch) {
  const float c = 2.0f * cosf(2.0f * PI * 1000.0f / SAMPLE_RATE);
  float s1 = 0, s2 = 0;
  for (uint32_t i = 0; i < n; i++) {
    float s0 = x[2 * i + ch] * (1.0f / 1048576) + c * s1 - s2;
    s2 = s1;
    s1 = s0;
  }
  float p = (s1 * s1 + s2 * s2 - c * s1 * s2) / ((float)n * n);
  return 10.0f * log10f(p + 1e-12f);
}

// есть ли сигнал: разброс сырых 24-битных отсчётов (у живого INMP441 даже в тишине — сотни единиц)
static bool micAlive(const int32_t *x, uint32_t n, int ch) {
  double sum = 0, sq = 0;
  for (uint32_t i = 0; i < n; i++) {
    double v = x[2 * i + ch] >> 8;
    sum += v;
    sq += v * v;
  }
  double m = sum / n;
  return sq / n - m * m > 8.0 * 8.0;
}

void selfTest() {
  const uint32_t F = SAMPLE_RATE * 4 / 10;   // 0,4 с
  int32_t *bg = (int32_t *)ps_malloc(F * 2 * sizeof(int32_t));
  int32_t *tn = (int32_t *)ps_malloc(F * 2 * sizeof(int32_t));
  if (!bg || !tn) { free(bg); free(tn); selfTestText = "нет памяти"; return; }
  bool wasRunning = gMicRun;
  micStart();
  delay(150);                                // первые отсчёты после запуска микрофонов пропускаем
  captureArm(bg, F);
  bool okBg = captureWait(F);
  // тон 0,8 с; запись включаем, когда он уже звучит
  spkOpen();
  int16_t fr[256];
  const uint32_t total = SAMPLE_RATE * 8 / 10, armAt = SAMPLE_RATE / 4;
  float ph = 0;
  for (uint32_t i = 0; i < total; i += 128) {
    for (int j = 0; j < 128; j++) {
      int16_t v = (int16_t)(8000.0f * sinf(ph));
      ph += 2.0f * PI * 1000.0f / SAMPLE_RATE;
      if (ph > 2.0f * PI) ph -= 2.0f * PI;
      fr[2 * j] = fr[2 * j + 1] = v;
    }
    spkI2S.write((uint8_t *)fr, sizeof(fr));
    if (i <= armAt && i + 128 > armAt) captureArm(tn, F);
  }
  memset(fr, 0, sizeof(fr));
  for (int k = 0; k < 8; k++) spkI2S.write((uint8_t *)fr, sizeof(fr));
  spkI2S.end();
  spkOn = false;
  spkOffAt = millis();
  bool okTn = captureWait(F);
  if (!wasRunning) micStop();

  String t;
  bool heard = false, allAlive = true;
  if (!okBg || !okTn) t = "микрофоны не дали звук (I2S)";
  else {
    for (int ch = 0; ch < MIC_COUNT; ch++) {
      bool alive = micAlive(bg, F, ch) || micAlive(tn, F, ch);
      float rise = toneDb(tn, F, ch) - toneDb(bg, F, ch);
      if (!alive) allAlive = false;
      if (alive && rise >= SELFTEST_HEARD_DB) heard = true;
      Log.printf("Самопроверка: микрофон %d %s, тон громче фона на %.0f дБ\n", ch + 1,
                 alive ? "даёт сигнал" : "НЕТ СИГНАЛА", rise);
      if (ch) t += "; ";
      t += "мик " + String(ch + 1) + (alive ? ": есть" : ": НЕТ СИГНАЛА");
      if (alive) t += " (тон +" + String((int)lroundf(rise > 0 ? rise : 0)) + " дБ)";
    }
    t += heard ? "; динамик слышен" : "; динамик не услышан (порог +" + String((int)SELFTEST_HEARD_DB) + " дБ)";
  }
  free(bg);
  free(tn);
  selfTestText = t;
  Log.printf("Самопроверка: %s%s\n", t.c_str(),
             allAlive && !heard ? ". Динамик далеко от микрофонов, это может быть и не поломка: проверьте /tone на слух" : "");
}

// ---------- Динамик ----------
void spkOpen() {
  spkOn = true;
  spkI2S.setPins(SPK_BCLK, SPK_LRC, SPK_DIN);
  if (!spkI2S.begin(I2S_MODE_STD, SAMPLE_RATE, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO, I2S_STD_SLOT_BOTH))
    Log.println("Ошибка: не запустился I2S динамика");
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
  int vol = volumeNow();
  bool stream = gRxOpen;                  // ответ ещё идёт: играем по мере прихода
  float sec = (float)((stream && gRxExpect > rxLen) ? gRxExpect / 2 : samples) / SAMPLE_RATE;
  if (autoVol && !isnan(noiseDb))
    Log.printf("Проигрываю: %.1f с, громкость %d%% (шум зала %.0f дБ)%s\n", sec, vol, noiseDb, stream ? ", по мере прихода" : "");
  else
    Log.printf("Проигрываю: %.1f с, громкость %d%%%s\n", sec, vol, stream ? ", по мере прихода" : "");
  uint32_t gotAt = millis(), waitMs = 0;
  if (listen) micStart();
  fxSet(FX_SPEAK);
  fxTick();
  spkOpen();
  const int16_t *pcm = (const int16_t *)rxBuf;
  static int16_t mono[256];
  static int16_t stereo[512];
  uint32_t speechMs = 0;
  size_t i = 0;
  for (;;) {
    if (gRxOpen) {                        // забираем, что пришло (после audio_end — нет: следующий ответ ждёт своей очереди)
      ws.loop();
      size_t now = rxLen / 2;
      if (now > samples) { samples = now; gotAt = millis(); }
    }
    if (i >= samples) {
      if (!gRxOpen) break;
      if (millis() - gotAt > 4000) { Log.println("Звук ответа перестал приходить"); break; }
      memset(stereo, 0, sizeof(stereo));  // данных нет: тишина 16 мс, ждём
      spkI2S.write((uint8_t *)stereo, sizeof(stereo));
      waitMs += 16;
      if (btnDown()) { result = PLAY_BUTTON; break; }
      continue;
    }
    size_t c = samples - i;
    if (c > 256) c = 256;
    for (size_t j = 0; j < c; j++) {
      mono[j] = clamp16(((int32_t)pcm[i + j] * vol) / 100);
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
  if (gRxOpen) gRxSkip = true;            // прервали посреди прихода: остаток не копим
  if (waitMs >= 200) Log.printf("Ждали звук посреди ответа: %.1f с (слабый Wi-Fi?)\n", waitMs / 1000.0f);
  rxLen = 0;
  return result;
}

// ---------- Автотест и калибровка вместе с человеком (прошивка 10, 22.11.2026) ----------
// Запуск: голосом «автотест светильника НОМЕР» (сервер сверяет номер) или командой /autotest на панели.
// Катя сама говорит, что делать (фразы озвучивает сервер без нейросети: {"type":"tts"}), светильник меряет
// и сам сохраняет настройки: порог сенсора, усиление микрофона, громкость в тишине и в шуме, проверку речи.
// Итог — строка «АВТОТЕСТ ИТОГ» в журнале. /calib — только шаг громкости при текущем фоне. /stop — прервать.
const int CALIB_STEPS[] = {25, 35, 50, 65, 80, 100};
const uint32_t CALIB_CLIP_MS = 3500, CALIB_WAIT_MS = 2500;
const int AT_SAY_VOL = 70;                // громкость подсказок автотеста
const int LIGHT_MIN = 10;                 // гость голосом / касанием не делает свет темнее (выключить — /led 0)
bool autotestPending = false;             // попросили автотест во время разговора: запустить после него
int lightPrev = 25;                       // яркость до «выключи свет» (для «включи свет»)

int lightNow() { return max(ledPct[0], ledPct[1]); }

// Обе линии к уровню pct, сохраняя их соотношение (без записи в память)
void lightLevel(int pct) {
  int cur = lightNow();
  for (int i = 0; i < 2; i++) {
    ledPct[i] = cur > 0 ? constrain((ledPct[i] * pct + cur / 2) / cur, 0, 100) : pct;
    ledApply(i);
  }
}

void lightSave() {
  prefs.putInt("led1", ledPct[0]);
  prefs.putInt("led2", ledPct[1]);
  if (lightNow() > 0) prefs.putInt("lprev", lightNow());
  if (state == IDLE && !convoActive) { delay(100); touchCalibrate(); }
  else touchCalPending = true;
}

// /light up|down|on|off|N — свет голосом гостя (сервер шлёт команду); гостю 10–100%, «выключи» = 0
void lightCmd(String a) {
  a.trim();
  int cur = lightNow(), t;
  if (a == "up") t = cur < LIGHT_MIN ? 25 : cur + 20;
  else if (a == "down") t = cur - 20;
  else if (a == "off") { if (cur > 0) lightPrev = cur; t = 0; }
  else if (a == "on") t = cur > 0 ? cur : lightPrev;
  else if (a.length() && isDigit(a[0])) t = a.toInt();
  else { Log.printf("Свет сейчас %d%%. /light up|down|on|off|10...100\n", cur); return; }
  if (a != "off") t = constrain(t, LIGHT_MIN, 100);
  lightLevel(t);
  lightSave();
  Log.printf("Свет: %d%% (GPIO%d %d%%, GPIO%d %d%%)\n", lightNow(), LED_PINS[0], ledPct[0], LED_PINS[1], ledPct[1]);
}

// Долгое касание (дольше 1 с) — свет плавно ярче до 100%, потом темнее до 10%, и так по кругу; отпустили — запомнили
void lightRamp() {
  btnRamp = true;
  fxSet(FX_IDLE);
  int dir = lightNow() >= 100 ? -1 : 1;
  float lv = max(lightNow(), LIGHT_MIN);
  Log.println("Долгое касание: меняю яркость");
  while (btnDown()) {
    lv += dir;
    if (lv >= 100) { lv = 100; dir = -1; }
    if (lv <= LIGHT_MIN) { lv = LIGHT_MIN; dir = 1; }
    lightLevel((int)lv);
    uint32_t t = millis();
    while (millis() - t < 40) { ws.loop(); delay(5); }
  }
  btnRamp = false;
  delay(200);
  lightSave();
  Log.printf("Яркость: %d%%\n", lightNow());
  btnFreeAt = millis() + 500;
}

// Прошивка 11: касание во время разговора. Короткое (палец убрали за 1 с) — true, разговор закончить;
// долгое — меняем яркость, разговор продолжается (false). Раньше долгое касание обрывало разговор,
// а палец на сенсоре плата принимала за залипание (журнал 22.11.2026)
uint32_t knockSeen = 0, knockPrevAt = 0, knockSaveAt = 0;

// Стук: следующий шаг яркости (100% → 0). Сохраняем через 3 с после последнего стука, а не на каждый
void knockLoop() {
  bool want = knockOn && state == IDLE && !convoActive && !spkOn && !autotestPending;
  if (want != gKnockRun) {               // стуки, пока не слушали (разговор, автотест, звук), не считаем
    gKnockRun = want;
    knockSeen = gKnockN;
    knockPrevAt = 0;
    return;
  }
  if (knockSaveAt && millis() > knockSaveAt) { knockSaveAt = 0; lightSave(); }
  uint32_t n = gKnockN;
  if (n == knockSeen) return;
  knockSeen = n;
  if (!want) return;
  uint32_t now = millis();
  Log.printf("Стук: пик %d, фон %d\n", (int)gKnockPk, (int)gKnockBg);
  if (knockMode == 2) {
    bool pair = knockPrevAt && now - knockPrevAt < 700;
    knockPrevAt = pair ? 0 : now;
    if (!pair) return;
  }
  int cur = lightNow();
  int t = cur >= 100 ? 0 : min(100, (cur / knockStep + 1) * knockStep);
  lightLevel(t);
  knockSaveAt = now + 3000;
  Log.printf("Яркость стуком: %d%%\n", t);
}

bool tapOrRamp() {
  uint32_t t0 = millis();
  while (btnDown()) {
    ws.loop();
    delay(10);
    if (millis() - t0 > 1000) {
      int m = fxMode;
      lightRamp();
      fxSet(m);
      return false;
    }
  }
  return true;
}
float calibNoise = NAN;

// Фон зала за ms: тихие 20% окон по 0,1 с (как у замера шума); в burst — самое громкое окно (всплески музыки)
float measureNoise(uint32_t ms, float *burst) {
  bool was = gMicRun;
  micStart();
  noiseBegin();
  uint32_t t0 = millis();
  while (millis() - t0 < ms) {
    afe_fetch_result_t *res;
    while ((res = afe->fetch_with_delay(afeData, 0)) != nullptr && res->ret_value != ESP_FAIL) {}
    noiseTick(true);
    ws.loop();
    fxTick();
    delay(5);
  }
  if (!was) micStop();
  if (nzWinN < 5) { nzWinN = 0; return NAN; }
  sortF(nzWin, nzWinN);
  float v = nzWin[nzWinN / 5];
  if (burst) *burst = nzWin[nzWinN - 1];
  nzWinN = 0;
  return v;
}

float measureNoiseNow(uint32_t ms) { return measureNoise(ms, nullptr); }

// Проигрывает pcm (16 кГц моно) на громкости vol. stopOnTouch: касание прерывает, вернёт true
bool playPcm(const int16_t *pcm, size_t n, int vol, bool stopOnTouch) {
  static int16_t stereo[512];
  bool touched = false;
  fxSet(FX_SPEAK);
  fxTick();
  spkOpen();
  for (size_t i = 0; i < n && !touched;) {
    size_t c = n - i;
    if (c > 256) c = 256;
    for (size_t j = 0; j < c; j++) stereo[2 * j] = stereo[2 * j + 1] = clamp16(((int32_t)pcm[i + j] * vol) / 100);
    spkI2S.write((uint8_t *)stereo, c * 2 * sizeof(int16_t));
    i += c;
    if (stopOnTouch && btnDown()) touched = true;
  }
  memset(stereo, 0, sizeof(stereo));
  for (int q = 0; q < 4; q++) spkI2S.write((uint8_t *)stereo, sizeof(stereo));
  spkI2S.end();
  spkOn = false;
  spkOffAt = millis();
  fxSet(FX_THINK);
  return touched;
}

// Озвучить фразу сервером: звук ложится в rxBuf. false — не пришла за 10 с
bool ttsGet(const char *text) {
  if (!ws.isConnected()) { Log.println("Автотест: нет связи с сервером"); return false; }
  String t = text;
  t.replace("\"", "'");
  t.replace("\\", " ");
  gPlayReady = gDone = gReplyGot = false;
  rxLen = 0;
  ws.sendTXT(String("{\"type\":\"tts\",\"text\":\"") + t + "\"}");
  uint32_t t0 = millis();
  while ((!gPlayReady || gRxOpen) && millis() - t0 < 10000 && !gStopReq) { ws.loop(); fxTick(); logPump(); delay(5); }
  if (!gPlayReady) { Log.println("Автотест: озвучка не пришла"); return false; }
  gPlayReady = false;
  return rxLen > 0;
}

bool ttsSay(const char *text) {
  Log.printf("Автотест: «%s»\n", text);
  logPump();
  if (!ttsGet(text)) { beep(660, 150); return false; }
  playPcm((const int16_t *)rxBuf, rxLen / 2, AT_SAY_VOL, false);
  rxLen = 0;
  return true;
}

// Ждать касания до ms. true — коснулись (палец уже убран)
bool waitTouch(uint32_t ms) {
  uint32_t t0 = millis();
  while (millis() - t0 < ms && !gStopReq) {
    ws.loop();
    fxTick();
    logPump();
    if (millis() - spkOffAt > 200 && btnDown()) {
      waitRelease();
      delay(300);
      return true;
    }
    delay(10);
  }
  return false;
}

// Записать фразу человека: пики микрофонов (дБ от предела при нынешнем MIC_SHIFT), самое громкое окно 0,1 с
// в шкале шума зала, был ли перегруз
void recordPhrase(uint32_t ms, float &pkL, float &pkR, float &loud, bool &clip) {
  micStart();
  delay(100);
  afeFlush();
  gMicPeak = 0;
  gMicPeakR = 0;
  gLvlSum = 0;
  gLvlCnt = 0;
  int32_t mL = 0, mR = 0;
  loud = -120;
  uint32_t t0 = millis(), lvAt = millis();
  fxSet(FX_LISTEN);
  while (millis() - t0 < ms) {
    afe_fetch_result_t *res;
    while ((res = afe->fetch_with_delay(afeData, 0)) != nullptr && res->ret_value != ESP_FAIL) {}
    if (millis() - lvAt >= 100) {
      lvAt = millis();
      float s = gLvlSum;
      uint32_t c = gLvlCnt;
      gLvlSum = 0;
      gLvlCnt = 0;
      float db = (c > 0 && s > 0) ? 20.0f * log10f(sqrtf(s / c) / 32768.0f) : -120.0f;
      if (db > loud) loud = db;
    }
    if (gMicPeak > mL) mL = gMicPeak;
    if (gMicPeakR > mR) mR = gMicPeakR;
    ws.loop();
    fxTick();
    delay(5);
  }
  micStop();
  fxSet(FX_THINK);
  clip = mL >= 32000 || mR >= 32000;
  pkL = mL > 0 ? 20.0f * log10f(mL / 32768.0f) : -90;
  pkR = mR > 0 ? 20.0f * log10f(mR / 32768.0f) : -90;
}

// Начало ответа Кати всё громче; человек касается, когда хорошо слышно. Вернёт громкость или -1
int volumeRamp() {
  if (!ttsGet("Добрый вечер! Я Катя, подскажу по меню и позову официанта.")) return -1;
  size_t clip = SAMPLE_RATE * CALIB_CLIP_MS / 1000;
  if (clip > rxLen / 2) clip = rxLen / 2;
  for (size_t k = 0; k < sizeof(CALIB_STEPS) / sizeof(CALIB_STEPS[0]) && !gStopReq; k++) {
    int vol = CALIB_STEPS[k];
    Log.printf("Громкость: пробую %d%%\n", vol);
    logPump();
    bool hit = playPcm((const int16_t *)rxBuf, clip, vol, true);
    if (!hit) hit = waitTouch(CALIB_WAIT_MS);
    else { waitRelease(); delay(300); }
    if (hit) { rxLen = 0; beep(880, 60); return vol; }
  }
  rxLen = 0;
  return -1;
}

void applyQuietVolume(int chosen, float noise) {
  volQuiet = chosen;
  prefs.putInt("vmin", chosen);
  noiseQuietDb = roundf(noise + 3);
  if (noiseLoudDb < noiseQuietDb + 6) noiseLoudDb = noiseQuietDb + 15;
  prefs.putFloat("nzq", noiseQuietDb);
  prefs.putFloat("nzl", noiseLoudDb);
  Log.printf("Громкость: в тишине (фон %.0f дБ) хорошо слышно с %d%%. Тихий зал теперь до %.0f дБ\n", noise, chosen,
             noiseQuietDb);
}

void applyNoisyVolume(int chosen, float noise) {
  int top = playVolume > 100 ? 100 : playVolume;
  int lo = volQuiet < top ? volQuiet : top;
  if (lo < 5) lo = 5;
  if (chosen <= lo || noise <= noiseQuietDb) {
    Log.printf("Громкость: при фоне %.0f дБ хватило %d%% — как в тишине, пороги не меняю\n", noise, chosen);
    return;
  }
  float t = (top > lo) ? logf((float)chosen / lo) / logf((float)top / lo) : 1;
  float loud = t >= 0.99f ? noise : noiseQuietDb + (noise - noiseQuietDb) / t;
  if (loud < noiseQuietDb + 3) loud = noiseQuietDb + 3;
  if (loud > 0) loud = 0;
  noiseLoudDb = roundf(loud);
  prefs.putFloat("nzl", noiseLoudDb);
  Log.printf("Громкость: при фоне %.0f дБ хорошо слышно с %d%%. Пороги шума теперь %.0f %.0f\n", noise, chosen,
             noiseQuietDb, noiseLoudDb);
}

// /calib: один шаг громкости при нынешнем фоне
void calibStart() {
  gKnockRun = false;
  Log.println("Калибровка громкости: сядьте на место гостя. Меряю фон 2 с, не говорите...");
  float noise = measureNoiseNow(2000);
  if (isnan(noise)) { Log.println("Калибровка: фон не измерился"); return; }
  Log.printf("Калибровка: фон %.0f дБ. Коснитесь светильника, как только станет хорошо слышно\n", noise);
  int chosen = volumeRamp();
  if (chosen < 0) { Log.println("Калибровка: касания не было даже на 100%. Ничего не меняю"); return; }
  if (noise <= noiseQuietDb + 3) applyQuietVolume(chosen, noise);
  else applyNoisyVolume(chosen, noise);
  noiseDb = noise;
  btnFreeAt = millis() + BTN_COOLDOWN_MS;
  printNoise();
}

void autoTest() {
  gStopReq = false;
  gKnockRun = false;
  noiseIdleStop();
  micStop();
  String sum = "";
  Log.println("===== АВТОТЕСТ: начало =====");
  // 0. Связь, температура, самопроверка динамика и микрофонов
  int rs = 0;
  for (int i = 0; i < 5; i++) { rs += WiFi.RSSI(); delay(50); }
  rs /= 5;
  Log.printf("Автотест: Wi-Fi %d дБм%s, %.0f °C\n", rs, rs < -72 ? " — слабо: роутер или повторитель ближе" : "",
             temperatureRead());
  sum += "Wi-Fi " + String(rs) + " дБм" + (rs < -72 ? " (слабо)" : "") + "; ";
  selfTest();
  sum += selfTestText + "; ";
  if (!ttsSay("Начинаю автотест светильника. Не трогайте светильник и помолчите пять секунд.")) goto done;
  {
    // 1. Ноль сенсора и фон тишины; заодно — не путают ли сенсор световые эффекты
    delay(500);
    touchCalibrate();
    uint32_t base = touchBase, maxNo = 0;
    float quietBurst = NAN;
    uint32_t t0 = millis();
    fxSet(FX_IDLE); ledOut(1);
    float quiet = NAN;
    {
      // 2 с тишины: фон и сенсор без касания
      bool was = gMicRun;
      micStart();
      noiseBegin();
      while (millis() - t0 < 2500) {
        afe_fetch_result_t *res;
        while ((res = afe->fetch_with_delay(afeData, 0)) != nullptr && res->ret_value != ESP_FAIL) {}
        noiseTick(true);
        uint32_t v = touchRead(BTN_PIN);
        if (v > maxNo) maxNo = v;
        ws.loop();
        delay(10);
      }
      if (!was) micStop();
      if (nzWinN >= 5) { sortF(nzWin, nzWinN); quiet = nzWin[nzWinN / 5]; quietBurst = nzWin[nzWinN - 1]; }
      nzWinN = 0;
    }
    uint32_t maxFx = 0;
    if (fxOn) {
      // 2,5 с эффектов «слушаю» и «думаю»: насколько они сдвигают сенсор
      uint32_t t1 = millis();
      fxSet(FX_LISTEN);
      while (millis() - t1 < 2500) {
        if (millis() - t1 > 1300 && fxMode == FX_LISTEN) fxSet(FX_THINK);
        fxTick();
        uint32_t v = touchRead(BTN_PIN);
        if (v > maxFx) maxFx = v;
        ws.loop();
        delay(10);
      }
      fxSet(FX_END);
      while (fxMode != FX_IDLE) { fxTick(); delay(10); }
    }
    Log.printf("Автотест: сенсор без касания %u (до %u), с эффектами света до %u; фон тишины %.0f дБ\n",
               (unsigned)base, (unsigned)maxNo, (unsigned)maxFx, quiet);
    logPump();
    // 2. Касания: три раза держать до сигнала
    if (!ttsSay("Теперь коснитесь светильника и держите, пока не услышите сигнал. Так три раза.")) goto done;
    uint32_t touchMin = UINT32_MAX;
    int got = 0;
    for (int n = 0; n < 3 && !gStopReq; n++) {
      uint32_t tw = millis(), above = 0;
      bool held = false;
      while (millis() - tw < 15000 && !gStopReq) {
        uint32_t v = touchRead(BTN_PIN);
        above = v > base * 1.03f ? above + 1 : 0;
        if (above >= 5) { held = true; break; }
        ws.loop();
        logPump();
        delay(10);
      }
      if (!held) break;
      delay(150);
      uint32_t mn = UINT32_MAX, ts = millis();
      while (millis() - ts < 500) { uint32_t v = touchRead(BTN_PIN); if (v < mn) mn = v; delay(10); }
      beep(880, 60);
      if (mn < touchMin) touchMin = mn;
      got++;
      uint32_t tr = millis();
      while (millis() - tr < 5000 && touchRead(BTN_PIN) > base * 1.02f) { ws.loop(); delay(10); }
      delay(400);
    }
    uint32_t noTouch = maxNo > maxFx ? maxNo : maxFx;
    if (got == 0) {
      Log.println("Автотест: касания не дождалась — порог сенсора не меняю");
      sum += "сенсор: не проверен; ";
    } else if (touchMin <= noTouch + base / 50) {
      Log.printf("Автотест: касание (%u) почти не отличается от «без касания» (%u): проверьте провод сенсора\n",
                 (unsigned)touchMin, (unsigned)noTouch);
      sum += "сенсор: ПЛОХО отличает касание; ";
    } else {
      float sens = ((noTouch + touchMin) / 2.0f) / base;
      if (sens < 1.03f) sens = 1.03f;
      if (sens > 1.6f) sens = 1.6f;
      TOUCH_SENS = sens;
      prefs.putFloat("sens", sens);
      Log.printf("Автотест: касание от %u, без касания до %u → порог x%.2f (%u)\n", (unsigned)touchMin,
                 (unsigned)noTouch, sens, (unsigned)(base * sens));
      sum += "сенсор x" + String(sens, 2) + "; ";
    }
    logPump();
    // 3. Микрофон: фраза с места гостя
    if (!ttsSay("Сядьте на место гостя и после сигнала скажите обычным голосом: принесите, пожалуйста, меню.")) goto done;
    for (int tries = 0; tries < 4 && !gStopReq; tries++) {
      beep(880, 80);
      float pkL, pkR, loud;
      bool clip;
      recordPhrase(4000, pkL, pkR, loud, clip);
      float over = isnan(quiet) ? 99 : loud - quiet;
      Log.printf("Автотест: микрофон 1 %.0f дБ, микрофон 2 %.0f дБ%s, речь громче фона на %.0f дБ (MIC_SHIFT %d)\n",
                 pkL, pkR, clip ? ", ПЕРЕГРУЗ" : "", over, MIC_SHIFT);
      logPump();
      if (over < 10) { if (!ttsSay("Я вас не расслышала. Скажите, пожалуйста, ещё раз.")) goto done; continue; }
      if (MIC_COUNT >= 2 && fabsf(pkL - pkR) > 10)
        Log.printf("Автотест: микрофон %d тише другого на %.0f дБ — проверьте его\n", pkL < pkR ? 1 : 2, fabsf(pkL - pkR));
      if (clip && MIC_SHIFT < 18) {
        MIC_SHIFT++;
        prefs.putInt("mshift", MIC_SHIFT);
        if (!ttsSay("Громковато для микрофона. Скажите, пожалуйста, ещё раз так же.")) goto done;
        continue;
      }
      if (!clip && (pkL > pkR ? pkL : pkR) < -24 && MIC_SHIFT > 12) {
        MIC_SHIFT--;
        prefs.putInt("mshift", MIC_SHIFT);
        if (!ttsSay("Тихо. Скажите, пожалуйста, ещё раз так же.")) goto done;
        continue;
      }
      break;
    }
    sum += "MIC_SHIFT " + String(MIC_SHIFT) + "; ";
    // 4. Громкость в тишине
    if (!ttsSay("Сейчас я буду говорить всё громче. Коснитесь светильника сразу, как только вам станет слышно без напряжения. Самую большую громкость ждать не нужно.")) goto done;
    {
      int q = volumeRamp();
      if (q > 0 && !isnan(quiet)) { applyQuietVolume(q, quiet); sum += "тишина " + String(q) + "%; "; }
      else sum += "тишина: не выбрано; ";
    }
    logPump();
    // 5. Шум зала: фон, всплески музыки, речь поверх шума, громкость в шуме
    if (!ttsSay("Теперь включите музыку или шум, как в зале вечером, и коснитесь светильника.")) goto done;
    float noisy = NAN, burst = NAN;
    for (int tries = 0; tries < 2 && !gStopReq; tries++) {
      if (!waitTouch(90000)) break;
      noisy = measureNoise(3000, &burst);
      if (!isnan(noisy) && !isnan(quiet) && noisy < quiet + 6) {
        Log.printf("Автотест: шум %.0f дБ почти как тишина (%.0f)\n", noisy, quiet);
        if (tries == 0 && !ttsSay("Шум слишком тихий. Сделайте погромче и коснитесь светильника.")) goto done;
        noisy = NAN;
        continue;
      }
      break;
    }
    if (isnan(noisy)) {
      sum += "шум: не проверен; ";
    } else {
      Log.printf("Автотест: фон в шуме %.0f дБ, всплески до +%.0f дБ\n", noisy, burst - noisy);
      if (!ttsSay("Скажите обычным голосом: позовите официанта.")) goto done;
      beep(880, 80);
      float pkL, pkR, loud;
      bool clip;
      recordPhrase(4000, pkL, pkR, loud, clip);
      float over = loud - noisy, need = roundf(burst - noisy + 3);
      if (need < 8) need = 8;
      if (need > 15) need = 15;               // прошивка 11: выше 15 дБ тихого гостя уже не слышно (автотест 22.11: 19 дБ)
      if (over - 6 < need) {
        Log.printf("Автотест: речь в шуме громче фона лишь на %.0f дБ (музыка до +%.0f)\n", over, burst - noisy);
        need = over - 6 < 8 ? 8 : roundf(over - 6);   // запас 6 дБ на гостя, который говорит тише
      }
      SPEECH_OVER_DB = need;
      prefs.putFloat("spdb", need);
      Log.printf("Автотест: речь в шуме +%.0f дБ → проверка речи %.0f дБ\n", over, need);
      sum += "речь " + String(need, 0) + " дБ; ";
      if (!ttsSay("Теперь снова коснитесь сразу, как только станет слышно без напряжения, громче ждать не нужно.")) goto done;
      int v = volumeRamp();
      if (v > 0) { applyNoisyVolume(v, noisy); sum += "шум " + String(v) + "% при " + String(noisy, 0) + " дБ; "; }
      noiseDb = noisy;
    }
    sum += "пороги " + String(noiseQuietDb, 0) + " " + String(noiseLoudDb, 0) + ", громкость " + String(volQuiet) +
           "–" + String(playVolume) + "%";
    ttsSay("Автотест окончен, настройки сохранены. Музыку можно выключить.");
  }
done:
  if (gStopReq) sum += " (прервано)";
  Log.println("АВТОТЕСТ ИТОГ: " + sum);
  Log.println("===== АВТОТЕСТ: конец =====");
  gStopReq = false;
  rxLen = 0;
  gPlayReady = false;
  fxSet(FX_END);
  btnFreeAt = millis() + BTN_COOLDOWN_MS;
  touchCalibrate();
}

// ---------- События WebSocket ----------
void onWsEvent(WStype_t type, uint8_t *payload, size_t length) {
  switch (type) {
    case WStype_DISCONNECTED:
      Log.println("Нет связи с сервером, переподключаюсь...");
      break;
    case WStype_CONNECTED: {
      Log.println("Подключено к серверу");
      String hello = String("{\"type\":\"hello\",\"role\":\"device\",\"table\":") + TABLE_NUMBER +
                     ",\"vad\":true,\"fw\":" + FW_VERSION + (otaTrial ? ",\"fw_trial\":true" : "") +
                     (otaFailedVer ? String(",\"fw_failed\":") + otaFailedVer : String("")) + lampHello() + "}";
      ws.sendTXT(hello);
      break;
    }
    case WStype_BIN:
      if (gRxSkip) break;
      if (rxBuf && rxLen + length <= RX_BUF_BYTES) {
        memcpy(rxBuf + rxLen, payload, length);
        rxLen += length;
      }
      if (rxStream && gRxOpen && !gRxEarly && !gPlayReady && rxLen >= RX_PREBUF_BYTES) { gRxEarly = true; gPlayReady = true; }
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
        gAnnounceListen = findIn(p, length, "\"listen\": true") != nullptr || findIn(p, length, "\"listen\":true") != nullptr;
        Log.println(gAnnounceListen ? "Сервер спрашивает гостей (пречек): после фразы слушаю ответ" : "Сообщение гостям от сервера");
      } else if (msgIs(p, length, "say")) {
        Log.printf("Помощник: %.*s\n", (int)(length > 200 ? 200 : length), p);
      } else if (msgIs(p, length, "final")) {
        gFinal = true;
        Log.printf("Распознано: %.*s\n", (int)(length > 200 ? 200 : length), p);
      } else if (msgIs(p, length, "reply")) {
        gFinal = true;
        gReplyGot = true;
        Log.printf("Ответ: %.*s\n", (int)(length > 400 ? 400 : length), p);
        if (findIn(p, length, "\"audio\": false")) gDone = true;
      } else if (msgIs(p, length, "audio_start")) {
        rxLen = 0;
        gRxOpen = true;
        gRxEarly = gRxSkip = false;
        const char *b = findIn(p, length, "\"bytes\":");
        gRxExpect = b ? (size_t)atol(b + 8) : 0;
      } else if (msgIs(p, length, "audio_end")) {
        gRxOpen = false;
        if (!gRxEarly && !gRxSkip && rxLen > 0) gPlayReady = true;
        gRxSkip = false;
        if (gReplyGot) gDone = true;
      } else if (msgIs(p, length, "cmd")) {
        const char *c = findIn(p, length, "\"cmd\":");
        if (c) {
          c += 6;
          while (c < p + length && (*c == ' ' || *c == '"')) c++;
          size_t n = 0;
          while (c + n < p + length && c[n] != '"' && n < sizeof(gRemoteCmd) - 1) n++;
          if (n == 5 && memcmp(c, "/stop", 5) == 0) gStopReq = true;   // сразу, даже посреди теста
          else if (!gRemoteCmdNew) {
            memcpy(gRemoteCmd, c, n);
            gRemoteCmd[n] = 0;
            gRemoteCmdNew = true;
          }
        }
      } else if (msgIs(p, length, "ota")) {
        otaOffer(p, length);
      } else if (msgIs(p, length, "ota_none")) {
        Log.printf("На сервере нет прошивки новее версии %d\n", FW_VERSION);
      } else if (msgIs(p, length, "error")) {
        Log.printf("Ошибка сервера: %.*s\n", (int)(length > 300 ? 300 : length), p);
        if (findIn(p, length, "\"auth\"")) gAuthBad = true;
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
  gRxOpen = gRxEarly = gRxSkip = false;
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
  if (lampPress()) return;                // не привязан или нет Wi-Fi: говорит свой номер и что делать
  if (!ws.isConnected()) {
    Log.println("Нет связи с сервером");
    beep(300, 250);
    return;
  }
  if (BUTTON_TYPE == 2 && touchHitV)
    Log.printf("Начинаю разговор (касание: сенсор %u, без касания %u, порог %u)\n", (unsigned)touchHitV,
               (unsigned)touchBase, (unsigned)(touchBase * TOUCH_SENS));
  else Log.println("Начинаю разговор");
  touchHitV = 0;
  dropAudioSince = 0;
  fxSet(FX_START);
  noiseIdleStop();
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
  if (!btnDown()) return false;
  return tapOrRamp();
}

void endConversationByButton() {
  Log.println("Разговор завершён кнопкой");
  micStop();
  ws.sendTXT("{\"type\":\"cancel\",\"end\":true}");
  convoActive = false;
  if (!fxOn) beep(440, 60);
  fxSet(FX_END);
  waitRelease();
  btnFreeAt = millis() + BTN_COOLDOWN_MS;
  dropAudioSince = millis();
  if (!dropAudioSince) dropAudioSince = 1;
  resetFlags();
  setState(IDLE);
}

// Слушает гостя: на сервер уходит только речь. Возвращает true, если гость нажал кнопку (закончить разговор).
bool listenTurn(bool skipBeep) {
  if (!skipBeep) {
    if (!fxOn) beep(880, 80);               // сигнал «говорите» (с эффектами вместо него «дышит» свет)
  }
  bool wasRunning = gMicRun;
  micStart();
  fxSet(FX_LISTEN);
  if (!skipBeep || !wasRunning) {
    delay(150);                             // прошивка 8: было 60 мс, и хвост сигнала «говорите» попадал в запись
    afeFlush();                             // наш сигнал «говорите» в запись не попадает
  }                                         // а если гость перебил голосом, его речь уже в буфере: не трогаем
  Log.println("Слушаю...");
  uint32_t lastLevel = millis();
  gMicPeak = 0;
  noiseBegin();                             // пока гость молчит, заодно меряем шум зала

  static int16_t out[3200];                 // копим ~0,2 с перед отправкой
  size_t n = 0;
  bool speaking = false, userEnd = false;
  uint32_t t0 = millis(), speechStart = 0, sent = 0;
  // громкость звука по 0,1 с (в шкале шума зала): три последних окна и самое громкое за фразу
  float lv[3] = {-120, -120, -120}, lvMax = -120;
  uint32_t lvAt = millis(), quietVad = 0;
  gLvlSum = 0;
  gLvlCnt = 0;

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
    logPump();
    if (convoActive && btnDown() && tapOrRamp()) { userEnd = true; break; }
    fxTick();
    noiseTick(!speaking);
    if (millis() - lvAt >= 100) {
      lvAt = millis();
      float s = gLvlSum;
      uint32_t c = gLvlCnt;
      gLvlSum = 0;
      gLvlCnt = 0;
      float db = (c > 0 && s > 0) ? 20.0f * log10f(sqrtf(s / c) / 32768.0f) : -120.0f;
      lv[0] = lv[1]; lv[1] = lv[2]; lv[2] = db;
      if (speaking && db > lvMax) lvMax = db;
    }
    afe_fetch_result_t *res = afe->fetch_with_delay(afeData, pdMS_TO_TICKS(30));
    if (!res || res->ret_value == ESP_FAIL) continue;
    uint32_t now = millis();
    if (now - lastLevel >= 500) {           // уровень микрофона раз в полсекунды: помогает подобрать MIC_SHIFT
      printLevel(speaking ? "речь  " : "ожидаю");
      lastLevel = now;
    }

    if (!speaking) {
      float loud = lv[0] > lv[1] ? lv[0] : lv[1];
      if (lv[2] > loud) loud = lv[2];
      bool gateOk = SPEECH_OVER_DB <= 0 || isnan(noiseDb) || loud >= noiseDb + SPEECH_OVER_DB;
      if (res->vad_state == VAD_SPEECH && !gateOk) {
        // детектор голоса сработал, а звук почти на уровне фона: это шум, не отправляем
        if (quietVad++ == 0)
          Log.printf("Похоже на шум, не на речь: громче фона на %.0f дБ (нужно %.0f). Не отправляю\n",
                     loud - noiseDb, SPEECH_OVER_DB);
        if (now - t0 > NO_SPEECH_MS) { Log.println("Гость молчит: ничего не отправлено"); break; }
      } else if (res->vad_state == VAD_SPEECH) {
        speaking = true;
        speechStart = now;
        lvMax = loud;
        if (isnan(noiseDb)) Log.println("Гость говорит, передаю звук");
        else Log.printf("Гость говорит, передаю звук (громче фона на %.0f дБ)\n", loud - noiseDb);
        if (res->vad_cache_size > 0) push(res->vad_cache, res->vad_cache_size / 2);   // начало фразы
        push(res->data, res->data_size / 2);
      } else if (now - t0 > NO_SPEECH_MS) {
        Log.println("Гость молчит: ничего не отправлено");
        break;
      }
    } else {
      push(res->data, res->data_size / 2);
      if (res->vad_state == VAD_SILENCE) {     // AFE уже выждал END_SILENCE_MS тишины
        if (isnan(noiseDb)) Log.println("Гость договорил");
        else Log.printf("Гость договорил (самое громкое: фон +%.0f дБ)\n", lvMax - noiseDb);
        break;
      }
      if (now - speechStart > MAX_SPEECH_MS) break;
    }
  }
  micStop();
  noiseEnd();
  if (n > 0 && !userEnd) { ws.sendBIN((uint8_t *)out, n * 2); sent += n; }
  if (userEnd) return true;
  ws.sendTXT("{\"type\":\"end\"}");
  fxSet(FX_THINK);
  Log.printf("Отправлено звука: %.1f с, жду ответ...\n", (float)sent / SAMPLE_RATE);
  return false;
}

// Вопрос текстом из Serial Monitor
void sendTextQuestion(String q) {
  q.trim();
  if (q.length() == 0) return;
  if (state != IDLE) { Log.println("Подождите, идёт диалог"); return; }
  if (!ws.isConnected()) { Log.println("Нет связи с сервером"); return; }
  q.replace("\"", "'");
  q.replace("\\", " ");
  resetFlags();
  convoActive = false;
  dropAudioSince = 0;
  String m = String("{\"type\":\"text\",\"table\":") + TABLE_NUMBER + ",\"text\":\"" + q + "\"}";
  ws.sendTXT(m);
  setState(WAIT_REPLY);
  Log.println("Отправил вопрос текстом: " + q);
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
  Log.printf("  микрофон [%s] %s %5.1f дБ%s\n", label, meter, db, pk >= 32000 ? "  ПЕРЕГРУЗ: увеличьте MIC_SHIFT" : "");
}

// Тестовый сигнал для проверки громкости: 1 кГц, затем «гамма» 300-3000 Гц
void toneTest() {
  Log.printf("Тест динамика, громкость %d%%\n", playVolume);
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
  Log.println("Тест динамика окончен");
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
  Log.printf("Тест микрофонов %d с. Говорите по очереди в каждый. Остановить раньше: кнопка или /stop.\n", seconds);
  Log.println(MIC_COUNT >= 2 ? "   время   микрофон 1 (L/R на GND)          микрофон 2 (L/R на 3V3)"
                                : "   время   микрофон 1 (L/R на GND)");
  micStart();
  gMicPeak = 0;
  gMicPeakR = 0;
  gStopReq = false;
  uint32_t t0 = millis(), last = millis();
  int dead1 = 0, dead2 = 0, lines = 0, louder1 = 0, louder2 = 0;
  while (millis() - t0 < (uint32_t)seconds * 1000) {
    afe_fetch_result_t *res;
    while ((res = afe->fetch_with_delay(afeData, 0)) != nullptr && res->ret_value != ESP_FAIL) {}
    if (btnDown()) { waitRelease(); break; }
    remotePoll();
    if (gStopReq) break;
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
        Log.printf("  %5.1f с  %s %5.1f дБ   %s %5.1f дБ%s\n", t, b1, d1, b2, d2, who);
      else
        Log.printf("  %5.1f с  %s %5.1f дБ\n", t, b1, d1);
    }
    delay(10);
  }
  micStop();
  // итог простыми словами
  Log.println("Итог теста:");
  if (lines == 0) return;
  Log.printf("  микрофон 1: %s\n", dead1 > lines / 2 ? "НЕТ СИГНАЛА (проверьте VDD, GND, SCK, WS, SD и L/R на GND)" : "даёт сигнал");
  if (MIC_COUNT >= 2) {
    Log.printf("  микрофон 2: %s\n", dead2 > lines / 2 ? "НЕТ СИГНАЛА (проверьте VDD, GND, SCK, WS, SD и L/R на 3V3)" : "даёт сигнал");
    Log.printf("  громче был микрофон 1: %d раз, микрофон 2: %d раз\n", louder1, louder2);
    if (louder1 == 0 || louder2 == 0)
      Log.println("  Если вы говорили в оба по очереди, а «громче» был только один: возможно, у обоих L/R подключён одинаково");
  }
  Log.println("Тест окончен. Нажмите кнопку или напишите вопрос.");
}

// Команды в Serial Monitor:
//   /vol 90   — громкость ответа в шумном зале 90% (не выше 100: больше — перезагрузка от просадки питания)
//   /volmin 55 — громкость в тихом зале;  /autovol on|off — громкость по шуму зала
//   /noise    — шум зала сейчас и громкость;  /noiseq -75 -55 — какой фон считать тихим и шумным, дБ
//   /selftest — тон 1 кГц: слышат ли его микрофоны (то же делается при включении)
//   /tone     — тестовый сигнал (проверить громкость и хрип динамика)
//   /mic      — минуту показывать уровни обоих микрофонов рядом (/mic 120 — две минуты)
//   /touch    — показания сенсорной кнопки (подобрать TOUCH_SENS);  /touchcal — заново замерить «без касания»
//   /led 50   — яркость светодиодов GPIO10 и GPIO11, %;  /led 30 70 — каждой линии отдельно
//   /micsd 18 — ножка данных микрофонов (6 или 18), запоминается, плата перезагружается
//   /calib    — калибровка громкости вместе с человеком (касание, когда хорошо слышно) при нынешнем фоне
//   /autotest — полный автотест: Катя говорит, что делать, светильник сам подбирает настройки («АВТОТЕСТ ИТОГ»)
//   /light up|down|on|off|N — свет гостя 10–100% (голосом: «сделай свет ярче»); долгое касание — то же
//   /fx on|off — световые эффекты вместо сигналов «говорите» / «конец»
//   /say      — сервер озвучит длинную фразу (приветствие гостей) — проверка громкости речи
//   /fw       — версия прошивки и состояние обновления
//   /status   — состояние платы (связь, память, сенсор, настройки)
//   /sens 1.2 — чувствительность сенсора;  /micshift 15 — усиление микрофона (меньше = громче)
//   /speechdb 15 — речь засчитывается, если громче фона зала на 15 дБ (0 = не проверять)
//   /stop     — прервать тест;  /reboot — перезагрузить плату
//   /ota      — спросить сервер, нет ли новой прошивки
//   любой другой текст — вопрос помощнику текстом
bool handleCommand(String line) {
  line.trim();
  dropAudioSince = 0;                     // команда с панели (/say и др.): её звук играем
  if (!line.startsWith("/")) return false;
  // эти можно и во время разговора
  if (line.startsWith("/status")) { printStatus(); return true; }
  if (line.startsWith("/noiseq")) {
    float q = NAN, l = NAN;
    if (sscanf(line.c_str() + 7, "%f %f", &q, &l) != 2 || q >= l || q < -100 || l > 0) {
      Log.println("Пороги шума: /noiseq ТИХО ШУМНО, например /noiseq -75 -55 (дБ, как в /noise)");
      return true;
    }
    noiseQuietDb = q;
    noiseLoudDb = l;
    prefs.putFloat("nzq", q);
    prefs.putFloat("nzl", l);
    printNoise();
    return true;
  }
  if (line.startsWith("/noise")) { printNoise(); return true; }
  if (line.startsWith("/autovol")) {
    String a = line.substring(8);
    a.trim();
    if (a == "on" || a == "off") {
      autoVol = (a == "on");
      prefs.putBool("avon", autoVol);
    } else Log.println("Автогромкость: /autovol on или /autovol off");
    printNoise();
    return true;
  }
  if (line.startsWith("/volmin")) {
    int v = line.substring(7).toInt();
    if (v < 5 || v > 100) { Log.println("Громкость в тихом зале: /volmin 5...100"); return true; }
    volQuiet = v;
    prefs.putInt("vmin", v);
    printNoise();
    return true;
  }
  if (line.startsWith("/led")) {
    // /led 50 — обе линии; /led 30 70 — по отдельности (GPIO10, GPIO11); /led — показать
    int a = -1, b = -1;
    int n = sscanf(line.c_str() + 4, "%d %d", &a, &b);
    if (n >= 1) {
      if (n == 1) b = a;
      if (a < 0 || a > 100 || b < 0 || b > 100) { Log.println("Светодиоды: /led 0...100 или /led A B"); return true; }
      ledPct[0] = a;
      ledPct[1] = b;
      for (int i = 0; i < 2; i++) ledApply(i);
      prefs.putInt("led1", a);
      prefs.putInt("led2", b);
      if (state == IDLE) { delay(100); touchCalibrate(); }
    }
    Log.printf("Светодиоды: GPIO%d %d%%, GPIO%d %d%%\n", LED_PINS[0], ledPct[0], LED_PINS[1], ledPct[1]);
    return true;
  }
  if (line.startsWith("/stop")) { gStopReq = true; return true; }
  if (line.startsWith("/reboot")) {
    Log.println("Перезагрузка по команде");
    uint32_t t = millis();
    while (millis() - t < 800) { ws.loop(); logPump(); delay(10); }   // успеть отправить журнал
    ESP.restart();
  }
  if (line.startsWith("/light")) { lightCmd(line.substring(6)); return true; }
  if (line.startsWith("/wake")) {
    // /wake on|off — разговор по фразе «Hi ESP» без касания; меняется после перезагрузки (модель грузится при старте)
    String a = line.substring(5);
    a.trim();
    if (a == "on" || a == "off") {
      prefs.putBool("wake", a == "on");
      Log.printf("Фраза «Hi ESP»: %s. Перезагружаюсь\n", a == "on" ? "включаю" : "выключаю");
      uint32_t t = millis();
      while (millis() - t < 800) { ws.loop(); logPump(); delay(10); }
      ESP.restart();
    }
    Log.printf("Фраза «Hi ESP»: %s (/wake on|off)\n", USE_WAKEWORD ? "включена" : "выключена");
    return true;
  }
  if (line.startsWith("/stream")) {
    String a = line.substring(7);
    a.trim();
    if (a == "on" || a == "off") { rxStream = (a == "on"); prefs.putBool("stream", rxStream); }
    Log.printf("Ответ Кати: %s (/stream on|off)\n", rxStream ? "играю по мере прихода, после 1,5 с звука" : "играю, когда пришёл целиком");
    return true;
  }
  if (line.startsWith("/knock")) {
    // /knock on|off; /knock 1|2 (каждый стук / двойной); /knock step 5; /knock min 12000 (меньше = чувствительнее)
    String a = line.substring(6);
    a.trim();
    if (a == "on" || a == "off") { knockOn = (a == "on"); prefs.putBool("knock", knockOn); }
    else if (a == "1" || a == "2") { knockMode = a.toInt(); prefs.putInt("kmode", knockMode); }
    else if (a.startsWith("step")) { int v = a.substring(4).toInt(); if (v >= 1 && v <= 50) { knockStep = v; prefs.putInt("kstep", v); } }
    else if (a.startsWith("min")) { int v = a.substring(3).toInt(); if (v >= 1000 && v <= 32000) { KNOCK_MIN = v; prefs.putInt("kmin", v); } }
    Log.printf("Стук: %s, %s, шаг %d%%, порог пика %d (во сколько раз громче фона: %d)\n", knockOn ? "включён" : "выключен",
               knockMode == 2 ? "двойной стук" : "каждый стук", knockStep, (int)KNOCK_MIN, (int)KNOCK_RATIO);
    return true;
  }
  if (line.startsWith("/fx")) {
    String a = line.substring(3);
    a.trim();
    if (a == "on" || a == "off") { fxOn = (a == "on"); prefs.putBool("fx", fxOn); }
    Log.printf("Световые эффекты: %s (/fx on|off)\n", fxOn ? "включены, сигналы «говорите» и «конец» — светом" : "выключены, сигналы звуком");
    return true;
  }
  if (line.startsWith("/autotest")) {
    if (state != IDLE || convoActive) {
      autotestPending = true;
      Log.println("Автотест начнётся после окончания разговора");
    } else autoTest();
    return true;
  }
  if (state != IDLE) { Log.println("Подождите окончания разговора"); return true; }
  if (line.startsWith("/sens")) {
    float v = line.substring(5).toFloat();
    if (v < 1.02f || v > 2.0f) { Log.println("Чувствительность сенсора: /sens 1.02...2.0 (меньше = чувствительнее)"); return true; }
    TOUCH_SENS = v;
    prefs.putFloat("sens", v);
    Log.printf("Сенсор: порог x%.2f, срабатывает от %u\n", TOUCH_SENS, (unsigned)(touchBase * TOUCH_SENS));
    return true;
  }
  if (line.startsWith("/speechdb")) {
    String a = line.substring(9);
    a.trim();
    float v = a.toFloat();
    if (a.length() && (v < 0 || v > 40)) { Log.println("Речь громче фона: /speechdb 0...40 дБ (0 = не проверять)"); return true; }
    if (a.length()) { SPEECH_OVER_DB = v; prefs.putFloat("spdb", v); }
    Log.printf("Речь засчитывается, если громче фона на %.0f дБ%s (фон сейчас %.0f дБ)\n", SPEECH_OVER_DB,
               SPEECH_OVER_DB <= 0 ? " — проверка выключена" : "", noiseDb);
    return true;
  }
  if (line.startsWith("/micshift")) {
    int v = line.substring(9).toInt();
    if (v < 10 || v > 20) { Log.println("Усиление микрофона: /micshift 10...20 (меньше = громче, сейчас " + String(MIC_SHIFT) + ")"); return true; }
    MIC_SHIFT = v;
    prefs.putInt("mshift", v);
    Log.printf("Усиление микрофона: MIC_SHIFT = %d\n", MIC_SHIFT);
    return true;
  }
  if (line.startsWith("/vol")) {
    int v = line.substring(4).toInt();
    if (v < 5 || v > 100) { Log.println("Громкость в шумном зале: /vol 5...100"); return true; }
    playVolume = v;
    prefs.putInt("vol", v);                 // запоминаем: после перезагрузки останется
    Log.printf("Громкость ответа в шумном зале: %d%%\n", playVolume);
    printNoise();
  } else if (line.startsWith("/selftest")) {
    selfTest();
  } else if (line.startsWith("/tone")) {
    toneTest();
  } else if (line.startsWith("/mic")) {
    int sec = line.substring(4).toInt();     // «/mic 120» — две минуты; просто «/mic» — минута
    micMeter(sec > 0 ? sec : 60);
  } else if (line.startsWith("/micsd")) {
    // ножка данных микрофонов: 6 (обычная разводка) или 18 (плата «тест 3» с микрофонами снизу)
    int v = line.substring(6).toInt();
    if (v != 6 && v != 18) { Log.printf("Ножка SD микрофонов сейчас GPIO%d. Сменить: /micsd 6 или /micsd 18\n", MIC_SD); return true; }
    prefs.putInt("micsd", v);
    Log.printf("Ножка SD микрофонов: GPIO%d. Перезагружаюсь\n", v);
    uint32_t t = millis();
    while (millis() - t < 800) { ws.loop(); logPump(); delay(10); }
    ESP.restart();
  } else if (line.startsWith("/touchcal")) {
    Log.println("Перекалибровка сенсора: не касайтесь его");
    delay(300);
    touchCalibrate();
  } else if (line.startsWith("/touch")) {
    touchMeter();
  } else if (line.startsWith("/calib")) {
    calibStart();
  } else if (line.startsWith("/say")) {
    sendTextQuestion("Расскажи историю про борщ");
  } else if (line.startsWith("/fw")) {
    Log.printf("Прошивка версии %d, место %s%s. Обновление из Arduino IDE: %s\n", FW_VERSION,
                  esp_ota_get_running_partition()->label, otaTrial ? ", НА ПРОВЕРКЕ" : "",
                  otaLanOn ? "включено" : "выключено (нет OTA_PASSWORD)");
  } else if (line.startsWith("/unpair")) {
    // забыть ключ стола: светильник снова ждёт привязки с телефона (Wi-Fi остаётся)
    prefs.putBool("phone", true);
    prefs.putString("ssid", WIFI_SSID);
    prefs.putString("pass", WIFI_PASSWORD);
    prefs.putString("token", "");
    Log.println("Ключ стола забыт, перезагружаюсь: светильник будет ждать привязки с телефона");
    delay(300);
    ESP.restart();
  } else if (line.startsWith("/lamp")) {
    lampSayNumber(VOICE_UNPAIRED);
  } else if (line.startsWith("/ota")) {
    if (!ws.isConnected()) Log.println("Нет связи с сервером");
    else {
      ws.sendTXT(String("{\"type\":\"ota_check\",\"fw\":") + FW_VERSION + "}");
      Log.println("Спросил сервер о новой прошивке");
    }
  } else {
    Log.println("Команды: /status, /vol N, /volmin N, /autovol on|off, /noise, /noiseq Т Ш, /selftest, /tone, /mic [с], "
                "/touch, /touchcal, /sens X, /micshift N, /led N [N2], /light up|down|on|off|N, /fx on|off, /autotest, /calib, /micsd 6|18, /say, /fw, /ota, /lamp, /unpair, /stop, /reboot");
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

// Слово-пробуждение в покое (если включено). Микрофоны работают всё время, поэтому фон зала меряем здесь же
uint32_t wakeNoiseAt = 0;
void idleWakeword() {
  if (!USE_WAKEWORD) return;
  if (spkOn) return;
  if (!gMicRun) { micStart(); noiseBegin(); wakeNoiseAt = millis(); }
  noiseTick(true);
  if (millis() - wakeNoiseAt > NOISE_SAMPLE_MS) { noiseEnd(); noiseBegin(); wakeNoiseAt = millis(); }
  afe_fetch_result_t *res;
  while ((res = afe->fetch_with_delay(afeData, 0)) != nullptr && res->ret_value != ESP_FAIL) {
    if (res->wakeup_state == WAKENET_DETECTED) {
      Log.println("Услышал «Hi ESP»");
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
const uint32_t OTA_IDLE_MS = 3 * 1000;          // обновление с сервера сразу, как только не идёт разговор
                                                // (ждать минуту тишины было нельзя: в зале тихо не бывает)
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
  // настройки с телефона (привязка к столу) главнее скетча; иначе прошивка с сервера берёт то, что плата помнит
  bool fromPhone = prefs.getBool("phone", false);
  bool fromServer = fromPhone ||
                    (prefs.isKey("table") && prefs.getString(key.c_str(), "") == elfId(esp_app_get_description()));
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
  // заглушки из скетча = не заполнено
  if (strcmp(WIFI_SSID, "ИМЯ_ВАШЕЙ_СЕТИ") == 0) WIFI_SSID = "";
  if (strcmp(DEVICE_TOKEN, "ПАРОЛЬ_УСТРОЙСТВА") == 0) DEVICE_TOKEN = "";
  Log.printf("Прошивка версии %d (%s), место %s. Стол %d, настройки %s\n", FW_VERSION, FW_MARK, run->label,
                TABLE_NUMBER, fromPhone ? "с телефона (привязка к столу)" :
                fromServer ? "из памяти платы (прошивка с сервера)" : "из скетча");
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
    Log.printf("НОВАЯ ПРОШИВКА на проверке: если за %d мин не выйдет на связь с сервером, вернётся прежняя\n",
                  (int)(OTA_TRIAL_MS / 60000));
    esp_timer_create_args_t a = {};
    a.callback = otaTrialTimeout;
    a.name = "ota_trial";
    if (esp_timer_create(&a, &otaTrialTimer) == ESP_OK) esp_timer_start_once(otaTrialTimer, (uint64_t)OTA_TRIAL_MS * 1000);
  } else if (tried != 0) {
    prefs.remove("ota_try");
    if (esp_ota_get_last_invalid_partition() != nullptr) {
      Log.printf("ВНИМАНИЕ: новая прошивка%s не прижилась, плата вернулась к версии %d\n",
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
  Log.printf("Новая прошивка не работает (%s): возвращаю прежнюю\n", why);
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
    Log.printf("Новая прошивка версии %d проверена и оставлена\n", FW_VERSION);
    ws.sendTXT(String("{\"type\":\"fw_ok\",\"fw\":") + FW_VERSION + "}");
  }
}

// Обновление из Arduino IDE по сети
void otaLanSetup() {
  if (strlen(OTA_PASSWORD) < 8) {
    Log.println("Обновление из Arduino IDE выключено: задайте OTA_PASSWORD (от 8 символов) и прошейте по USB");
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
    Log.println("Обновление из Arduino IDE: принимаю прошивку...");
  });
  ArduinoOTA.onEnd([]() { Log.println("Прошивка принята, перезагружаюсь"); });
  ArduinoOTA.onError([](ota_error_t e) {
    prefs.remove("ota_try");
    Log.printf("Обновление из Arduino IDE не удалось (ошибка %d%s), работаю на прежней\n", (int)e,
                  e == OTA_AUTH_ERROR ? ": неверный пароль" : "");
  });
  ArduinoOTA.begin();
  otaLanOn = true;
  Log.printf("Обновление из Arduino IDE: порт «%s» (%s), с паролем\n", host.c_str(), WiFi.localIP().toString().c_str());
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
    Log.printf("Сервер предлагает версию %d, но она уже дважды не прижилась: пропускаю\n", v);
    return;
  }
  m += 5;
  while (m < p + len && (*m == ' ' || *m == ':' || *m == '"')) m++;
  if (m + 32 > p + len) return;
  memcpy(otaOfferMd5, m, 32);
  otaOfferMd5[32] = 0;
  // прошивка 9: таймер повтора сбрасываем только для новой версии. Раньше сервер предлагал ту же версию после
  // каждого переподключения, и неудачная загрузка повторялась каждые 1,5 мин вместо 30
  if (v != otaOfferVer) otaRetryAt = 0;
  otaOfferVer = v;
  Log.printf("На сервере новая прошивка версии %d (у меня %d): ставлю, как только не идёт разговор\n", v, FW_VERSION);
}

// Скачивает прошивку с сервера и перезагружается в неё. При неудаче остаёмся на текущей.
void otaFromServer() {
  int ver = otaOfferVer;
  Log.printf("Обновление с сервера: версия %d -> %d, скачиваю...\n", FW_VERSION, ver);
  noiseIdleStop();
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
    if (pct / 10 != lastPct / 10) Log.printf("  скачано %d%%\n", pct);
    lastPct = pct;
  });
  // контрольную сумму сервер отдаёт в заголовке x-MD5: битый файл не запишется
  t_httpUpdate_return r = USE_SSL ? httpUpdate.update(tls, url) : httpUpdate.update(plain, url);
  if (r != HTTP_UPDATE_OK) {
    Log.printf("Обновление не удалось: %s. Работаю на прежней, попробую через %d мин\n",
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
  Log.println("Прошивка записана и проверена, перезагружаюсь в новую");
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
  Log.printf("Аварийный режим (%s): жду обновления прошивки по Wi-Fi\n", why);
  if (WiFi.status() != WL_CONNECTED) wifiConnect();
  if (!otaLanOn) otaLanSetup();
  if (!webOn) webSetup();
  if (!wsOn && !lampUnpaired()) wsConnect();
  for (;;) {
    if (wsOn) ws.loop();
    logPump();
    statusPump();
    if (webOn) web.handleClient();
    if (gRemoteCmdNew) {           // в аварийном режиме звука нет: только состояние и перезагрузка
      gRemoteCmdNew = false;
      if (strncmp(gRemoteCmd, "/reboot", 7) == 0) ESP.restart();
      printStatus();
    }
    if (otaLanOn) ArduinoOTA.handle();
    if (otaOfferVer > FW_VERSION && (otaRetryAt == 0 || (int32_t)(millis() - otaRetryAt) >= 0)) otaFromServer();
    delay(10);
  }
}

// ---------- Панель «Платы»: состояние, журнал и команды без USB ----------
// Основное: плата шлёт на сервер состояние (раз в 5 с) и все строки журнала; сервер показывает их на странице
// https://сервер/devices и передаёт плате команды с этой страницы (те же, что в Serial Monitor).
// Запасное: аварийная страница на самой плате http://адрес_платы/ (логин admin, пароль OTA_PASSWORD).
const uint32_t STATUS_EVERY_MS = 5000;

static void jsonStr(String &out, const char *s) {
  out += '"';
  for (; *s; s++) {
    uint8_t c = (uint8_t)*s;
    if (c == '"' || c == '\\') { out += '\\'; out += (char)c; }
    else if (c < 0x20) { char b[8]; sprintf(b, "\\u%04x", c); out += b; }
    else out += (char)c;
  }
  out += '"';
}

static const char *stateName() {
  switch (state) {
    case IDLE: return "ожидание";
    case WAIT_READY: return "начало разговора";
    case STREAMING: return "слушает гостя";
    case WAIT_REPLY: return "ждёт ответ";
  }
  return "?";
}

String statusJson() {
  String j = "{\"fw\":" + String(FW_VERSION) + ",\"trial\":" + (otaTrial ? "true" : "false");
  j += ",\"lamp\":\"" + String(lampNumber()) + "\"";
  j += ",\"up\":" + String(millis() / 1000);
  j += ",\"reset\":"; jsonStr(j, gResetWhy);
  j += ",\"state\":"; jsonStr(j, stateName());
  j += ",\"convo\":" + String(convoActive ? "true" : "false");
  j += ",\"rssi\":" + String(WiFi.RSSI());
  j += ",\"ip\":\"" + WiFi.localIP().toString() + "\"";
  j += ",\"server\":" + String(ws.isConnected() ? "true" : "false");
  j += ",\"heap\":" + String(ESP.getFreeHeap()) + ",\"heap_min\":" + String(ESP.getMinFreeHeap());
  j += ",\"psram\":" + String(ESP.getFreePsram());
  j += ",\"temp\":" + String(temperatureRead(), 1);
  j += ",\"vol\":" + String(playVolume) + ",\"mic_shift\":" + String(MIC_SHIFT) + ",\"mics\":" + String(MIC_COUNT) + ",\"mic_sd\":" + String(MIC_SD);
  j += ",\"vol_now\":" + String(volumeNow()) + ",\"vol_min\":" + String(volQuiet) + ",\"autovol\":" + (autoVol ? "true" : "false");
  if (!isnan(noiseDb)) j += ",\"noise\":" + String(noiseDb, 1);
  j += ",\"noise_q\":" + String(noiseQuietDb, 0) + ",\"noise_l\":" + String(noiseLoudDb, 0);
  if (selfTestText.length()) { j += ",\"selftest\":"; jsonStr(j, selfTestText.c_str()); }
  j += ",\"button\":" + String(BUTTON_TYPE) + ",\"sens\":" + String(TOUCH_SENS, 2) + ",\"speech_db\":" + String(SPEECH_OVER_DB, 0);
  if (BUTTON_TYPE == 2) j += ",\"touch_base\":" + String(touchBase) + ",\"touch_now\":" + String(touchRead(BTN_PIN));
  j += ",\"led1\":" + String(ledPct[0]) + ",\"led2\":" + String(ledPct[1]);
  j += ",\"ota_lan\":" + String(otaLanOn ? "true" : "false") + ",\"web\":" + String(webOn ? "true" : "false");
  if (otaOfferVer > FW_VERSION) j += ",\"ota_offer\":" + String(otaOfferVer);
  j += "}";
  return j;
}

void printStatus() {
  Log.printf("Состояние: прошивка %d%s, работает %lu с, запуск: %s, %s\n", FW_VERSION, otaTrial ? " (на проверке)" : "",
             (unsigned long)(millis() / 1000), gResetWhy, stateName());
  Log.printf("  Wi-Fi %d дБм, %s, сервер: %s; память: %u (минимум %u), PSRAM %u; %.1f °C\n", WiFi.RSSI(),
             WiFi.localIP().toString().c_str(), ws.isConnected() ? "есть" : "НЕТ", (unsigned)ESP.getFreeHeap(),
             (unsigned)ESP.getMinFreeHeap(), (unsigned)ESP.getFreePsram(), temperatureRead());
  printNoise();
  Log.printf("  громкость %d%%, MIC_SHIFT %d, микрофонов %d, кнопка типа %d, сенсор x%.2f (без касания %u)\n",
             playVolume, MIC_SHIFT, MIC_COUNT, BUTTON_TYPE, TOUCH_SENS, (unsigned)touchBase);
}

// Отправка на сервер новых строк журнала (не чаще 4 раз в секунду, до 20 строк за раз)
void logPump() {
  static uint32_t last = 0;
  if (!ws.isConnected() || Log.sent >= Log.head || millis() - last < 250) return;
  last = millis();
  if (Log.head - Log.sent > (uint32_t)LOG_LINES) Log.sent = Log.head - LOG_LINES;   // старые уже затёрты
  String j = "{\"type\":\"log\",\"from\":" + String(Log.sent) + ",\"lines\":[";
  static char line[LOG_LINE_LEN];
  uint32_t i = Log.sent;
  int n = 0;
  for (; i < Log.head && n < 20 && j.length() < 3500; i++, n++) {
    if (!Log.get(i, line)) continue;
    if (n) j += ',';
    jsonStr(j, line);
  }
  j += "]}";
  if (ws.sendTXT(j)) Log.sent = i;
}

void statusPump() {
  static uint32_t last = 0;
  if (!ws.isConnected() || millis() - last < STATUS_EVERY_MS) return;
  last = millis();
  String j = statusJson();
  j = "{\"type\":\"status\"," + j.substring(1);
  ws.sendTXT(j);
}

// Команда с панели или с аварийной страницы: выполняем в loop, как будто её набрали в Serial Monitor
void runRemoteCmd() {
  if (!gRemoteCmdNew) return;
  String c = gRemoteCmd;
  gRemoteCmdNew = false;
  Log.printf("Команда с панели: %s\n", c.c_str());
  if (!handleCommand(c)) sendTextQuestion(c);   // не команда: вопрос помощнику текстом
}

// Вызывается внутри длинных тестов (/mic, /touch): связь с сервером, журнал и страница не замирают
void remotePoll() {
  if (wsOn) ws.loop();
  logPump();
  if (webOn) web.handleClient();
}

static const char WEB_PAGE[] PROGMEM = R"HTML(<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Плата стола</title>
<style>body{font:15px/1.4 system-ui,sans-serif;margin:0;padding:12px;background:#f6f5f1;color:#1d1d1b}
@media(prefers-color-scheme:dark){body{background:#151514;color:#efeee9}pre,.c{background:#1f1f1d!important}}
h1{font-size:18px;margin:0 0 8px}.c{background:#fff;border-radius:10px;padding:10px;margin-bottom:10px}
pre{background:#fff;border-radius:10px;padding:10px;height:55vh;overflow:auto;white-space:pre-wrap;font-size:12px;margin:0}
button,input{font:inherit;padding:8px 10px;border-radius:8px;border:1px solid #ccc;margin:2px}
#st{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:4px;font-size:13px}</style></head><body>
<h1>Плата стола <span id="t"></span> <small>(аварийная страница: основная на сервере, /devices)</small></h1>
<div class="c" id="st">…</div>
<div class="c"><button onclick="c('/status')">Состояние</button><button onclick="c('/tone')">Тест динамика</button>
<button onclick="c('/mic 20')">Тест микрофонов 20 с</button><button onclick="c('/touch')">Тест сенсора</button>
<button onclick="c('/touchcal')">Перекалибровать сенсор</button>
<button onclick="c('/stop')">Стоп</button><button onclick="if(confirm('Перезагрузить плату?'))c('/reboot')">Перезагрузить</button></div>
<div class="c"><b>Светодиоды</b><br>
<label>GPIO10 <input id="l1" type="range" min="0" max="100" step="5" oninput="l1v.textContent=this.value+'%'" onchange="led()"> <span id="l1v"></span></label><br>
<label>GPIO11 <input id="l2" type="range" min="0" max="100" step="5" oninput="l2v.textContent=this.value+'%'" onchange="led()"> <span id="l2v"></span></label><br>
<button onclick="ledAll(0)">Выкл</button><button onclick="ledAll(25)">25%</button><button onclick="ledAll(50)">50%</button><button onclick="ledAll(100)">100%</button></div>
<div class="c">
<input id="cmd" placeholder="/vol 70, /sens 1.2, /micshift 15 или вопрос" size="34"><button onclick="c(cmd.value)">Отправить</button></div>
<pre id="log"></pre>
<script>
let from=0;const L=document.getElementById('log');
const names={fw:'прошивка',up:'работает, с',reset:'запуск',state:'сейчас',rssi:'Wi-Fi, дБм',server:'сервер',heap:'память',
heap_min:'память мин.',psram:'PSRAM',temp:'°C',vol:'громкость',mic_shift:'MIC_SHIFT',sens:'сенсор x',touch_base:'сенсор ноль',touch_now:'сенсор сейчас'};
async function c(x){if(!x)return;await fetch('/api/cmd?c='+encodeURIComponent(x));}
const l1=document.getElementById('l1'),l2=document.getElementById('l2'),l1v=document.getElementById('l1v'),l2v=document.getElementById('l2v');
function led(){c('/led '+l1.value+' '+l2.value);}
function ledAll(v){l1.value=l2.value=v;l1v.textContent=l2v.textContent=v+'%';led();}
async function tick(){try{
 const s=await (await fetch('/api/status')).json();let h='';
 for(const k in names)if(k in s)h+='<div><b>'+names[k]+':</b> '+s[k]+'</div>';document.getElementById('st').innerHTML=h;
 if('led1' in s&&document.activeElement!==l1&&document.activeElement!==l2){l1.value=s.led1;l2.value=s.led2;l1v.textContent=s.led1+'%';l2v.textContent=s.led2+'%';}
 const r=await (await fetch('/api/log?from='+from)).json();
 if(r.lines.length){const end=L.scrollTop+L.clientHeight>=L.scrollHeight-20;L.textContent+=r.lines.join('\n')+'\n';from=r.next;if(end)L.scrollTop=L.scrollHeight;}
}catch(e){}setTimeout(tick,1500);}
tick();
</script></body></html>)HTML";

static bool webAuth() {
  if (web.authenticate("admin", OTA_PASSWORD)) return true;
  web.requestAuthentication(BASIC_AUTH, "waiter");
  return false;
}

void webSetup() {
  if (strlen(OTA_PASSWORD) < 8) {
    Log.println("Аварийная страница на плате выключена: нет OTA_PASSWORD");
    return;
  }
  web.on("/", []() {
    if (lampFromAp()) return lampHomePage();     // телефон в сети светильника: страница привязки
    if (webAuth()) web.send_P(200, "text/html; charset=utf-8", WEB_PAGE);
  });
  web.on("/api/status", []() { if (webAuth()) web.send(200, "application/json", statusJson()); });
  web.on("/api/log", []() {
    if (!webAuth()) return;
    uint32_t from = web.arg("from").toInt();
    if (Log.head > (uint32_t)LOG_LINES && from < Log.head - LOG_LINES) from = Log.head - LOG_LINES;
    String j = "{\"lines\":[";
    static char line[LOG_LINE_LEN];
    uint32_t i = from;
    for (int n = 0; i < Log.head && n < 100; i++, n++) {
      if (!Log.get(i, line)) continue;
      if (n) j += ',';
      jsonStr(j, line);
    }
    j += "],\"next\":" + String(i) + "}";
    web.send(200, "application/json", j);
  });
  web.on("/api/cmd", []() {
    if (!webAuth()) return;
    String c = web.arg("c");
    c.trim();
    if (c == "/stop") gStopReq = true;
    else if (c.length() && c.length() < sizeof(gRemoteCmd) && !gRemoteCmdNew) {
      strcpy(gRemoteCmd, c.c_str());
      gRemoteCmdNew = true;
    }
    web.send(200, "text/plain", "ok");
  });
  web.begin();
  webOn = true;
  Log.printf("Аварийная страница на плате: http://%s/ (логин admin, пароль OTA_PASSWORD)\n", WiFi.localIP().toString().c_str());
}

// Каждый проход loop
void panelLoop() {
  logPump();
  statusPump();
  if (webOn) web.handleClient();
  runRemoteCmd();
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
  Log.printf("Причина запуска: %s (код %d)\n", why, (int)r);
  gResetWhy = why;
}

bool skipNextBeep = false;

// Подключение к Wi-Fi: ждём, пока не подключимся
void wifiConnect() {
  Log.printf("Подключаюсь к Wi-Fi «%s»", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED) {
    delay(300);
    Log.print(".");
    if (millis() - t0 > 30000) {
      Log.println("\nНе удаётся подключиться к Wi-Fi: проверьте имя сети, пароль и что сеть 2,4 ГГц.");
      t0 = millis();
    }
  }
  Log.print("\nWi-Fi подключён: ");
  Log.println(WiFi.localIP());
}

// Подключение к Wi-Fi не дольше ms: true — подключились. Дальше Wi-Fi переподключается сам
bool wifiTry(uint32_t ms) {
  Log.printf("Подключаюсь к Wi-Fi «%s»", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < ms) {
    delay(300);
    Log.print(".");
  }
  if (WiFi.status() != WL_CONNECTED) {
    Log.println("\nНе удаётся подключиться к Wi-Fi: проверьте имя сети, пароль и что сеть 2,4 ГГц.");
    return false;
  }
  Log.print("\nWi-Fi подключён: ");
  Log.println(WiFi.localIP());
  return true;
}

void wsConnect() {
  String path = "/";
  if (strlen(DEVICE_TOKEN) > 0) path = String("/?token=") + DEVICE_TOKEN;
  if (USE_SSL) ws.beginSSL(SERVER_HOST, SERVER_PORT, path.c_str());
  else ws.begin(SERVER_HOST, SERVER_PORT, path.c_str());
  ws.onEvent(onWsEvent);
  ws.setReconnectInterval(3000);
  wsOn = true;
  // проверка связи раз в 15 с. Ответ ждём до 8 с и рвём связь только после 3 пропусков подряд:
  // при слабом Wi-Fi (−75…−85 дБм) ответ на проверку стоит в очереди за звуком, и прежние 3 с × 2
  // обрывали связь посреди разговора ровно через 21 с после подключения
  ws.enableHeartbeat(15000, 8000, 3);
}

void setup() {
  Serial.begin(115200);
  Log.begin();
  delay(500);
  printResetReason();
  prefs.begin("waiter", false);
  otaBootCheck();
  loadSettings();
  MIC_SD = prefs.getInt("micsd", MIC_SD);
  Log.printf("Микрофоны: SCK GPIO%d, WS GPIO%d, SD GPIO%d\n", MIC_SCK, MIC_WS, MIC_SD);
  ledSetup();
  btnSetup();
  playVolume = prefs.getInt("vol", playVolume);
  TOUCH_SENS = prefs.getFloat("sens", TOUCH_SENS);     // меняются с панели: /sens, /micshift
  MIC_SHIFT = prefs.getInt("mshift", MIC_SHIFT);
  SPEECH_OVER_DB = prefs.getFloat("spdb", SPEECH_OVER_DB);
  fxOn = prefs.getBool("fx", true);
  lightPrev = prefs.getInt("lprev", 25);
  knockOn = prefs.getBool("knock", true);
  rxStream = prefs.getBool("stream", false);
  knockMode = prefs.getInt("kmode", 2);
  knockStep = prefs.getInt("kstep", 20);
  KNOCK_MIN = prefs.getInt("kmin", KNOCK_MIN);
  if (playVolume > 100) playVolume = 100;   // выше 100% звук обрезается и усилитель берёт лишний ток (была перезагрузка)
  autoVol = prefs.getBool("avon", autoVol);
  volQuiet = prefs.getInt("vmin", volQuiet);
  noiseQuietDb = prefs.getFloat("nzq", noiseQuietDb);
  noiseLoudDb = prefs.getFloat("nzl", noiseLoudDb);
  Log.printf("Громкость ответа: %d%% в шумном зале, %d%% в тихом, по шуму зала: %s\n", playVolume, volQuiet,
             autoVol ? "да" : "нет");

  rxBuf = (uint8_t *)ps_malloc(RX_BUF_BYTES);
  if (!rxBuf) {
    Log.println("Нет PSRAM: выберите PSRAM = OPI PSRAM в меню Tools");
    serviceMode("нет PSRAM");
  }
  USE_WAKEWORD = prefs.getBool("wake", false);
  if (!setupAfe()) {
    Log.println("Обработка звука не запустилась, проверьте настройки платы (см. начало файла)");
    serviceMode("не запустилась обработка звука");
  }
  selfTest();

  lampBoot();
  // без Wi-Fi или без ключа стола светильник не ждёт вечно, а включает свою сеть для привязки с телефона
  bool online = WIFI_SSID[0] && wifiTry(30000);
  if (online) otaLanSetup();
  webSetup();
  if (!lampUnpaired()) wsConnect();
  if (!online || lampUnpaired()) lampApStart();
  Log.println("Готово. Нажмите кнопку или напишите вопрос в Serial Monitor.");
}

void loop() {
  // своя сеть включена, а Wi-Fi нет: к серверу не пробиться, а попытка держит светильник и телефону не отвечают
  if (wsOn && !(lampApOn && WiFi.status() != WL_CONNECTED)) ws.loop();
  fxTick();
  if (state == IDLE && !convoActive && fxMode != FX_IDLE && fxMode != FX_END) fxSet(FX_END);
  if (state == WAIT_REPLY && fxMode == FX_SPEAK && !gPlayReady) fxSet(FX_THINK);
  handleSerial();
  panelLoop();
  otaLoop();
  lampLoop();
  knockLoop();

  if (autotestPending && state == IDLE && !convoActive && !gPlayReady) { autotestPending = false; autoTest(); }
  if (touchCalPending && state == IDLE && !convoActive && fxMode == FX_IDLE) { touchCalPending = false; touchCalibrate(); }
  if (gPlayReady && dropAudioSince && (state != IDLE || convoActive || millis() - dropAudioSince > DROP_AFTER_END_MS))
    dropAudioSince = 0;
  if (gPlayReady && dropAudioSince) {
    gPlayReady = false;
    gAnnounceListen = false;
    Log.println("Ответ пришёл после выключения касанием: не проигрываю");
  }
  if (gPlayReady) {
    gPlayReady = false;
    bool inReply = (state == WAIT_REPLY && convoActive);
    bool inGreeting = (state == WAIT_READY && convoActive);
    bool askListen = gAnnounceListen && state == IDLE && !convoActive;
    gAnnounceListen = false;
    PlayResult r = playRx(inReply || inGreeting);
    stateSince = millis();   // время проигрывания не считаем ожиданием ответа: иначе длинный ответ = «не пришёл вовремя»
    if (askListen && state == IDLE && !convoActive && ws.isConnected()) {
      // вопрос сервера прозвучал (пречек): слушаем ответ, как после реплики в разговоре; молчат — сервер усыпит
      Log.println("Слушаю ответ на вопрос сервера");
      dropAudioSince = 0;
      noiseIdleStop();
      micStop();
      resetFlags();
      convoActive = true;
      ws.sendTXT(String("{\"type\":\"start\",\"followup\":true,\"ask\":true,\"vad\":true,\"table\":") + TABLE_NUMBER +
                 ",\"rate\":" + SAMPLE_RATE + "}");
      setState(WAIT_READY);
      return;
    }
    if (r == PLAY_BUTTON || r == PLAY_VOICE) {
      if (inReply) {
        Log.println(r == PLAY_VOICE ? "Гость перебил голосом, слушаю" : "Ответ прерван кнопкой, слушаю");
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

  if (state != IDLE) noiseIdleStop();
  switch (state) {
    case IDLE:
      if ((int32_t)(millis() - btnFreeAt) < 0) {
        if (btnDown()) btnFreeAt = millis() + 500;   // палец ещё на сенсоре: ждём, пока уберут
      } else if (btnDown()) {
        // короткое касание — разговор (начинаем, как только убрали палец); дольше 1 с — меняем яркость
        uint32_t t0 = millis();
        bool ramp = false;
        while (btnDown()) {
          ws.loop();
          delay(10);
          if (millis() - t0 > 1000) { lightRamp(); ramp = true; break; }
        }
        if (!ramp) startDialog();
      } else {
        idleWakeword();
        noiseIdleLoop();
      }
      break;

    case WAIT_READY:
      // первые 1,5 с после касания сенсор не слушаем: палец ещё рядом, показание «дребезжит»,
      // и разговор тут же завершался «кнопкой» (в логе: «Начинаю разговор» и «Разговор завершён кнопкой» в одну секунду)
      if (convoActive && millis() - stateSince > 1500 && buttonPressed()) { endConversationByButton(); break; }
      if (gReady && !gPlayReady) {
        setState(STREAMING);
      } else if (gError || gDone || millis() - stateSince > READY_TIMEOUT_MS) {
        Log.println("Сервер не ответил на начало разговора");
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
        if (gNextListen && !autotestPending) sendFollowup();
        else {
          Log.println("Разговор завершён, жду нажатия кнопки");
          convoActive = false;
          setState(IDLE);
        }
      } else if (!convoActive && gDone) {
        Log.println("Ответ получен");
        setState(IDLE);
      } else if (millis() - stateSince > REPLY_TIMEOUT_MS) {
        Log.println("Ответ не пришёл вовремя");
        beep(300, 250);
        convoActive = false;
        setState(IDLE);
      }
      break;
  }
}
