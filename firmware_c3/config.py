# config.py — ESP32-C3 + pantalla GC9A01 1.28" (240×240 SPI) + táctil CST816D
# Placa ESP32-2424S012. MAC del ESP32-S3, pines SPI de la pantalla y táctil.

# ---------------------------------------------------------------------------
# ESPNow — MAC del ESP32-S3 (emisor). b"\xff..." = aceptar broadcast.
# ---------------------------------------------------------------------------
S3_MAC = b"\xff\xff\xff\xff\xff\xff"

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
LINK_TIMEOUT_MS = 5000

# ---------------------------------------------------------------------------
# Táctil capacitivo CST816D (I2C) — mapeo estándar de la ESP32-2424S012.
# ¡VERIFICAR con tu revisión de placa! Ojo: según el pinout publicado de la
# 2424S012 la retroiluminación va en GPIO3 y el LCD no tiene RST propio;
# aquí PIN_RST=3 / PIN_BL=11 se dejan como estaban porque la pantalla ya
# funciona. GPIO11 del C3 es VDD_SPI: si tu placa usa GPIO3 para BL, cambia
# PIN_BL = 3 y PIN_RST = -1 (y elimina el reset por pin en gc9a01.py).
# ---------------------------------------------------------------------------
PIN_TOUCH_SDA = 4
PIN_TOUCH_SCL = 5
PIN_TOUCH_INT = 0      # no se usa (sondeo I2C); reservado
PIN_TOUCH_RST = 1
TOUCH_ADDR    = 0x15
TOUCH_SWAP_XY = False  # ajustar si el toque sale rotado/espejado
TOUCH_INV_X   = False
TOUCH_INV_Y   = False

# ---------------------------------------------------------------------------
# Interfaz táctil
# ---------------------------------------------------------------------------
CAL_HOLD_MS     = 700      # pulsación larga en [CAL] → menú de calibración
STYLE_HOLD_MS   = 3000     # zona oculta superior → siguiente estilo de munición
STYLE_FILE      = "ui_style.txt"
S3_REPLY_MS     = 1500     # sin respuesta del S3 tras un comando → aviso
MONITOR_REFRESH_MS = 2000  # PROBAR: re-pide estado continuo al S3
FRAME_MS        = 30       # pausa del loop (~25 FPS con el render)
