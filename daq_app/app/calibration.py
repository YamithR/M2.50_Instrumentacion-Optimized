# calibration.py — Motor de calibración manual SIN finales de carrera.
#
# Python puro, compatible con MicroPython (ESP32-S3) y CPython (daq_app).
# daq_app/app/calibration.py es una COPIA EXACTA de este archivo (lo verifica
# tests/test_calibration.py): cualquier cambio se hace aquí y se copia.
#
# Modelo
#   · Coordenadas normalizadas de pantalla (u, w) ∈ [-1, +1]², w crece hacia
#     ABAJO (igual que el eje Y del HID absoluto [0, 32767]).
#   · Calibración de 5 puntos (Centro + 4 esquinas) → homografía por mínimos
#     cuadrados: absorbe desfase de origen, ganancias H/V, polaridad, asimetría
#     y el acoplamiento H↔V (roll del afuste o pantalla inclinada).
#   · Calibración rápida de 3 puntos (Centro, Sup-Izq, Inf-Der) → lineal por
#     tramos por eje. Los 3 puntos son colineales: no detecta el roll.
#   · Re-centrado de 1 punto → traslación rígida en cuentas (tras reiniciar el
#     S3 los encoders incrementales vuelven a [0, 0]).
#   · Rasgos: LIN = cuentas crudas; TAN = proyección central del cañón sobre un
#     plano (tanθH, tanθV/cosθH), con ángulos relativos al punto Centro.
#     Una homografía entre dos planos es exacta para la proyección central,
#     por eso TAN + 5 puntos no necesita conocer la distancia a la pantalla.
#     CIL = pared cilíndrica centrada en el arma: (θH, tanθV). El arco
#     horizontal es lineal en el ángulo; la vertical sigue la proyección.
#     Con 5 puntos la homografía degenera en afín (exacta para CIL).
#   · Elevación del Centro (TAN/CIL, 5 puntos): los encoders dan ángulos
#     RELATIVOS, pero la proyección depende de la elevación absoluta. Si el
#     arma no está a la altura del centro de la pantalla, esa elevación se
#     estima buscando la que mejor explica los 5 puntos (con 3 puntos se
#     supone 0: el arma nivelada al apuntar al Centro).
#
# Protocolo (mismos códigos por USB 0xBB cmd arg y por ESPNow 0xCB):
#   CMD_CAL_ACTION 0x05  arg = ACT_*
#   CMD_CAL_MODEL  0x06  arg = 0 LIN · 1 TAN · 2 CIL
#   CMD_CAL_CPR_H_HI/LO 0x07/0x08 · CMD_CAL_CPR_V_HI/LO 0x09/0x0A (uint16)

import math
import struct

# ── Modelos ──────────────────────────────────────────────────────────────
MODEL_LINEAR = 0
MODEL_TANGENTIAL = 1
MODEL_CYLINDRICAL = 2
MODEL_NAMES = ("LIN", "TAN", "CIL")

# ── Estados del asistente ────────────────────────────────────────────────
ST_IDLE = 0
ST_CAPTURE = 1
ST_OK = 2
ST_ERR = 3

# ── Códigos de resultado ─────────────────────────────────────────────────
ERR_NONE = 0
ERR_SPAN = 1          # semi-recorrido < MIN_HALF cuentas
ERR_ORDER = 2         # centro / esquinas incoherentes
ERR_SINGULAR = 3      # sistema mal condicionado
ERR_NO_CAL = 4        # re-centrado sin calibración previa
ERR_UNSTABLE = 5      # FIJAR con el arma en movimiento (transitorio)
ERR_TEXT = ("OK", "RECORRIDO CORTO", "ESQUINAS MAL", "SINGULAR",
            "SIN CALIBRAR", "ARMA EN MOVIMIENTO")

# ── Acciones (arg de CMD_CAL_ACTION) ─────────────────────────────────────
ACT_START_5 = 1
ACT_START_3 = 2
ACT_START_CENTER = 3
ACT_CONFIRM = 4
ACT_BACK = 5
ACT_CANCEL = 6
ACT_MONITOR_ON = 7    # el C3 pide estado continuo (pantalla PROBAR)
ACT_MONITOR_OFF = 8

# ── Comandos ─────────────────────────────────────────────────────────────
CMD_CAL_ACTION = 0x05
CMD_CAL_MODEL = 0x06
CMD_CAL_CPR_H_HI = 0x07
CMD_CAL_CPR_H_LO = 0x08
CMD_CAL_CPR_V_HI = 0x09
CMD_CAL_CPR_V_LO = 0x0A

# ── Magics de paquetes ───────────────────────────────────────────────────
HOST_CAL_MAGIC = 0xAC   # S3 → host, 22 bytes
C3_CAL_MAGIC = 0xCA     # S3 → C3 (ESPNow), 15 bytes
C3_CMD_MAGIC = 0xCB     # C3 → S3 (ESPNow), 4 bytes
HOST_CAL_SIZE = 22
C3_CAL_SIZE = 15
C3_CMD_SIZE = 4

# Bits de flags del estado de calibración (0xAC / 0xCA)
F_STABLE = 0x01
F_TAN = 0x02
F_CALIBRATED = 0x04
F_ACTIVE = 0x08
F_MONITOR = 0x10
F_CIL = 0x20            # modelo cilíndrico (0xAC y 0xCA)

# Estilo de munición del C3 en los flags de ESPNow (bits 5–6, 0..2).
# Lo fija la app (CMD_C3_STYLE) y el S3 lo reenvía en el paquete de munición.
ESP_STYLE_SHIFT = 5
ESP_STYLE_MASK = 0x60


def style_flags(style):
    """Bits 5–6 de los flags de munición para el estilo dado (0..2)."""
    return (int(style) % 3) << ESP_STYLE_SHIFT


def style_from_flags(flags):
    """Estilo (0..2) leído de los flags de munición; 3 se trata como 0."""
    s = (flags & ESP_STYLE_MASK) >> ESP_STYLE_SHIFT
    return s if s < 3 else 0

# ── Parámetros ───────────────────────────────────────────────────────────
EDGE_FRAC = 0.96        # objetivos a ±0.96 para que el cursor quede visible
MIN_HALF = 10           # cuentas mínimas entre el centro y cada esquina
STABLE_COUNTS = 2       # tolerancia de "arma quieta"
STABLE_MS = 300         # tiempo quieto para habilitar FIJAR
ANGLE_LIMIT = 1.3962634  # 80° — evita la singularidad de tan()
TILT_MAX_DEG = 45       # elevación del Centro buscada: ±45°
TILT_PRIOR = 0.01       # %/grado: ante la duda, arma nivelada
HID_MAX = 32767
SCHEMA = 1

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


# ═════════════════════════════ Utilidades ═══════════════════════════════
def clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def clamp16(x):
    """Recorte a int16: los contadores de Python no tienen límite y
    struct.pack('h') lanzaría OverflowError (colgaría el loop)."""
    return -32768 if x < -32768 else 32767 if x > 32767 else int(x)


def crc8(data):
    """CRC-8 (polinomio 0x07, init 0x00)."""
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 0x80:
                crc = ((crc << 1) ^ 0x07) & 0xFF
            else:
                crc = (crc << 1) & 0xFF
    return crc


def _sign(x):
    return -1 if x < 0 else 1


def _solve(M, y):
    """Gauss con pivoteo parcial. Retorna None si es singular."""
    n = len(y)
    for i in range(n):
        p = i
        for r in range(i + 1, n):
            if abs(M[r][i]) > abs(M[p][i]):
                p = r
        if abs(M[p][i]) < 1e-12:
            return None
        if p != i:
            M[i], M[p] = M[p], M[i]
            y[i], y[p] = y[p], y[i]
        piv = M[i][i]
        for r in range(i + 1, n):
            f = M[r][i] / piv
            if f:
                Mr, Mi = M[r], M[i]
                for c in range(i, n):
                    Mr[c] -= f * Mi[c]
                y[r] -= f * y[i]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        s = y[i]
        Mi = M[i]
        for c in range(i + 1, n):
            s -= Mi[c] * x[c]
        x[i] = s / Mi[i]
    return x


def norm_model(model):
    """Código de modelo válido (0 LIN, 1 TAN, 2 CIL). Cualquier otro valor
    se trata como TAN, que es el modelo por defecto."""
    m = int(model)
    return m if m in (MODEL_LINEAR, MODEL_TANGENTIAL, MODEL_CYLINDRICAL) \
        else MODEL_TANGENTIAL


def features(dh, dv, model, cpr_h, cpr_v, tilt=0.0):
    """Rasgos a partir de cuentas RELATIVAS al punto Centro. `tilt` es la
    elevación (rad) del arma al apuntar al Centro; LIN la ignora."""
    if model == MODEL_LINEAR:
        return float(dh), float(dv)
    th = clamp(dh * 2.0 * math.pi / cpr_h, -ANGLE_LIMIT, ANGLE_LIMIT)
    tv = clamp(dv * 2.0 * math.pi / cpr_v + tilt, -ANGLE_LIMIT, ANGLE_LIMIT)
    if model == MODEL_CYLINDRICAL:
        return th, math.tan(tv)
    return math.tan(th), math.tan(tv) / math.cos(th)


def norm_to_hid(u, w):
    x = int((clamp(u, -1.0, 1.0) + 1.0) * 0.5 * HID_MAX + 0.5)
    y = int((clamp(w, -1.0, 1.0) + 1.0) * 0.5 * HID_MAX + 0.5)
    return x, y


def validate(points):
    """Comprueba recorridos y orden geométrico de los puntos capturados.
    Es agnóstico a la polaridad de cada encoder."""
    n = len(points)
    if n not in (3, 5):
        return ERR_ORDER
    hc, vc = points[0]
    for h, v in points[1:]:
        if abs(h - hc) < MIN_HALF or abs(v - vc) < MIN_HALF:
            return ERR_SPAN
    sh = [_sign(p[0] - hc) for p in points]
    sv = [_sign(p[1] - vc) for p in points]
    if n == 3:
        if sh[1] == sh[2] or sv[1] == sv[2]:
            return ERR_ORDER
    else:
        # TL(1) y BL(4) del mismo lado en H, opuestos a TR(2)/BR(3)
        if not (sh[1] == sh[4] and sh[2] == sh[3] and sh[1] != sh[2]):
            return ERR_ORDER
        # TL(1)/TR(2) arriba, BR(3)/BL(4) abajo
        if not (sv[1] == sv[2] and sv[3] == sv[4] and sv[1] != sv[3]):
            return ERR_ORDER
    return ERR_NONE


# ═════════════════════════════ Modelo ═══════════════════════════════════
class CalibrationModel:
    def __init__(self, cpr_h=2400, cpr_v=2400, model=MODEL_TANGENTIAL,
                 edge=EDGE_FRAC):
        self.cpr_h = int(cpr_h)
        self.cpr_v = int(cpr_v)
        self.model = norm_model(model)
        self.edge = float(edge)
        self.points = None          # [(h, v), ...] en el marco de captura
        self.offset_h = 0           # traslación del re-centrado
        self.offset_v = 0
        self.residual = 0.0         # % RMS sobre los puntos capturados
        self.tilt = 0.0             # elevación estimada del Centro (rad)
        self._fit = None

    @property
    def calibrated(self):
        return self._fit is not None

    @property
    def npoints(self):
        return len(self.points) if self.points else 0

    # ── Ajuste ───────────────────────────────────────────────────────────
    def _feat(self, h, v):
        hc, vc = self.points[0]
        return features(h - hc, v - vc, self.model, self.cpr_h, self.cpr_v,
                        self.tilt)

    def set_points(self, points):
        pts = [(int(p[0]), int(p[1])) for p in points]
        err = validate(pts)
        if err:
            return err
        old = (self.points, self.offset_h, self.offset_v, self._fit,
               self.residual)
        self.points = pts
        self.offset_h = 0
        self.offset_v = 0
        err = self._refit()
        if err:
            (self.points, self.offset_h, self.offset_v, self._fit,
             self.residual) = old
        return err

    def _refit(self):
        if not self.points:
            self._fit = None
            return ERR_NO_CAL
        old = self.tilt
        self.tilt = 0.0
        err = self._solve_fit()
        if err:
            self.tilt = old          # el ajuste anterior sigue vigente
            return err
        if len(self.points) == 5 and self.model != MODEL_LINEAR:
            self.tilt = self._find_tilt()
            return self._solve_fit()
        return ERR_NONE

    def _tilt_cost(self, tilt):
        self.tilt = tilt
        if self._solve_fit():
            return 1e18
        p = TILT_PRIOR * math.degrees(tilt)
        return self.residual * self.residual + p * p

    def _find_tilt(self):
        """Rejilla de 5° y bisección: la elevación que mejor explica los puntos."""
        best, best_c = 0.0, self._tilt_cost(0.0)
        for d in range(-TILT_MAX_DEG, TILT_MAX_DEG + 1, 5):
            t = math.radians(d)
            c = self._tilt_cost(t)
            if c < best_c:
                best, best_c = t, c
        step = math.radians(5)
        for _ in range(7):
            step *= 0.5
            mid = best
            for t in (mid - step, mid + step):
                c = self._tilt_cost(t)
                if c < best_c:
                    best, best_c = t, c
        return best

    def _solve_fit(self):
        F = [self._feat(h, v) for h, v in self.points]
        e = self.edge
        if len(F) == 3:
            tl, br = F[1], F[2]
            if not (tl[0] and tl[1] and br[0] and br[1]):
                return ERR_SINGULAR
            self._fit = (3, tl, br)
        else:
            sa = max(abs(f[0]) for f in F)
            sb = max(abs(f[1]) for f in F)
            if not sa or not sb:
                return ERR_SINGULAR
            M = [[0.0] * 8 for _ in range(8)]
            y = [0.0] * 8
            for k in range(len(F)):
                a = F[k][0] / sa
                b = F[k][1] / sb
                u = TARGETS[5][k][0] * e
                w = TARGETS[5][k][1] * e
                for row, t in (((a, b, 1.0, 0.0, 0.0, 0.0, -a * u, -b * u), u),
                               ((0.0, 0.0, 0.0, a, b, 1.0, -a * w, -b * w), w)):
                    for i in range(8):
                        ri = row[i]
                        if not ri:
                            continue
                        y[i] += ri * t
                        Mi = M[i]
                        for j in range(8):
                            Mi[j] += ri * row[j]
            hm = _solve(M, y)
            if hm is None:
                return ERR_SINGULAR
            self._fit = (5, sa, sb, hm)
        self.residual = self._residual()
        return ERR_NONE

    def _map_feat(self, a, b):
        f = self._fit
        if f[0] == 3:
            tl, br, e = f[1], f[2], self.edge
            u = e * a / br[0] if a * br[0] >= 0 else -e * a / tl[0]
            w = e * b / br[1] if b * br[1] >= 0 else -e * b / tl[1]
            return u, w
        sa, sb, hm = f[1], f[2], f[3]
        a /= sa
        b /= sb
        d = hm[6] * a + hm[7] * b + 1.0
        if -1e-9 < d < 1e-9:
            d = 1e-9
        return ((hm[0] * a + hm[1] * b + hm[2]) / d,
                (hm[3] * a + hm[4] * b + hm[5]) / d)

    def _residual(self):
        n = len(self.points)
        acc = 0.0
        for k in range(n):
            u, w = self._map_feat(*self._feat(*self.points[k]))
            tu = TARGETS[n][k][0] * self.edge
            tw = TARGETS[n][k][1] * self.edge
            acc += (u - tu) ** 2 + (w - tw) ** 2
        return math.sqrt(acc / (2 * n)) * 50.0        # % de la pantalla

    # ── Cambios en caliente ──────────────────────────────────────────────
    def set_model(self, model):
        self.model = norm_model(model)
        if self.points:
            if self._refit():
                self._fit = None
        return self.calibrated

    def set_cpr(self, cpr_h=None, cpr_v=None):
        if cpr_h:
            self.cpr_h = int(cpr_h)
        if cpr_v:
            self.cpr_v = int(cpr_v)
        if self.points:
            if self._refit():
                self._fit = None
        return self.calibrated

    def recenter(self, h, v):
        if not self.calibrated:
            return ERR_NO_CAL
        self.offset_h = int(h) - self.points[0][0]
        self.offset_v = int(v) - self.points[0][1]
        return ERR_NONE

    # ── Mapeo ────────────────────────────────────────────────────────────
    def map_to_norm(self, h, v):
        """(enc_h, enc_v) → (u, w) normalizado, o None sin calibración."""
        if self._fit is None:
            return None
        return self._map_feat(*self._feat(h - self.offset_h,
                                          v - self.offset_v))

    def map_to_hid(self, h, v):
        r = self.map_to_norm(h, v)
        if r is None:
            return None
        return norm_to_hid(r[0], r[1])

    # ── Persistencia ─────────────────────────────────────────────────────
    def to_dict(self):
        return {
            "schema": SCHEMA,
            "model": self.model,
            "cpr_h": self.cpr_h,
            "cpr_v": self.cpr_v,
            "edge": self.edge,
            "points": [list(p) for p in self.points] if self.points else [],
            "offset": [self.offset_h, self.offset_v],
        }

    def from_dict(self, d):
        if d.get("schema") != SCHEMA:
            return False
        self.model = norm_model(d.get("model", MODEL_TANGENTIAL))
        self.cpr_h = int(d.get("cpr_h", self.cpr_h))
        self.cpr_v = int(d.get("cpr_v", self.cpr_v))
        self.edge = float(d.get("edge", self.edge))
        pts = d.get("points") or []
        self.points = None
        self._fit = None
        if pts and not self.set_points(pts):
            off = d.get("offset") or [0, 0]
            self.offset_h, self.offset_v = int(off[0]), int(off[1])
        return True


def save(model, path):
    """Escritura atómica: archivo temporal + rename."""
    import json
    import os
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(json.dumps(model.to_dict()))
    rep = getattr(os, "replace", None)
    if rep is not None:
        rep(tmp, path)
    else:
        os.rename(tmp, path)          # LittleFS: rename sobrescribe


def load(model, path):
    import json
    try:
        with open(path) as f:
            return model.from_dict(json.loads(f.read()))
    except (OSError, ValueError, KeyError, TypeError):
        return False


# ═════════════════════════════ Estabilidad ══════════════════════════════
class Stability:
    """FIJAR solo se habilita con el arma quieta (±tol cuentas, hold_ms)."""

    def __init__(self, tol=STABLE_COUNTS, hold_ms=STABLE_MS):
        self.tol = tol
        self.hold_ms = hold_ms
        self._h = None
        self._v = 0
        self._still = 0

    def update(self, h, v, dt_ms):
        if (self._h is None or abs(h - self._h) > self.tol
                or abs(v - self._v) > self.tol):
            self._h, self._v, self._still = h, v, 0
        elif self._still < 60000:
            self._still += dt_ms

    @property
    def stable(self):
        return self._still >= self.hold_ms


# ═════════════════════════════ Asistente ════════════════════════════════
class CalSession:
    def __init__(self, model):
        self.model = model
        self.state = ST_IDLE
        self.n = 0
        self.step = 0
        self.points = []
        self.error = ERR_NONE

    @property
    def active(self):
        return self.state == ST_CAPTURE

    def start(self, n):
        self.n = n
        self.step = 0
        self.points = []
        self.error = ERR_NONE
        if n == 1 and not self.model.calibrated:
            self._finish(ERR_NO_CAL)
        else:
            self.state = ST_CAPTURE
        return self.state

    def target(self):
        if not self.active:
            return None
        t = TARGETS[self.n][self.step]
        return t[0] * self.model.edge, t[1] * self.model.edge

    def target_name(self):
        if self.n in TARGET_NAMES and self.step < self.n:
            return TARGET_NAMES[self.n][self.step]
        return ""

    def confirm(self, h, v, stable=True):
        if not self.active:
            return self.state
        if not stable:
            self.error = ERR_UNSTABLE
            return self.state
        self.error = ERR_NONE
        if self.n == 1:
            self._finish(self.model.recenter(h, v))
            return self.state
        self.points.append((int(h), int(v)))
        self.step += 1
        if self.step >= self.n:
            self._finish(self.model.set_points(self.points))
        return self.state

    def back(self):
        if not self.active:
            return
        if self.step > 0:
            self.step -= 1
            self.points.pop()
            self.error = ERR_NONE
        else:
            self.cancel()

    def cancel(self):
        self.state = ST_IDLE
        self.step = 0
        self.points = []
        self.error = ERR_NONE

    def _finish(self, err):
        self.error = err
        self.state = ST_ERR if err else ST_OK

    def action(self, act, h, v, stable=True):
        """Despacha un ACT_*. Retorna True si el estado cambió de forma
        relevante (para persistir / notificar)."""
        if act == ACT_START_5:
            self.start(5)
        elif act == ACT_START_3:
            self.start(3)
        elif act == ACT_START_CENTER:
            self.start(1)
        elif act == ACT_CONFIRM:
            self.confirm(h, v, stable)
        elif act == ACT_BACK:
            self.back()
        elif act == ACT_CANCEL:
            self.cancel()
        else:
            return False
        return True

    def flags(self, stable=False, monitor=False):
        m = self.model
        return ((F_STABLE if stable else 0)
                | (F_TAN if m.model == MODEL_TANGENTIAL else 0)
                | (F_CIL if m.model == MODEL_CYLINDRICAL else 0)
                | (F_CALIBRATED if m.calibrated else 0)
                | (F_ACTIVE if self.active else 0)
                | (F_MONITOR if monitor else 0))

    def cursor_norm(self, h, v):
        """(u, w) que sigue el cursor HID: el objetivo durante la captura,
        el mapeo calibrado en otro caso (o None sin calibración)."""
        t = self.target()
        if t is not None:
            return t
        return self.model.map_to_norm(h, v)


# ═════════════════════════════ Paquetes ═════════════════════════════════
def _q(x):
    return clamp16(int(round(clamp(x, -3.2, 3.2) * 10000)))


def pack_c3_state(sess, h, v, stable=False, monitor=False):
    """S3 → C3 (15 B): magic, state, n<<4|step, flags, enc_h, enc_v,
    u_q, w_q, error, residual×10 (byte), crc8."""
    uw = sess.cursor_norm(h, v) or (0.0, 0.0)
    res = clamp(int(sess.model.residual * 10 + 0.5), 0, 255)
    b = bytearray(struct.pack(">BBBBhhhhBBB", C3_CAL_MAGIC, sess.state,
                              ((sess.n & 0x0F) << 4) | (sess.step & 0x0F),
                              sess.flags(stable, monitor),
                              clamp16(h), clamp16(v), _q(uw[0]), _q(uw[1]),
                              sess.error, res, 0))
    b[14] = crc8(b[:14])
    return bytes(b)


def unpack_c3_state(buf):
    if len(buf) != C3_CAL_SIZE or buf[0] != C3_CAL_MAGIC:
        return None
    if crc8(buf[:14]) != buf[14]:
        return None
    _, st, ns, fl, h, v, uq, wq, err, res, _c = struct.unpack(
        ">BBBBhhhhBBB", bytes(buf))
    return {"state": st, "n": ns >> 4, "step": ns & 0x0F, "flags": fl,
            "enc_h": h, "enc_v": v, "u": uq / 10000.0, "w": wq / 10000.0,
            "error": err, "residual": res / 10.0}


def pack_host_state(sess, h, v, stable=False, monitor=False):
    """S3 → host (22 B): magic, state, step, n, flags, error, cpr_h, cpr_v,
    u_q, w_q, enc_h, enc_v, residual×100, schema, crc8."""
    m = sess.model
    uw = sess.cursor_norm(h, v) or (0.0, 0.0)
    res = clamp(int(m.residual * 100 + 0.5), 0, 65535)
    b = bytearray(struct.pack(">BBBBBBHHhhhhHBB", HOST_CAL_MAGIC, sess.state,
                              sess.step, sess.n, sess.flags(stable, monitor),
                              sess.error, m.cpr_h & 0xFFFF, m.cpr_v & 0xFFFF,
                              _q(uw[0]), _q(uw[1]), clamp16(h), clamp16(v),
                              res, SCHEMA, 0))
    b[21] = crc8(b[:21])
    return bytes(b)


def unpack_host_state(buf):
    if len(buf) != HOST_CAL_SIZE or buf[0] != HOST_CAL_MAGIC:
        return None
    if crc8(buf[:21]) != buf[21]:
        return None
    (_, st, step, n, fl, err, ch, cv, uq, wq, h, v, res, schema,
     _c) = struct.unpack(">BBBBBBHHhhhhHBB", bytes(buf))
    return {"state": st, "step": step, "n": n, "flags": fl, "error": err,
            "cpr_h": ch, "cpr_v": cv, "u": uq / 10000.0, "w": wq / 10000.0,
            "enc_h": h, "enc_v": v, "residual": res / 100.0,
            "schema": schema}


def pack_c3_cmd(cmd, arg):
    b = bytearray((C3_CMD_MAGIC, cmd & 0xFF, arg & 0xFF, 0))
    b[3] = crc8(b[:3])
    return bytes(b)


def unpack_c3_cmd(buf):
    if (len(buf) != C3_CMD_SIZE or buf[0] != C3_CMD_MAGIC
            or crc8(buf[:3]) != buf[3]):
        return None
    return buf[1], buf[2]
