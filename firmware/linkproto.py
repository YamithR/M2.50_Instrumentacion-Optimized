# linkproto.py — Enlace ESP-NOW S3 ↔ C3 y espejo de la pantalla hacia la app.
# ESTE ARCHIVO ES IDÉNTICO en firmware/ y firmware_c3/ (lo verifica
# tests/test_link.py). Si cambia, se copia a ambos y se reflashean los dos.
#
#   S3 → C3  0xC5  munición        8 B  (seq, máx, actuales, flags, CRC-8)
#   S3 → C3  0xCA  calibración    15 B  (calibration.pack_c3_state)
#   C3 → S3  0xC3  estado visible 35 B  (lo que el C3 tiene en pantalla)
#   S3 → PC  0xAD  espejo         40 B  (estado del C3 + antigüedad), por USB
#
# Todos los campos multibyte van en big-endian.

import struct

VERSION = 1

AMMO_MAGIC = 0xC5
AMMO_FMT = ">BBHHB"
AMMO_SIZE = 8

CAL_MAGIC = 0xCA
CAL_SIZE = 15

ST_MAGIC = 0xC3
ST_FMT = ">BBBBBBBHHHHHH15s"
ST_SIZE = 35

MIRROR_MAGIC = 0xAD
MIRROR_SIZE = 40

# Bits de `bits` en el estado del C3
B_HAVE_DATA = 0x01
B_LINK_OK = 0x02
B_RELOADING = 0x04
B_HAS_CAL = 0x08

# Bits de `flags` en el espejo
M_ALIVE = 0x01          # el C3 reportó hace poco
M_SEEN = 0x02           # el C3 ha reportado alguna vez desde el arranque

BROADCAST = b"\xff\xff\xff\xff\xff\xff"


def _crc_byte(v):
    for _ in range(8):
        v = ((v << 1) ^ 0x07) & 0xFF if v & 0x80 else (v << 1) & 0xFF
    return v


_CRC_TABLE = bytes(_crc_byte(i) for i in range(256))


def crc8(data):
    """CRC-8 poli 0x07, init 0x00 (el mismo de los paquetes de calibración)."""
    crc = 0
    for b in data:
        crc = _CRC_TABLE[crc ^ b]
    return crc


def _seal(body):
    return body + bytes((crc8(body),))


def _open(buf, size, magic):
    if len(buf) != size or buf[0] != magic:
        return None
    body = bytes(buf[:size - 1])
    if crc8(body) != buf[size - 1]:
        return None
    return body


# ── Munición ────────────────────────────────────────────────────────────
def pack_ammo(seq, maximum, current, flags):
    return _seal(struct.pack(AMMO_FMT, AMMO_MAGIC, seq & 0xFF,
                             maximum & 0xFFFF, current & 0xFFFF, flags & 0xFF))


def unpack_ammo(buf):
    """(máx, actuales, flags) o None."""
    body = _open(buf, AMMO_SIZE, AMMO_MAGIC)
    if body is None:
        return None
    f = struct.unpack(AMMO_FMT, body)
    return f[2], f[3], f[4]


# ── Estado visible del C3 ───────────────────────────────────────────────
def _u16(v):
    return 0 if v < 0 else (0xFFFF if v > 0xFFFF else int(v))


def pack_status(seq, scr, style, bits, cal_flags, cur, mx, fire_ms,
                reload_ms, rpm, shots, cal_raw):
    return _seal(struct.pack(
        ST_FMT, ST_MAGIC, VERSION, seq & 0xFF, scr, style, bits, cal_flags,
        _u16(cur), _u16(mx), _u16(fire_ms), _u16(reload_ms), _u16(rpm),
        shots & 0xFFFF, cal_raw if cal_raw else bytes(CAL_SIZE)))


def valid_status(buf):
    return (_open(buf, ST_SIZE, ST_MAGIC) is not None
            and buf[1] == VERSION)


# ── Espejo hacia la app (USB) ───────────────────────────────────────────
def pack_mirror(flags, age_ms, status):
    head = struct.pack(">BBH", MIRROR_MAGIC, flags, _u16(age_ms))
    return _seal(head + (status if status else bytes(ST_SIZE)))
