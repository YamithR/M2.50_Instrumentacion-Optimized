# main.py — ESP32-C3 (ESP32-2424S012): pantalla GC9A01.
#
# La pantalla no es táctil y no manda órdenes: todo el control está en la app.
# Por ESP-NOW (ver linkproto.py):
#   RX  0xC5 munición y 0xCA calibración, desde el S3
#   TX  0xC3 estado visible → el S3 lo reenvía a la app, que dibuja EXACTAMENTE
#       lo que hay en esta pantalla. Se envía al cambiar y cada 500 ms.

import time
import network
import espnow
import config
import calproto
import linkproto as lp
from display import Display
from ui import UI


def _radio():
    sta = network.WLAN(network.STA_IF)
    sta.active(True)
    try:
        sta.disconnect()
    except Exception:
        pass
    # Mismo canal que el S3 y sin ahorro de energía (con modem-sleep el C3
    # pierde paquetes de forma intermitente).
    try:
        sta.config(channel=config.ESPNOW_CHANNEL)
    except Exception as ex:
        print("[c3] canal:", ex)
    try:
        sta.config(pm=sta.PM_NONE)
    except Exception as ex:
        print("[c3] pm:", ex)
    e = espnow.ESPNow()
    try:
        e.config(rxbuf=1052)
    except Exception:
        pass
    e.active(True)
    e.add_peer(lp.BROADCAST)
    print("[c3] ESPNow listo. MAC propia:", sta.config("mac").hex())
    return e


def run():
    disp = Display()
    disp.splash()
    e = _radio()
    ui = UI(disp)

    fixed = config.S3_MAC != lp.BROADCAST
    s3 = lp.BROADCAST               # destino del estado; se aprende del S3
    if fixed:
        s3 = config.S3_MAC
        e.add_peer(s3)
    last_rx = time.ticks_add(time.ticks_ms(), -config.LINK_TIMEOUT_MS)
    last_tx = last_rx
    last_key = None
    seq = 0
    recv = e.recv

    while True:
        # Drenar la cola: estados de calibración en orden y la última munición
        ammo = None
        while True:
            try:
                host, msg = recv(0)
            except Exception:
                break
            if msg is None:
                break
            host = bytes(host)
            if fixed and host != config.S3_MAC:
                continue
            got = lp.unpack_ammo(msg)
            if got is not None:
                ammo = got
            else:
                st = calproto.unpack_state(msg)
                if st is None:
                    continue
                ui.on_cal(st, bytes(msg), time.ticks_ms())
            last_rx = time.ticks_ms()
            if not fixed and host != s3:
                try:
                    if s3 != lp.BROADCAST:
                        e.del_peer(s3)
                    e.add_peer(host)
                    s3 = host
                except Exception:
                    pass
        now = time.ticks_ms()
        if ammo is not None:
            ui.on_ammo(ammo[0], ammo[1], ammo[2], now)

        ui.set_link(time.ticks_diff(now, last_rx) < config.LINK_TIMEOUT_MS)
        ui.step(now)

        # Reportar lo visible: inmediato si cambia, latido cada 500 ms
        key = ui.status_key()
        since = time.ticks_diff(now, last_tx)
        if since >= config.STATUS_PERIOD_MS or (
                key != last_key and since >= config.STATUS_MIN_GAP_MS):
            seq = (seq + 1) & 0xFF
            try:
                e.send(s3, ui.status_packet(seq, time.ticks_ms()), False)
                last_tx = now
                last_key = key
            except Exception:
                pass
        time.sleep_ms(config.FRAME_MS)


run()
