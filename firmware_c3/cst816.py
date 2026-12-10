# cst816.py — Driver I2C del controlador táctil capacitivo CST816D/CST816S
# (placa ESP32-2424S012). Lectura por sondeo, sin IRQ: más simple y robusto
# frente a los rebotes de INT; el loop del C3 lo consulta cada ~30 ms.
#
#   read() → (x, y) en coordenadas de pantalla 0..239, o None sin toque.
#
# El chip entra en reposo automático y deja de responder por I2C (OSError);
# se desactiva el auto-sleep (registro 0xFE = 1) y, por si acaso, cualquier
# OSError se trata como "sin toque".

import time
from machine import I2C, Pin

_REG_GESTURE = 0x01      # 0x01..0x06: gesto, dedos, XH, XL, YH, YL
_REG_DIS_AUTOSLEEP = 0xFE


class CST816:
    def __init__(self, sda, scl, rst=-1, addr=0x15, i2c_id=0, freq=400_000,
                 swap_xy=False, inv_x=False, inv_y=False, size=240):
        self.addr = addr
        self.swap_xy = swap_xy
        self.inv_x = inv_x
        self.inv_y = inv_y
        self.size = size
        self._buf = bytearray(6)
        self.i2c = I2C(i2c_id, sda=Pin(sda), scl=Pin(scl), freq=freq)
        if rst >= 0:
            p = Pin(rst, Pin.OUT, value=1)
            p.value(0)
            time.sleep_ms(10)
            p.value(1)
            time.sleep_ms(60)
        self.present = addr in self.i2c.scan()
        try:
            self.i2c.writeto_mem(addr, _REG_DIS_AUTOSLEEP, b"\x01")
        except OSError:
            pass

    def read(self):
        try:
            self.i2c.readfrom_mem_into(self.addr, _REG_GESTURE, self._buf)
        except OSError:
            return None
        b = self._buf
        if not (b[1] & 0x0F):                  # número de dedos
            return None
        x = ((b[2] & 0x0F) << 8) | b[3]
        y = ((b[4] & 0x0F) << 8) | b[5]
        if self.swap_xy:
            x, y = y, x
        m = self.size - 1
        if self.inv_x:
            x = m - x
        if self.inv_y:
            y = m - y
        return (min(m, max(0, x)), min(m, max(0, y)))
