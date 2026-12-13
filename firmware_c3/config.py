# config.py — ESP32-C3 + pantalla GC9A01 1.28" (240×240 SPI), sin táctil.
# Placa ESP32-2424S012. MAC del ESP32-S3 y pines SPI de la pantalla.

# ---------------------------------------------------------------------------
# ESPNow — MAC del ESP32-S3 (emisor). b"\xff..." = aceptar broadcast.
# ---------------------------------------------------------------------------
S3_MAC = b"\xff\xff\xff\xff\xff\xff"    # broadcast = aprender la MAC sola
ESPNOW_CHANNEL = 1          # el MISMO que ESPNOW_CHANNEL en firmware/config.py

# ---------------------------------------------------------------------------
# Pines SPI pantalla GC9A01 (módulo ESP32-C3 con pantalla integrada)
# Ajustar según el módulo concreto.
# ---------------------------------------------------------------------------
SPI_ID     = 1
PIN_SCK    = 6
PIN_MOSI   = 7
PIN_DC     = 2
PIN_CS     = 10
PIN_RST    = 3
PIN_BL     = 11        # backlight; -1 si no existe
SPI_BAUD   = 40_000_000

# ---------------------------------------------------------------------------
# Valores por defecto antes de recibir el primer paquete
# ---------------------------------------------------------------------------
DEFAULT_MAX = 50

# Timeout sin datos ESPNow para considerar enlace perdido (ms)
LINK_TIMEOUT_MS = 2000      # el S3 envía al menos cada 500 ms
STATUS_PERIOD_MS = 500      # latido del estado visible hacia el S3
STATUS_MIN_GAP_MS = 50      # separación mínima entre estados

# ---------------------------------------------------------------------------
# Interfaz: el C3 solo muestra (la pantalla no es táctil). Todo el control
# lo hace la app de escritorio a través del S3.
# ---------------------------------------------------------------------------
STYLE_FILE      = "ui_style.txt"
RESULT_HOLD_MS  = 4000     # tiempo que se ve el resultado antes de volver a munición
FRAME_MS        = 10       # pausa del loop; el render solo ocurre si hay cambios
CAL_STALE_MS    = 1000     # sin 0xCA → salir del asistente / PROBAR
