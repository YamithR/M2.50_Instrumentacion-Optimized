# main.py — ESP32-C3 (ESP32-2424S012): ESPNow bidireccional con el S3,
# pantalla GC9A01 y táctil CST816D.
#
# RX desde el S3:
#   · Munición (5 B): struct.pack(">HHB", balas_max, balas_actuales, flags)
#       flags bit0 = recarga efectiva reciente (1 s) → animación de recarga
#             bit1 = calibración activa · bit2 = calibrado · bit3 = modelo TAN
#             bit4 = modelo CIL
#   · Estado de calibración 0xCA (15 B, CRC-8) → asistente / PROBAR
# TX hacia el S3:
#   · Comando táctil 0xCB (4 B, CRC-8): CMD_CAL_ACTION / CMD_CAL_MODEL

import struct
import time
import network
import espnow
import config
import calproto
from display import Display
from ui import UI

_BCAST = b"\xff\xff\xff\xff\xff\xff"


def run():
    disp = Display()
    disp.splash()

    sta = network.WLAN(network.STA_IF)
    sta.active(True)
    try:
        sta.disconnect()
    except Exception:
        pass

    e = espnow.ESPNow()
    e.active(True)
    try:
        e.add_peer(config.S3_MAC)             # TX de comandos (broadcast o MAC)
    except OSError:
        pass
    print("[c3] ESPNow listo. MAC propia:", sta.config("mac").hex())

    touch = None
    try:
        from cst816 import CST816
        touch = CST816(config.PIN_TOUCH_SDA, config.PIN_TOUCH_SCL,
                       rst=config.PIN_TOUCH_RST, addr=config.TOUCH_ADDR,
                       swap_xy=config.TOUCH_SWAP_XY,
                       inv_x=config.TOUCH_INV_X, inv_y=config.TOUCH_INV_Y)
        print("[c3] Táctil CST816:", "OK" if touch.present else "no detectado")
    except Exception as ex:
        print("[c3] Táctil no disponible:", ex)

    def send(cmd, arg):
        try:
            e.send(config.S3_MAC, calproto.pack_cmd(cmd, arg), False)
        except Exception:
            pass

    ui = UI(disp, touch, send)
    last_rx = time.ticks_ms()

    while True:
        # Drenar la cola: munición (último) y estados de calibración
        ammo = None
        while True:
            try:
                host, msg = e.recv(0)
            except Exception:
                break
            if msg is None:
                break
            if config.S3_MAC != _BCAST and host != config.S3_MAC:
                continue
            if len(msg) == 5:
                ammo = msg
            else:
                st = calproto.unpack_state(msg)
                if st is not None:
                    ui.on_cal(st)
                    last_rx = time.ticks_ms()
        if ammo is not None:
            ui.on_ammo(*struct.unpack(">HHB", ammo))
            last_rx = time.ticks_ms()

        now = time.ticks_ms()
        ui.set_link(time.ticks_diff(now, last_rx) < config.LINK_TIMEOUT_MS)
        ui.step(now)
        time.sleep_ms(config.FRAME_MS)


run()
