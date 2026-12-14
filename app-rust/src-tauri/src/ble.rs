//! Enlace Bluetooth LE con el ESP32-S3 (firmware/ble_link.py).
//!
//! El S3 expone un "UART por BLE" (Nordic UART Service): por TX (notify)
//! llegan exactamente los mismos bytes que por USB y por RX (write) se mandan
//! los mismos comandos. Así se reutilizan `FrameParser`, el handshake y los
//! estados de enlace de `usb.rs`.
//!
//! El S3 exige emparejamiento con PIN: hasta que Windows lo empareja, no
//! entrega comandos ni emite datos, y el handshake no recibe respuesta.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, TryRecvError};
use std::sync::Arc;
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use btleplug::api::{Central, Characteristic, Manager as _, Peripheral as _, ScanFilter, WriteType};
use btleplug::platform::{Manager, Peripheral};
use futures::StreamExt;
use uuid::Uuid;

use crate::protocol::{build_host_bye, FrameParser, HANDSHAKE, HANDSHAKE_ACK};
use crate::usb::{Connection, Emit, Event, LinkState, SILENCE};

pub const DEVICE_NAME: &str = "M250-S3";
const NUS_SERVICE: Uuid = Uuid::from_u128(0x6E400001_B5A3_F393_E0A9_E50E24DCCA9E);
const NUS_RX: Uuid = Uuid::from_u128(0x6E400002_B5A3_F393_E0A9_E50E24DCCA9E);
const NUS_TX: Uuid = Uuid::from_u128(0x6E400003_B5A3_F393_E0A9_E50E24DCCA9E);

const SCAN_WINDOW: Duration = Duration::from_secs(8);
const HANDSHAKE_WINDOW: Duration = Duration::from_secs(4);
const TICK: Duration = Duration::from_millis(20);

const PAIR_HINT: &str = "El S3 no responde por Bluetooth. ¿Está emparejado? \
    Windows › Configuración › Bluetooth › Agregar dispositivo › M250-S3, con el PIN de config.py";

/// Lanza el hilo del enlace Bluetooth. `hello` se envía justo tras el handshake.
pub fn connect(hello: Vec<Vec<u8>>, after: Option<JoinHandle<()>>, emit: Emit) -> Connection {
    Connection::spawn("ble-link", after, move |rx, stop, up| {
        let rt = tokio::runtime::Builder::new_current_thread().enable_all().build();
        match rt {
            Ok(rt) => rt.block_on(run(hello, rx, stop, up, emit)),
            Err(e) => emit(Event::Link(LinkState::new("failed", format!("Bluetooth: {e}")))),
        }
    })
}

fn link(status: &'static str, detail: impl Into<String>) -> Event {
    Event::Link(LinkState::new(status, detail))
}

async fn run(hello: Vec<Vec<u8>>, rx: Receiver<Vec<u8>>, stop: Arc<AtomicBool>, up: Arc<AtomicBool>, emit: Emit) {
    emit(link("connecting", format!("Buscando {DEVICE_NAME} por Bluetooth…")));
    let dev = match find(&stop).await {
        Ok(Some(p)) => p,
        Ok(None) => return, // parada pedida
        Err(e) => {
            emit(link("failed", e));
            return;
        }
    };
    if stop.load(Ordering::SeqCst) {
        return;
    }
    if let Err(e) = dev.connect().await {
        emit(link("failed", format!("No se pudo conectar con {DEVICE_NAME}: {e}")));
        return;
    }
    let result = session(&dev, hello, &rx, &stop, &up, &emit).await;
    up.store(false, Ordering::SeqCst);
    let _ = dev.disconnect().await;
    match result {
        Ok(()) => {} // parada pedida: la despedida ya se envió
        Err((status, detail)) => emit(link(status, detail)),
    }
}

/// Busca el S3 por nombre o por el servicio UART que anuncia.
async fn find(stop: &AtomicBool) -> Result<Option<Peripheral>, String> {
    let manager = Manager::new().await.map_err(|e| format!("Bluetooth no disponible: {e}"))?;
    let central = manager
        .adapters()
        .await
        .map_err(|e| format!("Bluetooth no disponible: {e}"))?
        .into_iter()
        .next()
        .ok_or("Este PC no tiene adaptador Bluetooth")?;
    central
        .start_scan(ScanFilter::default())
        .await
        .map_err(|e| {
            let text = e.to_string();
            // 0x800710DF = "El dispositivo no está listo": radio apagada
            if text.contains("800710DF") || text.contains("800710df") {
                "El Bluetooth de este PC está apagado: actívalo en Configuración › Bluetooth".to_string()
            } else {
                format!("No se pudo buscar por Bluetooth: {text}")
            }
        })?;
    let deadline = Instant::now() + SCAN_WINDOW;
    let found = loop {
        if stop.load(Ordering::SeqCst) {
            break None;
        }
        if Instant::now() > deadline {
            let _ = central.stop_scan().await;
            return Err(format!("No se encontró {DEVICE_NAME} por Bluetooth: ¿encendido y cerca?"));
        }
        // Por nombre; otras placas con el mismo servicio UART pueden estar cerca.
        // Solo se acepta el servicio sin nombre si nadie se llama M250-S3
        // (Windows a veces aún no tiene el nombre de un dispositivo recién visto).
        let mut hit = None;
        let mut by_service = Vec::new();
        for p in central.peripherals().await.unwrap_or_default() {
            if let Ok(Some(props)) = p.properties().await {
                if props.local_name.as_deref() == Some(DEVICE_NAME) {
                    hit = Some(p);
                    break;
                }
                if props.local_name.is_none() && props.services.contains(&NUS_SERVICE) {
                    by_service.push(p);
                }
            }
        }
        if hit.is_none() && by_service.len() == 1 && Instant::now() + SCAN_WINDOW / 2 > deadline {
            hit = by_service.pop();
        }
        if hit.is_some() {
            break hit;
        }
        tokio::time::sleep(Duration::from_millis(250)).await;
    };
    let _ = central.stop_scan().await;
    Ok(found)
}

type Fail = (&'static str, String);

async fn write(dev: &Peripheral, rx_char: &Characteristic, data: &[u8]) -> Result<(), Fail> {
    dev.write(rx_char, data, WriteType::WithResponse)
        .await
        .map_err(|e| ("lost", format!("Bluetooth: error al enviar ({e})")))
}

async fn session(
    dev: &Peripheral,
    hello: Vec<Vec<u8>>,
    rx: &Receiver<Vec<u8>>,
    stop: &AtomicBool,
    up: &AtomicBool,
    emit: &Emit,
) -> Result<(), Fail> {
    dev.discover_services()
        .await
        .map_err(|e| ("failed", format!("Bluetooth: no se pudieron leer los servicios ({e})")))?;
    let chars = dev.characteristics();
    let tx_char = chars.iter().find(|c| c.uuid == NUS_TX).cloned();
    let rx_char = chars.iter().find(|c| c.uuid == NUS_RX).cloned();
    let (Some(tx_char), Some(rx_char)) = (tx_char, rx_char) else {
        return Err(("failed", "El S3 no ofrece el enlace Bluetooth: actualiza su firmware".into()));
    };
    let mut notes = dev
        .notifications()
        .await
        .map_err(|e| ("failed", format!("Bluetooth: {e}")))?;
    dev.subscribe(&tx_char).await.map_err(|_| ("failed", PAIR_HINT.to_string()))?;

    // ── Handshake: AA55 hasta ver 55AA (el S3 lo ignora si no está emparejado)
    let deadline = Instant::now() + HANDSHAKE_WINDOW;
    let mut acc: Vec<u8> = Vec::new();
    let mut last_hs = Instant::now() - Duration::from_secs(1);
    loop {
        if stop.load(Ordering::SeqCst) {
            // El S3 pudo haber aceptado ya un AA55: la despedida no hace daño
            let _ = dev.write(&rx_char, &build_host_bye(), WriteType::WithResponse).await;
            return Ok(());
        }
        if Instant::now() > deadline {
            return Err(("failed", PAIR_HINT.to_string()));
        }
        if last_hs.elapsed() >= Duration::from_millis(400) {
            last_hs = Instant::now();
            // Un fallo aquí suele ser "autenticación insuficiente": sin emparejar
            if dev.write(&rx_char, &HANDSHAKE, WriteType::WithResponse).await.is_err() {
                return Err(("failed", PAIR_HINT.to_string()));
            }
        }
        if let Ok(Some(n)) = tokio::time::timeout(TICK, notes.next()).await {
            if n.uuid == NUS_TX {
                acc.extend_from_slice(&n.value);
                if acc.windows(2).any(|w| w == HANDSHAKE_ACK) {
                    break;
                }
                if acc.len() > 4096 {
                    acc.drain(..acc.len() - 1);
                }
            }
        }
    }

    up.store(true, Ordering::SeqCst);
    let detail = format!("Bluetooth · {DEVICE_NAME}");
    emit(link("connected", detail.clone()));
    for data in &hello {
        write(dev, &rx_char, data).await?;
    }

    // ── Bucle: datos → interfaz, cola de comandos → S3 ─────────────────────
    let mut parser = FrameParser::default();
    // Lo que llegó junto al ACK ya es stream válido
    let tail = acc
        .windows(2)
        .position(|w| w == HANDSHAKE_ACK)
        .map(|i| acc.split_off(i + 2))
        .unwrap_or_default();
    let mut last_item = Instant::now();
    let mut last_probe = Instant::now();
    let mut last_check = Instant::now();
    let mut stale = false;
    let mut pending = tail;
    loop {
        if stop.load(Ordering::SeqCst) {
            let _ = dev.write(&rx_char, &build_host_bye(), WriteType::WithResponse).await;
            return Ok(());
        }
        loop {
            match rx.try_recv() {
                Ok(data) => write(dev, &rx_char, &data).await?,
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => {
                    // La interfaz soltó el enlace (desconectar/cerrar) mientras
                    // se escribía: despedirse igual, o el S3 se queda en modo BLE.
                    let _ = dev.write(&rx_char, &build_host_bye(), WriteType::WithResponse).await;
                    return Ok(());
                }
            }
        }
        if !pending.is_empty() {
            for item in parser.feed(&pending) {
                last_item = Instant::now();
                if stale {
                    stale = false;
                    emit(link("connected", detail.clone()));
                }
                emit(Event::Item(item));
            }
            pending.clear();
        }
        match tokio::time::timeout(TICK, notes.next()).await {
            Ok(Some(n)) if n.uuid == NUS_TX => pending = n.value,
            Ok(Some(_)) => {}
            Ok(None) => return Err(("lost", "Bluetooth desconectado".into())),
            Err(_) => {} // sin datos en este tic
        }
        if last_item.elapsed() > SILENCE && last_probe.elapsed() > SILENCE {
            last_probe = Instant::now();
            if !stale {
                stale = true;
                emit(link("stale", "El S3 no envía datos"));
            }
            write(dev, &rx_char, &HANDSHAKE).await?;
        }
        if last_check.elapsed() > Duration::from_secs(1) {
            last_check = Instant::now();
            if !dev.is_connected().await.unwrap_or(false) {
                return Err(("lost", "Bluetooth desconectado".into()));
            }
        }
    }
}
