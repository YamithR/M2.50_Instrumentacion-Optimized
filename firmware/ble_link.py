# ble_link.py — Enlace Bluetooth LE del S3 con la app (alternativa al USB).
#
# Servicio "UART por BLE" (Nordic UART Service): transporta EXACTAMENTE los
# mismos bytes que el USB — frames 0xAA/0xAC/0xAD hacia la app y comandos
# 0xBB cmd arg + handshake AA55 hacia el S3. transport.py decide qué canal
# está activo; este módulo solo mueve bytes.
#
# Seguridad: emparejamiento con PIN fijo (config.BLE_PIN, "passkey entry",
# LE Secure Connections). RX exige escritura autenticada y, además, no se
# entrega ni se emite nada hasta que el enlace está cifrado y autenticado.
# Las claves del emparejamiento se guardan en config.BLE_KEYS_FILE para no
# tener que repetir el PIN tras cada reinicio.
#
# Si el firmware de MicroPython no trae bluetooth o falla al iniciar, el
# módulo queda inactivo y el resto (USB, HID, ESP-NOW) sigue igual.

import time
import micropython
import config

_IRQ_CENTRAL_CONNECT    = 1
_IRQ_CENTRAL_DISCONNECT = 2
_IRQ_GATTS_WRITE        = 3
_IRQ_MTU_EXCHANGED      = 21
_IRQ_ENCRYPTION_UPDATE  = 28
_IRQ_GET_SECRET         = 29
_IRQ_SET_SECRET         = 30
_IRQ_PASSKEY_ACTION     = 31

_PASSKEY_ACTION_INPUT   = 2
_PASSKEY_ACTION_DISP    = 3
_PASSKEY_ACTION_NUMCMP  = 4

_IO_DISPLAY_ONLY        = 0

_FLAG_WRITE_NO_RESPONSE = 0x0004
_FLAG_WRITE             = 0x0008
_FLAG_NOTIFY            = 0x0010
_FLAG_WRITE_AUTHENTICATED = 0x2000

_ADV_INTERVAL_US        = 100_000
_RX_MAX                 = 512       # bytes pendientes de leer como máximo
_AUTH_TIMEOUT_MS        = 15_000    # conexión sin emparejar → se corta
_READV_MS               = 5_000     # relanzar el anuncio sin conexión

_ble     = None
_tx      = None
_rx      = None
_conn    = None                     # handle de la conexión actual
_conn_ms = 0                        # instante de la conexión
_readv_ms = 0                       # último relanzamiento del anuncio
_secure  = False                    # cifrado + autenticado (PIN correcto)
_mtu     = 23
_rx_buf  = bytearray()
_tx_buf  = bytearray()
_adv     = False                    # se quiere anunciar
_dropped = False                    # hubo desconexión desde la última consulta
_secrets = {}
_dirty   = False


def _uuid(short):
    import bluetooth
    return bluetooth.UUID("6E40%04X-B5A3-F393-E0A9-E50E24DCCA9E" % short)


def _adv_payload(name, uuid_bytes):
    # Flags (LE general discoverable, sin BR/EDR) + UUID de 128 bits + nombre
    p = bytearray(b"\x02\x01\x06")
    p += bytes((len(uuid_bytes) + 1, 0x07)) + uuid_bytes
    n = name.encode()
    p += bytes((len(n) + 1, 0x09)) + n
    return bytes(p)


def _load_secrets():
    global _secrets
    try:
        import json
        import binascii
        with open(config.BLE_KEYS_FILE) as f:
            for t, k, v in json.load(f):
                _secrets[(t, binascii.a2b_base64(k))] = binascii.a2b_base64(v)
    except Exception:
        _secrets = {}


def _save_secrets(_=None):
    global _dirty
    _dirty = False
    try:
        import json
        import binascii
        with open(config.BLE_KEYS_FILE, "w") as f:
            json.dump([[t, binascii.b2a_base64(k).strip(), binascii.b2a_base64(v).strip()]
                       for (t, k), v in _secrets.items()], f)
    except Exception as e:
        print("[ble] claves:", e)


def _irq(event, data):
    global _conn, _conn_ms, _secure, _mtu, _dropped, _dirty
    if event == _IRQ_CENTRAL_CONNECT:
        if _conn is not None:
            # Solo una app a la vez (un relanzamiento del anuncio pudo
            # coincidir con una conexión): la segunda se rechaza.
            try:
                _ble.gap_disconnect(data[0])
            except Exception:
                pass
            return
        _conn = data[0]
        _conn_ms = time.ticks_ms()
        _secure = False
        _mtu = 23
        _rx_buf[:] = b""
        _tx_buf[:] = b""
    elif event == _IRQ_CENTRAL_DISCONNECT:
        if data[0] == _conn:
            _conn = None
            _secure = False
            _rx_buf[:] = b""
            _tx_buf[:] = b""
            _dropped = True
            if _adv:
                _advertise(True)
    elif event == _IRQ_ENCRYPTION_UPDATE:
        conn, encrypted, authenticated, bonded, key_size = data
        if conn == _conn:
            _secure = bool(encrypted and authenticated)
            if encrypted and not authenticated:
                # Cifrado sin PIN ("just works"): no es un equipo emparejado
                try:
                    _ble.gap_disconnect(conn)
                except Exception:
                    pass
    elif event == _IRQ_GATTS_WRITE:
        conn, handle = data[0], data[1]
        if conn == _conn and handle == _rx and _secure:
            chunk = _ble.gatts_read(_rx)
            if len(_rx_buf) + len(chunk) <= _RX_MAX:
                _rx_buf.extend(chunk)
    elif event == _IRQ_MTU_EXCHANGED:
        if data[0] == _conn:
            _mtu = data[1]
    elif event == _IRQ_PASSKEY_ACTION:
        conn, action, _num = data
        if action in (_PASSKEY_ACTION_DISP, _PASSKEY_ACTION_INPUT):
            _ble.gap_passkey(conn, action, config.BLE_PIN)
        elif action == _PASSKEY_ACTION_NUMCMP:
            _ble.gap_passkey(conn, action, 0)       # sin pantalla: rechazar
    elif event == _IRQ_GET_SECRET:
        sec_type, index, key = data
        if key is None:
            i = 0
            for (t, _k), v in _secrets.items():
                if t == sec_type:
                    if i == index:
                        return v
                    i += 1
            return None
        return _secrets.get((sec_type, bytes(key)), None)
    elif event == _IRQ_SET_SECRET:
        sec_type, key, value = data
        key = (sec_type, bytes(key))
        if value is None:
            _secrets.pop(key, None)
        else:
            _secrets[key] = bytes(value)
        if not _dirty:
            _dirty = True
            try:
                micropython.schedule(_save_secrets, None)
            except RuntimeError:
                pass                                # cola llena: se guarda en el próximo cambio
        return True


_adv_err = None                     # último fallo al (re)anunciar (diagnóstico)


def _advertise(on):
    global _adv_err
    if _ble is None:
        return True
    try:
        if on:
            _ble.gap_advertise(_ADV_INTERVAL_US, adv_data=_ADV)
        else:
            _ble.gap_advertise(None)
        return True
    except Exception as e:
        _adv_err = repr(e)
        return False


_ADV = None


def init():
    """Activa BLE y empieza a anunciarse. Devuelve False si no está disponible."""
    global _ble, _tx, _rx, _ADV, _adv
    if not getattr(config, "BLE_ENABLED", True):
        return False
    try:
        import bluetooth
        _load_secrets()
        _ble = bluetooth.BLE()
        _ble.active(True)
        _ble.config(gap_name=config.BLE_NAME, mtu=247,
                    bond=True, mitm=True, le_secure=True, io=_IO_DISPLAY_ONLY)
        _ble.irq(_irq)
        svc = (_uuid(0x0001), (
            (_uuid(0x0003), _FLAG_NOTIFY),                                   # TX
            (_uuid(0x0002), _FLAG_WRITE | _FLAG_WRITE_NO_RESPONSE
                            | _FLAG_WRITE_AUTHENTICATED),                    # RX
        ))
        ((_tx, _rx),) = _ble.gatts_register_services((svc,))
        _ble.gatts_set_buffer(_rx, 256, True)
        _ADV = _adv_payload(config.BLE_NAME, bytes(_uuid(0x0001)))
        _adv = True
        _advertise(True)
        print("[ble] anunciando como", config.BLE_NAME)
        return True
    except Exception as e:
        print("[ble] No disponible:", e)
        _ble = None
        return False


def available():
    return _ble is not None


def connected():
    """Hay una app emparejada (cifrado y autenticado) al otro lado."""
    return _conn is not None and _secure


def tick(now):
    """Cada ciclo.
    · Un equipo que conecta y no se empareja con el PIN no puede quedarse con
      la única conexión (el S3 deja de anunciarse mientras dura).
    · Sin nadie conectado, el anuncio se relanza cada pocos segundos: tras un
      corte brusco (app cerrada a la fuerza) se vio una vez al S3 invisible."""
    global _readv_ms
    if _ble is None:
        return
    if _conn is not None:
        if not _secure and time.ticks_diff(now, _conn_ms) > _AUTH_TIMEOUT_MS:
            try:
                _ble.gap_disconnect(_conn)
            except Exception:
                pass
    elif _adv and time.ticks_diff(now, _readv_ms) > _READV_MS:
        _readv_ms = now
        _advertise(True)


def take_dropped():
    """True una vez tras cada desconexión BLE."""
    global _dropped
    d, _dropped = _dropped, False
    return d


def read_available():
    """Bytes recibidos desde la app desde la última llamada."""
    global _rx_buf
    if not _rx_buf:
        return b""
    # Intercambio de búfer: si la IRQ (planificador) entra entre la lectura y
    # la asignación, añade al objeto viejo, que es justo el que se devuelve.
    data, _rx_buf = _rx_buf, bytearray()
    return bytes(data)


def send(frame):
    """Acumula un frame; se emite en flush() (una tanda por ciclo)."""
    if connected() and len(_tx_buf) < 1024:
        _tx_buf.extend(frame)


def flush():
    """Envía lo acumulado en notificaciones de tamaño MTU-3."""
    if not _tx_buf:
        return
    if not connected():
        _tx_buf[:] = b""
        return
    step = max(20, _mtu - 3)
    data = bytes(_tx_buf)
    _tx_buf[:] = b""
    for i in range(0, len(data), step):
        try:
            _ble.gatts_notify(_conn, _tx, data[i:i + step])
        except Exception:
            break                                   # cola llena: se pierde la tanda


def advertise(on):
    """Anunciar o no (se apaga mientras la app usa el USB)."""
    global _adv
    if on == _adv:
        return                                      # se llama en cada ciclo
    _adv = on
    if _conn is None:
        _advertise(on)


def drop():
    """Cierra la conexión BLE actual (p. ej. porque la app conectó por USB)."""
    global _secure
    if _ble is not None and _conn is not None:
        _secure = False
        try:
            _ble.gap_disconnect(_conn)
        except Exception:
            pass
