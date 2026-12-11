# calproto.py — Subconjunto del protocolo de calibración para el ESP32-C3.
# Debe mantenerse compatible con firmware/calibration.py (lo verifica
# tests/test_calibration.py). Solo lo necesario para ahorrar RAM en el C3.

import struct

# Estados y errores (idénticos a calibration.py)
ST_IDLE = 0
ST_CAPTURE = 1
ST_OK = 2
ST_ERR = 3
ERR_UNSTABLE = 5
ERR_TEXT = ("OK", "RECORRIDO CORTO", "ESQUINAS MAL", "SINGULAR",
            "SIN CALIBRAR", "ARMA EN MOVIMIENTO")

ACT_START_5 = 1
ACT_START_3 = 2
ACT_START_CENTER = 3
ACT_CONFIRM = 4
ACT_BACK = 5
ACT_CANCEL = 6
ACT_MONITOR_ON = 7
ACT_MONITOR_OFF = 8

CMD_CAL_ACTION = 0x05
CMD_CAL_MODEL = 0x06

C3_CAL_MAGIC = 0xCA
C3_CMD_MAGIC = 0xCB
C3_CAL_SIZE = 15

F_STABLE = 0x01
F_TAN = 0x02
F_CALIBRATED = 0x04
F_ACTIVE = 0x08
F_CIL = 0x20            # paquete 0xCA (igual que calibration.F_CIL)

MODEL_LIN = 0
MODEL_TAN = 1
MODEL_CIL = 2
MODEL_NAMES = ("LIN", "TAN", "CIL")

EDGE_FRAC = 0.96
TARGETS = {
    5: ((0, 0), (-1, -1), (1, -1), (1, 1), (-1, 1)),
    3: ((0, 0), (-1, -1), (1, 1)),
    1: ((0, 0),),
}
TARGET_NAMES = {
    5: ("CENTRO", "SUP-IZQ", "SUP-DER", "INF-DER", "INF-IZQ"),
    3: ("CENTRO", "SUP-IZQ", "INF-DER"),
    1: ("CENTRO",),
}


def crc8(data):
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 0x80:
                crc = ((crc << 1) ^ 0x07) & 0xFF
            else:
                crc = (crc << 1) & 0xFF
    return crc


def pack_cmd(cmd, arg):
    b = bytearray((C3_CMD_MAGIC, cmd & 0xFF, arg & 0xFF, 0))
    b[3] = crc8(b[:3])
    return bytes(b)


def unpack_state(buf):
    """Paquete 0xCA (15 B) → dict, o None si no es válido."""
    if len(buf) != C3_CAL_SIZE or buf[0] != C3_CAL_MAGIC:
        return None
    if crc8(buf[:14]) != buf[14]:
        return None
    _, st, ns, fl, h, v, uq, wq, err, res, _c = struct.unpack(
        ">BBBBhhhhBBB", bytes(buf))
    return {"state": st, "n": ns >> 4, "step": ns & 0x0F, "flags": fl,
            "enc_h": h, "enc_v": v, "u": uq / 10000.0, "w": wq / 10000.0,
            "error": err, "residual": res / 10.0}
