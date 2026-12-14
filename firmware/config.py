# config.py — Única fuente de verdad (pines, timings, constantes)
# Firmware ESP32-S3 — M2.50 Instrumentación Optimizada

# ---------------------------------------------------------------------------
# Temporización
# ---------------------------------------------------------------------------
LOOP_HZ         = 50                     # frecuencia del loop principal
PERIOD_MS       = 1000 // LOOP_HZ        # 20 ms (pre-calculado)

# ---------------------------------------------------------------------------
# Pines GPIO — ESP32-S3 DevKitC-1 v1.1, N16R8
# NOTA: GPIO 35/36/37 reservados para Flash/PSRAM — NO USAR.
# ---------------------------------------------------------------------------
PIN_S1          = 17   # S1_BLOQUEADO  (activo-bajo, pull-up interno) → recarga
PIN_S2          = 16   # S2_RETENEDOR  (activo-bajo, pull-up interno)
PIN_S3          = 15   # S3_VÁLVULA    (activo-bajo, pull-up interno) → cuenta bala
PIN_ENC_H_A     = 4    # Encoder horizontal fase A (IRQ)
PIN_ENC_H_B     = 5    # Encoder horizontal fase B (lectura en ISR)
PIN_ENC_V_A     = 6    # Encoder vertical fase A (IRQ)
PIN_ENC_V_B     = 7    # Encoder vertical fase B (lectura en ISR)
PIN_VALVE_OUT   = 12   # Salida digital: electroválvula
PIN_LED_RGB     = 48   # WS2812 Neopixel — indicador de estado de fases

# ---------------------------------------------------------------------------
# Encoders — rangos de cuentas del mapeo HID SIN calibrar (legado).
# El frame USB ya no recorta a estos rangos: usa todo el int16.
# ---------------------------------------------------------------------------
ENC_H_CNT_MIN   = -1000
ENC_H_CNT_MAX   =  1000
ENC_V_CNT_MIN   =  -500
ENC_V_CNT_MAX   =   500

# Resolución efectiva (cuentas por vuelta). CPR = 2 × PPR porque sensors.py
# dispara la IRQ en RISING | FALLING de la fase A. Ajustable desde daq_app.
ENC_H_CPR       = 2400
ENC_V_CPR       = 2400

# ---------------------------------------------------------------------------
# Calibración manual sin finales de carrera (ver calibration.py)
# ---------------------------------------------------------------------------
CAL_FILE              = "calibration.json"
C3_STYLE_FILE         = "c3_style.txt"   # estilo de munición del C3 (lo fija la app)
CAL_DEFAULT_MODEL     = 1        # 0 = LIN · 1 = TAN · 2 = CIL (pared cilíndrica)
CAL_EDGE_FRAC         = 0.96     # objetivos a ±96 % → cursor visible
CAL_RESULT_HOLD_MS    = 3000     # tras OK/ERR vuelve a IDLE
CAL_MONITOR_MS        = 5000     # PROBAR en el C3: stream si se refresca
CAL_STATE_PERIOD_MS   = 100      # 0xAC / 0xCA a 10 Hz
CAL_ALLOW_S3_CONFIRM  = False    # True: el gatillo S3 también confirma paso

# ---------------------------------------------------------------------------
# USB HID Mouse absoluto (encoder → puntero de pantalla)
# ---------------------------------------------------------------------------
HID_ENC_H_MIN   = ENC_H_CNT_MIN
HID_ENC_H_MAX   = ENC_H_CNT_MAX
HID_ENC_V_MIN   = ENC_V_CNT_MIN
HID_ENC_V_MAX   = ENC_V_CNT_MAX
HID_INVERT_Y    = True    # True = elevación → cursor arriba (Y decrece)
HID_CLICK_MS    = 60      # duración del clic izquierdo en milisegundos

# ---------------------------------------------------------------------------
# Control por conteo de balas
# ---------------------------------------------------------------------------
BULLET_MAGAZINE = 100      # disparos antes de bloquear la válvula (magazine_max)
RELOAD_HOLD_MS  = 2500    # S1 debe estar activo continuamente esto para recargar

# ---------------------------------------------------------------------------
# Protocolo binario — ESP32-S3 ↔ Script Python
# ---------------------------------------------------------------------------
FRAME_MAGIC     = 0xAA    # header de frame device → host (14 bytes)
CMD_MAGIC       = 0xBB    # header de comando host → device (3 bytes)
CMD_VALVE_PULSE = 0x01    # cmd: pulso válvula manual
CMD_SET_SENSORS = 0x02    # cmd: ControlLink — forzar sensores (bit3=on, bits0-2=S1/S2/S3)
CMD_ENC_H       = 0x03    # cmd: ControlLink — delta encoder horizontal (int8 con signo)
CMD_ENC_V       = 0x04    # cmd: ControlLink — delta encoder vertical (int8 con signo)
CMD_CAL_ACTION  = 0x05    # cmd: calibración — arg = ACT_* (calibration.py)
CMD_CAL_MODEL   = 0x06    # cmd: calibración — arg 0 LIN · 1 TAN · 2 CIL
CMD_CAL_CPR_H_HI = 0x07   # cmd: CPR H byte alto (se aplica con el LO)
CMD_CAL_CPR_H_LO = 0x08
CMD_CAL_CPR_V_HI = 0x09
CMD_CAL_CPR_V_LO = 0x0A
CMD_C3_STYLE    = 0x0B    # cmd: estilo de munición del C3 — arg 0..2 (se reenvía por ESPNow)
CMD_HOST_BYE    = 0x0C    # cmd: la app se desconecta → salir del modo USB
CMD_KEEPALIVE   = 0x0D    # cmd: latido de la app (1 s) — no hace nada; ver USB_IDLE_MS
FRAME_CAL_MAGIC = 0xAC    # frame de estado de calibración device → host (22 B)
HANDSHAKE       = b"\xAA\x55"   # handshake que envía el script por USB
HANDSHAKE_ACK   = b"\x55\xAA"   # respuesta del ESP32-S3

# ---------------------------------------------------------------------------
# Fases de arranque (segundos desde inicio)
# ---------------------------------------------------------------------------
PHASE1_USB_S    = 10      # 0–10 s escucha USB UART; luego autónomo

# ---------------------------------------------------------------------------
# ESPNow — hacia ESP32-C3 (pantalla GC9A01)
# ---------------------------------------------------------------------------
ESPNOW_PEER_MAC = b"\xff\xff\xff\xff\xff\xff"   # broadcast; fijar MAC del C3 si se conoce
ESPNOW_HZ       = 20      # máximo de envíos de munición por segundo
ESPNOW_CHANNEL  = 1       # canal WiFi: el MISMO en firmware_c3/config.py
ESPNOW_KEEPALIVE_MS = 500 # reenvío de munición aunque no cambie
ESPNOW_CAL_MAGIC    = 0xCA   # S3 → C3: estado de calibración (15 B)
C3_TIMEOUT_MS       = 2000   # sin estado del C3 → se considera desconectado

# ---------------------------------------------------------------------------
# Bluetooth LE — enlace alternativo con la app (ver ble_link.py)
# ---------------------------------------------------------------------------
BLE_ENABLED     = True
BLE_NAME        = "M2.50-Control"      # nombre del periférico Bluetooth LE
BLE_PIN         = 142314      # PIN de 6 dígitos para emparejar en Windows. ¡Cámbialo!
BLE_KEYS_FILE   = "ble_keys.json"   # claves de emparejamiento guardadas
USB_IDLE_MS     = 3000        # app USB sin latido → el BLE vuelve a anunciarse

# ---------------------------------------------------------------------------
# LED RGB — colores (R, G, B) con brillo moderado
# ---------------------------------------------------------------------------
LED_OFF         = (0, 0, 0)
LED_VIOLET      = (40, 0, 60)     # inicializando
LED_BLUE        = (0, 0, 80)      # USB (Fase 1)
LED_GREEN       = (0, 70, 0)      # autónomo (Fase 2)
LED_RED         = (90, 0, 0)      # flash disparo (S3)
LED_ORANGE      = (80, 25, 0)     # flash recarga (S1)
LED_CYAN        = (0, 60, 60)     # calibración activa
LED_PURPLE      = (70, 0, 35)     # app conectada por Bluetooth (magenta, ≠ violeta)
FLASH_FIRE_MS   = 100
FLASH_RELOAD_MS = 300
BLINK_MS        = 500             # semiperiodo de parpadeo 1 Hz
