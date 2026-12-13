//! Motor de calibración manual sin finales de carrera.
//!
//! Port línea a línea de `firmware/calibration.py` (fuente de verdad del S3).
//! Mismos modelos (LIN/TAN/CIL), mismos códigos de error y los mismos bytes
//! en los paquetes 0xAC (host, 22 B) y 0xCA (C3, 15 B). Los tests comparan
//! contra vectores generados con el Python (`tests/fixtures/golden.json`).
#![allow(dead_code)]

use serde::{Deserialize, Serialize};
use std::f64::consts::PI;
use std::path::Path;

// ── Modelos ──────────────────────────────────────────────────────────────
pub const MODEL_LINEAR: u8 = 0;
pub const MODEL_TANGENTIAL: u8 = 1;
pub const MODEL_CYLINDRICAL: u8 = 2;
pub const MODEL_NAMES: [&str; 3] = ["LIN", "TAN", "CIL"];

// ── Estados del asistente ────────────────────────────────────────────────
pub const ST_IDLE: u8 = 0;
pub const ST_CAPTURE: u8 = 1;
pub const ST_OK: u8 = 2;
pub const ST_ERR: u8 = 3;

// ── Códigos de resultado ─────────────────────────────────────────────────
pub const ERR_NONE: u8 = 0;
pub const ERR_SPAN: u8 = 1;
pub const ERR_ORDER: u8 = 2;
pub const ERR_SINGULAR: u8 = 3;
pub const ERR_NO_CAL: u8 = 4;
pub const ERR_UNSTABLE: u8 = 5;
pub const ERR_TEXT: [&str; 6] = [
    "OK",
    "RECORRIDO CORTO",
    "ESQUINAS MAL",
    "SINGULAR",
    "SIN CALIBRAR",
    "ARMA EN MOVIMIENTO",
];

// ── Acciones (arg de CMD_CAL_ACTION) ─────────────────────────────────────
pub const ACT_START_5: u8 = 1;
pub const ACT_START_3: u8 = 2;
pub const ACT_START_CENTER: u8 = 3;
pub const ACT_CONFIRM: u8 = 4;
pub const ACT_BACK: u8 = 5;
pub const ACT_CANCEL: u8 = 6;
pub const ACT_MONITOR_ON: u8 = 7;
pub const ACT_MONITOR_OFF: u8 = 8;

// ── Comandos USB (0xBB cmd arg) ──────────────────────────────────────────
pub const CMD_CAL_ACTION: u8 = 0x05;
pub const CMD_CAL_MODEL: u8 = 0x06;
pub const CMD_CAL_CPR_H_HI: u8 = 0x07;
pub const CMD_CAL_CPR_H_LO: u8 = 0x08;
pub const CMD_CAL_CPR_V_HI: u8 = 0x09;
pub const CMD_CAL_CPR_V_LO: u8 = 0x0A;

// ── Magics y tamaños de paquetes ─────────────────────────────────────────
pub const HOST_CAL_MAGIC: u8 = 0xAC;
pub const C3_CAL_MAGIC: u8 = 0xCA;
pub const HOST_CAL_SIZE: usize = 22;
pub const C3_CAL_SIZE: usize = 15;

// ── Bits de flags del estado de calibración ──────────────────────────────
pub const F_STABLE: u8 = 0x01;
pub const F_TAN: u8 = 0x02;
pub const F_CALIBRATED: u8 = 0x04;
pub const F_ACTIVE: u8 = 0x08;
pub const F_MONITOR: u8 = 0x10;
pub const F_CIL: u8 = 0x20;

// ── Estilo de munición del C3 (bits 5–6 de los flags ESPNow) ─────────────
pub const ESP_STYLE_SHIFT: u8 = 5;
pub const ESP_STYLE_MASK: u8 = 0x60;

// ── Parámetros ───────────────────────────────────────────────────────────
pub const EDGE_FRAC: f64 = 0.96;
pub const MIN_HALF: i64 = 10;
pub const STABLE_COUNTS: i64 = 2;
pub const STABLE_MS: u32 = 300;
pub const ANGLE_LIMIT: f64 = 1.3962634; // 80°
pub const HID_MAX: f64 = 32767.0;
pub const SCHEMA: u32 = 1;
pub const DEFAULT_CPR: u32 = 2400;

/// Objetivos normalizados (u, w) por número de puntos.
pub fn targets(n: u8) -> &'static [(i32, i32)] {
    match n {
        5 => &[(0, 0), (-1, -1), (1, -1), (1, 1), (-1, 1)],
        3 => &[(0, 0), (-1, -1), (1, 1)],
        _ => &[(0, 0)],
    }
}

pub fn target_names(n: u8) -> &'static [&'static str] {
    match n {
        5 => &["CENTRO", "SUP-IZQ", "SUP-DER", "INF-DER", "INF-IZQ"],
        3 => &["CENTRO", "SUP-IZQ", "INF-DER"],
        1 => &["CENTRO"],
        _ => &[],
    }
}

// ═════════════════════════════ Utilidades ═══════════════════════════════
pub fn clamp(x: f64, lo: f64, hi: f64) -> f64 {
    if x < lo {
        lo
    } else if x > hi {
        hi
    } else {
        x
    }
}

/// Recorte a int16 (igual que `clamp16` del firmware).
pub fn clamp16(x: i64) -> i16 {
    x.clamp(i16::MIN as i64, i16::MAX as i64) as i16
}

/// CRC-8 (polinomio 0x07, init 0x00), igual que el firmware.
pub fn crc8(data: &[u8]) -> u8 {
    let mut crc: u8 = 0;
    for &b in data {
        crc ^= b;
        for _ in 0..8 {
            crc = if crc & 0x80 != 0 {
                (crc << 1) ^ 0x07
            } else {
                crc << 1
            };
        }
    }
    crc
}

fn sign(x: i64) -> i64 {
    if x < 0 {
        -1
    } else {
        1
    }
}

/// Gauss con pivoteo parcial. `None` si la matriz es singular.
fn solve(m: &mut [[f64; 8]; 8], y: &mut [f64; 8]) -> Option<[f64; 8]> {
    const N: usize = 8;
    for i in 0..N {
        let mut p = i;
        for r in (i + 1)..N {
            if m[r][i].abs() > m[p][i].abs() {
                p = r;
            }
        }
        if m[p][i].abs() < 1e-12 {
            return None;
        }
        if p != i {
            m.swap(i, p);
            y.swap(i, p);
        }
        let piv = m[i][i];
        let mi = m[i];
        let yi = y[i];
        for r in (i + 1)..N {
            let f = m[r][i] / piv;
            if f != 0.0 {
                for c in i..N {
                    m[r][c] -= f * mi[c];
                }
                y[r] -= f * yi;
            }
        }
    }
    let mut x = [0.0f64; N];
    for i in (0..N).rev() {
        let mut s = y[i];
        for c in (i + 1)..N {
            s -= m[i][c] * x[c];
        }
        x[i] = s / m[i][i];
    }
    Some(x)
}

/// Código de modelo válido; cualquier otro valor se trata como TAN.
pub fn norm_model(model: u8) -> u8 {
    if model <= MODEL_CYLINDRICAL {
        model
    } else {
        MODEL_TANGENTIAL
    }
}

const TILT_MAX_DEG: i32 = 45;
const TILT_PRIOR: f64 = 0.01;

/// Rasgos a partir de cuentas relativas al punto Centro (arma nivelada).
pub fn features(dh: i64, dv: i64, model: u8, cpr_h: u32, cpr_v: u32) -> (f64, f64) {
    features_tilt(dh, dv, model, cpr_h, cpr_v, 0.0)
}

/// Como `features`, con la elevación (rad) del arma al apuntar al Centro.
pub fn features_tilt(dh: i64, dv: i64, model: u8, cpr_h: u32, cpr_v: u32, tilt: f64) -> (f64, f64) {
    if model == MODEL_LINEAR {
        return (dh as f64, dv as f64);
    }
    let th = clamp(dh as f64 * 2.0 * PI / cpr_h as f64, -ANGLE_LIMIT, ANGLE_LIMIT);
    let tv = clamp(dv as f64 * 2.0 * PI / cpr_v as f64 + tilt, -ANGLE_LIMIT, ANGLE_LIMIT);
    if model == MODEL_CYLINDRICAL {
        (th, tv.tan())
    } else {
        (th.tan(), tv.tan() / th.cos())
    }
}

/// Normalizado → coordenadas HID absolutas [0, 32767].
pub fn norm_to_hid(u: f64, w: f64) -> (u16, u16) {
    let x = ((clamp(u, -1.0, 1.0) + 1.0) * 0.5 * HID_MAX + 0.5) as u16;
    let y = ((clamp(w, -1.0, 1.0) + 1.0) * 0.5 * HID_MAX + 0.5) as u16;
    (x, y)
}

/// Recorridos y orden geométrico de los puntos capturados.
pub fn validate(points: &[(i64, i64)]) -> u8 {
    let n = points.len();
    if n != 3 && n != 5 {
        return ERR_ORDER;
    }
    let (hc, vc) = points[0];
    for &(h, v) in &points[1..] {
        if (h - hc).abs() < MIN_HALF || (v - vc).abs() < MIN_HALF {
            return ERR_SPAN;
        }
    }
    let sh: Vec<i64> = points.iter().map(|p| sign(p.0 - hc)).collect();
    let sv: Vec<i64> = points.iter().map(|p| sign(p.1 - vc)).collect();
    if n == 3 {
        if sh[1] == sh[2] || sv[1] == sv[2] {
            return ERR_ORDER;
        }
    } else {
        // TL(1) y BL(4) del mismo lado en H, opuestos a TR(2)/BR(3)
        if !(sh[1] == sh[4] && sh[2] == sh[3] && sh[1] != sh[2]) {
            return ERR_ORDER;
        }
        // TL(1)/TR(2) arriba, BR(3)/BL(4) abajo
        if !(sv[1] == sv[2] && sv[3] == sv[4] && sv[1] != sv[3]) {
            return ERR_ORDER;
        }
    }
    ERR_NONE
}

// ═════════════════════════════ Modelo ═══════════════════════════════════
#[derive(Clone, Copy, Debug)]
enum Fit {
    /// Calibración de 3 puntos: lineal por tramos (Sup-Izq y Inf-Der).
    Three { tl: (f64, f64), br: (f64, f64) },
    /// Calibración de 5 puntos: homografía 3×3 (8 incógnitas, h22 = 1).
    Five { sa: f64, sb: f64, hm: [f64; 8] },
}

#[derive(Clone, Debug)]
pub struct CalibrationModel {
    pub cpr_h: u32,
    pub cpr_v: u32,
    pub model: u8,
    pub edge: f64,
    pub points: Option<Vec<(i64, i64)>>,
    pub offset_h: i64,
    pub offset_v: i64,
    pub residual: f64,
    /// Elevación estimada del Centro (rad); solo TAN/CIL con 5 puntos.
    pub tilt: f64,
    fit: Option<Fit>,
}

impl Default for CalibrationModel {
    fn default() -> Self {
        Self::new(DEFAULT_CPR, DEFAULT_CPR, MODEL_TANGENTIAL, EDGE_FRAC)
    }
}

impl CalibrationModel {
    pub fn new(cpr_h: u32, cpr_v: u32, model: u8, edge: f64) -> Self {
        Self {
            cpr_h,
            cpr_v,
            model: norm_model(model),
            edge,
            points: None,
            offset_h: 0,
            offset_v: 0,
            residual: 0.0,
            tilt: 0.0,
            fit: None,
        }
    }

    pub fn calibrated(&self) -> bool {
        self.fit.is_some()
    }

    fn feat(&self, h: i64, v: i64) -> (f64, f64) {
        let (hc, vc) = self.points.as_ref().map_or((0, 0), |p| p[0]);
        features_tilt(h - hc, v - vc, self.model, self.cpr_h, self.cpr_v, self.tilt)
    }

    fn map_feat(fit: &Fit, edge: f64, a: f64, b: f64) -> (f64, f64) {
        match *fit {
            Fit::Three { tl, br } => {
                let u = if a * br.0 >= 0.0 {
                    edge * a / br.0
                } else {
                    -edge * a / tl.0
                };
                let w = if b * br.1 >= 0.0 {
                    edge * b / br.1
                } else {
                    -edge * b / tl.1
                };
                (u, w)
            }
            Fit::Five { sa, sb, hm } => {
                let a = a / sa;
                let b = b / sb;
                let mut d = hm[6] * a + hm[7] * b + 1.0;
                if -1e-9 < d && d < 1e-9 {
                    d = 1e-9;
                }
                (
                    (hm[0] * a + hm[1] * b + hm[2]) / d,
                    (hm[3] * a + hm[4] * b + hm[5]) / d,
                )
            }
        }
    }

    fn residual_of(&self, fit: &Fit) -> f64 {
        let pts = match &self.points {
            Some(p) => p,
            None => return 0.0,
        };
        let n = pts.len();
        let mut acc = 0.0;
        for (k, &(h, v)) in pts.iter().enumerate() {
            let (a, b) = self.feat(h, v);
            let (u, w) = Self::map_feat(fit, self.edge, a, b);
            let t = targets(n as u8)[k];
            let tu = t.0 as f64 * self.edge;
            let tw = t.1 as f64 * self.edge;
            acc += (u - tu) * (u - tu) + (w - tw) * (w - tw);
        }
        (acc / (2 * n) as f64).sqrt() * 50.0
    }

    /// Recalcula el ajuste (y la elevación del Centro). Con error deja el
    /// ajuste anterior intacto.
    fn refit(&mut self) -> u8 {
        if self.points.is_none() {
            self.fit = None;
            return ERR_NO_CAL;
        }
        let old = self.tilt;
        self.tilt = 0.0;
        let err = self.solve_fit();
        if err != ERR_NONE {
            self.tilt = old;
            return err;
        }
        let five = self.points.as_ref().is_some_and(|p| p.len() == 5);
        if five && self.model != MODEL_LINEAR {
            self.tilt = self.find_tilt();
            return self.solve_fit();
        }
        ERR_NONE
    }

    fn tilt_cost(&mut self, tilt: f64) -> f64 {
        self.tilt = tilt;
        if self.solve_fit() != ERR_NONE {
            return 1e18;
        }
        let p = TILT_PRIOR * tilt.to_degrees();
        self.residual * self.residual + p * p
    }

    /// Rejilla de 5° y bisección: la elevación que mejor explica los puntos.
    fn find_tilt(&mut self) -> f64 {
        let (mut best, mut best_c) = (0.0, self.tilt_cost(0.0));
        for d in (-TILT_MAX_DEG..=TILT_MAX_DEG).step_by(5) {
            let t = (d as f64).to_radians();
            let c = self.tilt_cost(t);
            if c < best_c {
                (best, best_c) = (t, c);
            }
        }
        let mut step = 5f64.to_radians();
        for _ in 0..7 {
            step *= 0.5;
            let mid = best;
            for t in [mid - step, mid + step] {
                let c = self.tilt_cost(t);
                if c < best_c {
                    (best, best_c) = (t, c);
                }
            }
        }
        best
    }

    fn solve_fit(&mut self) -> u8 {
        let pts = match &self.points {
            Some(p) => p.clone(),
            None => {
                self.fit = None;
                return ERR_NO_CAL;
            }
        };
        let f: Vec<(f64, f64)> = pts.iter().map(|&(h, v)| self.feat(h, v)).collect();
        let fit = if f.len() == 3 {
            let (tl, br) = (f[1], f[2]);
            if tl.0 == 0.0 || tl.1 == 0.0 || br.0 == 0.0 || br.1 == 0.0 {
                return ERR_SINGULAR;
            }
            Fit::Three { tl, br }
        } else {
            let sa = f.iter().fold(0.0f64, |m, p| m.max(p.0.abs()));
            let sb = f.iter().fold(0.0f64, |m, p| m.max(p.1.abs()));
            if sa == 0.0 || sb == 0.0 {
                return ERR_SINGULAR;
            }
            let mut m = [[0.0f64; 8]; 8];
            let mut y = [0.0f64; 8];
            for (k, fk) in f.iter().enumerate() {
                let a = fk.0 / sa;
                let b = fk.1 / sb;
                let t = targets(5)[k];
                let u = t.0 as f64 * self.edge;
                let w = t.1 as f64 * self.edge;
                let rows = [
                    ([a, b, 1.0, 0.0, 0.0, 0.0, -a * u, -b * u], u),
                    ([0.0, 0.0, 0.0, a, b, 1.0, -a * w, -b * w], w),
                ];
                for (row, tv) in rows {
                    for i in 0..8 {
                        let ri = row[i];
                        if ri == 0.0 {
                            continue;
                        }
                        y[i] += ri * tv;
                        for j in 0..8 {
                            m[i][j] += ri * row[j];
                        }
                    }
                }
            }
            match solve(&mut m, &mut y) {
                Some(hm) => Fit::Five { sa, sb, hm },
                None => return ERR_SINGULAR,
            }
        };
        self.fit = Some(fit);
        self.residual = self.residual_of(&fit);
        ERR_NONE
    }

    /// Fija los puntos capturados y ajusta. Con error restaura el estado previo.
    pub fn set_points(&mut self, points: &[(i64, i64)]) -> u8 {
        let err = validate(points);
        if err != ERR_NONE {
            return err;
        }
        let old = (
            self.points.clone(),
            self.offset_h,
            self.offset_v,
            self.fit,
            self.residual,
        );
        self.points = Some(points.to_vec());
        self.offset_h = 0;
        self.offset_v = 0;
        let err = self.refit();
        if err != ERR_NONE {
            self.points = old.0;
            self.offset_h = old.1;
            self.offset_v = old.2;
            self.fit = old.3;
            self.residual = old.4;
        }
        err
    }

    pub fn set_model(&mut self, model: u8) -> bool {
        self.model = norm_model(model);
        if self.points.is_some() && self.refit() != ERR_NONE {
            self.fit = None;
        }
        self.calibrated()
    }

    /// Cambia CPR (0 se ignora, como en el firmware) y reajusta.
    pub fn set_cpr(&mut self, cpr_h: Option<u32>, cpr_v: Option<u32>) -> bool {
        if let Some(h) = cpr_h.filter(|&c| c > 0) {
            self.cpr_h = h;
        }
        if let Some(v) = cpr_v.filter(|&c| c > 0) {
            self.cpr_v = v;
        }
        if self.points.is_some() && self.refit() != ERR_NONE {
            self.fit = None;
        }
        self.calibrated()
    }

    /// Re-centrado de 1 punto: traslación rígida en cuentas.
    pub fn recenter(&mut self, h: i64, v: i64) -> u8 {
        let Some(c) = self.points.as_ref().map(|p| p[0]) else {
            return ERR_NO_CAL;
        };
        if !self.calibrated() {
            return ERR_NO_CAL;
        }
        self.offset_h = h - c.0;
        self.offset_v = v - c.1;
        ERR_NONE
    }

    /// (enc_h, enc_v) → (u, w) normalizado, o None sin calibración.
    pub fn map_to_norm(&self, h: i64, v: i64) -> Option<(f64, f64)> {
        let fit = self.fit?;
        let (a, b) = self.feat(h - self.offset_h, v - self.offset_v);
        Some(Self::map_feat(&fit, self.edge, a, b))
    }

    pub fn map_to_hid(&self, h: i64, v: i64) -> Option<(u16, u16)> {
        self.map_to_norm(h, v).map(|(u, w)| norm_to_hid(u, w))
    }

    pub fn to_file(&self) -> CalFile {
        CalFile {
            schema: SCHEMA,
            model: Some(self.model),
            cpr_h: Some(self.cpr_h),
            cpr_v: Some(self.cpr_v),
            edge: Some(self.edge),
            points: Some(
                self.points
                    .as_ref()
                    .map(|p| p.iter().map(|&(h, v)| [h, v]).collect())
                    .unwrap_or_default(),
            ),
            offset: Some([self.offset_h, self.offset_v]),
        }
    }

    /// Carga un archivo; devuelve false si el esquema no coincide.
    pub fn load_from(&mut self, f: &CalFile) -> bool {
        if f.schema != SCHEMA {
            return false;
        }
        self.model = norm_model(f.model.unwrap_or(MODEL_TANGENTIAL));
        self.cpr_h = f.cpr_h.unwrap_or(self.cpr_h);
        self.cpr_v = f.cpr_v.unwrap_or(self.cpr_v);
        self.edge = f.edge.unwrap_or(self.edge);
        self.points = None;
        self.fit = None;
        let pts: Vec<(i64, i64)> = f
            .points
            .as_ref()
            .map(|p| p.iter().map(|q| (q[0], q[1])).collect())
            .unwrap_or_default();
        if !pts.is_empty() && self.set_points(&pts) == ERR_NONE {
            let off = f.offset.unwrap_or([0, 0]);
            self.offset_h = off[0];
            self.offset_v = off[1];
        }
        true
    }
}

/// Formato JSON persistido (mismo esquema que el Python).
#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct CalFile {
    pub schema: u32,
    #[serde(default)]
    pub model: Option<u8>,
    #[serde(default)]
    pub cpr_h: Option<u32>,
    #[serde(default)]
    pub cpr_v: Option<u32>,
    #[serde(default)]
    pub edge: Option<f64>,
    #[serde(default)]
    pub points: Option<Vec<[i64; 2]>>,
    #[serde(default)]
    pub offset: Option<[i64; 2]>,
}

/// Escritura atómica: archivo temporal + rename (sobrescribe en Windows).
pub fn save(model: &CalibrationModel, path: &Path) -> std::io::Result<()> {
    let tmp = path.with_extension("json.tmp");
    let json = serde_json::to_string(&model.to_file())
        .map_err(std::io::Error::other)?;
    std::fs::write(&tmp, json)?;
    std::fs::rename(&tmp, path)
}

pub fn load(model: &mut CalibrationModel, path: &Path) -> bool {
    let Ok(text) = std::fs::read_to_string(path) else {
        return false;
    };
    match serde_json::from_str::<CalFile>(&text) {
        Ok(f) => model.load_from(&f),
        Err(_) => false,
    }
}

// ═════════════════════════════ Estabilidad ══════════════════════════════
/// FIJAR solo se habilita con el arma quieta (±tol cuentas durante hold_ms).
#[derive(Clone, Debug)]
pub struct Stability {
    tol: i64,
    hold_ms: u32,
    h: Option<i64>,
    v: i64,
    still: u32,
}

impl Default for Stability {
    fn default() -> Self {
        Self {
            tol: STABLE_COUNTS,
            hold_ms: STABLE_MS,
            h: None,
            v: 0,
            still: 0,
        }
    }
}

impl Stability {
    pub fn update(&mut self, h: i64, v: i64, dt_ms: u32) {
        let moved = match self.h {
            None => true,
            Some(ph) => (h - ph).abs() > self.tol || (v - self.v).abs() > self.tol,
        };
        if moved {
            self.h = Some(h);
            self.v = v;
            self.still = 0;
        } else if self.still < 60_000 {
            self.still += dt_ms;
        }
    }

    pub fn stable(&self) -> bool {
        self.still >= self.hold_ms
    }
}

// ═════════════════════════════ Asistente ════════════════════════════════
#[derive(Clone, Debug)]
pub struct CalSession {
    pub model: CalibrationModel,
    pub state: u8,
    pub n: u8,
    pub step: u8,
    pub points: Vec<(i64, i64)>,
    pub error: u8,
}

impl CalSession {
    pub fn new(model: CalibrationModel) -> Self {
        Self {
            model,
            state: ST_IDLE,
            n: 0,
            step: 0,
            points: Vec::new(),
            error: ERR_NONE,
        }
    }

    pub fn active(&self) -> bool {
        self.state == ST_CAPTURE
    }

    fn finish(&mut self, err: u8) {
        self.error = err;
        self.state = if err != ERR_NONE { ST_ERR } else { ST_OK };
    }

    pub fn start(&mut self, n: u8) -> u8 {
        self.n = n;
        self.step = 0;
        self.points.clear();
        self.error = ERR_NONE;
        if n == 1 && !self.model.calibrated() {
            self.finish(ERR_NO_CAL);
        } else {
            self.state = ST_CAPTURE;
        }
        self.state
    }

    /// Objetivo actual en (u, w) normalizado durante la captura.
    pub fn target(&self) -> Option<(f64, f64)> {
        if !self.active() {
            return None;
        }
        let t = targets(self.n)[self.step as usize];
        Some((t.0 as f64 * self.model.edge, t.1 as f64 * self.model.edge))
    }

    pub fn target_name(&self) -> &'static str {
        target_names(self.n)
            .get(self.step as usize)
            .copied()
            .unwrap_or("")
    }

    pub fn confirm(&mut self, h: i64, v: i64, stable: bool) -> u8 {
        if !self.active() {
            return self.state;
        }
        if !stable {
            self.error = ERR_UNSTABLE;
            return self.state;
        }
        self.error = ERR_NONE;
        if self.n == 1 {
            let err = self.model.recenter(h, v);
            self.finish(err);
            return self.state;
        }
        self.points.push((h, v));
        self.step += 1;
        if self.step >= self.n {
            let pts = self.points.clone();
            let err = self.model.set_points(&pts);
            self.finish(err);
        }
        self.state
    }

    pub fn back(&mut self) {
        if !self.active() {
            return;
        }
        if self.step > 0 {
            self.step -= 1;
            self.points.pop();
            self.error = ERR_NONE;
        } else {
            self.cancel();
        }
    }

    pub fn cancel(&mut self) {
        self.state = ST_IDLE;
        self.step = 0;
        self.points.clear();
        self.error = ERR_NONE;
    }

    /// Despacha un ACT_*. Devuelve false si la acción no es de calibración.
    pub fn action(&mut self, act: u8, h: i64, v: i64, stable: bool) -> bool {
        match act {
            ACT_START_5 => {
                self.start(5);
            }
            ACT_START_3 => {
                self.start(3);
            }
            ACT_START_CENTER => {
                self.start(1);
            }
            ACT_CONFIRM => {
                self.confirm(h, v, stable);
            }
            ACT_BACK => self.back(),
            ACT_CANCEL => self.cancel(),
            _ => return false,
        }
        true
    }

    pub fn flags(&self, stable: bool, monitor: bool) -> u8 {
        let m = self.model.model;
        let mut f = 0u8;
        if stable {
            f |= F_STABLE;
        }
        if m == MODEL_TANGENTIAL {
            f |= F_TAN;
        }
        if m == MODEL_CYLINDRICAL {
            f |= F_CIL;
        }
        if self.model.calibrated() {
            f |= F_CALIBRATED;
        }
        if self.active() {
            f |= F_ACTIVE;
        }
        if monitor {
            f |= F_MONITOR;
        }
        f
    }

    /// (u, w) que sigue el cursor: el objetivo durante la captura y el mapeo
    /// calibrado en otro caso.
    pub fn cursor_norm(&self, h: i64, v: i64) -> Option<(f64, f64)> {
        self.target().or_else(|| self.model.map_to_norm(h, v))
    }
}

// ═════════════════════════════ Paquetes ═════════════════════════════════
/// Normalizado → int16 con 4 decimales (×10000), como en el firmware.
fn q(x: f64) -> i16 {
    let c = clamp(x, -3.2, 3.2);
    clamp16((c * 10000.0).round_ties_even() as i64)
}

/// S3 → C3 (15 B): magic, state, n<<4|step, flags, enc_h, enc_v, u, w,
/// error, residual×10, crc8.
pub fn pack_c3_state(sess: &CalSession, h: i64, v: i64, stable: bool, monitor: bool) -> [u8; 15] {
    let (u, w) = sess.cursor_norm(h, v).unwrap_or((0.0, 0.0));
    let res = ((sess.model.residual * 10.0 + 0.5) as i64).clamp(0, 255) as u8;
    let mut b = [0u8; 15];
    b[0] = C3_CAL_MAGIC;
    b[1] = sess.state;
    b[2] = ((sess.n & 0x0F) << 4) | (sess.step & 0x0F);
    b[3] = sess.flags(stable, monitor);
    b[4..6].copy_from_slice(&clamp16(h).to_be_bytes());
    b[6..8].copy_from_slice(&clamp16(v).to_be_bytes());
    b[8..10].copy_from_slice(&q(u).to_be_bytes());
    b[10..12].copy_from_slice(&q(w).to_be_bytes());
    b[12] = sess.error;
    b[13] = res;
    b[14] = crc8(&b[..14]);
    b
}

/// Estado que el C3 muestra (desempaquetado de 0xCA).
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
pub struct C3State {
    pub state: u8,
    pub n: u8,
    pub step: u8,
    pub flags: u8,
    pub enc_h: i16,
    pub enc_v: i16,
    pub u: f64,
    pub w: f64,
    pub error: u8,
    pub residual: f64,
}

pub fn unpack_c3_state(buf: &[u8]) -> Option<C3State> {
    if buf.len() != C3_CAL_SIZE || buf[0] != C3_CAL_MAGIC || crc8(&buf[..14]) != buf[14] {
        return None;
    }
    Some(C3State {
        state: buf[1],
        n: buf[2] >> 4,
        step: buf[2] & 0x0F,
        flags: buf[3],
        enc_h: i16::from_be_bytes([buf[4], buf[5]]),
        enc_v: i16::from_be_bytes([buf[6], buf[7]]),
        u: i16::from_be_bytes([buf[8], buf[9]]) as f64 / 10000.0,
        w: i16::from_be_bytes([buf[10], buf[11]]) as f64 / 10000.0,
        error: buf[12],
        residual: buf[13] as f64 / 10.0,
    })
}

/// S3 → host (22 B): magic, state, step, n, flags, error, cpr_h, cpr_v,
/// u, w, enc_h, enc_v, residual×100, schema, crc8.
pub fn pack_host_state(
    sess: &CalSession,
    h: i64,
    v: i64,
    stable: bool,
    monitor: bool,
) -> [u8; 22] {
    let m = &sess.model;
    let (u, w) = sess.cursor_norm(h, v).unwrap_or((0.0, 0.0));
    let res = ((m.residual * 100.0 + 0.5) as i64).clamp(0, 65535) as u16;
    let mut b = [0u8; 22];
    b[0] = HOST_CAL_MAGIC;
    b[1] = sess.state;
    b[2] = sess.step;
    b[3] = sess.n;
    b[4] = sess.flags(stable, monitor);
    b[5] = sess.error;
    b[6..8].copy_from_slice(&((m.cpr_h & 0xFFFF) as u16).to_be_bytes());
    b[8..10].copy_from_slice(&((m.cpr_v & 0xFFFF) as u16).to_be_bytes());
    b[10..12].copy_from_slice(&q(u).to_be_bytes());
    b[12..14].copy_from_slice(&q(w).to_be_bytes());
    b[14..16].copy_from_slice(&clamp16(h).to_be_bytes());
    b[16..18].copy_from_slice(&clamp16(v).to_be_bytes());
    b[18..20].copy_from_slice(&res.to_be_bytes());
    b[20] = SCHEMA as u8;
    b[21] = crc8(&b[..21]);
    b
}

/// Estado de calibración para la app (desempaquetado de 0xAC).
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
pub struct HostState {
    pub state: u8,
    pub step: u8,
    pub n: u8,
    pub flags: u8,
    pub error: u8,
    pub cpr_h: u16,
    pub cpr_v: u16,
    pub u: f64,
    pub w: f64,
    pub enc_h: i16,
    pub enc_v: i16,
    pub residual: f64,
    pub schema: u8,
}

pub fn unpack_host_state(buf: &[u8]) -> Option<HostState> {
    if buf.len() != HOST_CAL_SIZE || buf[0] != HOST_CAL_MAGIC || crc8(&buf[..21]) != buf[21] {
        return None;
    }
    let be16 = |i: usize| u16::from_be_bytes([buf[i], buf[i + 1]]);
    Some(HostState {
        state: buf[1],
        step: buf[2],
        n: buf[3],
        flags: buf[4],
        error: buf[5],
        cpr_h: be16(6),
        cpr_v: be16(8),
        u: be16(10) as i16 as f64 / 10000.0,
        w: be16(12) as i16 as f64 / 10000.0,
        enc_h: be16(14) as i16,
        enc_v: be16(16) as i16,
        residual: be16(18) as f64 / 100.0,
        schema: buf[20],
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn crc8_check_value() {
        // Vector estándar CRC-8 (poli 0x07, init 0): "123456789" → 0xF4
        assert_eq!(crc8(b"123456789"), 0xF4);
    }

    #[test]
    fn norm_model_falls_back_to_tan() {
        assert_eq!(norm_model(0), MODEL_LINEAR);
        assert_eq!(norm_model(2), MODEL_CYLINDRICAL);
        assert_eq!(norm_model(7), MODEL_TANGENTIAL);
    }

    #[test]
    fn validate_rejects_short_span() {
        let pts = [(0, 0), (-5, -50), (50, -50), (50, 50), (-50, 50)];
        assert_eq!(validate(&pts), ERR_SPAN);
    }

    #[test]
    fn validate_accepts_five_point_layout() {
        let pts = [(0, 0), (-500, -500), (500, -500), (500, 500), (-500, 500)];
        assert_eq!(validate(&pts), ERR_NONE);
    }

    #[test]
    fn set_points_restores_on_error() {
        let mut m = CalibrationModel::default();
        let good = [(0, 0), (-500, -500), (500, -500), (500, 500), (-500, 500)];
        assert_eq!(m.set_points(&good), ERR_NONE);
        let r = m.residual;
        // Puntos de 3 con orden incoherente: debe rechazar y conservar el ajuste
        assert_eq!(m.set_points(&[(0, 0), (-500, -500), (-400, -400)]), ERR_ORDER);
        assert!(m.calibrated());
        assert_eq!(m.residual, r);
    }

    #[test]
    fn stability_requires_hold_time() {
        let mut s = Stability::default();
        s.update(100, 100, 0);
        assert!(!s.stable());
        for _ in 0..10 {
            s.update(100, 100, 30);
        }
        assert!(s.stable());
        s.update(200, 100, 30);
        assert!(!s.stable());
    }

    #[test]
    fn cpr_zero_is_ignored() {
        let mut m = CalibrationModel::default();
        m.set_cpr(Some(0), Some(0));
        assert_eq!((m.cpr_h, m.cpr_v), (DEFAULT_CPR, DEFAULT_CPR));
    }
}
