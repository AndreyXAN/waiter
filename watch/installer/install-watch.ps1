# Установка приложения «Катя: заявки» на часы Wear OS (Pixel Watch и др.)
# Запуск: двойной щелчок по «Установить на часы.cmd» в этой же папке.
# Пароль официанта берётся с сервера и уходит прямо на часы, на экран он не выводится.

[Console]::OutputEncoding = [Text.Encoding]::UTF8
$here   = Split-Path -Parent $MyInvocation.MyCommand.Path
$apk    = Join-Path $here 'waiter-watch.apk'
$server = 'kafeadmin@81.26.176.15'
$pkg    = 'ru.waiter.watch'

function Say([string]$t, [string]$c = 'White') { Write-Host $t -ForegroundColor $c }
function Fail([string]$t) {
    Say ''
    Say "ОШИБКА: $t" 'Red'
    Say 'Сфотографируйте или скопируйте этот текст и пришлите в чат.' 'Yellow'
    exit 1
}
function Run([string[]]$a) { (& $script:adb @a 2>&1 | Out-String).Trim() }

Say '=== Установка «Катя: заявки» на часы ===' 'Cyan'
if (-not (Test-Path $apk)) { Fail 'рядом с установщиком нет файла waiter-watch.apk' }

# ---------- 1. adb ----------
$script:adb = $null
foreach ($p in @('C:\platform-tools\adb.exe', (Join-Path $here 'platform-tools\adb.exe'),
                 (Join-Path $env:LOCALAPPDATA 'Android\Sdk\platform-tools\adb.exe'))) {
    if (Test-Path $p) { $script:adb = $p; break }
}
if (-not $script:adb) {
    $c = Get-Command adb -ErrorAction SilentlyContinue
    if ($c) { $script:adb = $c.Source }
}
if (-not $script:adb) {
    Say 'Скачиваю adb от Google (около 10 МБ)...'
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $zip = Join-Path $env:TEMP 'platform-tools.zip'
    try {
        Invoke-WebRequest 'https://dl.google.com/android/repository/platform-tools-latest-windows.zip' -OutFile $zip -UseBasicParsing
        Expand-Archive $zip -DestinationPath $here -Force
    } catch { Fail "не удалось скачать adb: $($_.Exception.Message)" }
    $script:adb = Join-Path $here 'platform-tools\adb.exe'
}
Run @('start-server') | Out-Null

# ---------- 2. Сопряжение с часами ----------
Say ''
Say 'На часах (Wi-Fi часов и компьютера должен быть один и тот же):' 'Cyan'
Say ' 1) Настройки > Система > О часах > Версии: 7 раз нажмите «Номер сборки»'
Say '    (если пункт «Для разработчиков» уже есть, пропустите).'
Say ' 2) Настройки > Для разработчиков: включите «Отладка по ADB» и «Отладка по Wi-Fi».'
Say ' 3) Откройте «Отладка по Wi-Fi» > «Подключить новое устройство».'
Say ''
$ip = $null; $pport = $null; $code = $null
while (-not $code) {
    $ans = Read-Host 'Введите адрес и 6-значный код с экрана часов через пробел (пример: 192.168.31.229:41234 123456)'
    if ($ans -match '(\d{1,3}(\.\d{1,3}){3}):(\d{2,5})') { $ip = $Matches[1]; $pport = $Matches[3] }
    $rest = $ans -replace '\d{1,3}(\.\d{1,3}){3}:\d{2,5}', ''
    if ($rest -match '(\d{6})') { $code = $Matches[1] }
    if (-not $ip -or -not $code) { Say 'Не разобрал. Нужно так: адрес:порт пробел код.' 'Yellow'; $code = $null }
}
$out = Run @('pair', "${ip}:${pport}", $code)
if ($out -notmatch 'Successfully paired') {
    Fail "часы не приняли код (возможно, он устарел, нажмите «Подключить новое устройство» ещё раз и запустите установщик снова): $out"
}
Say 'Часы сопряжены.' 'Green'

# ---------- 3. Подключение ----------
function Find-Device {
    $lines = (Run @('devices')) -split "`r?`n" | Where-Object { $_ -match '\tdevice$' }
    $all = @($lines | ForEach-Object { ($_ -split "`t")[0] })
    $mine = @($all | Where-Object { $_ -like "${ip}:*" -or $_ -like '*_adb-tls-connect*' })
    if ($mine.Count -gt 0) { return $mine[0] }
    if ($all.Count -eq 1) { return $all[0] }
    return $null
}
$dev = $null
for ($i = 0; $i -lt 8 -and -not $dev; $i++) { Start-Sleep -Seconds 1; $dev = Find-Device }
if (-not $dev) {
    $m = [regex]::Match((Run @('mdns', 'services')), '_adb-tls-connect\._tcp\s+(' + [regex]::Escape($ip) + '):(\d+)')
    if ($m.Success) { Run @('connect', "$($m.Groups[1].Value):$($m.Groups[2].Value)") | Out-Null; Start-Sleep -Seconds 2; $dev = Find-Device }
}
while (-not $dev) {
    $a = Read-Host 'Введите адрес с главного экрана «Отладка по Wi-Fi» (строка «IP-адрес и порт», пример 192.168.31.229:37555)'
    if ($a -match '(\d{1,3}(\.\d{1,3}){3}):(\d{2,5})') {
        $o = Run @('connect', "$($Matches[1]):$($Matches[3])")
        Start-Sleep -Seconds 2
        $dev = Find-Device
        if (-not $dev) { Say "Не подключилось: $o" 'Yellow' }
    }
}
Say "Часы подключены ($dev)." 'Green'

# ---------- 4. Установка ----------
Say 'Устанавливаю приложение (до минуты)...'
$out = Run @('-s', $dev, 'install', '-r', $apk)
if ($out -match 'INSTALL_FAILED_UPDATE_INCOMPATIBLE|signatures do not match') {
    Say 'На часах стоит версия с другой подписью, удаляю её и ставлю заново...' 'Yellow'
    Run @('-s', $dev, 'uninstall', $pkg) | Out-Null
    $out = Run @('-s', $dev, 'install', $apk)
}
if ($out -notmatch 'Success') { Fail "установка не прошла: $out" }
Say 'Приложение установлено.' 'Green'

# ---------- 5. Пароль сервера (официант потом входит своим PIN) ----------
Say 'Беру пароль официанта с сервера (на экран он не выводится)...'
$lines = & ssh -o ConnectTimeout=15 $server "sudo -n grep '^[[:space:]]*WAITER_TOKEN=' /etc/waiter/env"
$t = (($lines | Select-Object -Last 1) -replace '^[^=]*=', '') -replace '["''\s]', ''
Run @('-s', $dev, 'shell', 'dumpsys', 'deviceidle', 'whitelist', "+$pkg") | Out-Null
if ($t) {
    Run @('-s', $dev, 'shell', 'am', 'start', '-f', '0x10008000', '-n', "$pkg/.SettingsActivity",
          '--es', 'key', "'$t'") | Out-Null
    Say "Пароль сервера ($($t.Length) знаков) передан на часы." 'Green'
} else {
    Say 'Пароль с сервера взять не удалось: введите его на часах в «Настройках» сами.' 'Yellow'
}
Start-Sleep -Seconds 2
Run @('-s', $dev, 'shell', 'am', 'start', '-n', "$pkg/.MainActivity") | Out-Null

Say ''
Say 'ГОТОВО. На часах откроется «Катя: заявки» и попросит PIN официанта (он выдаётся в кабинете).' 'Green'
Say 'Если часы спросят про уведомления, нажмите «Разрешить».'
Say 'После проверки выключите на часах «Отладку по Wi-Fi».'
