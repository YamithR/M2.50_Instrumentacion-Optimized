# M2.50 Instrumentación Optimizada

Sistema de adquisición de datos (DAQ) optimizado para el sistema de arma M2.50, eliminando funcionalidades decorativas y conservando únicamente los componentes esenciales con máxima eficiencia.

---

## Visión General

```
[ESP32-S3]  ──ESPNow──►  [ESP32-C3 + GC9A01 1.28"]
     │
     └── USB UART (binario empaquetado)
          │
     [Script Python / PySide6]
          ├── Dashboard tiempo real
          ├── Gráficas encoders / sensores / balas
          ├── Ventana "Pantalla C3" (réplica del display en la app)
          └── Pestaña simulador intercambiable + ControlLink
```

> **Nota:** el soporte BLE se eliminó del firmware y de la app; el único
> transporte host↔dispositivo es USB UART.

---

## MÓDULO A — Firmware ESP32-S3 (MicroPython Optimizado)

### A.1 Componentes eliminados del proyecto de referencia

| Archivo / Componente | Motivo |
|---|---|
| `server.py` | WiFi + WebSocket + HTTP → eliminado completo |
| `gy89_driver.py` | Giroscopio / IMU → suprimido |
| `web/` completo | Dashboard HTML/JS/CSS → irrelevante |
| `lib/usb/device/core.py` / `hid.py` | Se **conservan** — HID sigue activo |

**`hid_mouse.py` y `hid_kbd.py` se conservan y mantienen activos en todo momento.**
- Encoders ENC_H + ENC_V → movimiento absoluto del mouse HID
- S3 (válvula / disparo) → clic HID
- S1 (recarga) → tecla `r` HID
- El script Python es una capa de **depuración paralela**, no reemplaza el HID

### A.2 Estructura de archivos del firmware

```
firmware/
├── boot.py          # CPU 240 MHz · sin WiFi · protege main
├── config.py        # Única fuente de verdad (pines, timings, constantes)
├── main.py          # Orquestador secuencia de arranque + loop principal
├── sensors.py       # S1, S2, S3, ENC_H(A+B), ENC_V(A+B), Electroválvula
├── transport.py     # Capa de transporte: USB UART / ninguno
├── espnow_tx.py     # Transmisor ESPNow → ESP32-C3
├── hid_mouse.py     # USB HID mouse absoluto (encoders)
├── hid_kbd.py       # USB HID teclado (recarga → tecla r)
└── lib/usb/device/
    ├── core.py
    └── hid.py
```

### A.3 Secuencia de arranque con LED RGB (GPIO 48 — WS2812)

```
boot.py  ─→  CPU 240 MHz, silencia logs

main.py:
  LED: 🟣 VIOLETA fijo — inicializando hardware (sensors, HID, ESPNow)

  ┌─ FASE 1: [0 – 10 s] ─────────────────────────────────────┐
  │  LED: 🔵 AZUL parpadeante (1 Hz)                         │
  │  Escucha USB UART esperando handshake del script Python   │
  │  Si recibe handshake → LED: 🔵 AZUL fijo                 │
  │                         modo USB binario activo           │
  │                         HID sigue activo                  │
  │                         salta FASE 2                      │
  └───────────────────────────────────────────────────────────┘
  ┌─ FASE 2: [> 10 s sin conexión USB] ───────────────────────┐
  │  LED: 🟢 VERDE fijo                                      │
  │  HID activo (encoders=mouse, S3=clic, S1=tecla r)        │
  │  ESPNow activo → ESP32-C3                                │
  │  Loop de sensores continuo, sin transmisión externa      │
  └───────────────────────────────────────────────────────────┘

  Evento especial:
  LED: 🔴 ROJO flash (100 ms) en cada disparo detectado (S3)
  LED: 🟠 NARANJA flash (300 ms) al recargar (S1)

  ESPNow hacia ESP32-C3: SIEMPRE activo desde el inicio
```

**Tabla resumen LED RGB:**

| Color | Estado |
|---|---|
| 🟣 Violeta fijo | Inicializando |
| 🔵 Azul parpadeo | Esperando USB (Fase 1) |
| 🔵 Azul fijo | Conectado por USB |
| 🟢 Verde fijo | Operación autónoma HID (Fase 2) |
| 🔴 Rojo flash | Disparo detectado (S3) |
| 🟠 Naranja flash | Recarga detectada (S1) |

### A.4 Sensores y pines (config.py)

| Señal | GPIO | Tipo | Descripción |
|---|---|---|---|
| S1 | 17 | Digital IN pull-up | Cerrojo bloqueado → recarga |
| S2 | 16 | Digital IN pull-up | Cerrojo retenido |
| S3 | 15 | Digital IN pull-up | Válvula gas → cuenta bala |
| ENC_H_A | 4 | IRQ rising | Encoder horizontal (azimut) |
| ENC_H_B | 5 | GPIO read en ISR | Encoder horizontal dirección |
| ENC_V_A | 6 | IRQ rising | Encoder vertical (elevación) |
| ENC_V_B | 7 | GPIO read en ISR | Encoder vertical dirección |
| VALVE_OUT | 12 | Digital OUT | Electroválvula |
| LED_RGB | 48 | WS2812 Neopixel | Indicador de estado de fases |

### A.5 Protocolo binario — ESP32-S3 → Script Python (14 bytes/frame)

```
Byte  0      : 0xAA  (magic header)
Bytes 1–4    : uint32  timestamp_ms  (ms desde boot)
Byte  5      : uint8   flags         (bit0=S1, bit1=S2, bit2=S3, bit3=valve_blocked)
Bytes 6–7    : int16   enc_h         (-1000 a +1000)
Bytes 8–9    : int16   enc_v         (-500  a +500)
Bytes 10–11  : uint16  rounds_fired  (0 a 65535)
Byte  12     : uint8   magazine_max  (configurable, ej. 50)
Byte  13     : uint8   checksum      (XOR bytes 0–12)

Total: 14 bytes por frame @ 50 Hz = 700 bytes/s
```

**Protocolo de control — Script Python → ESP32-S3 (3 bytes/comando):**

```
Byte 0: 0xBB  (magic comando host→device)
Byte 1: cmd
        0x01  pulso válvula manual   → byte 2 = duración en decenas de ms
        0x02  ControlLink sensores   → byte 2 = bit3=on, bit0=S1, bit1=S2, bit2=S3
        0x03  ControlLink encoder H  → byte 2 = delta con signo (+128, int8)
        0x04  ControlLink encoder V  → byte 2 = delta con signo (+128, int8)
```

Un pulso manual (`0x01`) produce exactamente el mismo efecto que un disparo
real: cuenta bala, clic HID, actualización de la electroválvula y aparece
en la gráfica dentro del mismo ciclo. ControlLink (`0x02`-`0x04`) permite
forzar sensores y encoders físicos desde la app para probar la respuesta
real del hardware sin accionar el arma.

**Calibración (comandos 0x05–0x0A, mismo bus 0xBB):**

```
0x05  acción de calibración  → arg = ACT_* (1 START_5 · 2 START_3 · 3 START_CENTER
                                · 4 CONFIRM · 5 BACK · 6 CANCEL · 7 MONITOR_ON · 8 MONITOR_OFF)
0x06  modelo                 → arg 0 = LIN · 1 = TAN · 2 = CIL (pared cilíndrica)
0x07/0x08  CPR horizontal    → byte alto / byte bajo (se aplica con el bajo)
0x09/0x0A  CPR vertical      → byte alto / byte bajo (se aplica con el bajo)
```

Frame de estado device → host **0xAC** (22 bytes, CRC-8 poly 0x07), enviado a 10 Hz:
`">BBBBBBHHhhhhHBB"` = magic, state, step, n, flags, error, cpr_h, cpr_v,
u_q, w_q, enc_h, enc_v, residual×100, schema, crc8.
Bits de `flags` del 0xAC: bit0 estable · bit1 TAN · bit2 calibrado · bit3 activa
· bit4 monitor · **bit5 CIL**. El modelo completo se lee de aquí.

El frame de datos **0xAA** (14 bytes) sigue con XOR. Sus bits 5–7 de `flags`
indican calibración activa, modelo TAN y calibrado. CIL no cabe en esos bits:
el host lo toma del 0xAC. El parser del host despacha por magic: 0xAA → 14 B,
0xAC → 22 B.

### A.6 ESPNow payload — ESP32-S3 ↔ ESP32-C3

```python
# S3 → C3: munición (5 bytes)
struct.pack(">HHB", balas_max, balas_actuales, flags)
#   flags bit0 = recarga efectiva reciente (ventana de 1 s) → spinner
#         bit1 = calibración activa · bit2 = calibrado · bit3 = modelo TAN
#         bit4 = modelo CIL

# S3 → C3: estado de calibración 0xCA (15 bytes, CRC-8), ~10 Hz mientras
#          haya captura, resultado reciente o PROBAR

# C3 → S3: sin transmisión. La pantalla no es táctil; todo el control
#          (calibración, estilo de munición) se hace desde la app de escritorio.
```

Filtro de origen: si `S3_MAC` (C3) o `ESPNOW_PEER_MAC` (S3) no es broadcast,
cada lado descarta los paquetes de otra MAC. Con broadcast acepta de cualquiera.

---

## MÓDULO B — Firmware ESP32-C3 + Pantalla GC9A01 1.28" (MicroPython, desde cero)

### B.1 Hardware objetivo

| Componente | Especificación |
|---|---|
| MCU | ESP32-C3 integrado en módulo de pantalla |
| Pantalla | Round IPS 1.28" GC9A01, 240×240 px, SPI |
| Comunicación entrante | ESPNow desde ESP32-S3 |
| Datos recibidos | `balas_max` (uint16) + `balas_actuales` (uint16) |

### B.2 Estructura de archivos

```
firmware_c3/
├── boot.py          # Mínimo, protege main
├── config.py        # MAC del ESP32-S3, pines SPI pantalla
├── main.py          # Recibe ESPNow → actualiza display
├── gc9a01.py        # Driver SPI nativo para GC9A01 (desde cero)
└── display.py       # Motor gráfico: animación balística + fade circular
```

### B.3 Interfaz gráfica (240×240 círculo)

```
┌─────────────────────────────────────────┐
│         Pantalla circular 1.28"         │
│                                         │
│    ╔═══════════════════════════╗         │
│    ║  Borde arco RGB dinámico  ║         │
│    ║   (fade-out ↓ por balas)  ║         │
│    ║                           ║         │
│    ║     ícono bala            ║         │
│    ║       animado             ║         │
│    ║                           ║         │
│    ║       32 / 50             ║         │
│    ║   (actuales / máx)        ║         │
│    ╚═══════════════════════════╝         │
└─────────────────────────────────────────┘
```

**Lógica visual del borde circular:**

- El borde se divide en arco completo (360°) = cargador lleno
- A medida que bajan las balas, el arco se reduce desde **arriba hacia abajo**
  (el remanente queda anclado en la parte inferior del círculo)
- Escala de colores del arco:
  - Verde (> 50% balas restantes)
  - Amarillo (20% – 50%)
  - Rojo (< 20%)
  - Rojo parpadeante (0 balas — cargador vacío)

**Fila central — 3 cartuchos .50 estáticos:**

- Se dibujan 3 cartuchos calibre .50 (culote, cuerpo, hombro, cuello, ojiva
  de cobre), no texto/ícono genérico
- Al disparar: el cartucho más próximo sale con salto + giro hacia afuera,
  mientras el siguiente entra con fade-in en el mismo lugar
- Al completarse una recarga (S1 sostenido ≥ 2.5 s continuos): la fila se
  sustituye por **dos flechas circulares girando juntas en el mismo
  sentido**, durante 1 s exactamente — antes de cumplirse los 2.5 s se
  siguen viendo los cartuchos normalmente
- Contador "actuales / máx" debajo del gráfico

---

## MÓDULO C — Script Python / PySide6

### C.1 Estructura de archivos

```
daq_app/
├── main.py
├── requirements.txt
└── app/
    ├── window.py              # Ventana principal
    ├── connection/
    │   ├── usb_handler.py     # Detección y lectura UART (pyserial)
    │   └── protocol.py        # Parser de frames + builders de comandos
    ├── views/
    │   ├── dashboard.py       # Vista principal datos en vivo
    │   ├── charts_view.py     # Gráficas encoders H/V en tiempo real (pyqtgraph)
    │   ├── sensors_panel.py   # LEDs virtuales S1/S2/S3 + válvula
    │   ├── ammo_panel.py      # Contador balas visual + botón pulso válvula
    │   ├── c3_display.py      # Réplica del display GC9A01 dentro de la app
    │   └── sim_window.py      # Ventana flotante simulador + ControlLink
    └── simulator/
        ├── sim_engine.py      # Máquina de estados real (S1/S2/S3 + encoders)
        └── sim_controls.py    # Sliders, toggles y checkbox ControlLink
```

### C.2 Dependencias Python

```
PySide6          # GUI principal
pyqtgraph        # Gráficas de alto rendimiento integradas en Qt
pyserial         # Comunicación USB UART
pynput           # Emula clic/movimiento de mouse local sin hardware (ControlLink)
```

### C.3 Layout del Dashboard principal

```
┌──────────────────────────────────────────────────────────────┐
│  M2.50 DAQ  │ 🔴 Desconectado ▼ COM3  [Conectar] [Simular]  │
├────────────────────────┬─────────────────────────────────────┤
│  SENSORES              │  GRÁFICAS TIEMPO REAL               │
│                        │                                     │
│  ● S1  [BLOQUEADO]     │  ENC_H ───────────────────┐         │
│  ● S2  [RETENEDOR]     │       ~~~~~~~~~~~~~~~      │         │
│  ● S3  [VÁLVULA]       │  ENC_V ───────────────────┘         │
│                        │                                     │
│  ELECTROVÁLVULA        │  S1/S2/S3 (timeline binario)        │
│  Estado: [■ BLOQUEADA] │  ▁▁▁▁██▁▁▁██▁▁▁▁▁▁▁▁▁▁▁▁▁▁         │
│  [⚡ PULSO MANUAL]     │                                     │
│  Duración: [▓▓░░] 50ms │  ENC_H: +312°  ENC_V: -18°         │
│                        │  Hz: 50  Latencia: 2ms             │
│  BALAS                 ├─────────────────────────────────────┤
│  ████████░░ 32/50      │                                     │
└────────────────────────┴─────────────────────────────────────┘
```

**Botón PULSO MANUAL (Electroválvula):**
- Envía comando de control `0xBB 0x01 <duración>` al ESP32-S3 por USB
- Duración ajustable desde el script: 10 ms – 500 ms
- Activa GPIO 12 (VALVE_OUT) durante la duración configurada y retorna al estado anterior
- Se comporta exactamente como un disparo real: cuenta bala, clic HID,
  bloqueo si el cargador se agota y aparece en la gráfica en el mismo ciclo

### C.4 Ventana flotante — Simulador intercambiable

```
┌────────────────────────────────────────┐
│  SIMULADOR  [Intercambiar con Real ⇄]  │
├────────────────────────────────────────┤
│  S1 [toggle]  S2 [toggle]  S3 [toggle] │
│                                        │
│  ENC_H: ─────●─────── +150            │
│  ENC_V: ─────●─────── -30             │
│                                        │
│  Balas Max: [50]  Actuales: [32]       │
│  Cadencia disparo: [██░░] 300 rpm      │
│                                        │
│  [▶ Simular ráfaga]  [⟳ Recargar]     │
│                                        │
│  ☐ ControlLink — forzar sensores      │
│    físicos (S1/S2/S3 + encoders) USB  │
└────────────────────────────────────────┘
```

El modo **"Intercambiar con Real ⇄"** conecta los datos del simulador a las mismas vistas del dashboard, permitiendo validar la interfaz completa sin el microcontrolador físico conectado. El simulador replica la máquina de estados real del firmware (S1/S2/S3 + conteo de balas + encoders), incluida la recarga por sostenimiento de S1 ≥ 2.5 s.

**ControlLink:** con el checkbox activo y un ESP32-S3 conectado por USB, los
toggles S1/S2/S3 y los sliders de encoder de esta ventana ya no solo mueven
el simulador local: se envían al hardware real (comandos `0xBB 0x02`-`0x04`)
y se combinan con OR sobre la lectura física de los sensores, permitiendo
probar la respuesta física real (recarga, disparo, movimiento HID) desde la
interfaz sin accionar el arma. Sin hardware conectado, ControlLink solo
emula localmente el mouse (vía `pynput`) como vista previa.

### C.5 Flujo de conexión automática del script

```
Script inicia
    │
    ├─► Escanea puertos COM/ttyUSB buscando ESP32-S3
    │       Si encuentra → envía handshake (0xAA 0x55)
    │       Si confirma  → modo USB activo → estado "🔵 USB"
    │
    └─► Si no hay USB → estado "🔴 Desconectado"
                        → ofrece activar modo Simulador
```

---

## App de escritorio (Tauri, `app-rust/`) y enlace S3 ↔ C3

Instalador: `cd app-rust && npm run build` genera el `.msi` en
`src-tauri/target/release/bundle/msi/`. Pruebas: `npm test`.

**Al actualizar, flashea las dos placas** (incluido `linkproto.py`, idéntico en
`firmware/` y `firmware_c3/`) e instala el `.msi` nuevo. Con firmware antiguo en
el S3 la app avisa de que no recibe el estado del C3. Esta sección sustituye a
lo que A.6 dice sobre el paquete de munición y sobre "C3 → S3: sin transmisión".

| Trama | Sentido | Tamaño | Contenido |
|---|---|---|---|
| `0xC5` | S3 → C3 (ESP-NOW) | 8 B | secuencia, cargador, balas, flags, CRC |
| `0xCA` | S3 → C3 (ESP-NOW) | 15 B | estado de calibración |
| `0xC3` | C3 → S3 (ESP-NOW) | 35 B | lo que el C3 está mostrando |
| `0xAD` | S3 → app (USB) | 40 B | espejo del C3: enlace, antigüedad y `0xC3` |

Comando USB nuevo `0x0C` (despedida del host). ESP-NOW usa el canal 1; las
placas se emparejan solas (broadcast y luego unicast).

La réplica del C3 en la app (`src/c3screen.js`) reproduce `display.py`/`ui.py`
píxel a píxel a partir del espejo; en modo simulador usa un C3 virtual. Si
cambias la pantalla del C3, regenera las referencias con
`python tests/golden/gen_c3_golden.py` y ejecuta `npm test`.

Los paneles se arrastran por la cabecera y se redimensionan por el borde o la
esquina; "Restablecer" recupera la disposición inicial.

### Conexión por Bluetooth (app 2.4.0 o posterior)

La app puede hablar con el S3 por cable USB **o por Bluetooth LE**. Por los dos
canales pasan los mismos datos y comandos, y la interfaz funciona igual. El
Bluetooth usa un servicio "UART por BLE" (Nordic UART Service) en
`firmware/ble_link.py`; HID, ESP-NOW y la calibración no cambian.

1. **PIN.** Cambia `BLE_PIN` en `firmware/config.py` (6 dígitos, por defecto
   `123456`) y flashea el S3, que se anuncia como `M250-S3`.
2. **Emparejar una vez.** En Windows: Configuración › Bluetooth y dispositivos
   › Agregar dispositivo › Bluetooth › `M250-S3`, e introduce el PIN. Las claves
   se guardan en el S3 (`ble_keys.json`). Si borras ese archivo o cambias el PIN,
   quita el dispositivo en Windows y vuelve a emparejar.
3. **Conectar.** En la app elige "Bluetooth (M250-S3)" en el selector de
   conexión y pulsa Conectar. La app recuerda la elección.

Reglas:

- **Sin emparejar no hay acceso.** El S3 no acepta comandos ni envía datos a un
  equipo que no esté emparejado con el PIN.
- **El USB tiene prioridad.** Si la app conecta por cable, el Bluetooth se corta
  y deja de anunciarse. Vuelve cuando la app se despide (comando `0x0C`) o deja
  de enviar su latido (`0x0D`, cada 1 s) durante 3 s, por ejemplo si se
  desenchufa el cable.
- **Corte del Bluetooth.** Si el enlace se cae sin despedida, el S3 lo trata
  como una despedida: suelta los sensores forzados y vuelve a anunciarse.
- **LED.** Azul: USB. Magenta: Bluetooth.
- **Radio compartida.** ESP-NOW y Bluetooth comparten la radio del S3. Si notas
  pérdidas hacia el C3, pon `BLE_ENABLED = False` en `config.py`.

---

## Fases de Implementación

| Fase | Módulo | Entregable | Depende de |
|---|---|---|---|
| **1** | A — Firmware S3 | `config.py`, `sensors.py` (sin IMU), `hid_mouse.py`, `hid_kbd.py` | — |
| **2** | A — Firmware S3 | `transport.py` (USB + handshake) + LED RGB en `main.py` | Fase 1 |
| **3** | A — Firmware S3 | `espnow_tx.py` + integración completa en `main.py` | Fase 1 |
| **4** | B — Firmware C3 | `gc9a01.py` driver SPI desde cero | — |
| **5** | B — Firmware C3 | `display.py` animación balística + `main.py` ESPNow RX | Fase 4 |
| **6** | C — Script Python | `protocol.py` + `usb_handler.py` | Fase 2 |
| **7** | C — Script Python | Dashboard PySide6 + gráficas pyqtgraph + botón válvula | Fase 6 |
| **8** | C — Script Python | Ventana flotante simulador intercambiable | Fase 7 |

---

## Resumen de archivos del proyecto optimizado

| Módulo | Archivos | Líneas estimadas |
|---|---|---|
| Firmware ESP32-S3 | 9 archivos `.py` | ~700 |
| Firmware ESP32-C3 | 5 archivos `.py` | ~400 |
| Script Python | 10 archivos `.py` | ~1200 |
| **Total** | **24 archivos** | **~2300** |

**Reducción vs proyecto de referencia:** se elimina servidor HTTP/WebSocket, WiFi stack, IMU/giroscopio, toda la capa web (HTML/JS/CSS) y el servidor de archivos estáticos. El HID y la lógica de sensores/actuadores se conservan y optimizan.

```
cd "C:\Users\YamithR\Documents\GitHub\M2.50_Instrumentacion-Optimized\daq_app"
python -m pip install -r requirements.txt
python main.py
```