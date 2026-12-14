"""firmware/transport.py: elección de canal USB / Bluetooth.

Se ejecuta en el PC con dobles de prueba para micropython, ble_link, stdout y
el reloj; comprueba las reglas de prioridad sin necesitar la placa."""
import io
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "firmware"))

AA55, ACK = b"\xaa\x55", b"\x55\xaa"


class FakeBle:
    def __init__(self):
        self.reset()

    def reset(self):
        self.rx = b""
        self.sent = bytearray()
        self.adv = True
        self.drops = 0
        self.dropped = False

    def read_available(self):
        d, self.rx = self.rx, b""
        return d

    def send(self, frame):
        self.sent += frame

    def flush(self):
        pass

    def advertise(self, on):
        self.adv = on

    def drop(self):
        self.drops += 1

    def take_dropped(self):
        d, self.dropped = self.dropped, False
        return d


class Clock:
    now = 0

    def ticks_ms(self):
        return self.now

    def ticks_diff(self, a, b):
        return a - b


class TransportTest(unittest.TestCase):
    def setUp(self):
        self.ble = FakeBle()
        self.kbd = []
        sys.modules["micropython"] = types.SimpleNamespace(kbd_intr=self.kbd.append)
        sys.modules["ble_link"] = self.ble
        sys.modules.pop("transport", None)
        import transport
        self.t = transport
        self.clock = Clock()
        transport.time = self.clock
        self.usb_in = b""
        self.usb_out = io.BytesIO()
        transport._usb_read_available = self._usb_read
        transport.sys = types.SimpleNamespace(stdout=types.SimpleNamespace(buffer=self.usb_out))

    def _usb_read(self):
        d, self.usb_in = self.usb_in, b""
        if d:
            self.t._usb_rx_ms = self.clock.now
        return d

    def connect_usb(self):
        self.usb_in = AA55
        self.assertTrue(self.t.check_handshake())
        self.assertEqual(self.t.mode(), "usb")

    def connect_ble(self):
        self.ble.rx = AA55
        self.assertTrue(self.t.check_handshake())
        self.assertEqual(self.t.mode(), "ble")

    def test_ble_handshake_and_commands(self):
        self.connect_ble()
        self.assertEqual(bytes(self.ble.sent), ACK)
        self.ble.rx = b"\xbb\x01\x05\xbb\x0b"
        self.assertEqual(self.t.poll_commands(), [(1, 5)])
        self.ble.rx = b"\x02"
        self.assertEqual(self.t.poll_commands(), [(0x0B, 2)])
        self.t.send(b"\xaa" * 14)
        self.assertEqual(bytes(self.ble.sent[2:]), b"\xaa" * 14)
        self.assertEqual(self.usb_out.getvalue(), b"")

    def test_usb_wins_over_ble(self):
        self.connect_ble()
        self.usb_in = AA55
        self.t.poll_commands()
        self.assertEqual(self.t.mode(), "usb")
        self.assertEqual(self.ble.drops, 1)
        self.assertFalse(self.ble.adv)
        self.assertEqual(self.usb_out.getvalue(), ACK)

    def test_ble_ignored_while_usb_app_alive(self):
        self.connect_usb()
        for _ in range(5):
            self.clock.now += 1000
            self.usb_in = b"\xbb\x0d\x00"           # latido de la app
            self.ble.rx = AA55
            self.assertEqual(self.t.poll_commands(), [(0x0D, 0)])
            self.assertEqual(self.t.mode(), "usb")
            self.assertFalse(self.ble.adv)
        self.assertEqual(bytes(self.ble.sent), b"")

    def test_ble_takes_over_when_usb_goes_quiet(self):
        self.connect_usb()
        self.clock.now += 3500                       # cable suelto, sin despedida
        self.t.poll_commands()
        self.assertTrue(self.ble.adv)
        self.ble.rx = AA55
        self.t.poll_commands()
        self.assertEqual(self.t.mode(), "ble")
        self.assertNotIn(3, self.kbd)                # el USB callado aún puede mandar 0x03
        self.assertEqual(bytes(self.ble.sent), ACK)
        self.ble.dropped = True                      # fin de la sesión BLE
        self.assertTrue(self.t.link_lost())
        self.t.disconnect()
        self.assertNotIn(3, self.kbd)
        self.connect_usb()                           # la app USB vuelve y se despide
        self.t.disconnect()
        self.assertEqual(self.kbd[-1], 3)

    def test_ble_drop_is_link_lost(self):
        self.connect_ble()
        self.ble.dropped = True
        self.assertTrue(self.t.link_lost())
        self.t.disconnect()
        self.assertEqual(self.t.mode(), "none")
        self.assertTrue(self.ble.adv)

    def test_drop_after_switch_to_usb_is_not_lost(self):
        self.connect_ble()
        self.usb_in = AA55
        self.t.poll_commands()
        self.ble.dropped = True                      # el corte lo provocó el USB
        self.assertFalse(self.t.link_lost())
        self.assertEqual(self.t.mode(), "usb")

    def test_bye_over_usb_reenables_ble(self):
        self.connect_usb()
        self.t.disconnect()
        self.assertTrue(self.ble.adv)
        self.assertEqual(self.t.mode(), "none")


if __name__ == "__main__":
    unittest.main()
