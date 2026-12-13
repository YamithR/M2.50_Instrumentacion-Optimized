# espnow_tx.py — Enlace ESP-NOW del S3 con la pantalla C3.
#
# TX  munición 0xC5 (8 B): al cambiar y como keep-alive cada 500 ms.
#     flags bit0 = recarga efectiva reciente (1 s) → animación del C3
#           bits 1–4 = calibración (activa, calibrado, TAN, CIL)
#           bits 5–6 = estilo de munición (lo fija la app)
# TX  calibración 0xCA (15 B) vía send_raw.
# RX  estado visible del C3 0xC3 (35 B) → se reenvía a la app como espejo 0xAD.
#
# Emparejamiento automático: se empieza en broadcast (sin confirmación de
# entrega) y, en cuanto el C3 reporta, se pasa a unicast hacia su MAC: el
# hardware confirma y retransmite cada paquete. Si el C3 calla, se vuelve a
# broadcast. Con config.ESPNOW_PEER_MAC fija no se aprende nada.

import time
import config
import linkproto as lp

_esp        = None
_peer       = None          # destino actual
_last_sent  = None
_last_ms    = 0
_seq        = 0
_MIN_GAP_MS = 1000 // config.ESPNOW_HZ

_status     = None          # último 0xC3 válido (bytes)
_status_ms  = 0
_status_new = False
_mirror_ms  = 0


def init():
    """Activa la interfaz STA (sin conectar a WiFi) y registra el peer."""
    global _esp, _peer, _status_ms, _mirror_ms
    try:
        import network
        import espnow
        sta = network.WLAN(network.STA_IF)
        sta.active(True)
        try:
            sta.disconnect()
        except Exception:
            pass
        # Mismo canal en ambos extremos y sin ahorro de energía: con el
        # modem-sleep activo se pierden paquetes de forma intermitente.
        try:
            sta.config(channel=config.ESPNOW_CHANNEL)
        except Exception as e:
            print("[espnow] canal:", e)
        try:
            sta.config(pm=sta.PM_NONE)
        except Exception as e:
            print("[espnow] pm:", e)
        _esp = espnow.ESPNow()
        try:
            _esp.config(rxbuf=1052)
        except Exception:
            pass
        _esp.active(True)
        _peer = config.ESPNOW_PEER_MAC
        _esp.add_peer(_peer)
        _status_ms = _mirror_ms = time.ticks_ms()
        print("[espnow] activo hacia", _peer.hex())
        return True
    except Exception as e:
        print("[espnow] No disponible:", e)
        _esp = None
        return False


def _send(payload):
    try:
        _esp.send(_peer, payload, False)
        return True
    except Exception:
        return False


def _set_peer(mac):
    global _peer, _last_sent
    if mac == _peer:
        return
    try:
        if _peer != lp.BROADCAST:
            _esp.del_peer(_peer)
    except Exception:
        pass
    try:
        _esp.add_peer(mac)
    except Exception:
        pass                    # ya registrado
    _peer = mac
    _last_sent = None           # reenviar el estado al nuevo destino


def poll(now):
    """Drena la recepción sin bloquear y aprende la MAC del C3."""
    global _status, _status_ms, _status_new
    if _esp is None:
        return
    fixed = config.ESPNOW_PEER_MAC != lp.BROADCAST
    for _ in range(8):
        try:
            host, msg = _esp.recv(0)
        except Exception:
            break
        if msg is None:
            break
        host = bytes(host)
        if fixed and host != config.ESPNOW_PEER_MAC:
            continue
        if not lp.valid_status(msg):
            continue
        _status = bytes(msg)
        _status_ms = now
        _status_new = True
        if not fixed:
            _set_peer(host)
    if (not fixed and _peer != lp.BROADCAST
            and time.ticks_diff(now, _status_ms) > config.C3_TIMEOUT_MS):
        _set_peer(lp.BROADCAST)


def update(magazine_max, rounds_fired, reload_active=False, extra_flags=0):
    """Envía (máx, actuales, flags) si cambió o como keep-alive.
    extra_flags: bits 1–6 (cal_ctrl.espnow_flags). Bit 0 lo pone
    reload_active."""
    global _last_sent, _last_ms, _seq
    if _esp is None:
        return

    remaining = max(0, magazine_max - rounds_fired)
    now = time.ticks_ms()
    flags = (1 if reload_active else 0) | (extra_flags & 0x7E)
    state = (magazine_max, remaining, flags)

    elapsed = time.ticks_diff(now, _last_ms)
    if state == _last_sent:
        if elapsed < config.ESPNOW_KEEPALIVE_MS:
            return
    elif _last_sent is not None and elapsed < _MIN_GAP_MS:
        return

    _seq = (_seq + 1) & 0xFF
    if _send(lp.pack_ammo(_seq, magazine_max, remaining, flags)):
        _last_sent = state
        _last_ms = now


def send_raw(payload):
    """Envía un paquete ya armado (estado de calibración 0xCA)."""
    if _esp is not None:
        _send(payload)


def mirror_packet(now):
    """Espejo 0xAD para la app: inmediato con cada estado nuevo del C3 y
    cada 500 ms aunque calle (para que la app sepa que no responde)."""
    global _status_new, _mirror_ms
    if not _status_new and time.ticks_diff(now, _mirror_ms) < 500:
        return None
    _status_new = False
    _mirror_ms = now
    age = time.ticks_diff(now, _status_ms)
    flags = 0
    if _status is not None:
        flags = lp.M_SEEN
        if age <= config.C3_TIMEOUT_MS:
            flags |= lp.M_ALIVE
    return lp.pack_mirror(flags, age, _status)
