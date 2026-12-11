# ui.py — Interfaz táctil de la pantallita C3 (munición + calibración).
#
# Pantallas:
#   AMMO  · munición en el estilo elegido; [CAL] abajo (mantener 0,7 s →
#           menú); zona OCULTA arriba (mantener 3 s → siguiente estilo).
#   MENU  · 5 PUNTOS · 3 PUNTOS · CENTRO · PROBAR · MODO LIN/TAN/CIL · SALIR
#   WIZ   · asistente guiado: paso n/N, mini-diagrama con el objetivo
#           parpadeando, cuentas H/V en vivo, "ESTABLE", FIJAR, <, X
#   RES   · resultado OK / error con su causa
#   TEST  · PROBAR: posición del cursor calibrado en vivo
#
# El S3 es la fuente de verdad del asistente: el C3 envía comandos 0xCB y
# dibuja lo que reporta el S3 en los paquetes 0xCA (si la calibración se
# lanza desde daq_app, la pantallita también la muestra).

import time
import config
import calproto as cp
import display as dsp

SCR_AMMO, SCR_MENU, SCR_WIZ, SCR_RES, SCR_TEST, SCR_RES_ERR = range(6)

# Regiones táctiles por pantalla: (id, x, y, w, h)
_REGIONS = {
    SCR_AMMO: (("hid", 50, 0, 140, 28), ("cal", 84, 182, 72, 34)),
    SCR_MENU: (("p5", 36, 50, 82, 56), ("p3", 122, 50, 82, 56),
               ("ce", 36, 112, 82, 56), ("te", 122, 112, 82, 56),
               ("mo", 46, 176, 72, 26), ("ex", 124, 176, 72, 26)),
    SCR_WIZ: (("fx", 60, 146, 120, 36), ("bk", 76, 190, 40, 22),
              ("cx", 124, 190, 40, 22)),
    SCR_RES: (("ok", 74, 160, 92, 28),),                   # resultado OK
    SCR_RES_ERR: (("rep", 52, 150, 64, 28), ("ex", 124, 150, 64, 28)),  # error
    SCR_TEST: (("tok", 62, 154, 52, 26), ("p5", 122, 154, 60, 26)),
}


def _hit(key, x, y):
    for rid, rx, ry, rw, rh in _REGIONS[key]:
        if rx <= x <= rx + rw and ry <= y <= ry + rh:
            return rid
    return None


class UI:
    def __init__(self, disp, touch, send_cmd):
        self.d = disp
        self.touch = touch
        self.send = send_cmd           # send(cmd, arg)
        self.scr = SCR_AMMO
        self.style = self._load_style()
        # Munición (paquete de 5 B)
        self.cur = config.DEFAULT_MAX
        self.mx = config.DEFAULT_MAX
        self.reloading = False
        self._reload_t = 0
        self.link_ok = False
        self.have_data = False
        self.cal_flags = 0             # bits 1–3 del paquete de munición
        # Calibración (paquete 0xCA)
        self.cal = None
        self._cal_t = 0
        self._pending = 0              # ticks del último comando sin respuesta
        self._want_n = 5
        self._monitor_t = 0
        # Táctil
        self._down = False
        self._t0 = 0
        self._id = None
        self._pos = (0, 0)
        self._used = False
        self._rel = 0
        self._toast = None
        self._toast_t = 0

    # ── Persistencia del estilo ─────────────────────────────────────────
    @staticmethod
    def _load_style():
        try:
            with open(config.STYLE_FILE) as f:
                return int(f.read().strip()) % 3
        except (OSError, ValueError):
            return dsp.STYLE_CLASSIC

    def _save_style(self):
        try:
            with open(config.STYLE_FILE, "w") as f:
                f.write(str(self.style))
        except OSError:
            pass

    # ── Entradas desde ESPNow ───────────────────────────────────────────
    def on_ammo(self, mx, cur, flags):
        if self.have_data and cur < self.cur:
            self.d.fire_animation()
        rl = bool(flags & 0x01)
        if rl and not self.reloading:
            self._reload_t = time.ticks_ms()
        self.reloading = rl
        self.cur, self.mx = cur, mx
        self.cal_flags = flags & 0x1E
        self.have_data = True
        # Calibración lanzada desde daq_app → mostrar el asistente
        if flags & 0x02 and self.scr in (SCR_AMMO, SCR_MENU):
            self.scr = SCR_WIZ
            self._pending = time.ticks_ms()

    def on_cal(self, st):
        self.cal = st
        self._cal_t = time.ticks_ms()
        self._pending = 0
        state = st["state"]
        if state == cp.ST_CAPTURE and self.scr in (SCR_AMMO, SCR_MENU,
                                                   SCR_RES):
            self.scr = SCR_WIZ
        elif self.scr == SCR_WIZ:
            if state in (cp.ST_OK, cp.ST_ERR):
                self.scr = SCR_RES
            elif state == cp.ST_IDLE:
                self.scr = SCR_AMMO          # cancelado (p. ej. desde la PC)

    def set_link(self, ok):
        self.link_ok = ok

    # ── Comandos ────────────────────────────────────────────────────────
    def _cmd(self, act):
        self.send(cp.CMD_CAL_ACTION, act)
        self._pending = time.ticks_ms()

    def toast(self, msg):
        self._toast = msg
        self._toast_t = time.ticks_ms()

    def _tap(self, rid):
        s = self.scr
        if s == SCR_AMMO:
            if rid == "cal":
                self.toast("MANTEN 0.7 s")
        elif s == SCR_MENU:
            if rid == "p5":
                self._start(5)
            elif rid == "p3":
                self._start(3)
            elif rid == "ce":
                self._start(1)
            elif rid == "te":
                self.scr = SCR_TEST
                self._monitor_t = 0
            elif rid == "mo":
                nxt = (self._model_code() + 1) % 3       # LIN → TAN → CIL
                self.send(cp.CMD_CAL_MODEL, nxt)
                self.cal_flags = ((self.cal_flags & ~0x18)
                                  | (0x08 if nxt == cp.MODEL_TAN else 0)
                                  | (0x10 if nxt == cp.MODEL_CIL else 0))
            elif rid == "ex":
                self.scr = SCR_AMMO
        elif s == SCR_WIZ:
            if rid == "fx":
                if self.cal and self.cal["flags"] & cp.F_STABLE:
                    self._cmd(cp.ACT_CONFIRM)
                else:
                    self.toast("ESPERA: ARMA QUIETA")
            elif rid == "bk":
                self._cmd(cp.ACT_BACK)
                if self.cal and self.cal["step"] == 0:
                    self.scr = SCR_MENU
            elif rid == "cx":
                self._cmd(cp.ACT_CANCEL)
                self.scr = SCR_AMMO
        elif s == SCR_RES:
            ok = self.cal and self.cal["state"] == cp.ST_OK
            if rid == "ok" and ok:
                self.scr = SCR_AMMO
            elif rid == "rep" and not ok:
                self._start(self._want_n)
            elif rid == "ex" and not ok:
                self.scr = SCR_AMMO
        elif s == SCR_TEST:
            if rid == "tok":
                self.send(cp.CMD_CAL_ACTION, cp.ACT_MONITOR_OFF)
                self.scr = SCR_AMMO
            elif rid == "p5":
                self.send(cp.CMD_CAL_ACTION, cp.ACT_MONITOR_OFF)
                self._start(5)

    def _start(self, n):
        self._want_n = n
        act = {5: cp.ACT_START_5, 3: cp.ACT_START_3, 1: cp.ACT_START_CENTER}[n]
        self.cal = None
        self._cmd(act)
        self.scr = SCR_WIZ

    # ── Táctil ──────────────────────────────────────────────────────────
    def _key(self):
        """Clave de regiones: RES con error usa otro juego de botones."""
        if self.scr == SCR_RES and not (self.cal and
                                        self.cal["state"] == cp.ST_OK):
            return SCR_RES_ERR
        return self.scr

    def _poll_touch(self, now):
        p = self.touch.read() if self.touch is not None else None
        if p is not None:
            self._rel = 0
            if not self._down:
                self._down = True
                self._t0 = now
                self._id = _hit(self._key(), p[0], p[1])
                self._used = False
            self._pos = p
            held = time.ticks_diff(now, self._t0)
            if not self._used and self.scr == SCR_AMMO:
                if self._id == "cal" and held >= config.CAL_HOLD_MS:
                    self._used = True
                    self.scr = SCR_MENU
                elif self._id == "hid" and held >= config.STYLE_HOLD_MS:
                    self._used = True
                    self.style = (self.style + 1) % 3
                    self._save_style()
                    self.toast("ESTILO: " + dsp.STYLE_NAMES[self.style])
        elif self._down:
            self._rel += 1
            if self._rel >= 2:                    # anti-rebote de liberación
                self._down = False
                if (not self._used and self._id is not None
                        and _hit(self._key(), *self._pos) == self._id):
                    self._tap(self._id)
                self._id = None

    def _progress(self, rid, hold_ms, now):
        if self._down and self._id == rid and not self._used:
            return time.ticks_diff(now, self._t0) / hold_ms
        return 0.0

    # ── Ciclo ───────────────────────────────────────────────────────────
    def step(self, now):
        self._poll_touch(now)
        # Sin respuesta del S3 a un comando del asistente
        if (self._pending and self.scr == SCR_WIZ
                and time.ticks_diff(now, self._pending) > config.S3_REPLY_MS):
            self._pending = 0
            if self.cal is None or self.cal["state"] != cp.ST_CAPTURE:
                self.toast("S3 NO RESPONDE")
                self.scr = SCR_MENU
        # PROBAR: mantener vivo el stream del S3
        if self.scr == SCR_TEST and (
                not self._monitor_t or time.ticks_diff(
                    now, self._monitor_t) > config.MONITOR_REFRESH_MS):
            self.send(cp.CMD_CAL_ACTION, cp.ACT_MONITOR_ON)
            self._monitor_t = now
        self.render(now)

    # ── Render ──────────────────────────────────────────────────────────
    def _model_code(self):
        """Modelo según los bits 3–4 de cal_flags (ESPNow)."""
        if self.cal_flags & 0x10:
            return cp.MODEL_CIL
        if self.cal_flags & 0x08:
            return cp.MODEL_TAN
        return cp.MODEL_LIN

    def _status(self):
        if not self.link_ok:
            return "SIN ENLACE", dsp.RED
        if self.cal_flags & 0x04:
            return ("ENLACE  CAL " + cp.MODEL_NAMES[self._model_code()]), dsp.TEAL
        return "ENLACE  SIN CAL", dsp.AMBER

    def render(self, now):
        d = self.d
        if not self.have_data and self.scr == SCR_AMMO:
            d.splash()
            return
        if self.scr == SCR_AMMO:
            txt, col = self._status()
            rp = 1.0
            if self.reloading:
                rp = min(1.0, time.ticks_diff(now, self._reload_t) / 1000)
            d.ammo(self.style, self.cur, self.mx, self.reloading, rp, txt,
                   col, self._progress("cal", config.CAL_HOLD_MS, now),
                   self._progress("hid", config.STYLE_HOLD_MS, now))
        else:
            d.clear()
            if self.scr == SCR_MENU:
                self._menu()
            elif self.scr == SCR_WIZ:
                self._wizard(now)
            elif self.scr == SCR_RES:
                self._result()
            else:
                self._test()
        if self._toast and time.ticks_diff(now, self._toast_t) < 1500:
            d.rbox(30, 104, 180, 30, dsp.CHAR, True)
            d.text(self._toast, 115, dsp.FLASH, 1)
        d.show()

    def _menu(self):
        d = self.d
        d.text("CALIBRACION", 28, dsp.LGREY, 1)
        d.button(36, 50, 82, 56, "5", dsp.TEALD, scale=3, sub="PUNTOS")
        d.button(122, 50, 82, 56, "3", dsp.DGREEN, scale=3, sub="PUNTOS")
        d.button(36, 112, 82, 56, "CENTRO", dsp.BLUE, scale=1, sub="1 PUNTO")
        d.button(122, 112, 82, 56, "PROBAR", dsp.CHAR, scale=1, sub="EN VIVO")
        d.button(46, 176, 72, 26, "MODO " + cp.MODEL_NAMES[self._model_code()],
                 dsp.CHAR)
        d.button(124, 176, 72, 26, "SALIR", border=dsp.MGREY, tc=dsp.LGREY)

    def _mini(self, n, step, blink, point=None):
        """Mini-diagrama 16:9 de la pantalla con los objetivos."""
        t = self.d.tft
        x0, y0, w, h = 70, 44, 100, 56
        t.rect(x0, y0, w, h, dsp.MGREY)
        e = cp.EDGE_FRAC
        for i, (tu, tw) in enumerate(cp.TARGETS.get(n, ())):
            px = int(x0 + (tu * e + 1) / 2 * w)
            py = int(y0 + (tw * e + 1) / 2 * h)
            if i < step:
                t.ellipse(px, py, 3, 3, dsp.TEALD, True)
            elif i == step and point is None:
                if blink:
                    t.ellipse(px, py, 5, 5, dsp.AMBER, True)
            else:
                t.ellipse(px, py, 3, 3, dsp.MGREY, False)
        if point is not None:
            u = max(-1.1, min(1.1, point[0]))
            v = max(-1.1, min(1.1, point[1]))
            t.ellipse(int(x0 + (u + 1) / 2 * w), int(y0 + (v + 1) / 2 * h),
                      3, 3, dsp.LBLUE, True)

    def _wizard(self, now):
        d = self.d
        c = self.cal
        blink = (now // 350) % 2 == 0
        if c is None or c["state"] != cp.ST_CAPTURE:
            d.text("ESPERANDO S3...", 110, dsp.LGREY, 1)
            d.button(124, 190, 40, 22, "X", border=dsp.REDD, tc=dsp.PINK)
            return
        n, step = c["n"], c["step"]
        name = cp.TARGET_NAMES.get(n, ("",) * 5)[min(step, n - 1)]
        d.text("PASO %d/%d  %s" % (step + 1, n, name), 26, dsp.LGREY, 1)
        self._mini(n, step, blink)
        d.text("H %+d  V %+d" % (c["enc_h"], c["enc_v"]), 110, dsp.WHITE, 1)
        stable = c["flags"] & cp.F_STABLE
        d.text("ESTABLE" if stable else "MOVIENDO...", 128,
               dsp.TEAL if stable else dsp.AMBER, 1)
        if stable:
            d.button(60, 146, 120, 36, "FIJAR", dsp.DGREEN, scale=2)
        else:
            d.button(60, 146, 120, 36, "FIJAR", dsp.CHAR, dsp.MGREY,
                     dsp.GREY, scale=2)
        if c["error"] == cp.ERR_UNSTABLE:
            d.text("ARMA EN MOVIMIENTO", 136, dsp.AMBER, 1)
        d.button(76, 190, 40, 22, "<", border=dsp.MGREY, tc=dsp.LGREY)
        d.button(124, 190, 40, 22, "X", border=dsp.REDD, tc=dsp.PINK)

    def _result(self):
        d = self.d
        c = self.cal or {"state": cp.ST_ERR, "error": 0, "residual": 0,
                         "flags": 0, "n": 0}
        ok = c["state"] == cp.ST_OK
        d._arc(1.0, dsp.TEALD if ok else dsp.TRACER, r_mid=113, thick=3)
        if ok:
            d.text("OK", 44, dsp.TEAL, 5)
            title = "RE-CENTRADO" if c["n"] == 1 else "CALIBRADO %d PTS" % c["n"]
            d.text(title, 98, dsp.WHITE, 1)
            m = (cp.MODEL_CIL if c["flags"] & cp.F_CIL
                 else cp.MODEL_TAN if c["flags"] & cp.F_TAN else cp.MODEL_LIN)
            d.text("MODELO " + cp.MODEL_NAMES[m], 118, dsp.LGREY, 1)
            if c["n"] == 5:
                d.text("RESIDUO %.1f %%" % c["residual"], 134, dsp.LGREY, 1)
            d.button(74, 160, 92, 28, "LISTO", dsp.BLUE, scale=2)
        else:
            d.text("X", 44, dsp.TRACER, 5)
            e = c["error"]
            d.text(cp.ERR_TEXT[e] if e < len(cp.ERR_TEXT) else "ERROR", 104,
                   dsp.WHITE, 1)
            d.button(52, 150, 64, 28, "REPETIR", dsp.DGREEN)
            d.button(124, 150, 64, 28, "SALIR", border=dsp.MGREY,
                     tc=dsp.LGREY)

    def _test(self):
        d = self.d
        c = self.cal
        d.text("PROBAR  " + cp.MODEL_NAMES[self._model_code()], 26, dsp.LGREY, 1)
        if c is None:
            d.text("ESPERANDO S3...", 110, dsp.LGREY, 1)
        elif not c["flags"] & cp.F_CALIBRATED:
            self._mini(0, 0, False)
            d.text("SIN CALIBRACION", 112, dsp.AMBER, 1)
        else:
            self._mini(0, 0, False, (c["u"], c["w"]))
            d.text("U %+.2f  W %+.2f" % (c["u"], c["w"]), 112, dsp.WHITE, 1)
            d.text("COMPARA MIRA Y CURSOR", 130, dsp.LGREY, 1)
        d.button(62, 154, 52, 26, "OK", dsp.BLUE)
        d.button(122, 154, 60, 26, "REHACER", dsp.CHAR)
