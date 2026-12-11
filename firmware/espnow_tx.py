# espnow_tx.py — Enlace ESPNow bidireccional con el ESP32-C3 (GC9A01 táctil).
# TX munición: struct.pack(">HHB", balas_max, balas_actuales, flags)  # 5 B
#   flags bit0 = recarga efectiva reciente (ventana de 1 s) → spinner del C3
#         bit1 = calibración activa · bit2 = calibrado · bit3 = modelo TAN
#         bit4 = modelo CIL
# TX calibración: paquete 0xCA de 15 B (calibration.pack_c3_state).
# RX comandos táctiles: paquete 0xCB de 4 B (calibration.unpack_c3_cmd).
# SIEMPRE activo desde el inicio; la munición se envía solo cuando cambia
# (con refresco periódico como keep-alive).

import struct
import time
import config
import calibration

_esp        = None
_last_sent  = (-1, -1)
_last_ms    = 0
_MIN_GAP_MS = 1000 // config.ESPNOW_HZ
_KEEPALIVE_MS = 2000
_BCAST = b"\xff\xff\xff\xff\xff\xff"


def init():
    """Activa la interfaz STA (sin conectar a WiFi) y registra el peer."""
    global _esp
    try:
        import network
        import espnow
        sta = network.WLAN(network.STA_IF)
        sta.active(True)
        try:
            sta.disconnect()
        except Exception:
            pass
        _esp = espnow.ESPNow()
        _esp.active(True)
        _esp.add_peer(config.ESPNOW_PEER_MAC)
        print("[espnow] TX activo hacia", config.ESPNOW_PEER_MAC.hex())
        return True
    except Exception as e:
        print("[espnow] No disponible:", e)
        _esp = None
        return False


def update(magazine_max, rounds_fired, reload_active=False, extra_flags=0):
    """Envía (balas_max, balas_actuales, flags) si cambió o como keep-alive.
    extra_flags: bits 1–4 de estado de calibración (cal_ctrl.espnow_flags)."""
    global _last_sent, _last_ms
    if _esp is None:
        return

    remaining = max(0, magazine_max - rounds_fired)
    now = time.ticks_ms()
    flags = (1 if reload_active else 0) | (extra_flags & 0x0E)
    state = (magazine_max, remaining, flags)

    if state == _last_sent and time.ticks_diff(now, _last_ms) < _KEEPALIVE_MS:
        return
    if state != _last_sent and time.ticks_diff(now, _last_ms) < _MIN_GAP_MS:
        return

    try:
        _esp.send(config.ESPNOW_PEER_MAC,
                 struct.pack(">HHB", magazine_max, remaining, flags), False)
        _last_sent = state
        _last_ms = now
    except Exception:
        pass


def send_raw(payload):
    """Envía un paquete ya armado (estado de calibración 0xCA)."""
    if _esp is None:
        return
    try:
        _esp.send(config.ESPNOW_PEER_MAC, payload, False)
    except Exception:
        pass


def poll_commands():
    """Comandos táctiles del C3 → lista de (cmd, arg). No bloquea.
    Si ESPNOW_PEER_MAC es una MAC concreta, solo se acepta ese emisor."""
    out = []
    if _esp is None:
        return out
    while True:
        try:
            host, msg = _esp.recv(0)
        except Exception:
            break
        if msg is None:
            break
        if (config.ESPNOW_PEER_MAC != _BCAST
                and host != config.ESPNOW_PEER_MAC):
            continue
        cmd = calibration.unpack_c3_cmd(msg)
        if cmd is not None:
            out.append(cmd)
    return out
