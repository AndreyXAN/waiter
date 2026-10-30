"""
Проверка push-уведомлений официантам без интернета: шифрование (RFC 8291) расшифровывается так, как это
делает браузер, подпись VAPID проверяется открытым ключом сервера, подписки проверяются и сохраняются,
заявка уходит только официантам своего ресторана и своих столов.

Запуск (из папки server):  python3 tests/check_push.py
"""
import base64
import json
import os
import sys
import tempfile

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

SERVER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SERVER)
tmp = tempfile.mkdtemp(prefix="katya-push-")
os.environ["SESSIONS_FILE"] = os.path.join(tmp, "sessions.json")
os.environ["CABINET_DB"] = os.path.join(tmp, "нет", "cabinet.db")
import server   # noqa: E402

failed, total = [], [0]


def check(cond, what):
    total[0] += 1
    print(("  ок  " if cond else "  НЕ ПРОЙДЕНО: ") + what)
    if not cond:
        failed.append(what)


def b64d(t):
    return base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))


def browser_keys():
    """Ключи «браузера»: что он присылает в подписке."""
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = os.urandom(16)
    return priv, {"p256dh": server.b64u(pub), "auth": server.b64u(auth)}


def browser_decrypt(priv, keys, body):
    """Расшифровка так, как это делает браузер (RFC 8291 / RFC 8188)."""
    salt, rs, idlen = body[:16], int.from_bytes(body[16:20], "big"), body[20]
    as_public = body[21:21 + idlen]
    ct = body[21 + idlen:]
    ua_public = b64d(keys["p256dh"])
    shared = priv.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))

    def hkdf(s, ikm, info, n):
        return HKDF(algorithm=hashes.SHA256(), length=n, salt=s, info=info).derive(ikm)
    ikm = hkdf(b64d(keys["auth"]), shared, b"WebPush: info\x00" + ua_public + as_public, 32)
    cek = hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    plain = AESGCM(cek).decrypt(nonce, ct, None)
    check(rs == 4096 and plain.endswith(b"\x02"), "заголовок aes128gcm и разделитель последней записи")
    return plain[:-1]


def main():
    wp = server.WebPush(os.path.join(tmp, "vapid.json"), os.path.join(tmp, "subs.json"))
    check(len(b64d(wp.public)) == 65, "открытый ключ VAPID (65 байт, для applicationServerKey)")
    check(oct(os.stat(os.path.join(tmp, "vapid.json")).st_mode & 0o777) == "0o600", "файл ключа VAPID закрыт (600)")
    again = server.WebPush(os.path.join(tmp, "vapid.json"), os.path.join(tmp, "subs.json"))
    check(again.public == wp.public, "ключ VAPID сохраняется между перезапусками")

    priv, keys = browser_keys()
    payload = json.dumps({"title": "Стол 5 · Счёт", "body": "счёт"}, ensure_ascii=False).encode()
    body = wp.encrypt(keys, payload)
    check(browser_decrypt(priv, keys, body) == payload, "браузер расшифровывает уведомление")

    auth = wp.vapid("https://fcm.googleapis.com/fcm/send/abc")
    jwt = auth.split("t=")[1].split(",")[0]
    head, claims, sig = jwt.split(".")
    c = json.loads(b64d(claims))
    check(c["aud"] == "https://fcm.googleapis.com" and c["exp"] > 0 and c["sub"], "поля VAPID (aud, exp, sub)")
    raw = b64d(sig)
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b64d(wp.public))
    try:
        pub.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                   f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
        ok = True
    except Exception:
        ok = False
    check(ok and auth.endswith("k=" + wp.public), "подпись VAPID проверяется открытым ключом сервера")

    check(not wp.subscribe({"endpoint": "http://evil", "keys": keys}, 1, None, ""), "подписка без https не принимается")
    check(not wp.subscribe({"endpoint": "https://x", "keys": {"p256dh": "AAAA", "auth": "BBBB"}}, 1, None, ""),
          "подписка с неверными ключами не принимается")
    _, k2 = browser_keys()
    _, k3 = browser_keys()
    check(wp.subscribe({"endpoint": "https://push.example/1", "keys": keys}, 1, 11, "Мария"), "подписка официанта")
    wp.subscribe({"endpoint": "https://push.example/2", "keys": k2}, 1, 12, "Иван")
    wp.subscribe({"endpoint": "https://push.example/3", "keys": k3}, 2, 21, "Чужой")
    check(set(json.load(open(os.path.join(tmp, "subs.json")))) == {"https://push.example/%d" % i for i in (1, 2, 3)},
          "подписки сохранены в файл")

    # закрепление столов: Мария — стол 5, Иван — без столов (все)
    server.cabinet.waiter_tables = lambda wid: {"5"} if wid == 11 else set()
    t = wp.targets(1, "5")
    check(set(t) == {"https://push.example/1", "https://push.example/2"}, "стол 5: Марии и Ивану (у него все столы)")
    t = wp.targets(1, "7")
    check(set(t) == {"https://push.example/2"}, "стол 7: только Ивану (Мария ведёт стол 5)")
    server.cabinet.waiter_tables = lambda wid: {"5"}
    t = wp.targets(1, "7")
    check(set(t) == {"https://push.example/1", "https://push.example/2"}, "стол 7 ничей: всем официантам ресторана")
    check(set(wp.targets(2, "1")) == {"https://push.example/3"}, "другой ресторан — только его официанту")
    check(set(wp.targets(1, "5", 12)) == {"https://push.example/2"}, "стол открыт в iiko Иваном: заявка только ему")
    check(set(wp.targets(1, "7", 99)) == {"https://push.example/1", "https://push.example/2"},
          "официант стола не подписан на уведомления: как раньше, по закреплению")
    # отправка: недоступная служба push не роняет сервер; «подписка больше не действует» (410) — удаляется
    import asyncio
    server.cabinet.waiter_tables = lambda wid: set()
    server.cabinet.legacy_rid = lambda: 1          # стол «5» без префикса — ресторан общих паролей
    req = {"id": 7, "table": "5", "kind": "bill", "text": "счёт", "time": "12:00"}
    codes = {"https://push.example/1": 201, "https://push.example/2": 410}
    sent = []
    real_send = wp.send_one
    wp.send_one = lambda ep, sub, payload: (sent.append(json.loads(payload)), codes[ep])[1]
    asyncio.run(wp.notify_request(req))
    check(len(sent) == 2 and sent[0]["title"] == "Стол 5 · Счёт" and sent[0]["tag"] == "req-7", "уведомление: стол и вид заявки")
    check("https://push.example/2" not in wp.subs and "https://push.example/1" in wp.subs, "подписка с ответом 410 удалена")
    wp.send_one = real_send
    check(wp.send_one("https://127.0.0.1:9/x", wp.subs["https://push.example/1"], b"{}") == 0, "нет связи со службой push: 0, без ошибки")
    wp.unsubscribe("https://push.example/3")
    check(not wp.targets(2, "1"), "отписка")

    print("Пройдено: %d из %d" % (total[0] - len(failed), total[0]))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
