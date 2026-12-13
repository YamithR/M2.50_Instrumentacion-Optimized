# calproto.py — Subconjunto del protocolo de calibración para el ESP32-C3.
# Solo recepción (la pantalla no es táctil). Debe mantenerse compatible con
# firmware/calibration.py: lo verifica tests/test_calibration.py.

import struct

# Estados y errores (idénticos a calibration.py)
ST_IDLE = 0
ST_CAPTURE = 1
ST_OK = 2
ST_ERR = 3
ERR_UNSTABLE = 5
ERR_TEXT = ("OK", "RECORRIDO CORTO", "ESQUINAS MAL", "SINGULAR",
            "SIN CALIBRAR", "ARMA EN MOVIMIENTO")

C3_CAL_MAGIC = 0xCA
C3_CAL_SIZE = 15

F_STABLE = 0x01
F_TAN = 0x02
F_CALIBRATED = 0x04
F_ACTIVE = 0x08
F_MONITOR = 0x10        # PROBAR: el S3 pide mostrar el cursor (igual que calibration.F_MONITOR)
F_CIL = 0x20            # paquete 0xCA (igual que calibration.F_CIL)

ESP_STYLE_SHIFT = 5     # bits 5–6 de los flags de munición (igual que calibration)


def style_from_flags(flags):
    """Estilo de munición (0..2) de los flags ESPNow; 3 se trata como 0."""
    s = (flags >> ESP_STYLE_SHIFT) & 0x03
    return s if s < 3 else 0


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

def _crc_byte(v):
    crc = v
    for _ in range(8):
        crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


# Tabla CRC-8 (poli 0x07) precalculada: 1 búsqueda por byte en vez de 8 bucles.
_CRC_TABLE = tuple(_crc_byte(i) for i in range(256))


def crc8(data):
    crc = 0
    for b in data:
        crc = _CRC_TABLE[crc ^ b]
    return crc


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
