# transport.py — Capa de transporte: USB UART / Bluetooth LE / ninguno.
# El host es la app (M2.50 DAQ). El protocolo es binario e idéntico en ambos
# canales:
#   device → host : frames 0xAA (14 B), 0xAC (22 B), 0xAD (40 B)
#   host → device : comandos de 3 bytes (0xBB cmd arg) y handshake AA55
#
# Modos: "none" | "usb" | "ble". El primer canal que completa el handshake
# gana. Un handshake por USB tiene prioridad: si llega con BLE activo, el
# BLE se corta y deja de anunciarse hasta que la app suelte el USB.

import sys
import time
import select
import micropython
import config
import ble_link

MODE_NONE = "none"
MODE_USB  = "usb"
MODE_BLE  = "ble"

_mode      = MODE_NONE
_poll      = None
_stdin_buf = b""
_ble_buf   = b""
_rx_cmds   = []          # comandos parseados pendientes
_usb_rx_ms = 0           # último byte recibido por USB
_usb_binary = False      # Ctrl-C desactivado por una sesión USB sin despedida


# ═══════════════════════════════════════════════════════════════════════════
# USB UART (consola USB-CDC del ESP32-S3, en paralelo con HID)
# ═══════════════════════════════════════════════════════════════════════════
def init_usb():
    """Prepara la escucha de handshake por USB UART (stdin binario)."""
    global _poll
    _poll = select.poll()
    _poll.register(sys.stdin, select.POLLIN)


def _usb_read_available():
    """Lee lo disponible en stdin sin bloquear (acotado por ciclo)."""
    global _usb_rx_ms
    data = bytearray()
    while _poll and len(data) < 256 and _poll.poll(0):
        ch = sys.stdin.buffer.read(1)
        if not ch:
            break
        data += ch
    if data:
        _usb_rx_ms = time.ticks_ms()
    return bytes(data)


def _usb_idle():
    """La app USB calla: cable suelto sin despedida, o una app antigua sin
    latido. Entonces el BLE vuelve a anunciarse y puede tomar el relevo."""
    return time.ticks_diff(time.ticks_ms(), _usb_rx_ms) > config.USB_IDLE_MS


def _take_usb_handshake():
    """Si hay un 0xAA 0x55 pendiente por USB, responde y activa el modo USB.
    Vale en cualquier momento (arranque, autónomo, BLE o ya conectado), así la
    app puede conectar o reconectar sin reiniciar la placa."""
    global _stdin_buf, _mode, _usb_binary
    idx = _stdin_buf.find(config.HANDSHAKE)
    if idx < 0:
        return False
    _stdin_buf = _stdin_buf[idx + len(config.HANDSHAKE):]
    # Con el protocolo binario activo, un byte 0x03 (cmd ENC_H o un CPR)
    # no debe interpretarse como Ctrl-C y detener el firmware.
    micropython.kbd_intr(-1)
    _usb_binary = True
    sys.stdout.buffer.write(config.HANDSHAKE_ACK)
    if _mode == MODE_BLE:
        _leave_ble()
    ble_link.advertise(False)
    _mode = MODE_USB
    return True


def _take_ble_handshake():
    """Handshake recibido por BLE. Con la app USB activa se ignora."""
    global _ble_buf, _mode
    idx = _ble_buf.find(config.HANDSHAKE)
    if idx < 0:
        return False
    _ble_buf = _ble_buf[idx + len(config.HANDSHAKE):]
    if _mode == MODE_USB:
        if not _usb_idle():
            return False
        # Ctrl-C sigue desactivado: la app USB podría seguir ahí (solo
        # callada) y un byte 0x03 de un comando detendría el firmware.
    ble_link.send(config.HANDSHAKE_ACK)
    ble_link.flush()
    _mode = MODE_BLE
    return True


def _leave_ble():
    global _ble_buf
    ble_link.drop()
    _ble_buf = b""


def _trim(buf):
    # Evitar crecimiento sin límite mientras se espera un handshake
    return buf[-2:] if len(buf) > 64 else buf


def check_handshake():
    """Escucha el handshake por USB y BLE mientras no hay host."""
    global _stdin_buf, _ble_buf
    _stdin_buf += _usb_read_available()
    if _take_usb_handshake():
        return True
    _stdin_buf = _trim(_stdin_buf)
    _ble_buf += ble_link.read_available()
    if _take_ble_handshake():
        return True
    _ble_buf = _trim(_ble_buf)
    return False


# Nombre anterior, por compatibilidad
usb_check_handshake = check_handshake


def disconnect():
    """La app cerró la conexión: volver a autónomo y restaurar Ctrl-C."""
    global _mode, _stdin_buf, _usb_binary
    was = _mode
    if _mode == MODE_BLE:
        _leave_ble()
    _mode = MODE_NONE
    _stdin_buf = b""
    # Ctrl-C solo vuelve cuando se despide la app USB; si la sesión BLE
    # sucedió a un USB callado, ese USB puede seguir enviando binario.
    if was == MODE_USB or not _usb_binary:
        _usb_binary = False
        micropython.kbd_intr(3)
    ble_link.advertise(True)


def link_lost():
    """True si el enlace BLE activo se cortó (la app no envió despedida).
    main.py lo trata igual que HOST_BYE."""
    dropped = ble_link.take_dropped()
    return dropped and _mode == MODE_BLE


# ═══════════════════════════════════════════════════════════════════════════
# API común
# ═══════════════════════════════════════════════════════════════════════════
def mode():
    return _mode


def send(frame):
    """Envía un frame binario por el canal activo. Silencioso si no hay canal."""
    if _mode == MODE_USB:
        try:
            sys.stdout.buffer.write(frame)
        except Exception:
            pass
    elif _mode == MODE_BLE:
        ble_link.send(frame)


def flush():
    """Fin de ciclo: el BLE agrupa los frames del ciclo en pocas notificaciones."""
    if _mode == MODE_BLE:
        ble_link.flush()


def _parse_cmds(buf):
    """Extrae comandos de 3 bytes (0xBB cmd arg) del buffer. Retorna resto."""
    while True:
        idx = buf.find(bytes([config.CMD_MAGIC]))
        if idx < 0:
            # Conservar un posible primer byte de handshake partido
            return b"\xaa" if buf.endswith(b"\xaa") else b""
        buf = buf[idx:]
        if len(buf) < 3:
            return buf
        _rx_cmds.append((buf[1], buf[2]))
        buf = buf[3:]


def poll_commands():
    """Retorna lista de (cmd, arg) recibidos desde el host y vacía la cola."""
    global _stdin_buf, _ble_buf, _rx_cmds
    if _mode == MODE_USB:
        _stdin_buf += _usb_read_available()
        _take_usb_handshake()                 # reconexión de la app
        _stdin_buf = _parse_cmds(_stdin_buf)
        if _usb_idle():
            # Cable suelto sin despedida: el BLE vuelve a estar disponible
            ble_link.advertise(True)
            _ble_buf = _trim(_ble_buf + ble_link.read_available())
            _take_ble_handshake()
        else:
            ble_link.advertise(False)
    elif _mode == MODE_BLE:
        # El USB sigue escuchándose: conectar el cable con la app gana
        _stdin_buf = _trim(_stdin_buf + _usb_read_available())
        if not _take_usb_handshake():
            _ble_buf += ble_link.read_available()
            _take_ble_handshake()             # reconexión de la app
            _ble_buf = _parse_cmds(_ble_buf)
        else:
            _stdin_buf = _parse_cmds(_stdin_buf)
    cmds, _rx_cmds = _rx_cmds, []
    return cmds
