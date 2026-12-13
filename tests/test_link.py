"""linkproto.py se copia a las dos placas: ambas copias deben ser idénticas."""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class LinkProtoCopies(unittest.TestCase):
    def test_copies_are_identical(self):
        self.assertEqual((ROOT / "firmware" / "linkproto.py").read_bytes(),
                         (ROOT / "firmware_c3" / "linkproto.py").read_bytes())


if __name__ == "__main__":
    unittest.main()
