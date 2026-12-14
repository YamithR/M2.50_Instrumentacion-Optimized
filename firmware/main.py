# main.py — Orquestador: secuencia de arranque con LED RGB + loop principal.
#
# FASE 1 [0–10 s]  : AZUL parpadeo — escucha handshake USB (0xAA 0x55)
# FASE 2 [>10 s]   : VERDE fijo — autónomo (HID + ESPNow, sin host externo)
# Eventos: ROJO flash 100 ms (disparo S3) · NARANJA flash 300 ms (recarga S1)
# CIAN fijo: calibración activa (válvula y clic HID bloqueados).
# HID y ESPNow SIEMPRE activos, independientes del transporte.

import struct
import time
import config
import sensors
import transport
import espnow_tx
import ble_link
import hid_mouse
import hid_kbd
import cal_ctrl
from calibration import clamp16

# ───────────────────────────── LED RGB (WS2812) ────────────────────────────
_np = None


def _led_init():
    global _np
    try:
        from machine import Pin
        import neopixel
        _np = neopixel.NeoPixel(Pin(config.PIN_LED_RGB), 1)
    except Exception as e:
        print("[led] WS2812 no disponible:", e)


def _led(color):
    if _np is not None:
        _np[0] = color
        _np.write()


# ───────────────────────── Empaquetado de frames ───────────────────────────
_frame = bytearray(14)


def _pack_frame(d):
    flags = ((1 if d["s1"] else 0)
             | (2 if d["s2"] else 0)
             | (4 if d["s3"] else 0)
             | (8 if d["valve_blocked"] else 0)
             | (16 if d["valve"] else 0)
             | cal_ctrl.frame_flags())             # bits 5–7: calibración
    # Rango int16 completo (sin finales de carrera el arma puede arrancar
    # desplazada); el recorte evita OverflowError en struct.pack.
    eh = clamp16(d["enc_h"])
    ev = clamp16(d["enc_v"])
    struct.pack_into(">BIBhhHB", _frame, 0,
                     config.FRAME_MAGIC,
                     d["ts_ms"] & 0xFFFFFFFF,
                     flags, eh, ev,
                     d["rounds_fired"] & 0xFFFF,
                     d["magazine"] & 0xFF)
    chk = 0
    for i in range(13):
        chk ^= _frame[i]
    _frame[13] = chk
    return _frame


# ───────────────────────────── Programa principal ──────────────────────────
def run():
    _led_init()
    _led(config.LED_VIOLET)                 # 🟣 inicializando

    sensors.init()
    cal_ctrl.init()                         # calibration.json → modelo HID
    hid_mouse.init()                        # HID mouse + teclado (compuesto)
    hid_mouse.set_mapper(cal_ctrl.hid_xy)
    espnow_tx.init()                        # ESPNow: siempre activo
    ble_link.init()                         # Bluetooth LE: se anuncia sin app USB
    transport.init_usb()

    t0 = time.ticks_ms()
    base_color = None                       # color de fondo actual del LED
    flash_until = 0
    flash_color = None

    while True:
        loop_start = time.ticks_ms()
        elapsed_s = time.ticks_diff(loop_start, t0) / 1000
        blink_on = (loop_start // config.BLINK_MS) % 2 == 0

        # ── Comandos del host — ANTES de leer sensores para que un pulso
        # manual se contabilice, actúe y aparezca en el frame de este mismo
        # ciclo (mismo efecto que un disparo real) ──────────────────────
        enc_h, enc_v = sensors.get_encoders()
        for cmd, arg in transport.poll_commands():
            if cal_ctrl.handle(cmd, arg, enc_h, enc_v):
                pass                                    # 0x05–0x0A
            elif cmd == config.CMD_VALVE_PULSE:
                sensors.valve_pulse(arg * 10)           # decenas de ms
            elif cmd == config.CMD_SET_SENSORS:
                sensors.set_override(arg)               # ControlLink
            elif cmd == config.CMD_ENC_H:
                sensors.inject_encoder(0, arg - 128)     # ControlLink (int8)
            elif cmd == config.CMD_ENC_V:
                sensors.inject_encoder(1, arg - 128)     # ControlLink (int8)
            elif cmd == config.CMD_HOST_BYE:
                sensors.set_override(0)             # nada forzado sin app
                transport.disconnect()
        ble_link.tick(loop_start)                   # corta conexiones sin PIN
        if transport.link_lost():                   # BLE cortado sin despedida
            sensors.set_override(0)
            transport.disconnect()
        cal_on = cal_ctrl.active()
        sensors.set_cal_lock(cal_on)

        # ── Gestión de fases / transporte ──────────────────────────────
        # El handshake se atiende en cualquier fase: la app puede conectarse
        # aunque la placa lleve horas encendida.
        if transport.mode() == transport.MODE_NONE:
            transport.check_handshake()             # USB o Bluetooth
        if transport.mode() == transport.MODE_USB:
            base_color = config.LED_BLUE                    # 🔵 fijo
        elif transport.mode() == transport.MODE_BLE:
            base_color = config.LED_PURPLE                  # 🟣 Bluetooth
        elif elapsed_s < config.PHASE1_USB_S:
            # FASE 1: escucha USB
            base_color = config.LED_BLUE if blink_on else config.LED_OFF
        else:
            # FASE 2: autónomo
            base_color = config.LED_GREEN                   # 🟢 fijo

        # ── Sensores + HID (siempre activos) ───────────────────────────
        d = sensors.read()
        cal_ctrl.tick(d["enc_h"], d["enc_v"], d["s3"], loop_start)
        cal_on = cal_ctrl.active()
        manual_shot = sensors.consume_manual_shot()
        # Con el cargador agotado no debe generarse clic HID por S3 (la
        # válvula ya está bloqueada); solo se libera al recargar.
        s3_gated = d["s3"] and not d["valve_blocked"]
        hid_mouse.update(d["enc_h"], d["enc_v"], s3_gated,
                         extra_click=manual_shot, suppress_click=cal_on)

        # ── Eventos → flashes LED + tecla r ────────────────────────────
        if sensors.fire_event():
            flash_color = config.LED_RED                    # 🔴 100 ms
            flash_until = time.ticks_add(loop_start, config.FLASH_FIRE_MS)
        if sensors.reload_event():
            flash_color = config.LED_ORANGE                 # 🟠 300 ms
            flash_until = time.ticks_add(loop_start, config.FLASH_RELOAD_MS)
            hid_kbd.send_reload()

        # ── ESPNow ↔ ESP32-C3 (siempre activo) ─────────────────────────
        espnow_tx.poll(loop_start)
        espnow_tx.update(d["magazine"], d["rounds_fired"], sensors.reload_active(),
                         cal_ctrl.espnow_flags())
        pkt = cal_ctrl.c3_packet(d["enc_h"], d["enc_v"], loop_start)
        if pkt is not None:
            espnow_tx.send_raw(pkt)

        # ── Transmisión binaria hacia el host ───────────────────────────
        if transport.mode() != transport.MODE_NONE:
            transport.send(_pack_frame(d))
            pkt = cal_ctrl.host_packet(d["enc_h"], d["enc_v"], loop_start)
            if pkt is not None:
                transport.send(pkt)                     # 0xAC (22 B)
            pkt = espnow_tx.mirror_packet(loop_start)
            if pkt is not None:
                transport.send(pkt)                     # 0xAD (40 B)
            transport.flush()                           # BLE: una tanda por ciclo

        # ── LED: flash prioritario sobre color base ────────────────────
        if cal_on:
            base_color = config.LED_CYAN                    # 🩵 calibrando
        if flash_color and time.ticks_diff(flash_until, loop_start) > 0:
            _led(flash_color)
        else:
            flash_color = None
            _led(base_color)

        # ── Cadencia 50 Hz ─────────────────────────────────────────────
        busy = time.ticks_diff(time.ticks_ms(), loop_start)
        if busy < config.PERIOD_MS:
            time.sleep_ms(config.PERIOD_MS - busy)


run()
