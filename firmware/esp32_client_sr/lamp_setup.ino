// ======================= ПРИВЯЗКА СВЕТИЛЬНИКА К СТОЛУ С ТЕЛЕФОНА =======================
// У каждого светильника свой номер из 4 цифр: он считается из заводского номера чипа (MAC) и не меняется.
// Светильник без ключа стола (не привязан), без Wi-Fi или с ключом, который сервер не принимает (отвязали
// в кабинете), включает свою сеть Katya-НОМЕР без пароля. При касании говорит свой номер и что делать.
//
// В кабинете ресторана: Столы → стол → «Привязать светильник». Телефон подключают к Katya-НОМЕР, кабинет
// открывает страницу светильника http://192.168.4.1/pair?t=БИЛЕТ&s=СЕТЬ&p=ПАРОЛЬ&n=СТОЛ. Светильник
// запоминает Wi-Fi ресторана и одноразовый билет, подключается к Wi-Fi, меняет билет на ключ стола
// (POST /cabinet/api/lamp/claim) и перезапускается уже за столом. Сервер Кати говорит через него «Готово».
// Ответы на проверки «есть ли интернет» (generate_204 и т. п.) у непривязанного светильника — «есть»: иначе
// телефон сам уходит из сети светильника или показывает окно входа поверх кабинета.
//
// СМЕНА WI-FI БЕЗ КАБИНЕТА (просьба Андрея 25.11.2026, переезд в другое помещение). Привязанный светильник без
// связи включает ту же сеть Katya-НОМЕР, но как «сеть с входом»: телефон, подключившись, сам открывает страницу
// светильника (как в гостинице). На ней список сетей вокруг, имя и пароль. Светильник выключает свою сеть,
// подключается и говорит «Я подключился к новой сети». Не вышло за 2 минуты — возвращает прежнюю сеть,
// снова включает Katya-НОМЕР и говорит «Я не могу подключиться к сети, которую вы ввели». Новая сеть
// запоминается, только когда к ней удалось подключиться. Ключ стола не меняется: стол остаётся тем же.

DNSServer lampDns;
bool lampApOn = false;
bool lampRoutes = false;
char lampId[5] = "";
char cfgTicket[24] = "";             // билет привязки (до обмена на ключ хранится и в памяти платы)
uint32_t lampJoinAt = 0;             // когда подключаться к Wi-Fi ресторана (после ответа телефону)
uint32_t lampClaimSince = 0;         // с какого времени ждём Wi-Fi, чтобы обменять билет
uint32_t lampClaimNext = 0;          // следующая попытка обмена
int lampClaimTries = 0;
bool lampClaimWait = false;
uint32_t lampOfflineSince = 0;       // с какого времени нет связи с сервером (0 — связь есть)
uint32_t lampOnlineSince = 0;
uint32_t lampStaRetryAt = 0;         // своя сеть включена, а Wi-Fi ресторана нет: когда пробовать снова
const uint32_t LAMP_AP_AFTER_MS = 120000;   // столько без связи — включаем свою сеть
const uint32_t LAMP_JOIN_MS = 45000;        // столько ждём подключения к Wi-Fi ресторана после привязки
char lampOldSsid[33] = "", lampOldPass[65] = "";   // прежняя сеть, пока пробуем новую
uint32_t lampNetJoinAt = 0;          // когда подключаться к сети, введённой на странице светильника
uint32_t lampNetSince = 0;           // с какого времени ждём связи с сервером через новую сеть
bool lampNetTry = false;             // пробуем сеть, введённую на странице
bool lampNetSaved = false;           // к новой сети подключились, она записана в память платы
const uint32_t LAMP_STA_RETRY_MS = 60000;   // при включённой своей сети Wi-Fi ресторана ищем раз в минуту
                                            // (поиск сети мешает телефону, подключённому к светильнику)

const char *lampNumber() {
  if (!lampId[0]) {
    uint64_t m = ESP.getEfuseMac();
    uint32_t h = (uint32_t)m ^ (uint32_t)(m >> 32);
    h ^= h >> 16; h *= 0x45d9f3b; h ^= h >> 16; h *= 0x45d9f3b; h ^= h >> 16;
    snprintf(lampId, sizeof(lampId), "%04u", (unsigned)(1000 + h % 9000));
  }
  return lampId;
}

bool lampUnpaired() { return DEVICE_TOKEN[0] == 0; }

// добавка к приветствию серверу: номер светильника и «только что привязан» (сервер скажет «Готово»)
String lampHello() {
  String s = String(",\"lamp\":\"") + lampNumber() + "\"";
  if (prefs.getBool("justpaired", false)) {
    s += ",\"paired\":true";
    prefs.remove("justpaired");
  }
  return s;
}

// ---------- Голос: фразы из voice_ru.h (8 кГц μ-law) → 16 кГц в буфер ответа ----------
static int16_t ulawDecode(uint8_t u) {
  u = ~u;
  int t = ((u & 0x0F) << 3) + 0x84;
  t <<= (u & 0x70) >> 4;
  return (u & 0x80) ? (0x84 - t) : (t - 0x84);
}

static void voiceAdd(const VoiceClip &c) {
  int16_t *dst = (int16_t *)rxBuf;
  size_t n = rxLen / 2, room = RX_BUF_BYTES / 2;
  int16_t prev = n ? dst[n - 1] : 0;
  for (uint32_t i = 0; i < c.len && n + 2 <= room; i++) {
    int16_t cur = ulawDecode(c.data[i]);
    dst[n++] = (int16_t)(((int32_t)prev + cur) / 2);     // 8 → 16 кГц: середина между отсчётами
    dst[n++] = cur;
    prev = cur;
  }
  rxLen = n * 2;
}

static void voiceGap(uint32_t ms) {
  size_t add = (size_t)SAMPLE_RATE * ms / 1000 * 2;
  if (rxLen + add > RX_BUF_BYTES) return;
  memset(rxBuf + rxLen, 0, add);
  rxLen += add;
}

// проигрывает собранное в буфере целиком (касание не прерывает: сенсор после касания ещё «дребезжит»)
static void voicePlay() {
  int vol = volumeNow();
  spkOpen();
  const int16_t *pcm = (const int16_t *)rxBuf;
  static int16_t stereo[512];
  size_t samples = rxLen / 2;
  for (size_t i = 0; i < samples;) {
    size_t c = samples - i;
    if (c > 256) c = 256;
    for (size_t j = 0; j < c; j++) stereo[2 * j] = stereo[2 * j + 1] = clamp16(((int32_t)pcm[i + j] * vol) / 100);
    spkI2S.write((uint8_t *)stereo, c * 2 * sizeof(int16_t));
    i += c;
  }
  memset(stereo, 0, sizeof(stereo));
  for (int k = 0; k < 4; k++) spkI2S.write((uint8_t *)stereo, sizeof(stereo));
  spkI2S.end();
  spkOn = false;
  spkOffAt = millis();
  rxLen = 0;
}

// «Светильник 4 7 2 1. <фраза>»
void lampSayNumber(const VoiceClip &tail) {
  if (!rxBuf) return;
  rxLen = 0;
  voiceAdd(VOICE_LAMP);
  voiceGap(150);
  for (const char *d = lampNumber(); *d; d++) {
    voiceAdd(*VOICE_DIGIT[*d - '0']);
    voiceGap(120);
  }
  voiceGap(350);
  voiceAdd(tail);
  Log.printf("Светильник %s говорит, как его привязать\n", lampNumber());
  voicePlay();
}

void lampSay(const VoiceClip &clip) {
  if (!rxBuf) return;
  rxLen = 0;
  voiceAdd(clip);
  voicePlay();
}

// Касание, когда светильник не может разговаривать с гостем. true — обработано здесь
bool lampPress() {
  bool noKey = lampUnpaired() || gAuthBad;
  bool noWifi = WiFi.status() != WL_CONNECTED;
  if (!noKey && !noWifi) return false;
  uint32_t t = millis();
  while (btnDown() && millis() - t < 3000) delay(10);
  delay(300);
  lampApStart();
  lampSayNumber(noKey ? VOICE_UNPAIRED : VOICE_NOWIFI);
  return true;
}

// ---------- Своя сеть Katya-НОМЕР ----------
bool lampFromAp() {
  return lampApOn && web.client().localIP() == WiFi.softAPIP();
}

static String htmlEsc(const String &s) {
  String o;
  for (size_t i = 0; i < s.length(); i++) {
    char c = s[i];
    if (c == '<') o += "&lt;";
    else if (c == '>') o += "&gt;";
    else if (c == '&') o += "&amp;";
    else if (c == '"') o += "&quot;";
    else o += c;
  }
  return o;
}

static void lampPage(int code, const String &body) {
  String h = F("<!doctype html><html lang=\"ru\"><head><meta charset=\"utf-8\">"
               "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>Светильник</title>"
               "<style>body{font:17px/1.45 system-ui,sans-serif;margin:0;padding:20px;background:#f6f5f1;color:#1d1d1b}"
               "@media(prefers-color-scheme:dark){body{background:#151514;color:#efeee9}}"
               "h1{font-size:22px;margin:0 0 12px}h2{font-size:18px;margin:18px 0 8px}.ok{color:#1f6f5c}.bad{color:#b3261e}"
               "p{margin:0 0 12px}.muted{opacity:.7;font-size:15px}label{display:block;margin:0 0 12px}"
               "input{display:block;box-sizing:border-box;width:100%;font:inherit;padding:10px;margin-top:4px;"
               "border:1px solid #999;border-radius:8px}.chk input{display:inline;width:auto;margin:0 6px 0 0}"
               "button{font:inherit;padding:12px;border-radius:8px;border:0;background:#E9A85C;color:#1E1B22;width:100%}"
               "button.net{display:block;text-align:left;background:transparent;color:inherit;border:1px solid #999;"
               "margin:0 0 8px;padding:10px}a{color:inherit}</style>"
               "</head><body>");
  h += "<h1>Светильник " + String(lampNumber()) + "</h1>" + body + "</body></html>";
  web.send(code, "text/html; charset=utf-8", h);
}

// страница смены Wi-Fi привязанного светильника: сети вокруг, имя, пароль
static void lampWifiForm(const String &st) {
  if (web.hasArg("scan")) {
    WiFi.scanDelete();
    WiFi.scanNetworks(true);
    web.sendHeader("Refresh", "5; url=/");
    lampPage(200, "<p>Ищу сети вокруг…</p>");
    return;
  }
  String list;
  // сети ищем, только когда страницу открыли: поиск уводит радио с канала и рвёт связь с сервером
  int n = WiFi.scanComplete();
  if (n == WIFI_SCAN_FAILED) WiFi.scanNetworks(true);
  for (int i = 0, shown = 0; i < n && shown < 12; i++) {
    String name = WiFi.SSID(i);
    if (!name.length() || name.startsWith("Katya-")) continue;
    bool dup = false;
    for (int j = 0; j < i; j++) if (WiFi.SSID(j) == name) dup = true;
    if (dup) continue;
    int bars = WiFi.RSSI(i) > -60 ? 3 : WiFi.RSSI(i) > -72 ? 2 : 1;
    list += "<button type=\"button\" class=\"net\" onclick=\"s.value=this.dataset.n;p.focus()\" data-n=\"" +
            htmlEsc(name) + "\">" + htmlEsc(name) + " <small>" + String("▂▄▆").substring(0, bars * 3) + "</small></button>";
    shown++;
  }
  if (!list.length()) list = n < 0 ? "<p class=\"muted\">Ищу сети вокруг…</p>" : "<p class=\"muted\">Сетей не нашлось.</p>";
  lampPage(200, "<p>" + st + "</p><h2>Новая сеть Wi‑Fi</h2>" + list +
    "<p><a href=\"/?scan=1\">Обновить список</a></p>"
    "<form method=\"post\" action=\"/wifi\">"
    "<label>Имя сети<input id=\"s\" name=\"s\" maxlength=\"32\" autocomplete=\"off\" autocapitalize=\"none\" required></label>"
    "<label>Пароль<input id=\"p\" name=\"p\" type=\"password\" maxlength=\"63\" autocomplete=\"off\"></label>"
    "<label class=\"chk\"><input type=\"checkbox\" onclick=\"p.type=this.checked?'text':'password'\"> показать пароль</label>"
    "<button>Сохранить и подключиться</button></form>"
    "<p class=\"muted\">Нужна сеть 2,4 ГГц с интернетом. Если за 2 минуты подключиться не получится, светильник "
    "вернёт прежнюю сеть, снова включит сеть Katya‑" + String(lampNumber()) + " и скажет об этом.</p>");
}

static void lampWifiSave() {
  String s = web.arg("s"), p = web.arg("p");
  s.trim();
  if (!s.length() || s.length() >= sizeof(cfgSsid) || p.length() >= sizeof(cfgPass) || (p.length() && p.length() < 8)) {
    lampPage(400, "<p class=\"bad\">Проверьте имя сети и пароль: пароль Wi‑Fi — от 8 знаков или пусто, "
                  "если сеть без пароля.</p><p><a href=\"/\">Назад</a></p>");
    return;
  }
  if (!lampNetTry && !lampNetJoinAt) {            // прежняя сеть: вернём её, если новая не подойдёт
    strlcpy(lampOldSsid, WIFI_SSID, sizeof(lampOldSsid));
    strlcpy(lampOldPass, WIFI_PASSWORD, sizeof(lampOldPass));
  }
  strlcpy(cfgSsid, s.c_str(), sizeof(cfgSsid));
  strlcpy(cfgPass, p.c_str(), sizeof(cfgPass));
  WIFI_SSID = cfgSsid;
  WIFI_PASSWORD = cfgPass;
  Log.printf("С телефона: новая сеть Wi-Fi «%s». Подключаюсь\n", cfgSsid);
  lampPage(200, "<p class=\"ok\"><b>Сеть «" + htmlEsc(s) + "» получена.</b></p><p>Светильник выключит свою сеть и "
                "подключится. Получится — скажет «Я подключился к новой сети». Не получится за 2 минуты — скажет "
                "об этом и снова включит сеть Katya‑" + String(lampNumber()) + ".</p>");
  lampNetJoinAt = millis() + 1500;     // сначала ответ дойдёт до телефона
  if (!lampNetJoinAt) lampNetJoinAt = 1;
}

void lampHomePage() {
  if (!lampUnpaired()) {
    lampWifiForm(WiFi.status() == WL_CONNECTED ? "Светильник привязан к столу, Wi‑Fi «" + htmlEsc(WIFI_SSID) +
                 "» на связи." : "Светильник привязан к столу. Нет связи с Wi‑Fi «" + htmlEsc(WIFI_SSID) + "».");
    return;
  }
  String st = lampUnpaired() ? "Пока не привязан к столу." :
              WiFi.status() == WL_CONNECTED ? "Привязан к столу, Wi-Fi «" + htmlEsc(WIFI_SSID) + "» на связи." :
              "Привязан к столу, но нет связи с Wi-Fi «" + htmlEsc(WIFI_SSID) + "».";
  lampPage(200, "<p>" + st + "</p><p>Чтобы привязать светильник к столу, откройте на этом телефоне кабинет "
                "ресторана: «Столы» → нужный стол → «Привязать светильник», и нажмите там «Отправить светильнику».</p>");
}

static void lampPairPage() {
  String t = web.arg("t"), s = web.arg("s"), p = web.arg("p"), n = web.arg("n");
  t.trim();
  if (!t.length() || t.length() >= sizeof(cfgTicket) || !s.length() || s.length() >= sizeof(cfgSsid) ||
      p.length() >= sizeof(cfgPass)) {
    lampPage(400, "<p class=\"bad\">Не хватает данных. Откройте кабинет и нажмите «Привязать светильник» ещё раз.</p>");
    return;
  }
  strlcpy(cfgSsid, s.c_str(), sizeof(cfgSsid));
  strlcpy(cfgPass, p.c_str(), sizeof(cfgPass));
  strlcpy(cfgTicket, t.c_str(), sizeof(cfgTicket));
  WIFI_SSID = cfgSsid;
  WIFI_PASSWORD = cfgPass;
  prefs.putBool("phone", true);
  prefs.putString("ssid", cfgSsid);
  prefs.putString("pass", cfgPass);
  prefs.putString("ticket", cfgTicket);
  Log.printf("С телефона: Wi-Fi «%s», стол %s. Подключаюсь\n", cfgSsid, n.c_str());
  lampPage(200, "<p class=\"ok\"><b>Настройки получены" + (n.length() ? " для стола " + htmlEsc(n) : String("")) +
                ".</b></p><p>Светильник подключается к Wi-Fi «" + htmlEsc(s) + "». Верните телефон в обычную сеть "
                "и откройте кабинет: там появится отметка, а светильник скажет «Готово».</p>");
  lampJoinAt = millis() + 1500;        // сначала ответ дойдёт до телефона
  if (!lampJoinAt) lampJoinAt = 1;
}

// привязанный светильник — «сеть с входом»: телефон сам открывает страницу смены Wi-Fi
// что спрашивает телефон в своей сети: разбор «страница сама не открывается» (Samsung, 25.11.2026)
int lampReqLogged = 0;
static void lampReqLog(const char *answer) {
  if (lampReqLogged >= 40) return;
  lampReqLogged++;
  Log.printf("Телефон в своей сети: %s %s%s -> %s\n", web.method() == HTTP_POST ? "POST" : "GET",
             web.hostHeader().c_str(), web.uri().c_str(), answer);
}

static bool lampPortal() {
  if (lampUnpaired()) { lampReqLog("«интернет есть»"); return false; }
  lampReqLog("302 на страницу настройки");
  web.sendHeader("Location", "http://" + WiFi.softAPIP().toString() + "/");
  web.sendHeader("Cache-Control", "no-store");
  web.send(302, "text/plain", "");
  return true;
}

static void lampSuccess() {
  if (lampPortal()) return;
  web.send(200, "text/html", "<HTML><HEAD><TITLE>Success</TITLE></HEAD><BODY>Success</BODY></HTML>");
}

void lampApStart() {
  if (lampApOn) return;
  String ssid = String("Katya-") + lampNumber();
  WiFi.setAutoReconnect(false);        // Wi-Fi ресторана ищем сами и редко: поиск мешает телефону
  WiFi.mode(WIFI_AP_STA);
  if (WiFi.status() != WL_CONNECTED) WiFi.disconnect(false);   // не искать прежнюю сеть в фоне (см. lampLoop)
  WiFi.softAP(ssid.c_str());
  // телефону по DHCP — адрес DNS (сам светильник) и ссылка «вход в сеть» (RFC 8910, Android 11+, iOS 14+).
  // Без адреса DNS телефон не может спросить «есть ли интернет», молча решает «нет» и страницу сам не
  // открывает (Samsung Андрея 25.11.2026), хотя по 192.168.4.1 она открывается
  IPAddress apIp(192, 168, 4, 1);
  WiFi.softAPConfig(apIp, apIp, IPAddress(255, 255, 255, 0), IPAddress(192, 168, 4, 2), apIp);
#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(5, 4, 2)
  WiFi.AP.enableDhcpCaptivePortal();
#endif
  lampDns.start(53, "*", WiFi.softAPIP());
  if (!lampRoutes) {
    web.on("/pair", lampPairPage);
    web.on("/wifi", HTTP_POST, lampWifiSave);
    web.on("/generate_204", []() { if (!lampPortal()) web.send(204); });   // Android: «интернет есть»
    web.on("/gen_204", []() { if (!lampPortal()) web.send(204); });
    web.on("/hotspot-detect.html", lampSuccess);                // iPhone
    web.on("/library/test/success.html", lampSuccess);
    web.on("/connecttest.txt", []() { if (!lampPortal()) web.send(200, "text/plain", "Microsoft Connect Test"); });
    web.on("/ncsi.txt", []() { if (!lampPortal()) web.send(200, "text/plain", "Microsoft NCSI"); });
    web.onNotFound([]() {
      if (lampFromAp()) lampReqLog("страница светильника");
      if (lampFromAp()) lampHomePage();
      else web.send(404, "text/plain", "not found");
    });
    lampRoutes = true;
  }
  if (!webOn) {
    web.begin();
    webOn = true;
  }
  lampApOn = true;
  // своя сеть включена — связи с сервером нет: попытки соединиться (защищённые, по несколько секунд) делаем
  // редко, иначе светильник занят ими и страница настройки на телефоне не открывается
  if (wsOn) ws.setReconnectInterval(30000);
  lampStaRetryAt = millis() + LAMP_STA_RETRY_MS;
  Log.printf("Своя сеть %s включена: настройка с телефона (http://%s/)\n", ssid.c_str(),
             WiFi.softAPIP().toString().c_str());
}

void lampApStop() {
  if (!lampApOn) return;
  lampDns.stop();
  WiFi.softAPdisconnect(true);
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  lampApOn = false;
  if (wsOn && !gAuthBad) ws.setReconnectInterval(3000);
  Log.println("Своя сеть светильника выключена");
}

// ---------- Обмен билета на ключ стола ----------
static String jsonField(const String &j, const char *name) {
  int i = j.indexOf(String("\"") + name + "\"");
  if (i < 0) return "";
  i = j.indexOf(':', i);
  if (i < 0) return "";
  i = j.indexOf('"', i);
  if (i < 0) return "";
  int e = j.indexOf('"', i + 1);
  return e < 0 ? "" : j.substring(i + 1, e);
}

static void lampClaim() {
  Log.printf("Меняю билет привязки на ключ стола (попытка %d)\n", lampClaimTries + 1);
  if (wsOn) ws.disconnect();           // память под защищённое соединение
  String url = String(USE_SSL ? "https://" : "http://") + SERVER_HOST + ":" + SERVER_PORT + "/cabinet/api/lamp/claim";
  NetworkClientSecure tls;
  NetworkClient plain;
  if (USE_SSL) tls.setCACertBundle(crtBundleStart, crtBundleEnd - crtBundleStart);
  HTTPClient http;
  int code = -1;
  String resp;
  if (USE_SSL ? http.begin(tls, url) : http.begin(plain, url)) {
    http.setTimeout(15000);
    http.addHeader("Content-Type", "application/json");
    http.addHeader("X-Cabinet", "1");
    code = http.POST(String("{\"ticket\":\"") + cfgTicket + "\",\"lamp\":\"" + lampNumber() + "\"}");
    if (code > 0) resp = http.getString();
    http.end();
  }
  String key = code == 200 ? jsonField(resp, "key") : "";
  if (key.startsWith("tbl_") && key.length() < sizeof(cfgToken)) {
    prefs.putBool("phone", true);
    prefs.putString("token", key);
    prefs.putBool("justpaired", true);
    prefs.remove("ticket");
    Log.printf("Светильник %s привязан к столу %s. Перезапускаюсь\n", lampNumber(), jsonField(resp, "table").c_str());
    delay(300);
    ESP.restart();
  }
  if (code == 400 || code == 404) {    // билет устарел или уже использован: начинать заново из кабинета
    Log.printf("Билет привязки не принят (%d): %s\n", code, resp.c_str());
    cfgTicket[0] = 0;
    prefs.remove("ticket");
    lampSay(VOICE_FAIL);
    return;
  }
  Log.printf("Сервер недоступен (%d), попробую ещё раз\n", code);
  if (++lampClaimTries >= 6) {
    lampClaimWait = false;
    lampSay(VOICE_FAIL);
    return;
  }
  lampClaimWait = true;
  lampClaimNext = millis() + 5000;
}

// ---------- Запуск и каждый проход loop ----------
void lampBoot() {
  Log.printf("Светильник %s: %s\n", lampNumber(), lampUnpaired() ? "не привязан к столу" : "привязан");
  prefs.getString("ticket", cfgTicket, sizeof(cfgTicket));
  if (cfgTicket[0] && WIFI_SSID[0]) {  // перезапустился посреди привязки: доделываем
    lampClaimWait = true;
    lampClaimSince = millis();
  }
}

void lampLoop() {
  if (lampApOn) lampDns.processNextRequest();
  uint32_t now = millis();
  static int stations = 0;
  int st = lampApOn ? WiFi.softAPgetStationNum() : 0;
  if (st != stations) {
    stations = st;
    Log.printf("К своей сети подключено устройств: %d\n", st);
    if (st) lampReqLogged = 0;
  }

  if (lampJoinAt && (int32_t)(now - lampJoinAt) >= 0) {
    lampJoinAt = 0;
    lampSay(VOICE_GOT);
    WiFi.disconnect(false);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    lampClaimWait = true;
    lampClaimTries = 0;
    lampClaimSince = lampClaimNext = millis();
    return;
  }
  // сеть, введённая на странице светильника
  if (lampNetJoinAt && (int32_t)(now - lampNetJoinAt) >= 0) {
    lampNetJoinAt = 0;
    lampSay(VOICE_GOT);
    lampApStop();
    WiFi.disconnect(false);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    lampNetTry = true;
    lampNetSaved = false;
    lampNetSince = millis();
    return;
  }
  if (lampNetTry) {
    if (WiFi.status() == WL_CONNECTED && !lampNetSaved) {   // сеть подошла: запоминаем
      lampNetSaved = true;
      prefs.putBool("phone", true);
      prefs.putString("ssid", WIFI_SSID);
      prefs.putString("pass", WIFI_PASSWORD);
      Log.printf("Подключился к Wi-Fi «%s», запомнил. Жду сервер\n", WIFI_SSID);
    }
    if (wsOn && ws.isConnected()) {
      lampNetTry = false;
      lampOfflineSince = 0;
      Log.println("Новая сеть: связь с сервером есть");
      lampSay(VOICE_NET_OK);
      return;
    }
    if (now - lampNetSince > LAMP_AP_AFTER_MS) {
      lampNetTry = false;
      if (!lampNetSaved && lampOldSsid[0]) {         // к сети не подключились: возвращаем прежнюю
        Log.printf("Не подключился к Wi-Fi «%s». Возвращаю «%s»\n", WIFI_SSID, lampOldSsid);
        strlcpy(cfgSsid, lampOldSsid, sizeof(cfgSsid));
        strlcpy(cfgPass, lampOldPass, sizeof(cfgPass));
        WIFI_SSID = cfgSsid;
        WIFI_PASSWORD = cfgPass;
      } else Log.printf("Wi-Fi «%s» есть, а сервера нет: нет интернета?\n", WIFI_SSID);
      lampOfflineSince = now | 1;
      lampApStart();
      lampSayNumber(lampNetSaved ? VOICE_NET_NOINET : VOICE_NET_BAD);
    }
    return;
  }

  if (lampClaimWait && cfgTicket[0]) {
    if (WiFi.status() == WL_CONNECTED) {
      if ((int32_t)(now - lampClaimNext) >= 0) {
        lampClaimWait = false;
        lampClaim();
      }
    } else if (now - lampClaimSince > LAMP_JOIN_MS) {
      lampClaimWait = false;
      Log.printf("Не подключился к Wi-Fi «%s»: проверьте сеть и пароль в кабинете\n", WIFI_SSID);
      lampSayNumber(VOICE_NOWIFI);
    }
    return;
  }

  // ключ не принят: переподключаемся редко (сервер не засоряем); снова на связи 20 с — значит, ключ в порядке
  static uint32_t wsSince = 0;
  static bool slow = false;
  if (wsOn && ws.isConnected()) {
    if (!wsSince) wsSince = now | 1;
    if (gAuthBad && (int32_t)(now - wsSince) > 20000) gAuthBad = false;
  } else wsSince = 0;
  if (wsOn && gAuthBad != slow) {
    slow = gAuthBad;
    ws.setReconnectInterval(slow ? 60000 : 3000);
    if (slow) Log.println("Сервер не принял ключ стола: светильник отвязали? Включаю свою сеть для новой привязки");
  }

  // связь с сервером: нет её долго (или ключ не принят) — включаем свою сеть, чтобы перенастроить с телефона
  bool online = WiFi.status() == WL_CONNECTED && !lampUnpaired() && !gAuthBad && ws.isConnected();
  if (online) {
    lampOfflineSince = 0;
    if (!lampOnlineSince) lampOnlineSince = now | 1;
    if (lampApOn && (int32_t)(now - lampOnlineSince) > 60000) lampApStop();
    return;
  }
  lampOnlineSince = 0;
  if (!lampOfflineSince) lampOfflineSince = now | 1;
  // разность со знаком: метка «now | 1» может быть на 1 мс впереди now (без знака это 4 млрд и «давно»)
  if (!lampApOn && (lampUnpaired() || gAuthBad || (int32_t)(now - lampOfflineSince) > (int32_t)LAMP_AP_AFTER_MS)) lampApStart();
  // пока телефон подключён к своей сети, прежний Wi-Fi не ищем: поиск уводит радио по всем каналам, телефон
  // теряет светильник, решает «интернета нет» и страницу настройки сам не открывает
  if (lampApOn && WIFI_SSID[0] && WiFi.status() != WL_CONNECTED && WiFi.softAPgetStationNum() == 0 &&
      (int32_t)(now - lampStaRetryAt) >= 0) {
    lampStaRetryAt = now + LAMP_STA_RETRY_MS;
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  }
}
