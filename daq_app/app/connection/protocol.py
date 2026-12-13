# protocol.py — Parser de frames binarios (ESP32-S3 → host) y constructores
# de comandos de control (host → ESP32-S3).
#
# Frame de datos 0xAA (14 bytes, big-endian, checksum XOR):
#   Byte  0     : 0xAA  magic
#   Bytes 1–4   : uint32 timestamp_ms
#   Byte  5     : uint8  flags (bit0=S1, bit1=S2, bit2=S3, bit3=valve_blocked,
#                               bit4=valve activa, bit5=cal_active,
#                               bit6=modelo TAN, bit7=calibrado)
#   Bytes 6–7   : int16  enc_h (rango int16 completo, recortado)
#   Bytes 8–9   : int16  enc_v
#   Bytes 10–11 : uint16 rounds_fired
#   Byte  12    : uint8  magazine_max
#   Byte  13    : uint8  checksum (XOR bytes 0–12)
#
# Frame de calibración 0xAC (22 bytes, CRC-8): ver calibration.pack_host_state.
# El parser despacha por magic y valida checksum/CRC antes de aceptar.

import struct
from dataclasses import dataclass

from .. import calibration as cal

FRAME_MAGIC = 0xAA
FRAME_SIZE = 14
FRAME_CAL_MAGIC = cal.HOST_CAL_MAGIC
FRAME_CAL_SIZE = cal.HOST_CAL_SIZE
CMD_MAGIC = 0xBB
CMD_VALVE_PULSE = 0x01
CMD_SET_SENSORS = 0x02
CMD_ENC_H = 0x03
CMD_ENC_V = 0x04
CMD_CAL_ACTION = cal.CMD_CAL_ACTION
CMD_CAL_MODEL = cal.CMD_CAL_MODEL
CMD_C3_STYLE = 0x0B            # estilo de munición del C3 (firmware/config.py)
HANDSHAKE = b"\xAA\x55"
HANDSHAKE_ACK = b"\x55\xAA"

_STRUCT = struct.Struct(">BIBhhHB")


@dataclass
class Frame:
    ts_ms: int
    s1: bool
    s2: bool
    s3: bool
    valve_blocked: bool
    valve: bool
    enc_h: int
    enc_v: int
    rounds_fired: int
    magazine_max: int
    cal_active: bool = False
    cal_model_tan: bool = True
    calibrated: bool = False

    @property
    def rounds_left(self) -> int:
        return max(0, self.magazine_max - self.rounds_fired)


@dataclass
class CalState:
    """Estado del asistente de calibración (frame 0xAC)."""
    state: int = cal.ST_IDLE
    step: int = 0
    n: int = 0
    stable: bool = False
    model_tan: bool = True
    model_cil: bool = False
    calibrated: bool = False
    active: bool = False
    error: int = cal.ERR_NONE
    cpr_h: int = 2400
    cpr_v: int = 2400
    u: float = 0.0
    w: float = 0.0
    enc_h: int = 0
    enc_v: int = 0
    residual: float = 0.0

    @classmethod
    def from_dict(cls, d: dict) -> "CalState":
        fl = d["flags"]
        return cls(state=d["state"], step=d["step"], n=d["n"],
                   stable=bool(fl & cal.F_STABLE),
                   model_tan=bool(fl & cal.F_TAN),
                   model_cil=bool(fl & cal.F_CIL),
                   calibrated=bool(fl & cal.F_CALIBRATED),
                   active=bool(fl & cal.F_ACTIVE),
                   error=d["error"], cpr_h=d["cpr_h"], cpr_v=d["cpr_v"],
                   u=d["u"], w=d["w"], enc_h=d["enc_h"], enc_v=d["enc_v"],
                   residual=d["residual"])

    @classmethod
    def from_session(cls, sess: cal.CalSession, h: int, v: int,
                     stable: bool = False) -> "CalState":
        """Construye el estado empaquetando/desempaquetando igual que el
        firmware (lo usa el simulador para ser 1:1 con el hardware)."""
        return cls.from_dict(cal.unpack_host_state(
            cal.pack_host_state(sess, h, v, stable)))

    @property
    def model_code(self) -> int:
        """0 LIN · 1 TAN · 2 CIL (mismo código que el comando 0x06)."""
        return cal.MODEL_CYLINDRICAL if self.model_cil else (
            cal.MODEL_TANGENTIAL if self.model_tan else cal.MODEL_LINEAR)

    @property
    def model_name(self) -> str:
        return cal.MODEL_NAMES[self.model_code]

    @property
    def target_name(self) -> str:
        names = cal.TARGET_NAMES.get(self.n, ())
        return names[self.step] if self.step < len(names) else ""


def checksum(data: bytes) -> int:
    chk = 0
    for b in data:
        chk ^= b
    return chk


def parse_frame(raw: bytes) -> Frame | None:
    """Parsea 14 bytes. Retorna None si magic o checksum son inválidos."""
    if len(raw) != FRAME_SIZE or raw[0] != FRAME_MAGIC:
        return None
    if checksum(raw[:13]) != raw[13]:
        return None
    _, ts_ms, flags, enc_h, enc_v, rounds, mag = _STRUCT.unpack(raw[:13])
    return Frame(
        ts_ms=ts_ms,
        s1=bool(flags & 0x01),
        s2=bool(flags & 0x02),
        s3=bool(flags & 0x04),
        valve_blocked=bool(flags & 0x08),
        valve=bool(flags & 0x10),
        enc_h=enc_h,
        enc_v=enc_v,
        rounds_fired=rounds,
        magazine_max=mag,
        cal_active=bool(flags & 0x20),
        cal_model_tan=bool(flags & 0x40),
        calibrated=bool(flags & 0x80),
    )


def parse_cal_frame(raw: bytes) -> CalState | None:
    d = cal.unpack_host_state(raw)
    return CalState.from_dict(d) if d else None


_PARSERS = {
    FRAME_MAGIC: (FRAME_SIZE, parse_frame),
    FRAME_CAL_MAGIC: (FRAME_CAL_SIZE, parse_cal_frame),
}


class FrameParser:
    """Acumula bytes de un stream y extrae frames válidos (0xAA y 0xAC).
    feed() retorna una lista mezclada de Frame y CalState."""

    def __init__(self):
        self._buf = bytearray()

    def feed(self, data: bytes) -> list:
        self._buf.extend(data)
        out = []
        buf = self._buf
        while buf:
            entry = _PARSERS.get(buf[0])
            if entry is None:
                # Saltar hasta el siguiente magic conocido
                nxt = [i for i in (buf.find(FRAME_MAGIC), buf.find(FRAME_CAL_MAGIC))
                       if i > 0]
                if not nxt:
                    buf.clear()
                    break
                del buf[:min(nxt)]
                continue
            size, parse = entry
            if len(buf) < size:
                break
            item = parse(bytes(buf[:size]))
            if item is None:
                del buf[0]              # magic falso → re-sincronizar
                continue
            del buf[:size]
            out.append(item)
        return out


def build_valve_pulse(duration_ms: int) -> bytes:
    """Comando 0xBB 0x01 <decenas de ms> — pulso manual de válvula."""
    tens = max(1, min(50, round(duration_ms / 10)))
    return bytes([CMD_MAGIC, CMD_VALVE_PULSE, tens])


def build_sensor_override(s1: bool, s2: bool, s3: bool, enable: bool) -> bytes:
    """Comando 0xBB 0x02 <arg> — ControlLink: fuerza sensores físicos.
    arg: bit0=S1, bit1=S2, bit2=S3, bit3=override habilitado."""
    arg = ((1 if s1 else 0) | (2 if s2 else 0) | (4 if s3 else 0)
           | (8 if enable else 0))
    return bytes([CMD_MAGIC, CMD_SET_SENSORS, arg])


def build_encoder_delta(axis: str, delta: int) -> bytes:
    """Comando 0xBB 0x03/0x04 <arg> — ControlLink: inyecta delta (-128..127)
    al contador real del encoder H o V. arg = delta + 128 (sin signo)."""
    cmd = CMD_ENC_H if axis == "h" else CMD_ENC_V
    delta = max(-128, min(127, delta))
    return bytes([CMD_MAGIC, cmd, delta + 128])


def build_cal_action(act: int) -> bytes:
    """Comando 0xBB 0x05 <ACT_*> — asistente de calibración."""
    return bytes([CMD_MAGIC, CMD_CAL_ACTION, act & 0xFF])


def build_cal_model(model: int) -> bytes:
    """Comando 0xBB 0x06 <0 LIN | 1 TAN | 2 CIL>."""
    return bytes([CMD_MAGIC, CMD_CAL_MODEL, int(model) & 0xFF])


def build_c3_style(style: int) -> bytes:
    """Comando 0xBB 0x0B <0..2>: estilo de munición del C3 (el S3 lo reenvía)."""
    return bytes([CMD_MAGIC, CMD_C3_STYLE, int(style) % 3])


def build_cal_cpr(axis: str, cpr: int) -> bytes:
    """Dos comandos (HI y LO): el CPR no cabe en el arg de 1 byte.
    El firmware aplica el valor al recibir el byte LO."""
    cpr = max(1, min(65535, int(cpr)))
    hi, lo = ((cal.CMD_CAL_CPR_H_HI, cal.CMD_CAL_CPR_H_LO) if axis == "h"
              else (cal.CMD_CAL_CPR_V_HI, cal.CMD_CAL_CPR_V_LO))
    return bytes([CMD_MAGIC, hi, cpr >> 8, CMD_MAGIC, lo, cpr & 0xFF])
