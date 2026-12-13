"""Pruebas del motor de calibración (LIN / TAN / CIL) y de sus copias.

Ejecutar desde la raíz del repo:
    python -m unittest tests.test_calibration -v
"""

import math
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "firmware"))
sys.path.insert(0, os.path.join(ROOT, "firmware_c3"))

import calibration as cal   # noqa: E402
import calproto as cp       # noqa: E402

# ── Banco de pruebas: pared cilíndrica de radio R centrada en el arma ─────
R = 2.57                    # m, radio de la pared
HALF_ANG = math.radians(60) # semiángulo horizontal Θ
HH = 1.44                   # m, semialto de la pantalla
CPR = 2400                  # CPR real de los encoders
OFF_H, OFF_V = 1000, -300   # offset absoluto de las cuentas (re-centrado)
GRID = [-0.95 + 0.095 * i for i in range(21)]


def rig_counts(u, w, cpr_h=CPR, cpr_v=CPR):
    """Cuentas que leería el encoder para apuntar a (u, w) normalizado."""
    th = u * HALF_ANG                 # arco lineal sobre la pared
    tv = math.atan(w * HH / R)        # vertical: proyección
    return (round(th * cpr_h / (2 * math.pi)),
            round(tv * cpr_v / (2 * math.pi)))


def calibrate(model, used_cpr=CPR):
    m = cal.CalibrationModel(used_cpr, used_cpr, model=model)
    pts = []
    for tu, tw in cal.TARGETS[5]:
        h, v = rig_counts(tu * cal.EDGE_FRAC, tw * cal.EDGE_FRAC)
        pts.append((OFF_H + h, OFF_V + v))
    err = m.set_points(pts)
    assert err == cal.ERR_NONE, cal.ERR_TEXT[err]
    return m


def rms_pct(m):
    """RMS (% de la pantalla) sobre una rejilla del área visible."""
    acc, n = 0.0, 0
    for u in GRID:
        for w in GRID:
            h, v = rig_counts(u, w)
            r = m.map_to_norm(OFF_H + h, OFF_V + v)
            e = math.hypot(r[0] - u, r[1] - w) * 50.0
            acc += e * e
            n += 1
    return math.sqrt(acc / n)


class ModelCodes(unittest.TestCase):
    def test_codes_and_names(self):
        self.assertEqual(cal.MODEL_LINEAR, 0)
        self.assertEqual(cal.MODEL_TANGENTIAL, 1)
        self.assertEqual(cal.MODEL_CYLINDRICAL, 2)
        self.assertEqual(cal.MODEL_NAMES, ("LIN", "TAN", "CIL"))

    def test_norm_model_falls_back_to_tan(self):
        self.assertEqual(cal.norm_model(0), cal.MODEL_LINEAR)
        self.assertEqual(cal.norm_model(2), cal.MODEL_CYLINDRICAL)
        self.assertEqual(cal.norm_model(7), cal.MODEL_TANGENTIAL)
        self.assertEqual(cal.norm_model(True), cal.MODEL_TANGENTIAL)

    def test_set_model_accepts_cil(self):
        m = cal.CalibrationModel(model=cal.MODEL_LINEAR)
        m.set_model(2)
        self.assertEqual(m.model, cal.MODEL_CYLINDRICAL)

    def test_persistence_keeps_cil(self):
        m = calibrate(cal.MODEL_CYLINDRICAL)
        d = m.to_dict()
        self.assertEqual(d["model"], 2)
        r = cal.CalibrationModel()
        self.assertTrue(r.from_dict(d))
        self.assertEqual(r.model, cal.MODEL_CYLINDRICAL)
        self.assertTrue(r.calibrated)
        self.assertAlmostEqual(rms_pct(r), rms_pct(m), places=9)

    def test_atomic_save_and_load(self):
        m = calibrate(cal.MODEL_CYLINDRICAL)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "calibration.json")
            cal.save(m, path)
            r = cal.CalibrationModel()
            self.assertTrue(cal.load(r, path))
            self.assertEqual(r.model, cal.MODEL_CYLINDRICAL)


class Accuracy(unittest.TestCase):
    """Con la pared cilíndrica simulada, CIL debe ser el modelo exacto."""

    def test_cil_is_exact_on_cylinder(self):
        self.assertLess(rms_pct(calibrate(cal.MODEL_CYLINDRICAL)), 0.3)

    def test_tan_fails_on_cylinder(self):
        self.assertGreater(rms_pct(calibrate(cal.MODEL_TANGENTIAL)), 5.0)

    def test_lin_is_usable_on_cylinder(self):
        self.assertLess(rms_pct(calibrate(cal.MODEL_LINEAR)), 2.5)

    def test_cil_beats_tan_and_lin(self):
        cil = rms_pct(calibrate(cal.MODEL_CYLINDRICAL))
        self.assertLess(cil, rms_pct(calibrate(cal.MODEL_LINEAR)))
        self.assertLess(cil, rms_pct(calibrate(cal.MODEL_TANGENTIAL)))

    def test_cil_horizontal_cpr_error_is_exact(self):
        # En H, CIL usa θH lineal: un CPR erróneo solo escala θH y la
        # normalización sa absorbe el factor. El error no cambia nada.
        exact = rms_pct(calibrate(cal.MODEL_CYLINDRICAL, CPR))
        off_h = cal.CalibrationModel(2520, CPR, model=cal.MODEL_CYLINDRICAL)
        pts = []
        for tu, tw in cal.TARGETS[5]:
            h, v = rig_counts(tu * cal.EDGE_FRAC, tw * cal.EDGE_FRAC)
            pts.append((OFF_H + h, OFF_V + v))
        self.assertEqual(off_h.set_points(pts), cal.ERR_NONE)
        self.assertAlmostEqual(exact, rms_pct(off_h), places=9)

    def test_cil_vertical_cpr_error_is_small(self):
        # En V aparece tan(·): un CPR 5 % erróneo cambia el error unas
        # centésimas de %, muy por debajo del efecto sobre TAN.
        m = cal.CalibrationModel(CPR, 2520, model=cal.MODEL_CYLINDRICAL)
        pts = []
        for tu, tw in cal.TARGETS[5]:
            h, v = rig_counts(tu * cal.EDGE_FRAC, tw * cal.EDGE_FRAC)
            pts.append((OFF_H + h, OFF_V + v))
        self.assertEqual(m.set_points(pts), cal.ERR_NONE)
        self.assertLess(rms_pct(m), 0.3)

    def test_tan_depends_strongly_on_cpr(self):
        exact = rms_pct(calibrate(cal.MODEL_TANGENTIAL, CPR))
        off = rms_pct(calibrate(cal.MODEL_TANGENTIAL, 2520))
        self.assertGreater(abs(exact - off), 0.5)

    def test_set_cpr_refits_cil_without_repeating_points(self):
        m = calibrate(cal.MODEL_CYLINDRICAL, CPR)
        before = rms_pct(m)
        m.set_cpr(cpr_h=2520)
        self.assertTrue(m.calibrated)
        self.assertAlmostEqual(before, rms_pct(m), places=9)


class Features(unittest.TestCase):
    def test_cil_features_are_theta_and_tan_v(self):
        dh, dv = 300, -120
        a, b = cal.features(dh, dv, cal.MODEL_CYLINDRICAL, CPR, CPR)
        th = dh * 2 * math.pi / CPR
        tv = dv * 2 * math.pi / CPR
        self.assertAlmostEqual(a, th, places=12)
        self.assertAlmostEqual(b, math.tan(tv), places=12)

    def test_tan_features_unchanged(self):
        a, b = cal.features(300, -120, cal.MODEL_TANGENTIAL, CPR, CPR)
        th = 300 * 2 * math.pi / CPR
        tv = -120 * 2 * math.pi / CPR
        self.assertAlmostEqual(a, math.tan(th), places=12)
        self.assertAlmostEqual(b, math.tan(tv) / math.cos(th), places=12)


class Protocol(unittest.TestCase):
    def test_c3_constants_match_firmware(self):
        self.assertEqual(cp.F_TAN, cal.F_TAN)
        self.assertEqual(cp.F_CIL, cal.F_CIL)
        self.assertEqual(cp.F_MONITOR, cal.F_MONITOR)
        self.assertEqual(cp.F_STABLE, cal.F_STABLE)
        self.assertEqual(cp.F_CALIBRATED, cal.F_CALIBRATED)
        self.assertEqual(cp.MODEL_NAMES, cal.MODEL_NAMES)

    def test_session_flags_carry_cil(self):
        m = calibrate(cal.MODEL_CYLINDRICAL)
        s = cal.CalSession(m)
        fl = s.flags()
        self.assertTrue(fl & cal.F_CIL)
        self.assertFalse(fl & cal.F_TAN)
        self.assertTrue(fl & cal.F_CALIBRATED)

    def test_host_packet_round_trip_cil(self):
        m = calibrate(cal.MODEL_CYLINDRICAL)
        s = cal.CalSession(m)
        buf = cal.pack_host_state(s, OFF_H, OFF_V)
        d = cal.unpack_host_state(buf)
        self.assertIsNotNone(d)
        self.assertTrue(d["flags"] & cal.F_CIL)
        self.assertTrue(d["flags"] & cal.F_CALIBRATED)

    def test_style_bits_do_not_touch_model_bits(self):
        for style in range(3):
            f = cal.style_flags(style)
            self.assertEqual(f & 0x1F, 0, "estilo invade bits 0–4")
            self.assertEqual(cal.style_from_flags(f), style)

    def test_style_round_trip_and_clamp(self):
        self.assertEqual(cal.style_flags(0), 0x00)
        self.assertEqual(cal.style_flags(1), 0x20)
        self.assertEqual(cal.style_flags(2), 0x40)
        self.assertEqual(cal.style_from_flags(0x60), 0)   # 3 inválido → 0

    def test_c3_style_decoder_matches_firmware(self):
        for flags in range(256):
            self.assertEqual(cp.style_from_flags(flags),
                             cal.style_from_flags(flags), hex(flags))

    def test_mirror_is_byte_identical(self):
        a = os.path.join(ROOT, "firmware", "calibration.py")
        b = os.path.join(ROOT, "daq_app", "app", "calibration.py")
        with open(a, "rb") as fa, open(b, "rb") as fb:
            self.assertEqual(fa.read(), fb.read())



class CenterElevation(unittest.TestCase):
    """Pantalla cuyo centro no está a la altura del arma (geometría propia)."""

    def _counts(self, cpr, up_deg, u, w, model):
        d, half_w, half_h = 2.0, 1.0, 0.56
        x, y = u * half_w, w * half_h - d * math.tan(math.radians(up_deg))
        if model == cal.MODEL_CYLINDRICAL:
            th = u * math.atan(half_w / d)
            tv = math.atan2(y, d)
        else:
            th = math.atan2(x, d)
            tv = math.atan2(y, math.hypot(x, d))
        k = cpr / (2 * math.pi)
        return round(th * k), round(tv * k)

    def test_five_points_recover_elevation(self):
        for model in (cal.MODEL_TANGENTIAL, cal.MODEL_CYLINDRICAL):
            for up in (-20, -10, 0, 10, 20):
                m = cal.CalibrationModel(2400, 2400, model)
                pts = [self._counts(2400, up, tu * m.edge, tw * m.edge, model)
                       for tu, tw in cal.TARGETS[5]]
                self.assertEqual(m.set_points(pts), 0)
                for u in (-0.8, -0.3, 0.0, 0.5, 0.9):
                    for w in (-0.8, 0.0, 0.7):
                        g = m.map_to_norm(*self._counts(2400, up, u, w, model))
                        self.assertLess(math.hypot(g[0] - u, g[1] - w), 0.02,
                                        "model %d up %d" % (model, up))

if __name__ == "__main__":
    unittest.main()
