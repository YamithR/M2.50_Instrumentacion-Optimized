//! Enlace USB con el ESP32-S3: detección de puertos, handshake y lectura/escritura
//! en un hilo propio. Port de `usb_handler.py`.

use std::io::Write;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, Sender, TryRecvError};
use std::sync::Arc;
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use serde::Serialize;
use serialport::{ClearBuffer, SerialPort, SerialPortType};

use crate::protocol::{build_host_bye, build_keepalive, FrameParser, Item, HANDSHAKE, HANDSHAKE_ACK};

/// Espressif, CP210x, CH340, FTDI: se prueban primero.
const ESP32_VIDS: [u16; 4] = [0x303A, 0x10C4, 0x1A86, 0x0403];
const BAUD: u32 = 115_200;
const HANDSHAKE_WINDOW: Duration = Duration::from_secs(3);
/// Sin un solo paquete válido durante este tiempo → "stale" y nuevo handshake.
pub const SILENCE: Duration = Duration::from_millis(1000);
/// Latido hacia el S3 (firmware: config.USB_IDLE_MS = 3 s).
const KEEPALIVE: Duration = Duration::from_millis(1000);

/// Evento que sale del hilo de E/S hacia la interfaz.
#[derive(Clone, Debug)]
pub enum Event {
    Item(Item),
    Link(LinkState),
}

#[derive(Clone, Debug, Serialize)]
pub struct LinkState {
    /// connecting · connected · stale · failed · lost · stopped
    pub status: &'static str,
    pub detail: String,
}

impl LinkState {
    pub fn new(status: &'static str, detail: impl Into<String>) -> Self {
        Self {
            status,
            detail: detail.into(),
        }
    }
}

pub type Emit = Arc<dyn Fn(Event) + Send + Sync>;

/// Puertos candidatos, primero los de VID conocido de ESP32.
pub fn scan_ports() -> Vec<String> {
    let Ok(ports) = serialport::available_ports() else {
        return Vec::new();
    };
    let mut known = Vec::new();
    let mut others = Vec::new();
    for p in ports {
        match &p.port_type {
            SerialPortType::UsbPort(info) if ESP32_VIDS.contains(&info.vid) => known.push(p.port_name),
            _ => others.push(p.port_name),
        }
    }
    known.extend(others);
    known
}

/// Mango de la conexión: la interfaz envía comandos y la para con `stop`.
pub struct Connection {
    tx: Sender<Vec<u8>>,
    stop: Arc<AtomicBool>,
    up: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
}

impl Connection {
    /// Handshake hecho y puerto vivo.
    pub fn is_up(&self) -> bool {
        self.up.load(Ordering::SeqCst)
    }

    pub fn send(&self, data: Vec<u8>) -> Result<(), String> {
        self.tx.send(data).map_err(|_| "Conexión cerrada".to_string())
    }

    pub fn stop(&self) {
        self.stop.store(true, Ordering::SeqCst);
    }

    /// El hilo se entrega a la siguiente conexión, que lo espera para que el
    /// puerto quede libre (sin bloquear la interfaz).
    pub fn take_thread(&mut self) -> Option<JoinHandle<()>> {
        self.thread.take()
    }
}

impl Connection {
    /// Hilo de enlace genérico (USB o Bluetooth): `body` recibe la cola de
    /// comandos, la bandera de parada y la de "handshake hecho". Antes espera
    /// al hilo anterior (`after`) para que el puerto o el dispositivo queden libres.
    pub fn spawn<F>(name: &str, after: Option<JoinHandle<()>>, body: F) -> Connection
    where
        F: FnOnce(Receiver<Vec<u8>>, Arc<AtomicBool>, Arc<AtomicBool>) + Send + 'static,
    {
        let (tx, rx) = mpsc::channel::<Vec<u8>>();
        let stop = Arc::new(AtomicBool::new(false));
        let up = Arc::new(AtomicBool::new(false));
        let (stop_thread, up_thread) = (stop.clone(), up.clone());
        let thread = thread::Builder::new()
            .name(name.into())
            .spawn(move || {
                if let Some(old) = after {
                    let _ = old.join();
                }
                body(rx, stop_thread, up_thread)
            })
            .expect("no se pudo crear el hilo del enlace");
        Connection {
            tx,
            stop,
            up,
            thread: Some(thread),
        }
    }
}

/// Lanza el hilo de conexión. `hello` se envía justo tras el handshake.
pub fn connect(port: Option<String>, hello: Vec<Vec<u8>>, after: Option<JoinHandle<()>>, emit: Emit) -> Connection {
    Connection::spawn("usb-link", after, move |rx, stop, up| run(port, hello, rx, stop, up, emit))
}

fn run(
    port: Option<String>,
    hello: Vec<Vec<u8>>,
    rx: Receiver<Vec<u8>>,
    stop: Arc<AtomicBool>,
    up: Arc<AtomicBool>,
    emit: Emit,
) {
    emit(Event::Link(LinkState::new("connecting", "Buscando ESP32-S3…")));
    let candidates = match port {
        Some(p) => vec![p],
        None => scan_ports(),
    };
    if candidates.is_empty() {
        emit(Event::Link(LinkState::new("failed", "Sin puertos serie disponibles")));
        return;
    }
    let mut busy = Vec::new();
    for name in candidates {
        if stop.load(Ordering::SeqCst) {
            return;
        }
        let Ok(mut serial) = serialport::new(&name, BAUD)
            .timeout(Duration::from_millis(100))
            .open()
        else {
            busy.push(name);
            continue;
        };
        // El CDC del ESP32-S3 no entrega datos si el host no activa DTR
        // (pyserial lo hacía solo; serialport-rs no).
        let _ = serial.write_data_terminal_ready(true);
        if handshake(serial.as_mut(), &stop) {
            up.store(true, Ordering::SeqCst);
            emit(Event::Link(LinkState::new("connected", name.clone())));
            for data in &hello {
                let _ = serial.write_all(data);
            }
            read_loop(serial.as_mut(), &name, &rx, &stop, &emit);
            up.store(false, Ordering::SeqCst);
            if stop.load(Ordering::SeqCst) {
                let _ = serial.write_all(&build_host_bye());
                let _ = serial.flush();
            } else {
                emit(Event::Link(LinkState::new("lost", "USB desconectado")));
            }
            return;
        }
    }
    let detail = if busy.is_empty() {
        "Ningún ESP32-S3 respondió al handshake".to_string()
    } else {
        format!("Sin respuesta del ESP32-S3 (puertos ocupados: {})", busy.join(", "))
    };
    emit(Event::Link(LinkState::new("failed", detail)));
}

/// Envía 0xAA 0x55 y espera 0x55 0xAA durante ~3 s. Si el S3 ya estaba
/// emitiendo, el ACK llega mezclado entre frames: se acumula todo.
fn handshake(serial: &mut dyn SerialPort, stop: &AtomicBool) -> bool {
    let deadline = Instant::now() + HANDSHAKE_WINDOW;
    let mut buf: Vec<u8> = Vec::new();
    let _ = serial.clear(ClearBuffer::Input);
    while Instant::now() < deadline && !stop.load(Ordering::SeqCst) {
        if serial.write_all(&HANDSHAKE).is_err() {
            return false;
        }
        thread::sleep(Duration::from_millis(200));
        while serial.bytes_to_read().unwrap_or(0) > 0 && buf.len() < 64 * 1024 {
            let mut chunk = [0u8; 512];
            match serial.read(&mut chunk) {
                Ok(n) if n > 0 => buf.extend_from_slice(&chunk[..n]),
                _ => break,
            }
        }
        if buf.windows(2).any(|w| w == HANDSHAKE_ACK) {
            return true;
        }
        // Conservar solo la cola: el ACK puede quedar partido
        if buf.len() > 4096 {
            buf.drain(..buf.len() - 1);
        }
    }
    false
}

fn read_loop(serial: &mut dyn SerialPort, name: &str, rx: &Receiver<Vec<u8>>, stop: &AtomicBool, emit: &Emit) {
    let mut parser = FrameParser::default();
    let mut chunk = [0u8; 256];
    let mut last_item = Instant::now();
    let mut last_probe = Instant::now();
    let mut last_beat = Instant::now();
    let mut stale = false;
    while !stop.load(Ordering::SeqCst) {
        // Latido: el S3 sabe que la app USB sigue viva; si calla (cable
        // suelto sin despedida) vuelve a ofrecer el Bluetooth.
        if last_beat.elapsed() >= KEEPALIVE {
            last_beat = Instant::now();
            if serial.write_all(&build_keepalive()).is_err() {
                return;
            }
        }
        loop {
            match rx.try_recv() {
                Ok(data) => {
                    if serial.write_all(&data).is_err() {
                        return;
                    }
                }
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => return,
            }
        }
        // Leer lo que haya (sin esperar a llenar el búfer) para no añadir latencia
        let pending = serial.bytes_to_read().unwrap_or(0) as usize;
        let want = pending.clamp(1, chunk.len());
        match serial.read(&mut chunk[..want]) {
            Ok(0) => {}
            Ok(n) => {
                for item in parser.feed(&chunk[..n]) {
                    last_item = Instant::now();
                    if stale {
                        stale = false;
                        emit(Event::Link(LinkState::new("connected", name)));
                    }
                    emit(Event::Item(item));
                }
            }
            Err(e) if e.kind() == std::io::ErrorKind::TimedOut => {}
            Err(_) => return,
        }
        if last_item.elapsed() > SILENCE && last_probe.elapsed() > SILENCE {
            last_probe = Instant::now();
            if !stale {
                stale = true;
                emit(Event::Link(LinkState::new("stale", "El S3 no envía datos")));
            }
            if serial.write_all(&HANDSHAKE).is_err() {
                return;
            }
        }
    }
}
