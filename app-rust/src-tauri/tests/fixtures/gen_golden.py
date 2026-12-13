"""Genera golden.json con el motor Python de referencia (firmware/calibration.py).

Uso (desde la raíz del repo):  python app-rust/src-tauri/tests/fixtures/gen_golden.py
Los tests de Rust (calibration.rs) deben reproducir estos valores exactamente
(bytes) o con tolerancia 1e-9 (floats).
"""
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
sys.path.insert(0, os.path.join(REPO, "firmware"))
import calibration as cal  # noqa: E402

FIVE = [(0, 0), (-600, -420), (580, -410), (590, 400), (-610, 405)]
THREE = [(0, 0), (-600, -420), (590, 400)]


def hexs(b):
    return bytes(b).hex()


def scenario(name, model, cpr_h, cpr_v, pts):
    m = cal.CalibrationModel(cpr_h, cpr_v, model)
    err = m.set_points(pts)
    queries = [(0, 0), (-300, 120), (450, -200), (-600, -420), (700, 500)]
    q_out = []
    for h, v in queries:
        r = m.map_to_norm(h, v)
        hid = m.map_to_hid(h, v)
        q_out.append({
            "h": h, "v": v,
            "uv": list(r) if r else None,
            "hid": list(hid) if hid else None,
        })
    return {
        "name": name, "model": model, "cpr_h": cpr_h, "cpr_v": cpr_v,
        "points": [list(p) for p in pts], "err": err,
        "calibrated": m.calibrated, "residual": m.residual,
        "queries": q_out,
    }


def session(name, model, steps):
    """Replica una sesión de asistente paso a paso y guarda los bytes."""
    m = cal.CalibrationModel(2400, 2400, model)
    s = cal.CalSession(m)
    out = []
    for st in steps:
        s.action(st["act"], st["h"], st["v"], st["stable"])
        out.append({
            "act": st["act"], "h": st["h"], "v": st["v"], "stable": st["stable"],
            "state": s.state, "error": s.error,
            "host": hexs(cal.pack_host_state(s, st["h"], st["v"], st["stable"], False)),
            "c3": hexs(cal.pack_c3_state(s, st["h"], st["v"], st["stable"], False)),
        })
    return {"name": name, "model": model, "steps": out}


def main():
    data = {
        "features": [],
        "scenarios": [],
        "sessions": [],
    }
    # Rasgos (cuentas relativas → features)
    for model in (0, 1, 2):
        for dh, dv in [(0, 0), (240, -120), (-1300, 800), (9000, -9000)]:
            f = cal.features(dh, dv, model, 2400, 2400)
            data["features"].append({"model": model, "dh": dh, "dv": dv,
                                     "f": list(f)})
    data["scenarios"].append(scenario("five_tan", 1, 2400, 2400, FIVE))
    data["scenarios"].append(scenario("five_lin", 0, 2400, 2400, FIVE))
    data["scenarios"].append(scenario("five_cil", 2, 2400, 2400, FIVE))
    data["scenarios"].append(scenario("five_cil_cpr_skew", 2, 2400, 2000, FIVE))
    # Arma 20° por debajo del centro: ejercita la estimación de elevación
    tilted = [(0, 0), (-171, -81), (171, -81), (171, 100), (-171, 100)]
    data["scenarios"].append(scenario("five_tan_tilt", 1, 2400, 2400, tilted))
    data["scenarios"].append(scenario("five_cil_tilt", 2, 2400, 2400, tilted))
    data["scenarios"].append(scenario("three_tan", 1, 2400, 2400, THREE))
    data["scenarios"].append(scenario("span_error", 1, 2400, 2400,
                                      [(0, 0), (-5, -5), (5, 5), (6, 6), (-6, -6)]))

    steps = [
        {"act": cal.ACT_START_5, "h": 0, "v": 0, "stable": True},
        {"act": cal.ACT_CONFIRM, "h": 0, "v": 0, "stable": False},
        {"act": cal.ACT_CONFIRM, "h": 0, "v": 0, "stable": True},
        {"act": cal.ACT_CONFIRM, "h": -600, "v": -420, "stable": True},
        {"act": cal.ACT_BACK, "h": 0, "v": 0, "stable": True},
        {"act": cal.ACT_CONFIRM, "h": -600, "v": -420, "stable": True},
        {"act": cal.ACT_CONFIRM, "h": 580, "v": -410, "stable": True},
        {"act": cal.ACT_CONFIRM, "h": 590, "v": 400, "stable": True},
        {"act": cal.ACT_CONFIRM, "h": -610, "v": 405, "stable": True},
    ]
    data["sessions"].append(session("five_tan_session", 1, steps))
    data["sessions"].append(session("recenter_no_cal", 1, [
        {"act": cal.ACT_START_CENTER, "h": 10, "v": 10, "stable": True}]))

    path = os.path.join(HERE, "golden.json")
    with open(path, "w") as f:
        json.dump(data, f, indent=1)
    print("escrito", path, "escenarios:", len(data["scenarios"]),
          "sesiones:", len(data["sessions"]))


if __name__ == "__main__":
    main()
