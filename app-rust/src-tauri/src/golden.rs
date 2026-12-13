//! Vectores dorados generados con el Python de referencia
//! (`tests/fixtures/gen_golden.py` → `golden.json`). Verifican que el port Rust
//! da los mismos rasgos, ajustes, mapeos y bytes 0xAC/0xCA que el firmware.

#![cfg(test)]

use crate::calibration::{self as cal, CalSession, CalibrationModel, EDGE_FRAC};
use serde_json::Value;

const GOLDEN: &str = include_str!("../tests/fixtures/golden.json");
const FLOAT_TOL: f64 = 1e-9;

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn close(a: f64, b: f64, what: &str) {
    assert!(
        (a - b).abs() <= FLOAT_TOL,
        "{what}: rust={a} python={b}"
    );
}

fn f64_of(v: &Value) -> f64 {
    v.as_f64().expect("número")
}

fn i64_of(v: &Value) -> i64 {
    v.as_i64().expect("entero")
}

#[test]
fn features_match_python() {
    let data: Value = serde_json::from_str(GOLDEN).unwrap();
    for e in data["features"].as_array().unwrap() {
        let model = i64_of(&e["model"]) as u8;
        let (a, b) = cal::features(i64_of(&e["dh"]), i64_of(&e["dv"]), model, 2400, 2400);
        close(a, f64_of(&e["f"][0]), "feature.a");
        close(b, f64_of(&e["f"][1]), "feature.b");
    }
}

#[test]
fn scenarios_match_python() {
    let data: Value = serde_json::from_str(GOLDEN).unwrap();
    for s in data["scenarios"].as_array().unwrap() {
        let name = s["name"].as_str().unwrap();
        let model = i64_of(&s["model"]) as u8;
        let mut m = CalibrationModel::new(
            i64_of(&s["cpr_h"]) as u32,
            i64_of(&s["cpr_v"]) as u32,
            model,
            EDGE_FRAC,
        );
        let pts: Vec<(i64, i64)> = s["points"]
            .as_array()
            .unwrap()
            .iter()
            .map(|p| (i64_of(&p[0]), i64_of(&p[1])))
            .collect();
        let err = m.set_points(&pts);
        assert_eq!(err as i64, i64_of(&s["err"]), "{name}: código de error");
        assert_eq!(m.calibrated(), s["calibrated"].as_bool().unwrap(), "{name}");
        close(m.residual, f64_of(&s["residual"]), &format!("{name}.residual"));

        for q in s["queries"].as_array().unwrap() {
            let (h, v) = (i64_of(&q["h"]), i64_of(&q["v"]));
            match (m.map_to_norm(h, v), q["uv"].as_array()) {
                (Some((u, w)), Some(uv)) => {
                    close(u, f64_of(&uv[0]), &format!("{name}.u@{h},{v}"));
                    close(w, f64_of(&uv[1]), &format!("{name}.w@{h},{v}"));
                }
                (None, None) => {}
                (got, want) => panic!("{name}: mapeo {got:?} vs {want:?}"),
            }
            match (m.map_to_hid(h, v), q["hid"].as_array()) {
                (Some((x, y)), Some(hid)) => {
                    assert_eq!(x as i64, i64_of(&hid[0]), "{name}.hid_x@{h},{v}");
                    assert_eq!(y as i64, i64_of(&hid[1]), "{name}.hid_y@{h},{v}");
                }
                (None, None) => {}
                (got, want) => panic!("{name}: hid {got:?} vs {want:?}"),
            }
        }
    }
}

#[test]
fn session_bytes_match_python_step_by_step() {
    let data: Value = serde_json::from_str(GOLDEN).unwrap();
    for s in data["sessions"].as_array().unwrap() {
        let name = s["name"].as_str().unwrap();
        let model = i64_of(&s["model"]) as u8;
        let mut sess = CalSession::new(CalibrationModel::new(2400, 2400, model, EDGE_FRAC));
        for (i, st) in s["steps"].as_array().unwrap().iter().enumerate() {
            let act = i64_of(&st["act"]) as u8;
            let (h, v) = (i64_of(&st["h"]), i64_of(&st["v"]));
            let stable = st["stable"].as_bool().unwrap();
            sess.action(act, h, v, stable);
            let ctx = format!("{name}[{i}]");
            assert_eq!(sess.state as i64, i64_of(&st["state"]), "{ctx} estado");
            assert_eq!(sess.error as i64, i64_of(&st["error"]), "{ctx} error");
            let host = cal::pack_host_state(&sess, h, v, stable, false);
            assert_eq!(hex(&host), st["host"].as_str().unwrap(), "{ctx} host 0xAC");
            let c3 = cal::pack_c3_state(&sess, h, v, stable, false);
            assert_eq!(hex(&c3), st["c3"].as_str().unwrap(), "{ctx} C3 0xCA");
        }
    }
}

#[test]
fn c3_state_round_trips() {
    let data: Value = serde_json::from_str(GOLDEN).unwrap();
    let s = &data["sessions"][0]["steps"][3];
    let bytes: Vec<u8> = (0..s["c3"].as_str().unwrap().len() / 2)
        .map(|i| u8::from_str_radix(&s["c3"].as_str().unwrap()[2 * i..2 * i + 2], 16).unwrap())
        .collect();
    let st = cal::unpack_c3_state(&bytes).expect("paquete 0xCA válido");
    assert_eq!(st.state as i64, i64_of(&s["state"]));
    assert_eq!(st.enc_h as i64, i64_of(&s["h"]));
    assert_eq!(st.enc_v as i64, i64_of(&s["v"]));
}
