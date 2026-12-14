//! Estado compartido y comandos Tauri que llama la interfaz.
//!
//! El modo es exclusivo: o hay enlace con el S3 (USB o Bluetooth, el mismo
//! `Connection` en `Backend.usb`) o hay simulador.

use std::path::PathBuf;
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter, Manager, State};

use crate::ble;
use crate::calibration as cal;
use crate::protocol::{self, Item};
use crate::sim::{self, Sim};
use crate::usb::{self, Connection, Emit, Event, LinkState};

const GITHUB_URL: &str = "https://github.com/YamithR";
const PORTFOLIO_URL: &str = "https://yamithr.github.io/C.V.-YamithR/";
const SETTINGS_FILE: &str = "settings.json";
const NO_LINK: &str = "Sin conexión: conecta el ESP32-S3 o activa el simulador";

#[derive(Default)]
pub struct Backend {
    usb: Option<Connection>,
    sim: Option<Arc<Mutex<Sim>>>,
    sim_stop: Option<Arc<AtomicBool>>,
    /// Hilo USB anterior, aún soltando el puerto.
    retired: Option<thread::JoinHandle<()>>,
    /// Estilo de munición del C3 (0 CLÁSICO · 1 CINTA · 2 TAMBOR)
    c3_style: u8,
}

#[derive(Default)]
pub struct AppState {
    backend: Mutex<Backend>,
    /// Sube en cada cambio de modo: los eventos de hilos anteriores se tiran.
    generation: Arc<Mutex<u64>>,
    settings_path: Mutex<Option<PathBuf>>,
}

impl AppState {
    fn lock(&self) -> MutexGuard<'_, Backend> {
        self.backend.lock().unwrap_or_else(|e| e.into_inner())
    }
}

#[derive(Serialize, Deserialize, Default)]
struct Settings {
    c3_style: u8,
}

#[derive(Serialize)]
pub struct AppInfo {
    name: &'static str,
    version: &'static str,
    github: &'static str,
    portfolio: &'static str,
}

/// Carga los ajustes persistidos al arrancar.
pub fn init(app: &AppHandle) -> Result<(), Box<dyn std::error::Error>> {
    let dir = app.path().app_data_dir()?;
    std::fs::create_dir_all(&dir)?;
    let path = dir.join(SETTINGS_FILE);
    let settings: Settings = std::fs::read_to_string(&path)
        .ok()
        .and_then(|t| serde_json::from_str(&t).ok())
        .unwrap_or_default();
    let state: State<AppState> = app.state();
    state.lock().c3_style = settings.c3_style % 3;
    *state.settings_path.lock().unwrap_or_else(|e| e.into_inner()) = Some(path);
    Ok(())
}

fn emit_event(app: &AppHandle, ev: Event) {
    let _ = match ev {
        Event::Item(Item::Frame(f)) => app.emit("frame", f),
        Event::Item(Item::Cal(c)) => app.emit("cal", c),
        Event::Item(Item::C3(c)) => app.emit("c3", c),
        Event::Item(Item::SimC3(c)) => app.emit("sim_c3", c),
        Event::Link(l) => app.emit("link", l),
    };
}

/// Emisor ligado a la generación actual: cuando cambia el modo, lo que aún
/// envíe un hilo viejo ya no llega a la interfaz.
fn emitter(app: &AppHandle, state: &AppState) -> Emit {
    let h = app.clone();
    let generation = state.generation.clone();
    let mine = *generation.lock().unwrap_or_else(|e| e.into_inner());
    Arc::new(move |ev| {
        let current = generation.lock().unwrap_or_else(|e| e.into_inner());
        if *current == mine {
            emit_event(&h, ev);
        }
    })
}

fn stop_all(b: &mut Backend, state: &AppState) {
    *state.generation.lock().unwrap_or_else(|e| e.into_inner()) += 1;
    if let Some(mut c) = b.usb.take() {
        c.stop();
        b.retired = c.take_thread().or(b.retired.take());
    }
    if let Some(flag) = b.sim_stop.take() {
        flag.store(true, Ordering::SeqCst);
    }
    b.sim = None;
}

/// Al cerrar la app: para todo y espera (con límite) a que el hilo USB envíe
/// la despedida; sin ella el S3 se queda en modo USB.
pub fn shutdown(app: &AppHandle) {
    let state = app.state::<AppState>();
    let thread = {
        let mut b = state.lock();
        stop_all(&mut b, &state);
        b.retired.take()
    };
    if let Some(t) = thread {
        let deadline = Instant::now() + Duration::from_millis(800);
        while !t.is_finished() && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(10));
        }
    }
}

/// Hilo del simulador: 50 Hz, emite frames, calibración y lo que iría al C3.
fn spawn_sim(emit: Emit, sim: Arc<Mutex<Sim>>, stop: Arc<AtomicBool>) {
    thread::Builder::new()
        .name("sim".into())
        .spawn(move || {
            let period = sim::period();
            while !stop.load(Ordering::SeqCst) {
                let started = Instant::now();
                let items = {
                    let mut s = sim.lock().unwrap_or_else(|e| e.into_inner());
                    s.tick(started).items
                };
                for it in items {
                    emit(Event::Item(it));
                }
                let elapsed = started.elapsed();
                if elapsed < period {
                    thread::sleep(period - elapsed);
                }
            }
        })
        .expect("no se pudo crear el hilo del simulador");
}

// ── Información y enlaces ────────────────────────────────────────────────
#[tauri::command]
pub fn app_info() -> AppInfo {
    AppInfo {
        name: "M2.50 DAQ",
        version: env!("CARGO_PKG_VERSION"),
        github: GITHUB_URL,
        portfolio: PORTFOLIO_URL,
    }
}

/// Abre solo los dos enlaces de "Acerca de" (lista fija, sin URL libres).
#[tauri::command]
pub fn open_link(kind: String) -> Result<(), String> {
    let url = match kind.as_str() {
        "github" => GITHUB_URL,
        "portfolio" => PORTFOLIO_URL,
        _ => return Err("enlace desconocido".into()),
    };
    // `explorer <url>` abre el navegador predeterminado sin invocar un shell.
    Command::new("explorer")
        .arg(url)
        .spawn()
        .map(|_| ())
        .map_err(|e| e.to_string())
}

#[tauri::command]
pub fn ports() -> Vec<String> {
    usb::scan_ports()
}

// ── Ajustes ──────────────────────────────────────────────────────────────
#[tauri::command]
pub fn set_c3_style(state: State<AppState>, style: u8) -> Result<(), String> {
    let style = style % 3;
    {
        let mut b = state.lock();
        b.c3_style = style;
        if let Some(sim) = &b.sim {
            sim.lock().unwrap_or_else(|e| e.into_inner()).style = style;
        }
        // También mientras conecta: la cola se vacía tras el saludo, así que
        // gana el último estilo elegido. Si el hilo ya murió no hay nada que hacer.
        if let Some(c) = &b.usb {
            let _ = c.send(protocol::build_c3_style(style));
        }
    }
    let path = state.settings_path.lock().unwrap_or_else(|e| e.into_inner()).clone();
    if let Some(path) = path {
        let text = serde_json::to_string(&Settings { c3_style: style }).map_err(|e| e.to_string())?;
        std::fs::write(&path, text).map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[tauri::command]
pub fn get_c3_style(state: State<AppState>) -> u8 {
    state.lock().c3_style
}

// ── Conexión ─────────────────────────────────────────────────────────────
#[tauri::command]
pub fn connect_usb(app: AppHandle, state: State<AppState>, port: Option<String>) -> Result<(), String> {
    let mut b = state.lock();
    stop_all(&mut b, &state);
    let after = b.retired.take();
    // El estilo guardado se sincroniza con el S3 en cuanto haya enlace
    let hello = vec![protocol::build_c3_style(b.c3_style)];
    b.usb = Some(usb::connect(port, hello, after, emitter(&app, &state)));
    Ok(())
}

/// Igual que `connect_usb`, pero por Bluetooth LE (S3 emparejado con PIN).
#[tauri::command]
pub fn connect_ble(app: AppHandle, state: State<AppState>) -> Result<(), String> {
    let mut b = state.lock();
    stop_all(&mut b, &state);
    let after = b.retired.take();
    let hello = vec![protocol::build_c3_style(b.c3_style)];
    b.usb = Some(ble::connect(hello, after, emitter(&app, &state)));
    Ok(())
}

#[tauri::command]
pub fn disconnect(app: AppHandle, state: State<AppState>) -> Result<(), String> {
    let mut b = state.lock();
    stop_all(&mut b, &state);
    emit_event(&app, Event::Link(LinkState::new("stopped", "Desconectado")));
    Ok(())
}

#[tauri::command]
pub fn start_sim(app: AppHandle, state: State<AppState>) -> Result<(), String> {
    let mut b = state.lock();
    stop_all(&mut b, &state);
    let mut fresh = Sim::new(Instant::now());
    fresh.style = b.c3_style;
    let sim = Arc::new(Mutex::new(fresh));
    let stop = Arc::new(AtomicBool::new(false));
    // Primero el aviso de modo (la interfaz limpia su estado) y luego los datos
    emit_event(&app, Event::Link(LinkState::new("simulator", "Simulador")));
    spawn_sim(emitter(&app, &state), sim.clone(), stop.clone());
    b.sim = Some(sim);
    b.sim_stop = Some(stop);
    Ok(())
}

#[tauri::command]
pub fn stop_sim(app: AppHandle, state: State<AppState>) -> Result<(), String> {
    disconnect(app, state)
}

// ── Calibración y disparo ────────────────────────────────────────────────
/// Canal USB solo si el handshake está hecho: nada de órdenes encoladas que
/// luego disparen la válvula por sorpresa.
fn usb_up(b: &Backend) -> Result<&Connection, String> {
    b.usb.as_ref().filter(|c| c.is_up()).ok_or_else(|| NO_LINK.to_string())
}

/// Envía un comando de calibración al simulador (motor local) o al S3 (USB).
fn with_target(
    app: &AppHandle,
    state: &State<AppState>,
    on_sim: impl FnOnce(&mut Sim),
    on_usb: impl FnOnce() -> Vec<u8>,
) -> Result<(), String> {
    let b = state.lock();
    if let Some(sim) = b.sim.clone() {
        drop(b);
        let cal_state = {
            let mut s = sim.lock().unwrap_or_else(|e| e.into_inner());
            on_sim(&mut s);
            s.cal_state()
        };
        let _ = app.emit("cal", cal_state);
        return Ok(());
    }
    usb_up(&b)?.send(on_usb())
}

#[tauri::command]
pub fn cal_action(app: AppHandle, state: State<AppState>, act: u8) -> Result<(), String> {
    with_target(
        &app,
        &state,
        |s| {
            s.handle_cal(cal::CMD_CAL_ACTION, act);
        },
        || protocol::build_cal_action(act),
    )
}

#[tauri::command]
pub fn cal_model(app: AppHandle, state: State<AppState>, model: u8) -> Result<(), String> {
    let model = cal::norm_model(model);
    with_target(
        &app,
        &state,
        |s| {
            s.handle_cal(cal::CMD_CAL_MODEL, model);
        },
        || protocol::build_cal_model(model),
    )
}

#[tauri::command]
pub fn set_cpr(app: AppHandle, state: State<AppState>, axis_h: bool, cpr: u32) -> Result<(), String> {
    let cpr = cpr.clamp(1, 65535);
    let (hi, lo) = if axis_h {
        (cal::CMD_CAL_CPR_H_HI, cal::CMD_CAL_CPR_H_LO)
    } else {
        (cal::CMD_CAL_CPR_V_HI, cal::CMD_CAL_CPR_V_LO)
    };
    with_target(
        &app,
        &state,
        |s| {
            s.handle_cal(hi, (cpr >> 8) as u8);
            s.handle_cal(lo, (cpr & 0xFF) as u8);
        },
        || protocol::build_cal_cpr(axis_h, cpr),
    )
}

#[tauri::command]
pub fn pulse(state: State<AppState>, ms: u32) -> Result<(), String> {
    let b = state.lock();
    if let Some(sim) = &b.sim {
        sim.lock()
            .unwrap_or_else(|e| e.into_inner())
            .manual_pulse(Duration::from_millis(ms as u64), Instant::now());
        return Ok(());
    }
    usb_up(&b)?.send(protocol::build_valve_pulse(ms))
}

#[tauri::command]
pub fn sensor_override(state: State<AppState>, s1: bool, s2: bool, s3: bool, enable: bool) -> Result<(), String> {
    let b = state.lock();
    if let Some(sim) = &b.sim {
        let mut s = sim.lock().unwrap_or_else(|e| e.into_inner());
        if enable {
            s.s1 = s1;
            s.s2 = s2;
            s.s3 = s3;
        }
        return Ok(());
    }
    usb_up(&b)?.send(protocol::build_sensor_override(s1, s2, s3, enable))
}

/// Mueve los encoders SOLO del simulador: en hardware alteraría el puntero HID
/// y una calibración en curso.
#[tauri::command]
pub fn encoder_delta(state: State<AppState>, axis_h: bool, delta: i32) -> Result<(), String> {
    let b = state.lock();
    let Some(sim) = &b.sim else {
        return Err("Solo disponible con el simulador".into());
    };
    let mut s = sim.lock().unwrap_or_else(|e| e.into_inner());
    if axis_h {
        s.enc_h += delta as i64;
    } else {
        s.enc_v += delta as i64;
    }
    Ok(())
}

/// Controles del simulador. Solo cambian los campos que llegan.
#[derive(Deserialize)]
pub struct SimControl {
    pub s1: Option<bool>,
    pub s2: Option<bool>,
    pub s3: Option<bool>,
    pub enc_h: Option<i64>,
    pub enc_v: Option<i64>,
    pub magazine: Option<u32>,
    pub rpm: Option<u32>,
    pub burst: Option<bool>,
    pub current_rounds: Option<u32>,
    pub reload: Option<bool>,
}

#[tauri::command]
pub fn sim_control(state: State<AppState>, ctl: SimControl) -> Result<(), String> {
    let b = state.lock();
    let Some(sim) = &b.sim else {
        return Err("El simulador no está activo".into());
    };
    let mut s = sim.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(v) = ctl.s1 {
        s.s1 = v;
    }
    if let Some(v) = ctl.s2 {
        s.s2 = v;
    }
    if let Some(v) = ctl.s3 {
        s.s3 = v;
    }
    if let Some(v) = ctl.enc_h {
        s.enc_h = v;
    }
    if let Some(v) = ctl.enc_v {
        s.enc_v = v;
    }
    if let Some(v) = ctl.magazine {
        s.magazine_max = v.clamp(1, 255);
    }
    if let Some(v) = ctl.rpm {
        s.rate_rpm = v.clamp(1, 1200);
    }
    if let Some(on) = ctl.burst {
        if on {
            s.start_burst();
        } else {
            s.stop_burst();
        }
    }
    if let Some(c) = ctl.current_rounds {
        s.set_current_rounds(c);
    }
    if ctl.reload == Some(true) {
        s.reload();
    }
    Ok(())
}
