//! Simulador del ESP32-S3 (máquina de estados del firmware: S1/S2/S3,
//! encoders, cargador y calibración). Port de `sim_engine.py`.
//!
//! Usa el mismo motor de calibración que el firmware, así que los resultados
//! y los bytes de estado coinciden con el hardware real.
#![allow(dead_code)]

use std::time::{Duration, Instant};

use crate::calibration::{self as cal, CalSession, CalibrationModel, Stability};
use crate::protocol::{self, CalState, Frame, Item, SimC3};

pub const PERIOD_MS: u32 = 20; // 50 Hz
pub const RELOAD_HOLD: Duration = Duration::from_millis(2500);
const CAL_RESULT_TIMEOUT: Duration = Duration::from_secs(3);
const CAL_EMIT_DIV: u8 = 5; // estado de calibración a 10 Hz
const RELOAD_SHOW: Duration = Duration::from_millis(1000); // igual que sensors.py
const MONITOR: Duration = Duration::from_millis(5000); // config.CAL_MONITOR_MS
const C3_NOTIFY: Duration = Duration::from_millis(500); // cal_ctrl.c3_packet
const C3_KEEPALIVE: Duration = Duration::from_millis(500);

pub struct Sim {
    // Entradas controlables
    pub s1: bool,
    pub s2: bool,
    pub s3: bool,
    pub enc_h: i64,
    pub enc_v: i64,
    pub magazine_max: u32,
    pub rate_rpm: u32,
    burst_active: bool,
    burst_phase_ms: u32,

    // Estado interno (réplica del firmware)
    rounds_fired: u32,
    valve_blocked: bool,
    s1_prev: bool,
    s3_prev: bool,
    s1_hold_start: Instant,
    s1_reloaded_this_hold: bool,
    manual_pulse_until: Option<Instant>,

    // Calibración
    pub cal: CalSession,
    stab: Stability,
    cpr_hi: [u8; 2], // [H, V] byte alto pendiente de su LO
    cal_key: Option<(u8, u8, u8)>,
    cal_key_t: Instant,
    cal_div: u8,

    /// Estilo de munición del C3 (lo fija la app).
    pub style: u8,
    reload_until: Option<Instant>,
    monitor_until: Option<Instant>,
    mon_prev: bool,
    notify_t: Instant,
    c3_last: Option<(u16, u16, u8)>,
    c3_last_t: Instant,
    c3_cal_t: Instant,

    t0: Instant,
}

/// Resultado de un tick: lo que hay que emitir a la interfaz.
pub struct Tick {
    pub items: Vec<Item>,
}

impl Sim {
    pub fn new(now: Instant) -> Self {
        Self {
            s1: false,
            s2: false,
            s3: false,
            enc_h: 0,
            enc_v: 0,
            magazine_max: 50,
            rate_rpm: 300,
            burst_active: false,
            burst_phase_ms: 0,
            rounds_fired: 0,
            valve_blocked: false,
            s1_prev: false,
            s3_prev: false,
            s1_hold_start: now,
            s1_reloaded_this_hold: false,
            manual_pulse_until: None,
            cal: CalSession::new(CalibrationModel::default()),
            stab: Stability::default(),
            cpr_hi: [0, 0],
            cal_key: None,
            cal_key_t: now,
            cal_div: 0,
            style: 0,
            reload_until: None,
            monitor_until: None,
            mon_prev: false,
            notify_t: now,
            c3_last: None,
            c3_last_t: now,
            c3_cal_t: now,
            t0: now,
        }
    }

    pub fn rounds_fired(&self) -> u32 {
        self.rounds_fired
    }

    pub fn valve_blocked(&self) -> bool {
        self.valve_blocked
    }

    /// Fija las balas actuales (restantes) directamente.
    pub fn set_current_rounds(&mut self, current: u32) {
        let current = current.min(self.magazine_max);
        self.rounds_fired = self.magazine_max - current;
        self.valve_blocked = self.rounds_fired >= self.magazine_max;
    }

    pub fn start_burst(&mut self) {
        self.burst_active = true;
        self.burst_phase_ms = 0;
    }

    pub fn stop_burst(&mut self) {
        self.burst_active = false;
        self.s3 = false;
    }

    /// Recarga instantánea desde el simulador.
    pub fn reload(&mut self) {
        self.reload_until = Some(Instant::now() + RELOAD_SHOW);
        self.rounds_fired = 0;
        self.valve_blocked = false;
        self.s1_prev = false;
        self.s1_reloaded_this_hold = false;
    }

    /// Pulso manual: cuenta la bala, bloquea si agota el cargador y mantiene
    /// la válvula activa durante `duration`.
    pub fn manual_pulse(&mut self, duration: Duration, now: Instant) {
        if self.valve_blocked || self.cal.active() {
            return;
        }
        self.rounds_fired += 1;
        if self.rounds_fired >= self.magazine_max {
            self.valve_blocked = true;
            return;
        }
        self.manual_pulse_until = Some(now + duration);
    }

    /// Mismos comandos que el firmware (0x05–0x0A). Devuelve el estado a emitir.
    pub fn handle_cal(&mut self, cmd: u8, arg: u8) -> CalState {
        match cmd {
            cal::CMD_CAL_ACTION => {
                if arg == cal::ACT_MONITOR_ON {
                    self.monitor_until = Some(Instant::now() + MONITOR);
                } else if arg == cal::ACT_MONITOR_OFF {
                    self.monitor_until = None;
                } else {
                    let (h, v, st) = (self.enc_h, self.enc_v, self.stab.stable());
                    self.cal.action(arg, h, v, st);
                }
            }
            cal::CMD_CAL_MODEL => {
                self.cal.model.set_model(arg);
            }
            cal::CMD_CAL_CPR_H_HI => self.cpr_hi[0] = arg,
            cal::CMD_CAL_CPR_V_HI => self.cpr_hi[1] = arg,
            cal::CMD_CAL_CPR_H_LO => {
                let c = ((self.cpr_hi[0] as u32) << 8) | arg as u32;
                self.cal.model.set_cpr(Some(c), None);
            }
            cal::CMD_CAL_CPR_V_LO => {
                let c = ((self.cpr_hi[1] as u32) << 8) | arg as u32;
                self.cal.model.set_cpr(None, Some(c));
            }
            _ => {}
        }
        self.cal_state()
    }

    /// Estado de calibración empaquetado y desempaquetado como en el hardware.
    pub fn cal_state(&self) -> CalState {
        let monitor = self.monitor(Instant::now());
        let bytes = cal::pack_host_state(&self.cal, self.enc_h, self.enc_v, self.stab.stable(), monitor);
        cal::unpack_host_state(&bytes)
            .expect("el paquete generado por el simulador siempre es válido")
            .into()
    }

    fn monitor(&self, now: Instant) -> bool {
        self.monitor_until.is_some_and(|t| now < t)
    }

    /// Lo que espnow_tx / cal_ctrl enviarían al C3 en este ciclo.
    fn c3_tx(&mut self, now: Instant) -> Option<SimC3> {
        let reloading = self.reload_until.is_some_and(|t| now < t);
        let model = self.cal.model.model;
        let flags = (reloading as u8)
            | if self.cal.active() { 0x02 } else { 0 }
            | if self.cal.model.calibrated() { 0x04 } else { 0 }
            | if model == cal::MODEL_TANGENTIAL { 0x08 } else { 0 }
            | if model == cal::MODEL_CYLINDRICAL { 0x10 } else { 0 }
            | ((self.style % 3) << cal::ESP_STYLE_SHIFT);
        let mx = self.magazine_max.min(u16::MAX as u32) as u16;
        let cur = self.magazine_max.saturating_sub(self.rounds_fired).min(u16::MAX as u32) as u16;

        let monitor = self.monitor(now);
        let busy = self.cal.state != cal::ST_IDLE || monitor || now.duration_since(self.notify_t) < C3_NOTIFY;
        let due = self.notify_t == now || now.duration_since(self.c3_cal_t) >= Duration::from_millis(100);
        let packet = if busy && due {
            self.c3_cal_t = now;
            let raw = cal::pack_c3_state(&self.cal, self.enc_h, self.enc_v, self.stab.stable(), monitor);
            protocol::parse_c3_cal(&raw)
        } else {
            None
        };

        let key = (mx, cur, flags);
        if packet.is_none() && Some(key) == self.c3_last && now.duration_since(self.c3_last_t) < C3_KEEPALIVE {
            return None;
        }
        self.c3_last = Some(key);
        self.c3_last_t = now;
        Some(SimC3 { mx, cur, flags, cal: packet })
    }

    /// Avanza un ciclo de 20 ms.
    pub fn tick(&mut self, now: Instant) -> Tick {
        let mut items = Vec::with_capacity(2);
        let (s1, s2) = (self.s1, self.s2);
        let mut s3 = self.s3;

        // Ráfaga: pulso S3 según la cadencia (rpm)
        if self.burst_active && self.rate_rpm > 0 {
            let cycle_ms = 60_000 / self.rate_rpm;
            self.burst_phase_ms = (self.burst_phase_ms + PERIOD_MS) % cycle_ms;
            s3 = self.burst_phase_ms < 60.min(cycle_ms / 2);
            if self.valve_blocked {
                self.stop_burst();
                s3 = false;
            }
        }

        // Válvula (idéntica al firmware)
        let s1_rising = s1 && !self.s1_prev;
        let s1_falling = !s1 && self.s1_prev;
        self.s1_prev = s1;
        let s3_rising = s3 && !self.s3_prev;
        self.s3_prev = s3;

        if s1_rising {
            self.s1_hold_start = now;
            self.s1_reloaded_this_hold = false;
        }
        if s1_falling {
            self.s1_reloaded_this_hold = false;
        }

        // Recarga por sostenimiento de S1
        if s1 && !self.s1_reloaded_this_hold && now.duration_since(self.s1_hold_start) >= RELOAD_HOLD {
            self.rounds_fired = 0;
            self.valve_blocked = false;
            self.s1_reloaded_this_hold = true;
            self.reload_until = Some(now + RELOAD_SHOW);
        }

        // Calibración: estabilidad, fin del resultado y bloqueo de válvula
        self.stab.update(self.enc_h, self.enc_v, PERIOD_MS);
        let mon = self.monitor(now);
        if mon != self.mon_prev {
            self.mon_prev = mon;
            self.notify_t = now;
        }
        let key = (self.cal.state, self.cal.step, self.cal.error);
        if Some(key) != self.cal_key {
            self.cal_key = Some(key);
            self.cal_key_t = now;
            self.notify_t = now;
        } else if matches!(self.cal.state, cal::ST_OK | cal::ST_ERR)
            && now.duration_since(self.cal_key_t) > CAL_RESULT_TIMEOUT
        {
            self.cal.cancel();
        }
        self.cal_div = (self.cal_div + 1) % CAL_EMIT_DIV;
        if self.cal_div == 0 {
            items.push(Item::Cal(self.cal_state()));
        }

        let fire_allowed = !self.valve_blocked && !self.cal.active();
        if fire_allowed && s3_rising {
            self.rounds_fired += 1;
            if self.rounds_fired >= self.magazine_max {
                self.valve_blocked = true;
            }
        }

        // Válvula como _valve_tick: sigue a S3 o al pulso manual; cerrada si
        // está bloqueada o en calibración.
        let manual_active = self.manual_pulse_until.is_some_and(|t| now < t);
        let valve = (s3 || manual_active) && !self.valve_blocked && !self.cal.active();

        let frame = Frame {
            ts_ms: now.duration_since(self.t0).as_millis() as u32,
            s1,
            s2,
            s3,
            valve_blocked: self.valve_blocked,
            valve,
            enc_h: self.enc_h.clamp(i16::MIN as i64, i16::MAX as i64) as i16,
            enc_v: self.enc_v.clamp(i16::MIN as i64, i16::MAX as i64) as i16,
            rounds_fired: self.rounds_fired.min(u16::MAX as u32) as u16,
            magazine_max: self.magazine_max.min(255) as u8,
            cal_active: self.cal.active(),
            cal_model_tan: self.cal.model.model == cal::MODEL_TANGENTIAL,
            calibrated: self.cal.model.calibrated(),
        };
        items.insert(0, Item::Frame(frame));
        if let Some(tx) = self.c3_tx(now) {
            items.push(Item::SimC3(tx));
        }
        Tick { items }
    }
}

/// Período del simulador como `Duration`.
pub fn period() -> Duration {
    Duration::from_millis(PERIOD_MS as u64)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shots_count_on_rising_edge_and_block_at_magazine() {
        let t0 = Instant::now();
        let mut s = Sim::new(t0);
        s.magazine_max = 2;
        let mut now = t0;
        for _ in 0..2 {
            s.s3 = true;
            s.tick(now);
            s.s3 = false;
            now += period();
            s.tick(now);
        }
        assert_eq!(s.rounds_fired(), 2);
        assert!(s.valve_blocked());
    }

    #[test]
    fn long_s1_hold_reloads() {
        let t0 = Instant::now();
        let mut s = Sim::new(t0);
        s.magazine_max = 1;
        s.s3 = true;
        s.tick(t0);
        s.s3 = false;
        assert!(s.valve_blocked());
        s.s1 = true;
        let mut now = t0;
        for _ in 0..200 {
            now += period();
            s.tick(now);
        }
        assert_eq!(s.rounds_fired(), 0);
        assert!(!s.valve_blocked());
    }

    #[test]
    fn cpr_bytes_set_model_cpr() {
        let mut s = Sim::new(Instant::now());
        s.handle_cal(cal::CMD_CAL_CPR_H_HI, 0x09);
        s.handle_cal(cal::CMD_CAL_CPR_H_LO, 0x60);
        assert_eq!(s.cal.model.cpr_h, 2400);
    }

    #[test]
    fn frames_are_valid_host_packets() {
        let t0 = Instant::now();
        let mut s = Sim::new(t0);
        let tick = s.tick(t0);
        assert!(matches!(tick.items[0], Item::Frame(_)));
    }
}
