//! Protocolo S3 ↔ host por USB.
//!
//! Port de `daq_app/app/connection/protocol.py`.
//!   · 0xAA  frame de datos (14 B, XOR)
//!   · 0xAC  estado de calibración (22 B, CRC-8)
//!   · 0xAD  espejo de la pantalla del C3 (40 B, CRC-8), ver firmware/linkproto.py
//!   · 0xBB cmd arg  comandos host → S3 (algunos de 6 B por el CPR)
#![allow(dead_code)]

use serde::Serialize;

use crate::calibration::{self as cal, HostState};

pub const FRAME_MAGIC: u8 = 0xAA;
pub const FRAME_SIZE: usize = 14;
pub const CMD_MAGIC: u8 = 0xBB;
pub const CMD_VALVE_PULSE: u8 = 0x01;
pub const CMD_SET_SENSORS: u8 = 0x02;
pub const CMD_ENC_H: u8 = 0x03;
pub const CMD_ENC_V: u8 = 0x04;
pub const CMD_C3_STYLE: u8 = 0x0B;
pub const CMD_HOST_BYE: u8 = 0x0C;
pub const CMD_KEEPALIVE: u8 = 0x0D;
pub const MIRROR_MAGIC: u8 = 0xAD;
pub const MIRROR_SIZE: usize = 40;
pub const STATUS_MAGIC: u8 = 0xC3;
pub const STATUS_SIZE: usize = 35;
const STATUS_VERSION: u8 = 1;
pub const HANDSHAKE: [u8; 2] = [0xAA, 0x55];
pub const HANDSHAKE_ACK: [u8; 2] = [0x55, 0xAA];

/// Frame de datos 0xAA (bits de `flags`: s1, s2, s3, valve_blocked, valve,
/// cal_active, modelo TAN, calibrado).
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
pub struct Frame {
    pub ts_ms: u32,
    pub s1: bool,
    pub s2: bool,
    pub s3: bool,
    pub valve_blocked: bool,
    pub valve: bool,
    pub enc_h: i16,
    pub enc_v: i16,
    pub rounds_fired: u16,
    pub magazine_max: u8,
    pub cal_active: bool,
    pub cal_model_tan: bool,
    pub calibrated: bool,
}

impl Frame {
    pub fn rounds_left(&self) -> u16 {
        (self.magazine_max as u16).saturating_sub(self.rounds_fired)
    }
}

/// Checksum XOR de todos los bytes.
pub fn checksum(data: &[u8]) -> u8 {
    data.iter().fold(0u8, |a, b| a ^ b)
}

pub fn parse_frame(raw: &[u8]) -> Option<Frame> {
    if raw.len() != FRAME_SIZE || raw[0] != FRAME_MAGIC || checksum(&raw[..13]) != raw[13] {
        return None;
    }
    let flags = raw[5];
    Some(Frame {
        ts_ms: u32::from_be_bytes([raw[1], raw[2], raw[3], raw[4]]),
        s1: flags & 0x01 != 0,
        s2: flags & 0x02 != 0,
        s3: flags & 0x04 != 0,
        valve_blocked: flags & 0x08 != 0,
        valve: flags & 0x10 != 0,
        enc_h: i16::from_be_bytes([raw[6], raw[7]]),
        enc_v: i16::from_be_bytes([raw[8], raw[9]]),
        rounds_fired: u16::from_be_bytes([raw[10], raw[11]]),
        magazine_max: raw[12],
        cal_active: flags & 0x20 != 0,
        cal_model_tan: flags & 0x40 != 0,
        calibrated: flags & 0x80 != 0,
    })
}

/// Estado de calibración listo para la interfaz.
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
pub struct CalState {
    pub state: u8,
    pub step: u8,
    pub n: u8,
    pub stable: bool,
    pub model_tan: bool,
    pub model_cil: bool,
    pub calibrated: bool,
    pub active: bool,
    pub monitor: bool,
    pub error: u8,
    pub cpr_h: u16,
    pub cpr_v: u16,
    pub u: f64,
    pub w: f64,
    pub enc_h: i16,
    pub enc_v: i16,
    pub residual: f64,
    /// 0 LIN · 1 TAN · 2 CIL
    pub model: u8,
}

impl From<HostState> for CalState {
    fn from(h: HostState) -> Self {
        let fl = h.flags;
        let model = if fl & cal::F_CIL != 0 {
            cal::MODEL_CYLINDRICAL
        } else if fl & cal::F_TAN != 0 {
            cal::MODEL_TANGENTIAL
        } else {
            cal::MODEL_LINEAR
        };
        CalState {
            state: h.state,
            step: h.step,
            n: h.n,
            stable: fl & cal::F_STABLE != 0,
            model_tan: fl & cal::F_TAN != 0,
            model_cil: fl & cal::F_CIL != 0,
            calibrated: fl & cal::F_CALIBRATED != 0,
            active: fl & cal::F_ACTIVE != 0,
            monitor: fl & cal::F_MONITOR != 0,
            error: h.error,
            cpr_h: h.cpr_h,
            cpr_v: h.cpr_v,
            u: h.u,
            w: h.w,
            enc_h: h.enc_h,
            enc_v: h.enc_v,
            residual: h.residual,
            model,
        }
    }
}

/// Paquete de calibración 0xCA tal como lo recibe el C3.
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
pub struct C3Cal {
    pub state: u8,
    pub step: u8,
    pub n: u8,
    pub flags: u8,
    pub enc_h: i16,
    pub enc_v: i16,
    pub u: f64,
    pub w: f64,
    pub error: u8,
    pub residual: f64,
}

pub fn parse_c3_cal(raw: &[u8]) -> Option<C3Cal> {
    if raw.len() != cal::C3_CAL_SIZE || raw[0] != cal::C3_CAL_MAGIC || cal::crc8(&raw[..14]) != raw[14] {
        return None;
    }
    let i16_at = |i: usize| i16::from_be_bytes([raw[i], raw[i + 1]]);
    Some(C3Cal {
        state: raw[1],
        n: raw[2] >> 4,
        step: raw[2] & 0x0F,
        flags: raw[3],
        enc_h: i16_at(4),
        enc_v: i16_at(6),
        u: i16_at(8) as f64 / 10000.0,
        w: i16_at(10) as f64 / 10000.0,
        error: raw[12],
        residual: raw[13] as f64 / 10.0,
    })
}

/// Lo que el C3 físico tiene en pantalla, reenviado por el S3.
#[derive(Clone, Copy, Debug, Default, PartialEq, Serialize)]
pub struct C3Mirror {
    /// El C3 reportó hace poco.
    pub alive: bool,
    /// Ha reportado alguna vez desde que arrancó el S3 (si no, no hay estado).
    pub seen: bool,
    pub age_ms: u16,
    pub scr: u8,
    pub style: u8,
    pub have_data: bool,
    pub link_ok: bool,
    pub reloading: bool,
    pub cal_flags: u8,
    pub cur: u16,
    pub mx: u16,
    pub fire_ms: u16,
    pub reload_ms: u16,
    pub rpm: u16,
    pub shots: u16,
    pub cal: Option<C3Cal>,
}

pub fn parse_mirror(raw: &[u8]) -> Option<C3Mirror> {
    if raw.len() != MIRROR_SIZE || raw[0] != MIRROR_MAGIC || cal::crc8(&raw[..39]) != raw[39] {
        return None;
    }
    let mut m = C3Mirror {
        alive: raw[1] & 0x01 != 0,
        seen: raw[1] & 0x02 != 0,
        age_ms: u16::from_be_bytes([raw[2], raw[3]]),
        ..C3Mirror::default()
    };
    if !m.seen {
        return Some(m);
    }
    let s = &raw[4..4 + STATUS_SIZE];
    if s[0] != STATUS_MAGIC || s[1] != STATUS_VERSION || cal::crc8(&s[..34]) != s[34] {
        return None;
    }
    let u16_at = |i: usize| u16::from_be_bytes([s[i], s[i + 1]]);
    let bits = s[5];
    m.scr = s[3];
    m.style = s[4];
    m.have_data = bits & 0x01 != 0;
    m.link_ok = bits & 0x02 != 0;
    m.reloading = bits & 0x04 != 0;
    m.cal_flags = s[6];
    m.cur = u16_at(7);
    m.mx = u16_at(9);
    m.fire_ms = u16_at(11);
    m.reload_ms = u16_at(13);
    m.rpm = u16_at(15);
    m.shots = u16_at(17);
    m.cal = if bits & 0x08 != 0 { parse_c3_cal(&s[19..34]) } else { None };
    Some(m)
}

/// Simulador: lo que el S3 enviaría al C3 por ESP-NOW.
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
pub struct SimC3 {
    pub mx: u16,
    pub cur: u16,
    pub flags: u8,
    pub cal: Option<C3Cal>,
}

/// Un paquete recibido: datos, calibración o nada.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Item {
    Frame(Frame),
    Cal(CalState),
    C3(C3Mirror),
    SimC3(SimC3),
}

/// Acumula bytes del stream y extrae frames válidos (0xAA y 0xAC).
#[derive(Default)]
pub struct FrameParser {
    buf: Vec<u8>,
}

impl FrameParser {
    pub fn feed(&mut self, data: &[u8]) -> Vec<Item> {
        self.buf.extend_from_slice(data);
        let mut out = Vec::new();
        while let Some(&first) = self.buf.first() {
            let size = match first {
                FRAME_MAGIC => FRAME_SIZE,
                cal::HOST_CAL_MAGIC => cal::HOST_CAL_SIZE,
                MIRROR_MAGIC => MIRROR_SIZE,
                _ => {
                    // Saltar hasta el siguiente magic conocido
                    let next = self.buf[1..]
                        .iter()
                        .position(|&b| b == FRAME_MAGIC || b == cal::HOST_CAL_MAGIC || b == MIRROR_MAGIC);
                    match next {
                        Some(i) => {
                            self.buf.drain(..i + 1);
                            continue;
                        }
                        None => {
                            self.buf.clear();
                            break;
                        }
                    }
                }
            };
            if self.buf.len() < size {
                break;
            }
            let item = match first {
                FRAME_MAGIC => parse_frame(&self.buf[..size]).map(Item::Frame),
                MIRROR_MAGIC => parse_mirror(&self.buf[..size]).map(Item::C3),
                _ => cal::unpack_host_state(&self.buf[..size]).map(|h| Item::Cal(h.into())),
            };
            match item {
                Some(it) => {
                    self.buf.drain(..size);
                    out.push(it);
                }
                None => {
                    // Magic falso → re-sincronizar
                    self.buf.remove(0);
                }
            }
        }
        out
    }
}

// ── Constructores de comandos host → S3 ─────────────────────────────────
pub fn build_valve_pulse(duration_ms: u32) -> Vec<u8> {
    let tens = ((duration_ms as f64 / 10.0).round_ties_even() as i64).clamp(1, 50) as u8;
    vec![CMD_MAGIC, CMD_VALVE_PULSE, tens]
}

pub fn build_sensor_override(s1: bool, s2: bool, s3: bool, enable: bool) -> Vec<u8> {
    let arg = (s1 as u8) | ((s2 as u8) << 1) | ((s3 as u8) << 2) | ((enable as u8) << 3);
    vec![CMD_MAGIC, CMD_SET_SENSORS, arg]
}

/// Delta (-128..127) inyectado en el contador H o V del encoder.
pub fn build_encoder_delta(axis_h: bool, delta: i32) -> Vec<u8> {
    let cmd = if axis_h { CMD_ENC_H } else { CMD_ENC_V };
    let d = delta.clamp(-128, 127);
    vec![CMD_MAGIC, cmd, (d + 128) as u8]
}

pub fn build_cal_action(act: u8) -> Vec<u8> {
    vec![CMD_MAGIC, cal::CMD_CAL_ACTION, act]
}

/// 0 LIN · 1 TAN · 2 CIL
pub fn build_cal_model(model: u8) -> Vec<u8> {
    vec![CMD_MAGIC, cal::CMD_CAL_MODEL, model]
}

pub fn build_c3_style(style: u8) -> Vec<u8> {
    vec![CMD_MAGIC, CMD_C3_STYLE, style % 3]
}

/// La app se va: el S3 sale del modo USB (deja de emitir y restaura Ctrl-C).
pub fn build_host_bye() -> Vec<u8> {
    vec![CMD_MAGIC, CMD_HOST_BYE, 0]
}

/// Latido de la app (1 s). El S3 no hace nada con él salvo anotar que la app
/// sigue al otro lado del USB.
pub fn build_keepalive() -> Vec<u8> {
    vec![CMD_MAGIC, CMD_KEEPALIVE, 0]
}

/// CPR no cabe en un byte: se envían HI y LO. El firmware lo aplica con LO.
pub fn build_cal_cpr(axis_h: bool, cpr: u32) -> Vec<u8> {
    let cpr = cpr.clamp(1, 65535) as u16;
    let (hi, lo) = if axis_h {
        (cal::CMD_CAL_CPR_H_HI, cal::CMD_CAL_CPR_H_LO)
    } else {
        (cal::CMD_CAL_CPR_V_HI, cal::CMD_CAL_CPR_V_LO)
    };
    vec![
        CMD_MAGIC,
        hi,
        (cpr >> 8) as u8,
        CMD_MAGIC,
        lo,
        (cpr & 0xFF) as u8,
    ]
}

#[cfg(test)]
mod tests {
    use super::*;

    fn frame_bytes(flags: u8, h: i16, v: i16, rounds: u16, mag: u8) -> Vec<u8> {
        let mut b = vec![FRAME_MAGIC, 0, 0, 1, 2, flags];
        b.extend_from_slice(&h.to_be_bytes());
        b.extend_from_slice(&v.to_be_bytes());
        b.extend_from_slice(&rounds.to_be_bytes());
        b.push(mag);
        let c = checksum(&b);
        b.push(c);
        b
    }

    #[test]
    fn parses_valid_frame() {
        let raw = frame_bytes(0x1F, -120, 340, 7, 50);
        let f = parse_frame(&raw).unwrap();
        assert!(f.s1 && f.s2 && f.s3 && f.valve_blocked && f.valve);
        assert_eq!((f.enc_h, f.enc_v), (-120, 340));
        assert_eq!(f.rounds_left(), 43);
        assert_eq!(f.ts_ms, 0x0000_0102);
    }

    #[test]
    fn rejects_bad_checksum() {
        let mut raw = frame_bytes(0, 0, 0, 0, 10);
        raw[13] ^= 0xFF;
        assert!(parse_frame(&raw).is_none());
    }

    #[test]
    fn parser_resyncs_after_garbage() {
        let mut p = FrameParser::default();
        let mut stream = vec![0x00, 0x11, 0x22];
        stream.extend(frame_bytes(0x02, 1, 2, 3, 4));
        let items = p.feed(&stream);
        assert_eq!(items.len(), 1);
        match items[0] {
            Item::Frame(f) => assert!(f.s2),
            _ => panic!("se esperaba frame"),
        }
    }

    #[test]
    fn parser_waits_for_partial_frames() {
        let raw = frame_bytes(0, 5, 5, 0, 50);
        let mut p = FrameParser::default();
        assert!(p.feed(&raw[..7]).is_empty());
        assert_eq!(p.feed(&raw[7..]).len(), 1);
    }

    /// Por Bluetooth el stream llega en notificaciones de tamaño MTU-3 (20 B
    /// sin negociar): los frames quedan partidos en cualquier punto.
    #[test]
    fn parser_reassembles_ble_sized_chunks() {
        let mut stream = Vec::new();
        for i in 0..30 {
            stream.extend(frame_bytes(0x01, i, -i, i as u16, 50));
            stream.extend(mirror_bytes(0x00, &[]));
        }
        for chunk in [1usize, 7, 20, 61, 244] {
            let mut p = FrameParser::default();
            let mut frames = 0;
            let mut mirrors = 0;
            for part in stream.chunks(chunk) {
                for it in p.feed(part) {
                    match it {
                        Item::Frame(_) => frames += 1,
                        Item::C3(_) => mirrors += 1,
                        _ => {}
                    }
                }
            }
            assert_eq!((frames, mirrors), (30, 30), "trozos de {chunk} B");
        }
    }

    #[test]
    fn cpr_command_splits_bytes() {
        assert_eq!(
            build_cal_cpr(true, 2400),
            vec![0xBB, 0x07, 0x09, 0xBB, 0x08, 0x60]
        );
    }

    #[test]
    fn encoder_delta_is_offset_by_128() {
        assert_eq!(build_encoder_delta(true, -1), vec![0xBB, 0x03, 127]);
        assert_eq!(build_encoder_delta(false, 500), vec![0xBB, 0x04, 255]);
    }

    #[test]
    fn valve_pulse_clamps_to_range() {
        assert_eq!(build_valve_pulse(0), vec![0xBB, 0x01, 1]);
        assert_eq!(build_valve_pulse(9999), vec![0xBB, 0x01, 50]);
    }

    fn mirror_bytes(flags: u8, status: &[u8]) -> Vec<u8> {
        let mut b = vec![MIRROR_MAGIC, flags, 0x01, 0x02];
        b.extend_from_slice(status);
        b.resize(MIRROR_SIZE - 1, 0);
        let c = cal::crc8(&b);
        b.push(c);
        b
    }

    /// Estados reales generados por firmware_c3/ui.py (tests/golden).
    #[test]
    fn mirror_matches_firmware_status_packets() {
        let golden: serde_json::Value =
            serde_json::from_str(include_str!("../../../tests/golden/c3_screen.json")).unwrap();
        let mut steps = 0;
        for sc in golden["scenarios"].as_array().unwrap() {
            for st in sc["steps"].as_array().unwrap() {
                let h = st["status"].as_str().unwrap();
                let status: Vec<u8> = (0..h.len())
                    .step_by(2)
                    .map(|i| u8::from_str_radix(&h[i..i + 2], 16).unwrap())
                    .collect();
                let mut p = FrameParser::default();
                let items = p.feed(&mirror_bytes(0x03, &status));
                let Some(Item::C3(m)) = items.first().copied() else {
                    panic!("espejo no reconocido");
                };
                assert!(m.alive && m.seen);
                assert_eq!(m.age_ms, 0x0102);
                assert_eq!(m.scr as i64, st["scr"].as_i64().unwrap());
                steps += 1;
            }
        }
        assert!(steps > 100);
    }

    #[test]
    fn mirror_without_c3_has_no_state() {
        let m = parse_mirror(&mirror_bytes(0x00, &[])).unwrap();
        assert!(!m.seen && !m.alive && m.cal.is_none());
    }

    #[test]
    fn style_command_wraps_modulo_three() {
        assert_eq!(build_c3_style(4), vec![0xBB, 0x0B, 1]);
    }
}
