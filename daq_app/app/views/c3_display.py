# c3_display.py — Réplica de la pantalla GC9A01 del ESP32-C3 dentro de la app.
# No se conecta al C3: toma los datos de los frames del ESP32-S3 (o del
# simulador) y reproduce firmware_c3/display.py y firmware_c3/ui.py:
#   · 3 estilos de munición (zona oculta arriba, mantener 3 s, cambia):
#       0 CLÁSICO  arco perimetral + 3 cartuchos + transición de disparo
#       1 CINTA    anillo de 50 segmentos + contador + mini cinta
#       2 TAMBOR   tambor de 12 alojamientos que gira por disparo
#   · Botón [CAL] (mantener 0,7 s) → menú de calibración, asistente,
#     resultado y PROBAR. Los clics emiten cal_command(cmd, arg), que la
#     ventana enruta al S3 real o al simulador (mismo camino que el panel).
#   · El estilo se guarda con QSettings.
# Los comandos y el estado son los de calibration.py (1:1 con el firmware).

import math
import time

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush, QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF,
)
from PySide6.QtWidgets import QVBoxLayout, QWidget

from .. import calibration as cal
from ..connection.protocol import CMD_C3_STYLE, CalState, Frame

# ── Colores (mismos valores que firmware_c3/display.py) ────────────────
_GREEN = QColor("#2ecc40")
_YELLOW = QColor("#ffdc00")
_RED = QColor("#ff4136")
_GREY = QColor("#5a5a5a")
_COPPER = QColor("#c46a32")
_BRASS = QColor("#d6a83c")
_BLACK = QColor("#000000")
_WHITE = QColor("#ffffff")
_DGREY = QColor("#262626")
_MGREY = QColor("#5f5e5a")
_LGREY = QColor("#b4b2a9")
_CHAR = QColor("#444441")
_TEAL = QColor("#5dcaa5")
_TEALD = QColor("#0f6e56")
_AMBER = QColor("#efad27")
_BLUE = QColor("#185fa5")
_DGREEN = QColor("#3b6d11")
_REDD = QColor("#a32d2d")
_DRED = QColor("#5a0000")
_PINK = QColor("#f09595")
_LBLUE = QColor("#85b7eb")
_FLASH = QColor("#fac775")
_SILVER = QColor("#c9c9c9")
_TRACER = QColor("#e24b4a")
_HOLE = QColor("#050505")
_BODY = QColor("#1c1c1c")
_BRASS_DIM = QColor(214, 168, 60, 90)
_BRASS_RIM = QColor(214, 168, 60, 170)
_FLASHBG = QColor(60, 25, 0)

_ROW_Y = 102.0          # centro vertical de la fila de cartuchos (clásico)
_SLOT_DX = 52.0
_RELOAD_SHOW_S = 1.0    # spinner tras una recarga efectiva
_ANIM_STEP = 0.14       # avance de la transición de disparo por tick
_HOLD_CAL_S = 0.7       # [CAL] mantenido → menú
_HOLD_STYLE_S = 3.0     # zona oculta superior → siguiente estilo
_MONITOR_S = 2.0        # PROBAR: refrescar el stream del S3

STYLE_NAMES = ("CLASICO", "CINTA", "TAMBOR")

# Pantallas (mismas que ui.py)
SCR_AMMO, SCR_MENU, SCR_WIZ, SCR_RES, SCR_TEST, SCR_RES_ERR = range(6)

# Regiones táctiles en coordenadas 0..240 (mismas que ui.py)
_REGIONS = {
    SCR_AMMO: (("hid", 50, 0, 140, 28), ("cal", 84, 182, 72, 34)),
    SCR_MENU: (("p5", 36, 50, 82, 56), ("p3", 122, 50, 82, 56),
               ("ce", 36, 112, 82, 56), ("te", 122, 112, 82, 56),
               ("mo", 46, 176, 72, 26), ("ex", 124, 176, 72, 26)),
    SCR_WIZ: (("fx", 60, 146, 120, 36), ("bk", 76, 190, 40, 22),
              ("cx", 124, 190, 40, 22)),
    SCR_RES: (("ok", 74, 160, 92, 28),),
    SCR_RES_ERR: (("rep", 52, 150, 64, 28), ("ex", 124, 150, 64, 28)),
    SCR_TEST: (("tok", 62, 154, 52, 26), ("p5", 122, 154, 60, 26)),
}


def _level(frac: float) -> QColor:
    return _GREEN if frac > 0.5 else _YELLOW if frac >= 0.2 else _RED


class C3DisplayWidget(QWidget):
    """Widget circular 240×240 (escalable) que replica la GC9A01."""
    cal_command = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(260, 260)
        self._settings = QSettings("M2.50", "DAQ-C3")
        self._style = int(self._settings.value("style", 0)) % 3
        self._current = 0
        self._maximum = 50
        self._have_data = False
        self._calibrated = False
        self._tan = True
        self._blink = False
        self._flash = 0
        self._spin_angle = 0.0
        self._reload_until = 0.0
        self._reload_t0 = 0.0
        self._anim_t = None          # transición clásica 0..1
        self._fire_t = -10.0         # monotonic() del último disparo
        self._rpm = 0
        self._shots = 0
        self._casings = []           # [x, y, vx, vy, k] en coordenadas 0..240
        self._last_step = time.monotonic()

        # Calibración / pantallas
        self._scr = SCR_AMMO
        self._cal = None             # CalState del S3
        self._want_n = 5
        self._mon_t = 0.0
        self._down = False
        self._down_t = 0.0
        self._down_id = None
        self._down_pos = (0.0, 0.0)
        self._used = False
        self._toast = ""
        self._toast_t = 0.0

        self._anim = QTimer(self)
        self._anim.setInterval(60)
        self._anim.timeout.connect(self._on_anim)
        self._anim.start()

    # ── Datos entrantes ────────────────────────────────────────────────
    def update_frame(self, f: Frame):
        cur = f.rounds_left
        now = time.monotonic()
        if self._have_data and cur < self._current:
            self._fire(now)
        if self._have_data and cur > self._current:
            self._reload_until = now + _RELOAD_SHOW_S
            self._reload_t0 = now
        self._current = cur
        self._maximum = max(1, f.magazine_max)
        self._calibrated = f.calibrated
        self._tan = f.cal_model_tan
        self._have_data = True
        self.update()

    def update_cal(self, st: CalState):
        """Estado del S3 → cambia de pantalla como ui.py en el C3."""
        self._cal = st
        if st.state == cal.ST_CAPTURE:
            if self._scr in (SCR_AMMO, SCR_MENU, SCR_RES, SCR_RES_ERR):
                self._scr = SCR_WIZ
        elif self._scr == SCR_WIZ:
            if st.state in (cal.ST_OK, cal.ST_ERR):
                self._scr = SCR_RES
            elif st.state == cal.ST_IDLE:
                self._scr = SCR_AMMO
        self.update()

    def _fire(self, now: float):
        dt = now - self._fire_t
        self._rpm = int(60.0 / dt) if 0.0 < dt < 1.0 else 0
        self._fire_t = now
        self._flash = 3
        self._anim_t = 0.0
        self._shots += 1
        if len(self._casings) < 6:
            self._casings.append([58.0, 156.0, 20.0 + (self._shots * 7) % 40,
                                  -55.0 - (self._shots * 5) % 30, 0])

    def _reloading(self, now: float) -> bool:
        return now < self._reload_until

    def _reload_p(self, now: float) -> float:
        return min(1.0, (now - self._reload_t0) / 1.0)

    # ── Temporizadores: animación y mantener pulsado ───────────────────
    def _on_anim(self):
        now = time.monotonic()
        self._blink = not self._blink
        if self._flash > 0:
            self._flash -= 1
        if self._reloading(now):
            self._spin_angle = (self._spin_angle + 14) % 360
        if self._anim_t is not None:
            self._anim_t += _ANIM_STEP
            if self._anim_t >= 1.0:
                self._anim_t = None
        if self._toast and now - self._toast_t > 1.5:
            self._toast = ""

        if self._down and not self._used and self._scr == SCR_AMMO:
            held = now - self._down_t
            if self._down_id == "cal" and held >= _HOLD_CAL_S:
                self._used = True
                self._scr = SCR_MENU
            elif self._down_id == "hid" and held >= _HOLD_STYLE_S:
                self._used = True
                self._cycle_style()

        if self._scr == SCR_TEST and now - self._mon_t > _MONITOR_S:
            self._send(cal.ACT_MONITOR_ON, cmd=cal.CMD_CAL_ACTION)
        self._last_step = now
        self.update()

    def _cycle_style(self):
        self._style = (self._style + 1) % 3
        self._settings.setValue("style", self._style)
        # La réplica no decide sola: el S3 reenvía el estilo al C3 físico
        self.cal_command.emit(CMD_C3_STYLE, self._style)
        self._toast_show("ESTILO: " + STYLE_NAMES[self._style])

    def _toast_show(self, msg: str):
        self._toast = msg
        self._toast_t = time.monotonic()

    # ── Táctil (ratón) ─────────────────────────────────────────────────
    def _to_logical(self, pos):
        side = min(self.width(), self.height())
        ox = (self.width() - side) / 2
        oy = (self.height() - side) / 2
        return ((pos.x() - ox) * 240.0 / side, (pos.y() - oy) * 240.0 / side)

    def _key(self) -> int:
        if self._scr == SCR_RES and not (self._cal and
                                         self._cal.state == cal.ST_OK):
            return SCR_RES_ERR
        return self._scr

    def _hit(self, x: float, y: float):
        for rid, rx, ry, rw, rh in _REGIONS[self._key()]:
            if rx <= x <= rx + rw and ry <= y <= ry + rh:
                return rid
        return None

    def mousePressEvent(self, e):
        x, y = self._to_logical(e.position())
        self._down = True
        self._down_t = time.monotonic()
        self._down_id = self._hit(x, y)
        self._down_pos = (x, y)
        self._used = False

    def mouseReleaseEvent(self, e):
        if not self._down:
            return
        self._down = False
        x, y = self._to_logical(e.position())
        if (not self._used and self._down_id is not None
                and self._hit(x, y) == self._down_id):
            self._tap(self._down_id)
        self._down_id = None

    def _tap(self, rid: str):
        s = self._key()          # distingue RES OK de RES_ERR (REPETIR/SALIR)
        if s == SCR_AMMO and rid == "cal":
            self._toast_show("MANTEN 0.7 s")
        elif s == SCR_MENU:
            if rid == "p5":
                self._start(5)
            elif rid == "p3":
                self._start(3)
            elif rid == "ce":
                self._start(1)
            elif rid == "te":
                self._scr = SCR_TEST
                self._send(cal.ACT_MONITOR_ON, cmd=cal.CMD_CAL_ACTION)
            elif rid == "mo":
                code = (self._cal.model_code if self._cal
                        else (1 if self._tan else 0))
                self.cal_command.emit(cal.CMD_CAL_MODEL, (code + 1) % 3)
            elif rid == "ex":
                self._scr = SCR_AMMO
        elif s == SCR_WIZ:
            if rid == "fx":
                if self._cal and self._cal.stable:
                    self._send(cal.ACT_CONFIRM)
                else:
                    self._toast_show("ESPERA: ARMA QUIETA")
            elif rid == "bk":
                self._send(cal.ACT_BACK)
            elif rid == "cx":
                self._send(cal.ACT_CANCEL)
                self._scr = SCR_AMMO
        elif s == SCR_RES:
            if rid == "ok":
                self._scr = SCR_AMMO
        elif s == SCR_RES_ERR:
            if rid == "rep":
                self._start(self._want_n)
            elif rid == "ex":
                self._scr = SCR_AMMO
        elif s == SCR_TEST:
            if rid == "tok":
                self._send(cal.ACT_MONITOR_OFF)
                self._scr = SCR_AMMO
            elif rid == "p5":
                self._send(cal.ACT_MONITOR_OFF)
                self._start(5)
        self.update()

    def _send(self, act: int, cmd: int = cal.CMD_CAL_ACTION):
        if cmd == cal.CMD_CAL_ACTION and act == cal.ACT_MONITOR_ON:
            self._mon_t = time.monotonic()
        self.cal_command.emit(cmd, act)

    def _start(self, n: int):
        self._want_n = n
        act = {5: cal.ACT_START_5, 3: cal.ACT_START_3,
               1: cal.ACT_START_CENTER}[n]
        self._cal = None
        self._send(act)
        self._scr = SCR_WIZ

    # ── Dibujo: utilidades ─────────────────────────────────────────────
    @staticmethod
    def _txt(p: QPainter, text, rect, color, size=8, bold=False):
        p.setPen(QPen(color))
        p.setFont(QFont("Monospace", size,
                        QFont.Bold if bold else QFont.Normal))
        p.drawText(rect, Qt.AlignCenter, text)

    @staticmethod
    def _btn(p: QPainter, rect, label, fill=None, border=None, tc=_WHITE,
             size=9, sub=None):
        if fill is not None:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(fill))
            p.drawRoundedRect(rect, 8, 8)
        if border is not None:
            p.setPen(QPen(border, 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(rect, 8, 8)
        if sub:
            top = QRectF(rect.x(), rect.y() + 2, rect.width(), rect.height() / 2)
            bot = QRectF(rect.x(), rect.y() + rect.height() / 2,
                         rect.width(), rect.height() / 2)
            C3DisplayWidget._txt(p, label, top, tc, size, True)
            C3DisplayWidget._txt(p, sub, bot, tc, 6)
        else:
            C3DisplayWidget._txt(p, label, rect, tc, size, True)

    # ── Paint ──────────────────────────────────────────────────────────
    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        side = min(self.width(), self.height())
        p.translate((self.width() - side) / 2, (self.height() - side) / 2)
        p.scale(side / 240.0, side / 240.0)

        # El destello de fondo es solo del estilo clásico (como en display.py)
        flash_bg = (self._scr == SCR_AMMO and self._flash > 0
                    and self._style == 0)
        bg = _FLASHBG if flash_bg else _BLACK
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(bg))
        p.drawEllipse(QRectF(0, 0, 240, 240))

        if not self._have_data and self._scr == SCR_AMMO:
            self._draw_splash(p)
        elif self._scr == SCR_AMMO:
            self._draw_ammo(p)
        elif self._scr == SCR_MENU:
            self._draw_menu(p)
        elif self._scr == SCR_WIZ:
            self._draw_wizard(p)
        elif self._scr in (SCR_RES, SCR_RES_ERR):
            self._draw_result(p)
        else:
            self._draw_test(p)

        if self._toast and time.monotonic() - self._toast_t < 1.5:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(_CHAR))
            p.drawRoundedRect(QRectF(30, 104, 180, 30), 8, 8)
            self._txt(p, self._toast, QRectF(30, 106, 180, 24), _FLASH, 7)
        p.end()

    def _draw_splash(self, p: QPainter):
        self._ring(p, 1.0, _GREY)
        self._txt(p, "M2-DAQ", QRectF(0, 84, 240, 40), _WHITE, 20, True)
        self._txt(p, "esperando datos", QRectF(0, 130, 240, 14), _GREY, 7)

    def _draw_ammo(self, p: QPainter):
        now = time.monotonic()
        cur, mx = self._current, self._maximum
        reloading = self._reloading(now)
        rp = self._reload_p(now) if reloading else 1.0

        if self._style == 1:
            self._draw_belt(p, now, cur, mx, reloading, rp)
        elif self._style == 2:
            self._draw_drum(p, now, cur, mx, reloading, rp)
        else:
            self._draw_classic(p, cur, mx, reloading)

        # Estado del enlace / calibración y botón [CAL]
        if self._calibrated:
            status = "CAL " + self._model_name()
            col = _TEAL
        else:
            status = "SIN CAL"
            col = _AMBER
        self._txt(p, status, QRectF(0, 166, 240, 12), col, 7)
        self._btn(p, QRectF(88, 186, 64, 24), "CAL", None, _MGREY, _LGREY, 9)

    # Clásico (arco 360° + cartuchos + spinner) — igual que display.py
    def _ring(self, p: QPainter, frac: float, color: QColor):
        p.setPen(QPen(color, 14, Qt.SolidLine, Qt.FlatCap))
        p.setBrush(Qt.NoBrush)
        span = 360.0 * max(0.0, min(1.0, frac))
        start = -90.0 + span / 2.0
        p.drawArc(QRectF(11, 11, 218, 218), int(start * 16), int(-span * 16))

    def _draw_classic(self, p: QPainter, cur, mx, reloading):
        frac = cur / mx
        if cur <= 0:
            arc_color = _RED if self._blink else _BLACK
            arc_frac = 1.0
        else:
            arc_color, arc_frac = _level(frac), frac
        self._ring(p, arc_frac, arc_color)

        if reloading:
            self._draw_spinner(p, 120, _ROW_Y)
        else:
            self._draw_cartridges(p, cur > 0)

        self._txt(p, "%d / %d" % (cur, mx), QRectF(0, 150, 240, 40),
                  _WHITE if cur > 0 else _RED, 18, True)

    def _draw_cartridges(self, p: QPainter, alive: bool):
        tip = _COPPER if alive else _GREY
        case = _BRASS if alive else _GREY
        xs = [120.0 + (k - 1) * _SLOT_DX for k in range(3)]
        for x in xs[1:]:
            self._cartridge(p, x, _ROW_Y, tip, case, scale=0.9)
        if self._anim_t is None:
            self._cartridge(p, xs[0], _ROW_Y, tip, case, scale=0.9)
            return
        t = min(1.0, self._anim_t)
        p.save()
        p.setOpacity(1.0 - t)
        self._cartridge(p, xs[0] - 55.0 * t, _ROW_Y - 90.0 * t * (2.0 - t),
                        tip, case, scale=0.9, angle=-340.0 * t)
        p.restore()
        p.save()
        p.setOpacity(t)
        self._cartridge(p, xs[0], _ROW_Y, tip, case, scale=0.9)
        p.restore()

    def _cartridge(self, p: QPainter, x, y, tip, case, scale=1.0, angle=0.0):
        p.save()
        p.translate(x, y)
        if angle:
            p.rotate(angle)
        p.scale(scale, scale)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(case))
        p.drawRect(QRectF(-13, 28, 26, 5))
        p.drawRect(QRectF(-11, 0, 22, 28))
        p.drawPolygon(QPolygonF([QPointF(-11, 0), QPointF(-6.5, -8),
                                 QPointF(6.5, -8), QPointF(11, 0)]))
        p.drawRect(QRectF(-6.5, -14, 13, 6))
        path = QPainterPath()
        path.moveTo(-6.5, -14)
        path.lineTo(-6.5, -20)
        path.quadTo(-6.0, -33, 0, -41)
        path.quadTo(6.0, -33, 6.5, -20)
        path.lineTo(6.5, -14)
        path.closeSubpath()
        p.setBrush(QBrush(tip))
        p.drawPath(path)
        p.setPen(QPen(QColor(255, 255, 255, 90), 2))
        p.drawLine(QPointF(-7, 3), QPointF(-7, 25))
        p.drawLine(QPointF(-3.5, -18), QPointF(-1.5, -32))
        p.restore()

    def _draw_spinner(self, p: QPainter, cx, cy):
        r = 34.0
        p.save()
        p.translate(cx, cy)
        p.rotate(self._spin_angle)
        p.setPen(QPen(_WHITE, 5, Qt.SolidLine, Qt.RoundCap))
        p.setBrush(Qt.NoBrush)
        rect = QRectF(-r, -r, 2 * r, 2 * r)
        for k in range(2):
            base = k * 180.0
            p.drawArc(rect, int(base * 16), int(130 * 16))
            self._arrow_head(p, r, base)
        p.restore()

    @staticmethod
    def _arrow_head(p: QPainter, r, angle_deg):
        a = math.radians(angle_deg)
        tipx, tipy = r * math.cos(a), -r * math.sin(a)
        tx, ty = math.sin(a), math.cos(a)
        for ang in (-0.5, 0.5):
            ca, sa = math.cos(ang), math.sin(ang)
            bx = tipx - 13 * (tx * ca - ty * sa)
            by = tipy - 13 * (tx * sa + ty * ca)
            p.drawLine(QPointF(tipx, tipy), QPointF(bx, by))

    # Cinta + anillo (50 segmentos) — igual que display.py estilo 1
    def _draw_belt(self, p: QPainter, now, cur, mx, reloading, rp):
        n = 50
        shown = int(n * rp) if reloading else round(cur * n / mx)
        col = _level(cur / mx)
        since = now - self._fire_t
        for i in range(n):
            spent = i < n - shown
            if not reloading and cur <= 0:
                c = _DRED if self._blink else _DGREY
            elif not spent:
                c = _TEAL if reloading else col
            elif i == n - shown - 1 and since < 0.25:
                c = _WHITE
            else:
                c = _DGREY
            p.setPen(QPen(c, 11, Qt.SolidLine, Qt.FlatCap))
            p.setBrush(Qt.NoBrush)
            start = 90.0 - i * 7.2 - 0.6            # horario desde arriba
            p.drawArc(QRectF(8.5, 8.5, 223, 223), int(start * 16),
                      int(-6.2 * 16))

        val = shown if reloading else cur
        self._txt(p, str(val), QRectF(0, 30, 240, 60),
                  _WHITE if (cur > 0 or reloading) else _RED, 34, True)
        self._txt(p, "RECARGANDO" if reloading else "/ %d  .50 BMG" % mx,
                  QRectF(0, 90, 240, 14), _TEAL if reloading else _GREY, 7)

        # Mini cinta que entra al cajón y disparo
        pa = min(1.0, max(0.0, since / 0.12))
        cnt = cur + (1 if pa < 1 else 0)
        sx = 88 - 15 * pa
        if reloading:
            sx = 88 + 150 * (1 - rp)
        first = (mx - cur) - (1 if pa < 1 else 0)
        p.setPen(QPen(_MGREY, 1))
        for i in range(cnt):
            x = sx + i * 15
            if x > 240:
                break
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(x - 7, 129, 15, 4))
            p.drawRect(QRectF(x - 7, 139, 15, 4))
            self._scart(p, x, 112, (first + i) % 5 == 4)
        rk = 2 if since < 0.06 else 0
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(_CHAR))
        p.drawRect(QRectF(6 + rk, 129, 30, 8))
        p.drawRect(QRectF(50 + rk, 152, 14, 4))
        p.setBrush(QBrush(_MGREY))
        p.drawRect(QRectF(34 + rk, 112, 44, 44))
        p.setBrush(QBrush(_CHAR))
        p.drawRect(QRectF(34 + rk, 112, 44, 6))
        if since < 0.07:
            p.setBrush(QBrush(_FLASH))
            p.drawEllipse(QRectF(2, 127, 24, 12))
            p.setBrush(QBrush(_WHITE))
            p.drawEllipse(QRectF(2, 129, 8, 8))
        self._casings_step(p, now)
        if cur <= 0 and not reloading and self._blink:
            self._txt(p, "RECARGA S1", QRectF(150, 128, 90, 12), _RED, 6)

    def _scart(self, p: QPainter, x, y, tracer: bool):
        tip = _TRACER if tracer else _COPPER
        p.setPen(Qt.NoPen)
        for rect, col in (((x - 1, y, 2, 3), tip), ((x - 2, y + 3, 4, 3), tip),
                          ((x - 3, y + 6, 6, 4), tip),
                          ((x - 3, y + 10, 6, 3), _BRASS),
                          ((x - 5, y + 13, 10, 2), _BRASS),
                          ((x - 5, y + 15, 10, 20), _BRASS),
                          ((x - 6, y + 35, 12, 3), _BRASS)):
            p.fillRect(QRectF(*rect), col)

    def _casings_step(self, p: QPainter, now):
        dt = 0.016
        keep = []
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(_BRASS))
        for c in self._casings:
            c[3] += 500 * dt
            c[0] += c[2] * dt
            c[1] += c[3] * dt
            c[4] += 1
            if c[1] < 245:
                keep.append(c)
                x, y = c[0], c[1]
                if (c[4] // 2) % 2:
                    p.drawRect(QRectF(x - 9, y - 3, 18, 6))
                else:
                    p.drawRect(QRectF(x - 3, y - 9, 6, 18))
        self._casings = keep

    # Tambor de 12 alojamientos — igual que display.py estilo 2
    def _draw_drum(self, p: QPainter, now, cur, mx, reloading, rp):
        CX, CY, R = 120.0, 96.0, 54.0
        col = _level(cur / mx) if cur > 0 else (_RED if self._blink else _BLACK)
        p.setPen(QPen(col, 6, Qt.SolidLine, Qt.FlatCap))
        p.setBrush(Qt.NoBrush)
        p.drawArc(QRectF(7, 7, 226, 226), 0, 360 * 16)

        since = now - self._fire_t
        e = 1 - (1 - min(1.0, max(0.0, since / 0.15))) ** 3
        spin = (1 - (1 - rp) ** 3) * 360.0 if reloading else 0.0
        p.setPen(QPen(_CHAR, 1))
        p.setBrush(QBrush(_BODY))
        p.drawEllipse(QRectF(CX - R - 17, CY - R - 17, 2 * (R + 17),
                             2 * (R + 17)))

        fired = mx - cur
        for j in range(-6, 7):
            k = fired + j
            a = math.radians(-90.0 + (j + (1 - e)) * 30.0 + spin)
            x = CX + R * math.cos(a)
            y = CY + R * math.sin(a)
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(_HOLE))
            p.drawEllipse(QRectF(x - 12, y - 12, 24, 24))
            if k < 0 or (k >= mx and not reloading):
                continue
            if k < fired and not reloading:                 # vaina vacía
                p.setPen(QPen(_BRASS_DIM, 1))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QRectF(x - 10, y - 10, 20, 20))
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(_CHAR))
                p.drawEllipse(QRectF(x - 3, y - 3, 6, 6))
                continue
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(_BRASS))
            p.drawEllipse(QRectF(x - 11, y - 11, 22, 22))
            p.setPen(QPen(_BRASS_RIM, 1))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QRectF(x - 8, y - 8, 16, 16))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(_SILVER))
            p.drawEllipse(QRectF(x - 4, y - 4, 8, 8))
            if k % 5 == 4:
                p.setPen(QPen(_TRACER, 2))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QRectF(x - 11, y - 11, 22, 22))

        # Recámara (arriba) y destello
        tc = col if cur > 0 else _MGREY
        p.setPen(QPen(tc, 1))
        for i in range(8):
            x0 = CX - 6 + (i * 6) // 8
            p.drawLine(QPointF(x0, CY - R - 24 + i),
                       QPointF(x0 + 12 - (i * 12) // 8, CY - R - 24 + i))
        if since < 0.09:
            p.setPen(QPen(_FLASH, 2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QRectF(CX - 15, CY - R - 15, 30, 30))

        # Cubo central: contador y cadencia
        p.setPen(QPen(_MGREY, 1))
        p.setBrush(QBrush(QColor("#111111")))
        p.drawEllipse(QRectF(CX - 34, CY - 34, 68, 68))
        num_c = _WHITE if cur > 0 else (_RED if self._blink else _DRED)
        self._txt(p, str(cur), QRectF(CX - 40, CY - 30, 80, 36), num_c, 22, True)
        burst = since < 0.45 and self._rpm > 60
        sub = ("CARGANDO" if reloading else
               ("%d rpm" % self._rpm) if burst else ("/ %d" % mx))
        sub_c = _TEAL if reloading else (_FLASH if burst else _GREY)
        self._txt(p, sub, QRectF(CX - 50, CY + 12, 100, 12), sub_c, 6)
        if cur <= 0 and not reloading and self._blink:
            self._txt(p, "RECARGA S1", QRectF(150, 150, 90, 12), _RED, 6)

    # ── Pantallas de calibración (menú, asistente, resultado, PROBAR) ──
    def _draw_menu(self, p: QPainter):
        self._txt(p, "CALIBRACION", QRectF(0, 20, 240, 14), _LGREY, 8)
        self._btn(p, QRectF(36, 50, 82, 56), "5", _TEALD, sub="PUNTOS")
        self._btn(p, QRectF(122, 50, 82, 56), "3", _DGREEN, sub="PUNTOS")
        self._btn(p, QRectF(36, 112, 82, 56), "CENTRO", _BLUE, sub="1 PUNTO",
                  size=7)
        self._btn(p, QRectF(122, 112, 82, 56), "PROBAR", _CHAR, sub="EN VIVO",
                  size=7)
        self._btn(p, QRectF(46, 176, 72, 26), "MODO " + self._model_name(),
                  _CHAR, size=7)
        self._btn(p, QRectF(124, 176, 72, 26), "SALIR", None, _MGREY, _LGREY,
                  size=7)

    def _mini(self, p: QPainter, n: int, step: int, blink: bool, point=None):
        x0, y0, w, h = 70.0, 44.0, 100.0, 56.0
        p.setPen(QPen(_MGREY, 1))
        p.setBrush(Qt.NoBrush)
        p.drawRect(QRectF(x0, y0, w, h))
        e = cal.EDGE_FRAC
        for i, (tu, tw) in enumerate(cal.TARGETS.get(n, ())):
            px = x0 + (tu * e + 1) / 2 * w
            py = y0 + (tw * e + 1) / 2 * h
            p.setPen(Qt.NoPen)
            if i < step:
                p.setBrush(QBrush(_TEALD))
                p.drawEllipse(QPointF(px, py), 3, 3)
            elif i == step and point is None:
                if blink:
                    p.setBrush(QBrush(_AMBER))
                    p.drawEllipse(QPointF(px, py), 5, 5)
            else:
                p.setPen(QPen(_MGREY, 1))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QPointF(px, py), 3, 3)
        if point is not None:
            u = max(-1.1, min(1.1, point[0]))
            v = max(-1.1, min(1.1, point[1]))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(_LBLUE))
            p.drawEllipse(QPointF(x0 + (u + 1) / 2 * w, y0 + (v + 1) / 2 * h),
                          3, 3)

    def _draw_wizard(self, p: QPainter):
        now = time.monotonic()
        blink = (int(now * 1000) // 350) % 2 == 0
        st = self._cal
        if st is None or st.state != cal.ST_CAPTURE:
            self._txt(p, "ESPERANDO S3...", QRectF(0, 104, 240, 14), _LGREY, 7)
            self._btn(p, QRectF(124, 190, 40, 22), "X", None, _REDD, _PINK)
            return
        n, step = st.n, st.step
        names = cal.TARGET_NAMES.get(n, ())
        name = names[min(step, len(names) - 1)] if names else ""
        self._txt(p, "PASO %d/%d  %s" % (step + 1, n, name),
                  QRectF(0, 18, 240, 14), _LGREY, 7)
        self._mini(p, n, step, blink)
        self._txt(p, "H %+d  V %+d" % (st.enc_h, st.enc_v),
                  QRectF(0, 106, 240, 14), _WHITE, 7)
        self._txt(p, "ESTABLE" if st.stable else "MOVIENDO...",
                  QRectF(0, 122, 240, 14), _TEAL if st.stable else _AMBER, 7)
        if st.stable:
            self._btn(p, QRectF(60, 146, 120, 36), "FIJAR", _DGREEN, size=12)
        else:
            self._btn(p, QRectF(60, 146, 120, 36), "FIJAR", _CHAR, _MGREY,
                      _GREY, size=12)
        self._btn(p, QRectF(76, 190, 40, 22), "<", None, _MGREY, _LGREY)
        self._btn(p, QRectF(124, 190, 40, 22), "X", None, _REDD, _PINK)

    def _draw_result(self, p: QPainter):
        st = self._cal or CalState(state=cal.ST_ERR, error=cal.ERR_NONE)
        ok = st.state == cal.ST_OK
        self._ring(p, 1.0, _TEALD if ok else _TRACER)
        if ok:
            self._txt(p, "OK", QRectF(0, 26, 240, 50), _TEAL, 30, True)
            title = ("RE-CENTRADO" if st.n == 1
                     else "CALIBRADO %d PTS" % st.n)
            self._txt(p, title, QRectF(0, 92, 240, 14), _WHITE, 8)
            self._txt(p, "MODELO " + st.model_name,
                      QRectF(0, 110, 240, 14), _LGREY, 7)
            if st.n == 5:
                self._txt(p, "RESIDUO %.1f %%" % st.residual,
                          QRectF(0, 126, 240, 14), _LGREY, 7)
            self._btn(p, QRectF(74, 160, 92, 28), "LISTO", _BLUE, size=10)
        else:
            self._txt(p, "X", QRectF(0, 26, 240, 50), _TRACER, 30, True)
            e = st.error
            text = cal.ERR_TEXT[e] if e < len(cal.ERR_TEXT) else "ERROR"
            self._txt(p, text, QRectF(0, 96, 240, 14), _WHITE, 7)
            self._btn(p, QRectF(52, 150, 64, 28), "REPETIR", _DGREEN, size=8)
            self._btn(p, QRectF(124, 150, 64, 28), "SALIR", None, _MGREY,
                      _LGREY, size=8)

    def _model_name(self) -> str:
        """Nombre del modelo: del último estado 0xAC o, sin él, del frame."""
        if self._cal is not None:
            return self._cal.model_name
        return "TAN" if self._tan else "LIN"

    def _draw_test(self, p: QPainter):
        self._txt(p, "PROBAR  " + self._model_name(),
                  QRectF(0, 18, 240, 14), _LGREY, 7)
        st = self._cal
        if st is None:
            self._txt(p, "ESPERANDO S3...", QRectF(0, 104, 240, 14), _LGREY, 7)
        elif not st.calibrated:
            self._mini(p, 0, 0, False)
            self._txt(p, "SIN CALIBRACION", QRectF(0, 104, 240, 14), _AMBER, 7)
        else:
            self._mini(p, 0, 0, False, (st.u, st.w))
            self._txt(p, "U %+.2f  W %+.2f" % (st.u, st.w),
                      QRectF(0, 104, 240, 14), _WHITE, 7)
            self._txt(p, "COMPARA MIRA Y CURSOR", QRectF(0, 122, 240, 14),
                      _LGREY, 6)
        self._btn(p, QRectF(62, 154, 52, 26), "OK", _BLUE, size=9)
        self._btn(p, QRectF(122, 154, 60, 26), "REHACER", _CHAR, size=7)


class C3DisplayWindow(QWidget):
    """Ventana flotante 'Pantalla C3' alimentada por frames del ESP32-S3."""
    closed = Signal()
    cal_command = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Pantalla C3 — Contador de balas")
        self.setWindowFlag(self.windowFlags().Window, True)
        self.setStyleSheet("background:#1a1a1a;")
        lay = QVBoxLayout(self)
        self.display = C3DisplayWidget()
        self.display.cal_command.connect(self.cal_command)
        lay.addWidget(self.display)
        self.resize(320, 340)

    def update_frame(self, f: Frame):
        self.display.update_frame(f)

    def update_cal(self, st: CalState):
        self.display.update_cal(st)

    def closeEvent(self, event):
        self.closed.emit()
        super().closeEvent(event)
