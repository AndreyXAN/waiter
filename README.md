# ИИ официант

- `server/` — сервер помощника (Yandex Cloud, служба `waiter`). Установка: `server/deploy/setup.sh`.
- `server/deploy/autodeploy/` — автообновление сервера из этого репозитория (один раз: `sudo bash install.sh ВЛАДЕЛЕЦ/ИМЯ`).
- `cabinet/` — кабинет ресторанов: сайт со столами, официантами и меню (`https://сервер/cabinet/`), см. `cabinet/README.md`.
- `firmware/` — скетчи для платы ESP32-S3.

Секретов в репозитории нет и быть не должно: они только в `/etc/waiter/env` на сервере.
