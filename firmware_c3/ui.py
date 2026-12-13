# ui.py — Pantallita del C3 (solo salida: la pantalla NO es táctil).
#
# Todo el control lo hace la app de escritorio / el S3; el C3 solo muestra:
#   AMMO  · munición en el estilo elegido + estado de enlace/calibración
#   WIZ   · asistente de calibración en curso (paso, cuentas H/V, ESTABLE)
#   RES   · resultado OK / error; vuelve a AMMO tras RESULT_HOLD_MS
#   TEST  · PROBAR: posición del cursor calibrado en vivo (flag F_MONITOR)
#
# Solo se redibuja cuando cambia algo visible (ver _signature), para no
# saturar el SPI: el show() de 240×240×16 bit es la operación más cara.
#
# app-rust/src/c3screen.js es el port exacto de esta lógica: cualquier cambio
# aquí o en display.py se replica allí (lo verifican las pruebas golden).

import time
import config
import calproto as cp
import display as dsp
import linkproto as lp

SCR_AMMO, SCR_WIZ, SCR_RES, SCR_TEST = range(4)
_BLINK_MS = 350
_RELOAD_ANIM_MS = 1000


class UI:
    def __init__(self, disp):
        self.d = disp
        self.scr = SCR_AMMO
        self.style = self._load_style()
        self.cur = config.DEFAULT_MAX
        self.mx = config.DEFAULT_MAX
        self.reloading = False
        self._reload_t = 0
        self.link_ok = False
        self.have_data = False
        self.cal_flags = 0             # bits 1–4 del paquete de munición
        self.cal = None                # último estado 0xCA (dict)
        self.cal_raw = None            # el mismo paquete, para el espejo
        self._cal_t = 0
        self._res_t = 0
        self._last_sig = None

    # ── Persistencia del estilo (lo fija la app; se guarda para el arranque)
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
    def on_ammo(self, mx, cur, flags, now):
        if self.have_data and cur < self.cur:
            self.d.fire_animation(now)
        rl = bool(flags & 0x01)
        if rl and not self.reloading:
            self._reload_t = now
        self.reloading = rl
        self.cur, self.mx = cur, mx
        self.cal_flags = flags & 0x1E
        st = cp.style_from_flags(flags)
        if st != self.style:
            self.style = st
            self._save_style()
        self.have_data = True
        # Calibración activa (lanzada desde la app) → asistente
        if flags & 0x02 and self.scr == SCR_AMMO:
            self.scr = SCR_WIZ
            self._cal_t = now

    def on_cal(self, st, raw, now):
        state = st["state"]
        monitor = bool(st["flags"] & cp.F_MONITOR)
        self._cal_t = now
        # El S3 vuelve a IDLE antes de que se quite la pantalla de resultado:
        # se conserva el paquete del resultado (pantalla y espejo).
        if (self.scr == SCR_RES and not monitor
                and state not in (cp.ST_CAPTURE, cp.ST_OK, cp.ST_ERR)):
            return
        self.cal = st
        self.cal_raw = raw
        if state == cp.ST_CAPTURE:
            self.scr = SCR_WIZ
        elif monitor:
            self.scr = SCR_TEST
        elif state in (cp.ST_OK, cp.ST_ERR):
            if self.scr == SCR_WIZ:
                self.scr = SCR_RES
                self._res_t = now
            elif self.scr == SCR_TEST:
                self.scr = SCR_AMMO
        elif self.scr in (SCR_WIZ, SCR_TEST):
            self.scr = SCR_AMMO          # cancelado o terminado sin resultado

    def set_link(self, ok):
        self.link_ok = ok

    # ── Ciclo ───────────────────────────────────────────────────────────
    def step(self, now):
        if (self.scr == SCR_RES and
                time.ticks_diff(now, self._res_t) > config.RESULT_HOLD_MS):
            self.scr = SCR_AMMO
        # Asistente / PROBAR sin noticias: se perdió el aviso de fin
        if self.scr in (SCR_WIZ, SCR_TEST):
            stale = time.ticks_diff(now, self._cal_t) > config.CAL_STALE_MS
            still = self.scr == SCR_WIZ and self.cal_flags & 0x02
            if not self.link_ok or (stale and not still):
                self.scr = SCR_AMMO
        self.render(now)

    # ── Estado visible: si no cambia, no se redibuja ────────────────────
    def _status(self):
        if not self.link_ok:
            return "SIN ENLACE", dsp.RED
        if self.cal_flags & 0x04:
            return "ENLACE  CAL " + cp.MODEL_NAMES[self._model_code()], dsp.TEAL
        return "ENLACE  SIN CAL", dsp.AMBER

    def _model_code(self):
        """Modelo según los bits 3–4 de cal_flags (ESPNow)."""
        if self.cal_flags & 0x10:
            return cp.MODEL_CIL
        if self.cal_flags & 0x08:
            return cp.MODEL_TAN
        return cp.MODEL_LIN

    def _reload_ms(self, now):
        if not self.reloading:
            return 0
        return min(_RELOAD_ANIM_MS, max(0, time.ticks_diff(now, self._reload_t)))

    def _signature(self, now):
        s = self.scr
        if s == SCR_AMMO:
            blink = (now // _BLINK_MS) % 2 if self.cur <= 0 else 0
            return (s, self.style, self.cur, self.mx, self.reloading,
                    self.link_ok, self.cal_flags, blink,
                    self.d.busy(self.style, now))
        c = self.cal
        if c is None:
            return (s, None)
        if s == SCR_WIZ:
            return (s, c["n"], c["step"], c["enc_h"], c["enc_v"],
                    c["flags"], c["error"], (now // _BLINK_MS) % 2)
        if s == SCR_RES:
            return (s, c["state"], c["error"], c["n"], c["residual"],
                    c["flags"])
        return (s, c["flags"], c["u"], c["w"], self.cal_flags)     # SCR_TEST

    def render(self, now):
        d = self.d
        if not self.have_data and self.scr == SCR_AMMO:
            if self._last_sig != "splash":
                d.splash()
                self._last_sig = "splash"
            return
        sig = self._signature(now)
        animating = self.scr == SCR_AMMO and (
            self.reloading or d.busy(self.style, now))
        if sig == self._last_sig and not animating:
            return
        self._last_sig = sig
        self.draw(now)
        d.show()

    def draw(self, now):
        """Compone el fotograma en el framebuffer (sin enviarlo al panel)."""
        d = self.d
        if self.scr == SCR_AMMO:
            txt, col = self._status()
            d.ammo(self.style, self.cur, self.mx, self.reloading,
                   self._reload_ms(now), txt, col, now,
                   (now // _BLINK_MS) % 2 == 0)
            return
        d.clear()
        if self.scr == SCR_WIZ:
            self._wizard(now)
        elif self.scr == SCR_RES:
            self._result()
        else:
            self._test()

    # ── Espejo hacia la app ─────────────────────────────────────────────
    def status_key(self):
        """Cambia cuando conviene avisar ya (sin los contadores de tiempo)."""
        return (self.scr, self.style, self.cur, self.mx, self.reloading,
                self.link_ok, self.have_data, self.cal_flags, self.cal_raw)

    def status_packet(self, seq, now):
        bits = ((lp.B_HAVE_DATA if self.have_data else 0)
                | (lp.B_LINK_OK if self.link_ok else 0)
                | (lp.B_RELOADING if self.reloading else 0)
                | (lp.B_HAS_CAL if self.cal_raw else 0))
        d = self.d
        return lp.pack_status(seq, self.scr, self.style, bits, self.cal_flags,
                              self.cur, self.mx, d.fire_ms(now),
                              self._reload_ms(now), d._rpm, d._shots,
                              self.cal_raw)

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
        blink = (now // _BLINK_MS) % 2 == 0
        if c is None or c["state"] != cp.ST_CAPTURE:
            d.text("ESPERANDO S3...", 110, dsp.LGREY, 1)
            return
        n, step = c["n"], c["step"]
        name = cp.TARGET_NAMES.get(n, ("",) * 5)[min(step, n - 1)]
        d.text("PASO %d/%d  %s" % (step + 1, n, name), 26, dsp.LGREY, 1)
        self._mini(n, step, blink)
        d.text("H %+d  V %+d" % (c["enc_h"], c["enc_v"]), 110, dsp.WHITE, 1)
        stable = c["flags"] & cp.F_STABLE
        d.text("ESTABLE" if stable else "MOVIENDO...", 128,
               dsp.TEAL if stable else dsp.AMBER, 1)
        if c["error"] == cp.ERR_UNSTABLE:
            d.text("ARMA EN MOVIMIENTO", 146, dsp.AMBER, 1)
        d.text("CONTROL EN LA APP", 190, dsp.LGREY, 1)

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
        else:
            d.text("X", 44, dsp.TRACER, 5)
            e = c["error"]
            d.text(cp.ERR_TEXT[e] if e < len(cp.ERR_TEXT) else "ERROR", 104,
                   dsp.WHITE, 1)
            d.text("REPITE DESDE LA APP", 150, dsp.LGREY, 1)

    def _test(self):
        d = self.d
        c = self.cal
        d.text("PROBAR  " + cp.MODEL_NAMES[self._model_code()], 26, dsp.LGREY, 1)
        if not c["flags"] & cp.F_CALIBRATED:
            self._mini(0, 0, False)
            d.text("SIN CALIBRACION", 112, dsp.AMBER, 1)
        else:
            self._mini(0, 0, False, (c["u"], c["w"]))
            d.text("U %+.2f  W %+.2f" % (c["u"], c["w"]), 112, dsp.WHITE, 1)
            d.text("COMPARA MIRA Y CURSOR", 130, dsp.LGREY, 1)
