# display.py — Motor gráfico de la pantalla GC9A01 240×240 (ESP32-C3).
#
# Tres estilos de pantalla de munición (se alternan manteniendo 3 s la zona
# oculta superior, ver ui.py):
#   0 CLÁSICO  · arco perimetral 360° que se vacía de ARRIBA hacia ABAJO,
#                3 cartuchos .50 con salto/giro + fade-in al disparar,
#                spinner de dos flechas tras una recarga, "actuales / máx".
#   1 CINTA    · anillo de 50 segmentos (uno por cartucho) + contador grande
#                + mini cinta que entra al cajón con fogonazo, retroceso,
#                vaina expulsada y trazadora cada 5 (punta roja).
#   2 TAMBOR   · vista trasera de un tambor de 12 alojamientos que gira un
#                paso por disparo (culote, fulminante, aro rojo = trazadora),
#                recámara arriba, contador y cadencia (rpm) en el centro.
# Colores de nivel: verde (>50 %), amarillo (20–50 %), rojo (<20 %),
# rojo parpadeante con 0 balas.
#
# Además: primitivas de UI (texto escalado, botones) para ui.py.
# Las funciones de dibujo NO llaman a show(): lo hace ui.py al final.

import math
import time
from array import array
import gc9a01
from gc9a01 import color565

_CX = 120
_CY = 120
_R_OUT = 118        # radio exterior del arco (estilo clásico)
_R_IN  = 104        # radio interior del arco
_ROW_Y = 94         # centro vertical de la fila de cartuchos / spinner
_SLOT_DX = 52       # separación horizontal entre cartuchos
# Las animaciones dependen del TIEMPO, no del número de fotogramas: así se ven
# igual vaya como vaya el loop, y la app puede reproducirlas exactamente
# (app-rust/src/c3screen.js es el port de este archivo).
_ANIM_STEPS = 8     # pasos de la transición de disparo (clásico)
_ANIM_MS = 400      # duración de esa transición
_FLASH_MS = 100     # destello de fondo al disparar (clásico)
_BELT_MS = 250      # casilla blanca del anillo (cinta)
_DRUM_MS = 450      # giro, destello y rpm (tambor)

STYLE_CLASSIC = 0
STYLE_BELT = 1
STYLE_DRUM = 2
STYLE_NAMES = ("CLASICO", "CINTA", "TAMBOR")

BLACK  = color565(0, 0, 0)
WHITE  = color565(255, 255, 255)
GREY   = color565(90, 90, 90)
GREEN  = color565(0, 220, 60)
YELLOW = color565(255, 200, 0)
RED    = color565(255, 30, 30)
DRED   = color565(90, 0, 0)
DGREY  = color565(38, 38, 38)
MGREY  = color565(95, 94, 90)
LGREY  = color565(180, 178, 169)
CHAR   = color565(68, 68, 65)
TEAL   = color565(93, 202, 165)
TEALD  = color565(15, 110, 86)
AMBER  = color565(239, 159, 39)
BLUE   = color565(24, 95, 165)
DGREEN = color565(59, 109, 17)
REDD   = color565(163, 45, 45)
PINK   = color565(240, 149, 149)
LBLUE  = color565(133, 183, 235)
FLASH  = color565(250, 199, 117)
SILVER = color565(201, 201, 201)
TRACER = color565(226, 75, 74)
HOLE   = color565(5, 5, 5)
BODY   = color565(28, 28, 28)
FLASHBG = color565(60, 25, 0)


def _dim(r, g, b, f):
    return color565(int(r * f), int(g * f), int(b * f))


# Niveles de brillo (framebuf no soporta alpha): 0 = tenue … 3 = pleno
_BRASS_LV  = [_dim(214, 168, 60, f) for f in (0.25, 0.5, 0.75, 1.0)]
_COPPER_LV = [_dim(196, 106, 50, f) for f in (0.25, 0.5, 0.75, 1.0)]
BRASS  = _BRASS_LV[3]
COPPER = _COPPER_LV[3]
BRASS_DIM = _dim(214, 168, 60, 0.35)
BRASS_RIM = _dim(214, 168, 60, 0.65)
HILITE = _dim(255, 255, 255, 0.45)


def level_color(frac):
    return GREEN if frac > 0.5 else YELLOW if frac >= 0.2 else RED


class Display:
    def __init__(self):
        import config
        self.tft = gc9a01.GC9A01(
            config.SPI_ID, config.PIN_SCK, config.PIN_MOSI,
            config.PIN_DC, config.PIN_CS, config.PIN_RST,
            bl=config.PIN_BL, baud=config.SPI_BAUD,
        )
        self.tft.backlight(True)
        self._blink = False
        self._now = 0
        self._fire_t = time.ticks_add(time.ticks_ms(), -60000)
        self._casings = []           # vainas expulsadas (t0, vx, vy)
        self._shots = 0              # disparos vistos
        self._rpm = 0
        self._ring = self._ring_geometry(50)

    # ── Eventos ─────────────────────────────────────────────────────────
    def fire_animation(self, now):
        """Disparo: flash + transición (clásico), avance de cinta, vaina
        y giro del tambor (cinta / tambor)."""
        dt = time.ticks_diff(now, self._fire_t)
        self._rpm = 60000 // dt if 0 < dt < 1000 else 0
        self._fire_t = now
        self._shots += 1
        self._prune_casings(now)
        if len(self._casings) < 6:
            self._casings.append((now, 20.0 + (self._shots * 7) % 40,
                                  -55.0 - (self._shots * 5) % 30))

    @staticmethod
    def _casing_pos(c, now):
        t = time.ticks_diff(now, c[0]) / 1000.0
        return 58.0 + c[1] * t, 156.0 + c[2] * t + 250.0 * t * t

    def _prune_casings(self, now):
        self._casings = [c for c in self._casings
                         if self._casing_pos(c, now)[1] < 245]

    def fire_ms(self, now):
        """Milisegundos desde el último disparo (saturado)."""
        dt = time.ticks_diff(now, self._fire_t)
        return dt if 0 <= dt < 65535 else 65535

    def show(self):
        self.tft.show()

    def clear(self, color=BLACK):
        self.tft.fill(color)

    # ── Texto y botones ─────────────────────────────────────────────────
    def text(self, s, y, color, scale=2, x=None):
        """Texto 8×8 centrado en x (por defecto el centro de la pantalla).
        y = borde superior. Escala por bloques (framebuf no escala)."""
        cx = _CX if x is None else x
        w = len(s) * 8
        if scale == 1:
            self.tft.text(s, cx - w // 2, y, color)
            return
        import framebuf
        buf = bytearray(w * 8 * 2)
        fb = framebuf.FrameBuffer(buf, w, 8, framebuf.RGB565)
        fb.text(s, 0, 0, 0xFFFF)
        x0 = cx - (w * scale) // 2
        tft = self.tft
        for yy in range(8):
            row = yy * w * 2
            for xx in range(w):
                if buf[row + xx * 2]:
                    tft.fill_rect(x0 + xx * scale, y + yy * scale,
                                  scale, scale, color)

    def rbox(self, x, y, w, h, color, fill=True, r=8):
        """Rectángulo de esquinas redondeadas (cuadrantes de elipse)."""
        t = self.tft
        r = min(r, w // 2, h // 2)
        if fill:
            t.fill_rect(x + r, y, w - 2 * r, h, color)
            t.fill_rect(x, y + r, w, h - 2 * r, color)
        else:
            t.hline(x + r, y, w - 2 * r, color)
            t.hline(x + r, y + h - 1, w - 2 * r, color)
            t.vline(x, y + r, h - 2 * r, color)
            t.vline(x + w - 1, y + r, h - 2 * r, color)
        t.ellipse(x + w - r - 1, y + r, r, r, color, fill, 1)
        t.ellipse(x + r, y + r, r, r, color, fill, 2)
        t.ellipse(x + r, y + h - r - 1, r, r, color, fill, 4)
        t.ellipse(x + w - r - 1, y + h - r - 1, r, r, color, fill, 8)

    def button(self, x, y, w, h, label, fill=None, border=None, tc=WHITE,
               scale=1, sub=None):
        if fill is not None:
            self.rbox(x, y, w, h, fill, True)
        if border is not None:
            self.rbox(x, y, w, h, border, False)
        if sub:
            th = 8 * scale + 10
            y0 = y + (h - th) // 2
            self.text(label, y0, tc, scale, x + w // 2)
            self.text(sub, y0 + 8 * scale + 2, tc, 1, x + w // 2)
        else:
            self.text(label, y + (h - 8 * scale) // 2 + 1, tc, scale,
                      x + w // 2)

    # ── Geometría precalculada ──────────────────────────────────────────
    @staticmethod
    def _ring_geometry(n):
        segs = []
        step = 2 * math.pi / n
        for i in range(n):
            a0 = -math.pi / 2 + i * step + 0.025
            a1 = a0 + step - 0.05
            pts = []
            for r, a in ((117, a0), (117, a1), (106, a1), (106, a0)):
                pts.append(int(_CX + r * math.cos(a)))
                pts.append(int(_CY + r * math.sin(a)))
            segs.append(array("h", pts))
        return segs

    # ── Helpers de dibujo (clásico) ─────────────────────────────────────
    def _arc(self, frac, color, r_mid=None, thick=None):
        """Arco de munición: 360° = lleno. El vacío crece desde ARRIBA
        (0°) hacia abajo; el remanente queda centrado en la parte
        inferior (180°) del círculo."""
        if frac <= 0:
            return
        tft = self.tft
        half_span = 180.0 * min(1.0, frac)
        thick = thick or (_R_OUT - _R_IN) // 2
        r_mid = r_mid or (_R_OUT + _R_IN) // 2
        step = 2 if thick > 4 else 1.5
        a = -half_span
        while a <= half_span:
            rad = math.radians(a + 90.0)
            tft.ellipse(int(_CX + r_mid * math.cos(rad)),
                        int(_CY + r_mid * math.sin(rad)),
                        thick, thick, color, True)
            a += step

    def _cartridge(self, x, y, tip, case, horizontal=False):
        """Cartucho .50 BMG (~64 px de alto)."""
        tft = self.tft
        if not horizontal:
            tft.fill_rect(x - 12, y + 26, 24, 5, case)
            tft.fill_rect(x - 10, y - 2, 20, 28, case)
            tft.fill_rect(x - 9,  y - 5, 18, 3, case)
            tft.fill_rect(x - 8,  y - 8, 16, 3, case)
            tft.fill_rect(x - 6,  y - 14, 12, 6, case)
            tft.fill_rect(x - 6,  y - 20, 12, 6, tip)
            tft.fill_rect(x - 5,  y - 26, 10, 6, tip)
            tft.fill_rect(x - 4,  y - 30, 8, 4, tip)
            tft.fill_rect(x - 3,  y - 34, 6, 4, tip)
            tft.fill_rect(x - 1,  y - 38, 2, 4, tip)
            tft.vline(x - 7, y, 22, HILITE)
        else:
            tft.fill_rect(x - 31, y - 12, 5, 24, case)
            tft.fill_rect(x - 26, y - 10, 28, 20, case)
            tft.fill_rect(x + 2,  y - 8, 6, 16, case)
            tft.fill_rect(x + 8,  y - 6, 12, 12, tip)
            tft.fill_rect(x + 20, y - 4, 6, 8, tip)
            tft.fill_rect(x + 26, y - 2, 5, 4, tip)

    def _cartridge_row(self, alive):
        tip = COPPER if alive else GREY
        case = BRASS if alive else GREY
        x0 = _CX - _SLOT_DX
        self._cartridge(_CX, _ROW_Y, tip, case)
        self._cartridge(_CX + _SLOT_DX, _ROW_Y, tip, case)
        since = self.fire_ms(self._now)
        if since >= _ANIM_MS:
            self._cartridge(x0, _ROW_Y, tip, case)
            return
        k = since * _ANIM_STEPS // _ANIM_MS
        t = (k + 1) / _ANIM_STEPS
        jx = int(x0 - 50 * t)
        jy = int(_ROW_Y - 80 * t * (2.0 - t))
        if t < 0.85:
            self._cartridge(jx, jy, tip, case, horizontal=(k // 2) % 2 == 1)
        lv = min(3, int(t * 4))
        if alive:
            self._cartridge(x0, _ROW_Y, _COPPER_LV[lv], _BRASS_LV[lv])
        else:
            self._cartridge(x0, _ROW_Y, GREY, GREY)

    def _spinner(self, cx, cy, angle):
        r = 30
        for k in range(2):
            self._arrow_arc(cx, cy, r, angle + k * 180, 130, WHITE)

    def _arrow_arc(self, cx, cy, r, start_deg, span_deg, color):
        tft = self.tft
        a = 0
        while a <= span_deg:
            rad = math.radians(start_deg + a)
            tft.ellipse(int(cx + r * math.cos(rad)),
                        int(cy + r * math.sin(rad)), 3, 3, color, True)
            a += 6
        rad_end = math.radians(start_deg + span_deg)
        tip_x = cx + r * math.cos(rad_end)
        tip_y = cy + r * math.sin(rad_end)
        tang = math.radians(start_deg + span_deg + 90)
        for da in (-0.45, 0.45):
            bx = tip_x - 12 * math.cos(tang + da)
            by = tip_y - 12 * math.sin(tang + da)
            tft.line(int(tip_x), int(tip_y), int(bx), int(by), color)

    # ── Estilo 0: clásico ───────────────────────────────────────────────
    def _style_classic(self, current, maximum, reloading, reload_ms):
        frac = current / maximum
        if current <= 0:
            arc_color = RED if self._blink else BLACK
        else:
            arc_color = level_color(frac)
        self._arc(frac if current > 0 else 1.0, arc_color)
        if reloading:
            self._spinner(_CX, _ROW_Y - 2, (reload_ms * 2 // 3) % 360)
        else:
            self._cartridge_row(alive=current > 0)
        self.text("%d / %d" % (current, maximum), 136,
                  WHITE if current > 0 else RED, 3)

    # ── Estilo 1: cinta + anillo ────────────────────────────────────────
    def _scart(self, x, y, tracer):
        """Mini cartucho vertical (~38 px) para la cinta."""
        t = self.tft
        tip = TRACER if tracer else COPPER
        t.fill_rect(x - 1, y, 2, 3, tip)
        t.fill_rect(x - 2, y + 3, 4, 3, tip)
        t.fill_rect(x - 3, y + 6, 6, 4, tip)
        t.fill_rect(x - 3, y + 10, 6, 3, BRASS)
        t.fill_rect(x - 5, y + 13, 10, 2, BRASS)
        t.fill_rect(x - 5, y + 15, 10, 20, BRASS)
        t.fill_rect(x - 6, y + 35, 12, 3, BRASS)
        t.vline(x - 4, y + 16, 17, HILITE)

    def _casings_step(self, now):
        t = self.tft
        self._prune_casings(now)
        for c in self._casings:
            fx, fy = self._casing_pos(c, now)
            x, y = int(fx), int(fy)
            if (time.ticks_diff(now, c[0]) // 80) % 2:
                t.fill_rect(x - 9, y - 3, 18, 6, BRASS)
            else:
                t.fill_rect(x - 3, y - 9, 6, 18, BRASS)

    def _style_belt(self, current, maximum, reloading, reload_p, now):
        tft = self.tft
        n = 50
        shown = int(n * reload_p) if reloading else (
            round(current * n / maximum) if maximum != n else current)
        col = level_color(current / maximum)
        since = time.ticks_diff(now, self._fire_t)
        for i in range(n):
            spent = i < n - shown
            if not reloading and current <= 0:
                c = DRED if self._blink else DGREY
            elif not spent:
                c = TEAL if reloading else col
            elif i == n - shown - 1 and since < 250:
                c = WHITE
            else:
                c = DGREY
            tft.poly(0, 0, self._ring[i], c, True)

        val = shown if reloading else current
        self.text(str(val), 46, WHITE if (current > 0 or reloading) else RED,
                  5)
        self.text("RECARGANDO" if reloading else "/ %d  .50 BMG" % maximum,
                  92, TEAL if reloading else GREY, 1)

        # Mini cinta (paso 15 px) que entra al cajón por la derecha
        P, X0 = 15, 88
        pa = min(1.0, max(0.0, since / 120))
        cnt = current + (1 if pa < 1 else 0)
        sx = X0 - int(P * pa)
        if reloading:
            sx = X0 + int(150 * (1 - reload_p))
        first = (maximum - current) - (1 if pa < 1 else 0)   # índice absoluto
        for i in range(cnt):
            x = sx + i * P
            if x > 240:
                break
            tft.rect(x - 7, 129, P, 4, MGREY)
            tft.rect(x - 7, 139, P, 4, MGREY)
            self._scart(x, 112, (first + i) % 5 == 4)
        rk = 2 if since < 60 else 0
        tft.fill_rect(6 + rk, 129, 30, 8, CHAR)                 # cañón
        tft.fill_rect(34 + rk, 112, 44, 44, MGREY)              # cajón
        tft.fill_rect(34 + rk, 112, 44, 6, CHAR)
        tft.fill_rect(50 + rk, 152, 14, 4, CHAR)                # expulsión
        if since < 70:
            tft.ellipse(8, 133, 12, 6, FLASH, True)             # fogonazo
            tft.ellipse(6, 133, 4, 4, WHITE, True)
        self._casings_step(now)
        if current <= 0 and not reloading and self._blink:
            self.text("RECARGA S1", 134, RED, 1, 150)

    # ── Estilo 2: tambor ────────────────────────────────────────────────
    def _style_drum(self, current, maximum, reloading, reload_p, now):
        tft = self.tft
        frac = current / maximum
        col = level_color(frac)
        self._arc(frac if current > 0 else 1.0,
                  col if current > 0 else (RED if self._blink else BLACK),
                  r_mid=113, thick=3)
        CX, CY, R, N = _CX, 96, 54, 12
        st = 2 * math.pi / N
        since = time.ticks_diff(now, self._fire_t)
        p = min(1.0, max(0.0, since / 150))
        e = 1 - (1 - p) ** 3
        spin = (1 - (1 - reload_p) ** 3) * 2 * math.pi if reloading else 0
        tft.ellipse(CX, CY, R + 17, R + 17, BODY, True)
        tft.ellipse(CX, CY, R + 17, R + 17, CHAR, False)
        fired = maximum - current
        for j in range(-6, 7):
            k = fired + j
            a = -math.pi / 2 + (j + (1 - e)) * st + spin
            x = int(CX + R * math.cos(a))
            y = int(CY + R * math.sin(a))
            tft.ellipse(x, y, 12, 12, HOLE, True)
            if k < 0 or (k >= maximum and not reloading):
                continue
            if k < fired and not reloading:                 # vaina vacía
                tft.ellipse(x, y, 10, 10, BRASS_DIM, False)
                tft.ellipse(x, y, 3, 3, CHAR, True)
                continue
            tft.ellipse(x, y, 11, 11, BRASS, True)
            tft.ellipse(x, y, 8, 8, BRASS_RIM, False)
            tft.ellipse(x, y, 4, 4, SILVER, True)
            tft.ellipse(x, y, 1, 1, GREY, True)
            if k % 5 == 4:
                tft.ellipse(x, y, 11, 11, TRACER, False)
                tft.ellipse(x, y, 10, 10, TRACER, False)
        # Indicador de recámara (arriba) y destello al disparar
        tc = col if current > 0 else MGREY
        for i in range(8):
            tft.hline(CX - 6 + i * 6 // 8, CY - R - 24 + i, 12 - i * 12 // 8,
                      tc)
        if since < 90:
            tft.ellipse(CX, CY - R, 15, 15, FLASH, False)
            tft.ellipse(CX, CY - R, 16, 16, FLASH, False)
        # Cubo central: contador y cadencia
        tft.ellipse(CX, CY, 34, 34, color565(17, 17, 17), True)
        tft.ellipse(CX, CY, 34, 34, MGREY, False)
        num_c = WHITE if current > 0 else (RED if self._blink else DRED)
        self.text(str(current), CY - 18, num_c, 3)
        burst = since < 450 and self._rpm > 60
        sub = ("CARGANDO" if reloading else "%d rpm" % self._rpm if burst
               else "/ %d" % maximum)
        self.text(sub, CY + 12, TEAL if reloading else FLASH if burst
                  else GREY, 1)
        if current <= 0 and not reloading and self._blink:
            self.text("RECARGA S1", 156, RED, 1)

    # ── Render de la pantalla de munición ───────────────────────────────
    def busy(self, style, now):
        """True mientras la animación de disparo del estilo sigue en curso."""
        since = self.fire_ms(now)
        if style == STYLE_BELT:
            self._prune_casings(now)
            return since < _BELT_MS or len(self._casings) > 0
        return since < (_DRUM_MS if style == STYLE_DRUM else _ANIM_MS)

    def ammo(self, style, current, maximum, reloading=False, reload_ms=0,
             status="", status_col=GREY, now=0, blink=False):
        tft = self.tft
        self._now = now
        self._blink = blink
        maximum = max(1, maximum)
        reload_p = min(1.0, reload_ms / 1000) if reloading else 1.0

        if style == STYLE_CLASSIC and self.fire_ms(now) < _FLASH_MS:
            tft.fill(FLASHBG)
        else:
            tft.fill(BLACK)

        if style == STYLE_BELT:
            self._style_belt(current, maximum, reloading, reload_p, now)
        elif style == STYLE_DRUM:
            self._style_drum(current, maximum, reloading, reload_p, now)
        else:
            self._style_classic(current, maximum, reloading, reload_ms)

        # Estado del enlace / calibración (sin controles: la pantalla no es táctil)
        self.text(status, 180, status_col, 1)

    def splash(self):
        tft = self.tft
        tft.fill(BLACK)
        self._arc(1.0, GREY)
        self.text("M2-DAQ", 100, WHITE, 3)
        self.text("esperando datos", 140, GREY, 1)
        tft.show()
