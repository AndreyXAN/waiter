/*
  Устройство на столе: клиент тестового сервера (server.py).

  Нажали кнопку -> сервер говорит «Чем вам помочь?» -> говорите вопрос ->
  устройство передаёт звук серверу -> сервер распознаёт, находит ответ по меню, озвучивает ->
  устройство проигрывает ответ -> снова слушает (можно дополнить вопрос) ->
  тишина: «Я ещё могу вам чем-то помочь?» -> снова тишина или «нет, спасибо»: устройство засыпает до нажатия.

  Кнопка во время разговора:
    - пока устройство говорит ответ: ответ обрывается, устройство сразу слушает новый вопрос;
    - пока устройство слушает или ждёт ответ: разговор заканчивается.
  Когда официант в своём приложении нажимает «Посадить гостей», устройство само здоровается с гостями
  (нажатие кнопки во время приветствия останавливает его и начинает разговор).

  Без микрофона можно проверить связь и динамик: откройте Serial Monitor (115200, конец строки «Новая строка»)
  и напишите вопрос текстом, например: что входит в борщ. Ответ придёт голосом.

  Нужные библиотеки (Sketch -> Include Library -> Manage Libraries):
    - WebSockets  (автор Markus Sattler)      [ESP_I2S и WiFi входят в ядро ESP32 3.x]

  Настройки Arduino IDE (Tools): та же плата ESP32-S3, PSRAM включена (OPI или QSPI, как в скетче audio_test),
  Serial Monitor 115200.

  Пины те же, что в audio_test.ino.
*/

#include <WiFi.h>
#include <WebSocketsClient.h>
#include <ESP_I2S.h>

// ======================= НАСТРОЙКИ: ЗАПОЛНИТЕ =======================
const char *WIFI_SSID     = "ИМЯ_ВАШЕЙ_СЕТИ";     // сеть 2,4 ГГц (ESP32 не работает на 5 ГГц)
const char *WIFI_PASSWORD = "ПАРОЛЬ_СЕТИ";

// Сервер в облаке (после установки скрипт setup.sh напечатает эти три значения):
const char *SERVER_HOST   = "81-26-176-15.sslip.io";   // адрес сервера без https://
const uint16_t SERVER_PORT = 443;
const bool USE_SSL        = true;                 // true для облака (https), false для сервера на своём компьютере
const char *DEVICE_TOKEN  = "ПАРОЛЬ_УСТРОЙСТВА";   // DEVICE_TOKEN с сервера; пусто, если пароли не включены
// Сервер на своём компьютере в той же сети: SERVER_HOST = "192.168.1.50", SERVER_PORT = 8765, USE_SSL = false

const int TABLE_NUMBER    = 5;                    // номер стола
const bool CONVERSATION   = true;                 // true: после ответа слушать снова; false: один вопрос на нажатие
// =====================================================================

// ---------- Пины ----------
const int MIC_SCK = 4, MIC_WS = 5, MIC_SD = 6;        // INMP441
const int SPK_BCLK = 15, SPK_LRC = 16, SPK_DIN = 17;  // MAX98357A
const int BTN_PIN = 7;                                // кнопка на GND

// ---------- Звук ----------
const uint32_t SAMPLE_RATE = 16000;
const int MIC_SHIFT = 14;                 // усиление микрофона (16 = без усиления, 14 = x4, 13 = x8)
const int PLAY_VOLUME_PCT = 70;           // громкость ответа
const uint32_t MIC_SETTLE_MS = 150;       // первые мс микрофона отбрасываем
const uint32_t MAX_LISTEN_MS = 10000;     // максимум слушаем вопрос
const uint32_t REPLY_TIMEOUT_MS = 25000;  // максимум ждём ответ сервера
const uint32_t READY_TIMEOUT_MS = 15000;  // максимум ждём приветствие и «ready»
const size_t RX_BUF_BYTES = 16000 * 2 * 30;   // буфер под звук ответа: до 30 секунд
const size_t SEND_SAMPLES = 1600;         // отправляем порциями по 0,1 с

I2SClass micI2S;
I2SClass spkI2S;
WebSocketsClient ws;

// ---------- Состояние ----------
enum State { IDLE, WAIT_READY, STREAMING, WAIT_REPLY };
State state = IDLE;
uint32_t stateSince = 0;

volatile bool gReady = false;       // сервер готов слушать
volatile bool gFinal = false;       // сервер услышал конец фразы
volatile bool gReplyGot = false;    // пришёл текст ответа
volatile bool gDone = false;        // ответ получен целиком (текст и звук)
volatile bool gPlayReady = false;   // в буфере звук, который надо проиграть
volatile bool gExpectAudio = false;
volatile bool gTurnEnd = false;     // сервер закончил ход
volatile bool gNextListen = false;  // ...и просит слушать дальше
volatile bool gError = false;

uint8_t *rxBuf = nullptr;
size_t rxExpected = 0, rxLen = 0;

// ---------- Разбор JSON без библиотек ----------
// Все сообщения сервера начинаются с "type": "...", ищем именно его.
static const char *findIn(const char *p, size_t len, const char *needle) {
  size_t n = strlen(needle);
  if (n == 0 || len < n) return nullptr;
  for (size_t i = 0; i + n <= len; i++) {
    if (memcmp(p + i, needle, n) == 0) return p + i;
  }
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

// ---------- Звук ----------
inline int16_t clamp16(int32_t v) {
  if (v > 32767) return 32767;
  if (v < -32768) return -32768;
  return (int16_t)v;
}

void micOpen() {
  micI2S.setPins(MIC_SCK, MIC_WS, -1, MIC_SD, -1);
  if (!micI2S.begin(I2S_MODE_STD, SAMPLE_RATE, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO, I2S_STD_SLOT_LEFT)) {
    Serial.println("Ошибка: не запустился I2S микрофона");
  }
}

void spkOpen() {
  spkI2S.setPins(SPK_BCLK, SPK_LRC, SPK_DIN);
  if (!spkI2S.begin(I2S_MODE_STD, SAMPLE_RATE, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO, I2S_STD_SLOT_BOTH)) {
    Serial.println("Ошибка: не запустился I2S динамика");
  }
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

// Проигрывает звук из rxBuf (моно, 16 бит, 16 кГц). Возвращает true, если гость нажал кнопку и оборвал звук.
bool playRx() {
  size_t samples = rxLen / 2;
  if (samples == 0) return false;
  bool stopped = false;
  Serial.printf("Проигрываю ответ: %.1f с\n", (float)samples / SAMPLE_RATE);
  spkOpen();
  const int16_t *pcm = (const int16_t *)rxBuf;
  static int16_t stereo[512];
  size_t i = 0;
  while (i < samples) {
    size_t c = samples - i;
    if (c > 256) c = 256;
    for (size_t j = 0; j < c; j++) {
      int16_t s = clamp16(((int32_t)pcm[i + j] * PLAY_VOLUME_PCT) / 100);
      stereo[2 * j] = s;
      stereo[2 * j + 1] = s;
    }
    spkI2S.write((uint8_t *)stereo, c * 2 * sizeof(int16_t));
    i += c;
    if (digitalRead(BTN_PIN) == LOW) {        // гость нажал кнопку: замолкаем
      stopped = true;
      break;
    }
  }
  memset(stereo, 0, sizeof(stereo));
  for (int k = 0; k < 4; k++) spkI2S.write((uint8_t *)stereo, sizeof(stereo));
  spkI2S.end();
  rxLen = 0;
  return stopped;
}

// ---------- События WebSocket ----------
void onWsEvent(WStype_t type, uint8_t *payload, size_t length) {
  switch (type) {
    case WStype_DISCONNECTED:
      Serial.println("Нет связи с сервером, переподключаюсь... (если повторяется: проверьте адрес, порт, USE_SSL и пароль)");
      break;

    case WStype_CONNECTED: {
      Serial.println("Подключено к серверу");
      // сообщаем серверу номер стола: так официант видит устройство и может «посадить гостей»
      String hello = String("{\"type\":\"hello\",\"role\":\"device\",\"table\":") + TABLE_NUMBER + "}";
      ws.sendTXT(hello);
      break;
    }

    case WStype_BIN:
      // кусок звука ответа
      if (rxBuf && rxLen + length <= RX_BUF_BYTES) {
        memcpy(rxBuf + rxLen, payload, length);
        rxLen += length;
      }
      break;

    case WStype_TEXT: {
      const char *p = (const char *)payload;
      if (msgIs(p, length, "ready")) {
        gReady = true;
      } else if (msgIs(p, length, "partial")) {
        // промежуточный текст не выводим
      } else if (msgIs(p, length, "turn_end")) {
        gTurnEnd = true;
        gNextListen = findIn(p, length, "\"listen\"") != nullptr;
      } else if (msgIs(p, length, "silence")) {
        gFinal = true;                 // гость молчит: перестаём слать звук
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
        if (findIn(p, length, "\"audio\": false")) {
          gDone = true;   // озвучки не будет
        } else {
          gExpectAudio = true;
        }
      } else if (msgIs(p, length, "audio_start")) {
        rxLen = 0;
      } else if (msgIs(p, length, "audio_end")) {
        if (rxLen > 0) gPlayReady = true;
        if (gReplyGot) gDone = true;   // иначе это приветствие
      } else if (msgIs(p, length, "error")) {
        Serial.printf("Ошибка сервера: %.*s\n", (int)(length > 300 ? 300 : length), p);
        gFinal = true;
        gDone = true;
        if (!findIn(p, length, "\"tts\"")) gError = true;
        if (!gReplyGot) gReplyGot = true;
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
  gReady = gFinal = gReplyGot = gDone = gPlayReady = gExpectAudio = false;
  gTurnEnd = gNextListen = gError = false;
  rxLen = 0;
}

void sendStart() {
  String m = String("{\"type\":\"start\",\"table\":") + TABLE_NUMBER + ",\"rate\":" + SAMPLE_RATE + ",\"greet\":true" +
             ",\"conversation\":" + (CONVERSATION ? "true" : "false");
  m += "}";
  ws.sendTXT(m);
}

bool convoActive = false;   // идёт разговор голосом (а не вопрос текстом)

// Следующий ход разговора: снова слушаем гостя без приветствия
void sendFollowup() {
  resetFlags();
  String m = String("{\"type\":\"start\",\"followup\":true,\"table\":") + TABLE_NUMBER + ",\"rate\":" + SAMPLE_RATE + "}";
  ws.sendTXT(m);
  setState(WAIT_READY);
}

void startDialog() {
  if (!ws.isConnected()) {
    Serial.println("Нет связи с сервером");
    beep(300, 250);
    return;
  }
  Serial.println("Кнопка нажата, начинаю диалог");
  resetFlags();
  convoActive = true;
  sendStart();
  setState(WAIT_READY);
}

void waitRelease() {
  while (digitalRead(BTN_PIN) == LOW) { ws.loop(); delay(10); }
  delay(30);
}

bool buttonPressed() {
  if (digitalRead(BTN_PIN) != LOW) return false;
  delay(20);
  return digitalRead(BTN_PIN) == LOW;
}

// Гость нажал кнопку, пока устройство слушало или ждало ответ: заканчиваем разговор
void endConversationByButton() {
  Serial.println("Разговор завершён кнопкой");
  ws.sendTXT("{\"type\":\"cancel\",\"end\":true}");
  convoActive = false;
  beep(440, 60);
  waitRelease();
  resetFlags();
  setState(IDLE);
}

// Передаёт звук с микрофона на сервер, пока не придёт конец фразы.
// Возвращает true, если гость нажал кнопку (хочет закончить разговор).
bool streamMic() {
  bool userEnd = false;
  Serial.println("Слушаю...");
  beep(880, 80);                       // сигнал «говорите»
  micOpen();

  static int32_t chunk[256];
  static int16_t out[SEND_SAMPLES];
  size_t n = 0;
  size_t skip = (size_t)SAMPLE_RATE * MIC_SETTLE_MS / 1000;
  uint32_t t0 = millis();

  while (!gFinal && !gDone && millis() - t0 < MAX_LISTEN_MS) {
    if (convoActive && digitalRead(BTN_PIN) == LOW) { userEnd = true; break; }
    size_t got = micI2S.readBytes((char *)chunk, sizeof(chunk));
    size_t cnt = got / sizeof(int32_t);
    for (size_t i = 0; i < cnt; i++) {
      if (skip > 0) { skip--; continue; }
      out[n++] = clamp16(chunk[i] >> MIC_SHIFT);
      if (n >= SEND_SAMPLES) {
        ws.sendBIN((uint8_t *)out, n * sizeof(int16_t));
        n = 0;
      }
    }
    ws.loop();
  }
  micI2S.end();
  if (userEnd) return true;
  ws.sendTXT("{\"type\":\"end\"}");
  Serial.println("Звук отправлен, жду ответ...");
  return false;
}

// Вопрос текстом из Serial Monitor (проверка без микрофона)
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

void handleSerial() {
  static String line;
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      if (line.length()) sendTextQuestion(line);
      line = "";
    } else if (line.length() < 200) {
      line += c;
    }
  }
}

// ---------- Arduino ----------
void setup() {
  Serial.begin(115200);
  delay(500);
  pinMode(BTN_PIN, INPUT_PULLUP);

  rxBuf = (uint8_t *)ps_malloc(RX_BUF_BYTES);
  if (!rxBuf) rxBuf = (uint8_t *)malloc(RX_BUF_BYTES / 4);   // запасной вариант: короче ответ
  if (!rxBuf) {
    Serial.println("Не хватило памяти под буфер ответа. Включите PSRAM в меню Tools.");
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
      Serial.println("\nНе удалось подключиться к Wi-Fi. Проверьте имя сети, пароль и что сеть 2,4 ГГц.");
      t0 = millis();
    }
  }
  Serial.print("\nWi-Fi подключён, адрес устройства: ");
  Serial.println(WiFi.localIP());

  String path = "/";
  if (strlen(DEVICE_TOKEN) > 0) path = String("/?token=") + DEVICE_TOKEN;
  if (USE_SSL) {
    // Соединение шифруется. Сертификат сервера здесь не проверяется: для пилота этого достаточно,
    // для продажи устройств добавим проверку сертификата (beginSslWithCA).
    ws.beginSSL(SERVER_HOST, SERVER_PORT, path.c_str());
  } else {
    ws.begin(SERVER_HOST, SERVER_PORT, path.c_str());
  }
  ws.onEvent(onWsEvent);
  ws.setReconnectInterval(3000);
  ws.enableHeartbeat(15000, 3000, 2);

  Serial.println("Готово. Нажмите кнопку или напишите вопрос текстом в Serial Monitor.");
}

void loop() {
  ws.loop();
  handleSerial();

  // проигрываем пришедший звук (приветствие или ответ) вне обработчика событий
  if (gPlayReady) {
    gPlayReady = false;
    bool stopped = playRx();
    stateSince = millis();   // время проигрывания не считаем ожиданием ответа
    if (stopped) {
      if (state == WAIT_REPLY && convoActive) {
        // оборвали ответ: сразу слушаем новый вопрос
        Serial.println("Ответ прерван кнопкой, слушаю");
        waitRelease();
        ws.sendTXT("{\"type\":\"cancel\"}");
        uint32_t t = millis();
        while (millis() - t < 300) { ws.loop(); delay(5); }   // дочитываем хвост старого ответа
        gPlayReady = false;
        sendFollowup();
        return;
      } else if (state == WAIT_READY && convoActive) {
        endConversationByButton();             // оборвали приветствие «Чем вам помочь?»
        return;
      }
      // в покое (приветствие новых гостей): кнопка дальше сработает как обычное нажатие
    }
  }

  switch (state) {
    case IDLE:
      if (digitalRead(BTN_PIN) == LOW) {
        delay(20);
        if (digitalRead(BTN_PIN) == LOW) {
          startDialog();
          while (digitalRead(BTN_PIN) == LOW) { ws.loop(); delay(10); }
        }
      }
      break;

    case WAIT_READY:
      if (convoActive && buttonPressed()) { endConversationByButton(); break; }
      if (gReady && !gPlayReady) {
        setState(STREAMING);
      } else if (gError || gDone || millis() - stateSince > READY_TIMEOUT_MS) {
        Serial.println("Сервер не ответил на начало диалога");
        beep(300, 250);
        setState(IDLE);
      }
      break;

    case STREAMING:
      if (streamMic()) {
        endConversationByButton();
      } else {
        setState(WAIT_REPLY);
      }
      break;

    case WAIT_REPLY:
      if (gPlayReady) break;                      // сначала доиграть звук
      if (convoActive && buttonPressed()) { endConversationByButton(); break; }
      if (gError) {
        beep(300, 250);
        convoActive = false;
        setState(IDLE);
      } else if (convoActive && gTurnEnd) {
        if (gNextListen) {
          sendFollowup();                         // слушаем дальше
        } else {
          Serial.println("Разговор завершён, жду нажатия кнопки");
          convoActive = false;
          setState(IDLE);
        }
      } else if (!convoActive && gDone) {
        Serial.println("Диалог завершён");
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
