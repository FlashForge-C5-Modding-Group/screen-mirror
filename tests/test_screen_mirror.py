"""python3 tests/test_screen_mirror.py"""
import os
import struct
import sys
import tempfile
import time
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin"))
import screen_mirror as m


class Settings(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "screen-mirror.cfg")

    def test_off_until_there_is_a_link(self):
        self.assertEqual(m.read_config(self.path), {"link": "", "touch": True, "rotate": 1})

    def test_key_is_added_once_and_kept(self):
        m.read_config(self.path)
        text = open(self.path).read().replace("\nlink:", "\nlink: https://relay.example/")
        open(self.path, "w").write(text)
        link = m.read_config(self.path)["link"]
        self.assertRegex(link, r"^https://relay\.example/[\w-]{32}$")
        self.assertEqual(m.read_config(self.path)["link"], link)
        self.assertIn("\nlink: " + link + "\n", open(self.path).read())

    def test_not_a_link(self):
        open(self.path, "w").write("link: relay.example\ntouch: no\nrotate: 9\n")
        self.assertEqual(m.read_config(self.path), {"link": "", "touch": False, "rotate": 1})

    def test_plain_http_only_at_home(self):
        key = "/" + "k" * 32
        for host, allowed in (("192.168.1.5:8787", True), ("100.113.1.2:8787", True), ("localhost:8787", True),
                              ("8.8.8.8", False), ("relay.example", False)):
            open(self.path, "w").write("link: http://" + host + key + "\n")
            self.assertEqual(bool(m.read_config(self.path)["link"]), allowed, host)


class FakeScreen(unittest.TestCase):
    W, H, STRIDE = 6, 40, 32  # a stride wider than the picture

    def setUp(self):
        folder = tempfile.mkdtemp()
        for name, text in (("virtual_size", "6,80"), ("modes", "U:6x40p-0"), ("stride", "32"), ("bits_per_pixel", "32"), ("pan", "0,40")):
            open(os.path.join(folder, name), "w").write(text)
        m.FB, m.FB_SYS = os.path.join(folder, "fb"), folder
        self.pixels = bytearray(b"\x11\x22\x33\x00" * (self.STRIDE // 4) * self.H)
        self.write()
        self.screen = m.Screen()

    def tearDown(self):
        self.screen.close()

    def write(self):
        with open(m.FB, "wb") as f:  # what is shown is the second buffer
            f.write(b"\xff" * self.STRIDE * self.H + self.pixels)

    def test_all_then_only_what_changed(self):
        first = self.screen.changes()
        self.assertEqual([(y, rows) for y, rows, _ in first], [(0, 40)])
        n = self.W * 40
        self.assertEqual(zlib.decompress(first[0][2]), b"\x33" * n + b"\x22" * n + b"\x11" * n)
        self.assertEqual(self.screen.changes(), [])
        self.pixels[35 * self.STRIDE] = 0xAA
        self.write()
        self.assertEqual([(y, rows) for y, rows, _ in self.screen.changes()], [(32, 8)])
        self.screen.forget()
        self.assertEqual(len(self.screen.changes()), 1)


class Touch(unittest.TestCase):
    def setUp(self):
        m.TOUCH = os.path.join(tempfile.mkdtemp(), "event")
        open(m.TOUCH, "w").close()
        self.finger = m.Finger(480, 800)

    def tearDown(self):
        m.TOUCH = ""

    def events(self):
        return [e[2:] for e in struct.iter_unpack("=iiHHi", open(m.TOUCH, "rb").read())]

    def test_tap_stays_on_the_panel(self):
        self.finger.move(9999, -5)
        self.finger.lift()
        self.finger.lift()
        events = self.events()
        self.assertEqual(events[0], (1, 330, 1))
        self.assertIn((3, 53, 479), events)
        self.assertIn((3, 54, 0), events)
        self.assertEqual(events[-3:], [(1, 330, 0), (0, 2, 0), (0, 0, 0)])
        self.assertEqual(events.count((1, 330, 0)), 1)
        self.finger.close()

    def test_a_lost_finger_is_lifted(self):
        mirror = m.Mirror({"touch": True})
        mirror.handle('{"t":"touch","x":1,"y":2}', self.finger)
        self.finger.lift_forgotten()
        self.assertTrue(self.finger.down)
        self.finger.seen -= m.FINGER_SECONDS + 1
        self.finger.lift_forgotten()
        self.assertFalse(self.finger.down)
        mirror.handle('{"t":"touch","x":1,"y":2}', self.finger)
        mirror.handle('{"t":"viewers","n":0}', self.finger)
        self.assertFalse(self.finger.down)
        for junk in ("", "[]", '{"t":"touch"}', '{"t":"touch","x":"a","y":null}', '{"t":"viewers","n":{}}', '{"t":"touch","x":1e999,"y":1}'):
            mirror.handle(junk, self.finger)
        self.finger.close()


if __name__ == "__main__":
    unittest.main()
