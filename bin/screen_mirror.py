"""Shows the touchscreen on a relay's web page, and brings its touches back.

The printer connects to the relay (relay/worker.js), so nothing on the network
has to be opened. The screen is only read while somebody is looking at it, and
then this uses about a fifth of one core at most, at the lowest priority.
"""
import base64
import ipaddress
import json
import mmap
import os
import re
import secrets
import socket
import ssl
import struct
import time
import urllib.parse
import zlib

FB = os.environ.get("MIRROR_FB", "/dev/fb0")
FB_SYS = os.environ.get("MIRROR_FB_SYS", "/sys/class/graphics/fb0")
TOUCH = os.environ.get("MIRROR_TOUCH", "")

STRIP = 16          # rows compared at a time
MESSAGE_ROWS = 64   # rows sent at a time
BUSY_PART = 0.2     # of one core, for reading and packing the screen
FASTEST = 0.1       # seconds from one picture to the next
FINGER_SECONDS = 4  # a finger nobody says is still there is lifted

DEFAULT_CONFIG = """\
# Screen Mirror: see and touch this printer's screen from anywhere.
#
# Set the link to your relay, for example
#   link: https://screen-mirror.example.workers.dev
# A long random key is added to it here within a few seconds. Open the link with
# the key in a browser to see the screen. EVERYBODY WHO HAS IT CAN USE THE
# PRINTER: do not share it. Delete the key to get another one, or the whole link
# to turn this off.
link:

# no only shows the screen
touch: yes

# how the panel is turned, the same number as the screen's display_rotate
rotate: 1
"""


def log(text):
    print(time.strftime("%H:%M:%S ") + text)


# ---------------------------------------------------------------- settings
def config_path():
    folder = os.environ.get("OC_CONFIG_DIR", "")
    if not os.path.isdir(folder):  # a tunneled printer has none
        folder = os.environ.get("OC_PLUGIN_DATA", ".")
    return os.path.join(folder, "screen-mirror.cfg")


def own_network(host):
    """An address nobody on the internet is in between of."""
    if host == "localhost":
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return False


def read_config(path):
    """The settings; a link without a key gets one, in the file as well."""
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(DEFAULT_CONFIG)
    with open(path) as f:
        text = f.read()
    found = dict(re.findall(r"^(\w+)[ \t]*[:=][ \t]*(.*?)[ \t]*$", text, re.M))
    link = found.get("link", "").rstrip("/")
    if link:
        url = urllib.parse.urlsplit(link)
        # the key is in the link: without https anybody on the way could read it
        if not url.hostname or not (url.scheme == "https" or url.scheme == "http" and own_network(url.hostname)):
            log("the link has to start with https:// (http:// only for an address in your own network)")
            link = ""
        elif not url.path:
            link += "/" + secrets.token_urlsafe(24)
            text = re.sub(r"^link[ \t]*[:=].*$", lambda m: "link: " + link, text, count=1, flags=re.M)
            with open(path + ".new", "w") as f:
                f.write(text)
            os.replace(path + ".new", path)
            log("added a key to the link in " + path)
    rotate = found.get("rotate", "1")
    return {"link": link, "touch": found.get("touch", "yes").lower() not in ("no", "false", "0", "off"),
            "rotate": int(rotate) if rotate in ("0", "1", "2", "3") else 1}


# ---------------------------------------------------------------- websocket
class Closed(Exception):
    pass


class WebSocket:
    """Only what is needed to talk to the relay."""

    def __init__(self, link):
        url = urllib.parse.urlsplit(link)
        secure = url.scheme == "https"
        port = url.port or (443 if secure else 80)
        self.sock = socket.create_connection((url.hostname, port), timeout=15)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if secure:
            self.sock = ssl.create_default_context().wrap_socket(self.sock, server_hostname=url.hostname)
        self.buffer = b""
        host = url.hostname if url.port is None else "%s:%d" % (url.hostname, port)
        self.sock.sendall(("GET %s/ws?role=printer HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\nUser-Agent: opencreator-screen-mirror\r\n\r\n"
                           % (url.path, host, base64.b64encode(os.urandom(16)).decode())).encode())
        while b"\r\n\r\n" not in self.buffer:
            self._fill()
            if len(self.buffer) > 65536:
                raise Closed("not a relay")
        head, self.buffer = self.buffer.split(b"\r\n\r\n", 1)
        status = head.split(b"\r\n", 1)[0].decode("ascii", "replace")
        if " 101 " not in status + " ":
            raise Closed("the relay said " + status)
        self.heard = time.monotonic()

    def _fill(self):
        data = self.sock.recv(65536)
        if not data:
            raise Closed("the relay closed the connection")
        self.buffer += data

    def send(self, data, opcode=None):
        if opcode is None:
            opcode = 1 if isinstance(data, str) else 2
        if isinstance(data, str):
            data = data.encode()
        size = len(data)
        head = bytes([0x80 | opcode])
        if size < 126:
            head += bytes([0x80 | size])
        elif size < 65536:
            head += struct.pack(">BH", 0x80 | 126, size)
        else:
            head += struct.pack(">BQ", 0x80 | 127, size)
        # Clients have to mask. Against proxies that take what is sent for a
        # request of its own, which a mask of zeroes leaves as it is: so a random
        # one, all of it at once as one large number.
        mask = os.urandom(4)
        whole = mask * (size // 4 + 1)
        masked = (int.from_bytes(data, "big") ^ int.from_bytes(whole[:size], "big")).to_bytes(size, "big")
        self.sock.settimeout(30)
        self.sock.sendall(head + mask + masked)

    def _frame(self):
        """The first whole frame in the buffer, taken out of it, or None."""
        if len(self.buffer) < 2:
            return None
        first, second = self.buffer[:2]
        size = second & 0x7F
        if size > 125 or second & 0x80:
            raise Closed("not a relay")  # it sends nothing this long, nor masked
        if len(self.buffer) < 2 + size:
            return None
        data, self.buffer = self.buffer[2:2 + size], self.buffer[2 + size:]
        return first & 0x0F, data

    def receive(self, seconds):
        """The next text message, None when there is none in that time."""
        until = time.monotonic() + seconds
        while True:
            frame = self._frame()
            if frame is None:
                try:
                    self.sock.settimeout(max(0.001, until - time.monotonic()))
                    self._fill()
                except (socket.timeout, ssl.SSLWantReadError):
                    if time.monotonic() - self.heard > 60:
                        raise Closed("the relay went quiet")
                    return None
                continue
            self.heard = time.monotonic()
            opcode, data = frame
            if opcode == 8:
                raise Closed("the relay closed the connection")
            if opcode == 9:
                self.send(data, 10)
            elif opcode == 1:
                return data.decode("utf-8", "replace")

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


# ---------------------------------------------------------------- screen
def numbers(name):
    with open(os.path.join(FB_SYS, name)) as f:
        return [int(n) for n in f.read().replace(",", " ").split()]


class Screen:
    def __init__(self):
        # virtual_size counts the second buffer too; modes has the real one
        self.width, height = numbers("virtual_size")
        with open(os.path.join(FB_SYS, "modes")) as f:
            size = re.search(r":(\d+)x(\d+)", f.read())
        self.height = int(size.group(2)) if size else height
        self.stride = numbers("stride")[0]
        if numbers("bits_per_pixel")[0] != 32:
            raise RuntimeError("only a 32 bit screen can be mirrored")
        self.fb = open(FB, "rb", buffering=0)
        self.last = None

    def close(self):
        self.fb.close()

    def forget(self):
        self.last = None

    def changes(self):
        """(first row, rows, packed pixels) for each part that changed."""
        start, size = numbers("pan")[1] * self.stride, self.height * self.stride
        if start:
            # a program that draws the next picture beside the one that is shown: the
            # kernel only lets read() at the first, but maps both
            with mmap.mmap(self.fb.fileno(), start + size, mmap.MAP_SHARED, mmap.PROT_READ) as both:
                now = both[start:]
        else:
            self.fb.seek(0)
            now = self.fb.read(size)
        while len(now) < size:
            more = self.fb.read(size - len(now))
            if not more:
                raise RuntimeError("the screen could not be read")
            now += more
        step = STRIP * self.stride
        before, self.last = self.last, now
        changed = [y for y in range(0, self.height, STRIP)
                   if before is None or now[y * self.stride:y * self.stride + step] != before[y * self.stride:y * self.stride + step]]
        out = []
        while changed:
            first = changed.pop(0)
            end = first + STRIP
            while changed and changed[0] == end and end - first < MESSAGE_ROWS:
                end = changed.pop(0) + STRIP
            end = min(end, self.height)
            out.append((first, end - first, self.pack(now, first, end)))
        return out

    def pack(self, pixels, first, end):
        part = pixels[first * self.stride:end * self.stride]
        if self.stride != self.width * 4:
            part = b"".join(part[i:i + self.width * 4] for i in range(0, len(part), self.stride))
        # a colour at a time: it packs better, and leaves out the unused fourth
        return zlib.compress(part[2::4] + part[1::4] + part[0::4], 1)


# ---------------------------------------------------------------- touch
def touch_device():
    if TOUCH:
        return TOUCH
    with open("/proc/bus/input/devices") as f:
        for device in f.read().split("\n\n"):
            name = re.search(r'^N: Name="(.*)"', device, re.M)
            event = re.search(r"^H: Handlers=.*\b(event\d+)", device, re.M)
            if name and event and re.search("goodix|touch", name.group(1), re.I):
                return "/dev/input/" + event.group(1)
    return "/dev/input/event2"


class Finger:
    """Puts events into the touch device, in the form its driver has them."""
    KEY, ABS, SYN = 1, 3, 0

    def __init__(self, width, height):
        self.fd = os.open(touch_device(), os.O_WRONLY)
        self.width, self.height = width, height
        self.down = False
        self.seen = 0

    def _write(self, *events):
        os.write(self.fd, b"".join(struct.pack("=iiHHi", 0, 0, *event) for event in events + ((0, 2, 0), (0, 0, 0))))

    def move(self, x, y):
        x = max(0, min(self.width - 1, int(x)))
        y = max(0, min(self.height - 1, int(y)))
        at = [(self.ABS, 53, x), (self.ABS, 54, y), (self.ABS, 48, 20), (self.ABS, 50, 20), (self.ABS, 57, 0)]
        if not self.down:
            at.insert(0, (self.KEY, 330, 1))
        self.down = True
        self.seen = time.monotonic()
        self._write(*at)

    def lift(self):
        if self.down:
            self.down = False
            self._write((self.KEY, 330, 0))

    def lift_forgotten(self):
        if self.down and time.monotonic() - self.seen > FINGER_SECONDS:
            self.lift()

    def close(self):
        self.lift()
        os.close(self.fd)


# ---------------------------------------------------------------- mirror
class Mirror:
    def __init__(self, settings):
        self.settings = settings
        self.viewers = 0
        self.start_over = True
        self.drawn = True

    def handle(self, text, finger):
        try:
            message = json.loads(text)
            kind = message.get("t")
            if kind == "viewers":
                self.viewers = int(message["n"])
                self.start_over = self.drawn = True
                if finger and not self.viewers:
                    finger.lift()
            elif kind == "ok":
                self.drawn = True
            elif kind == "touch" and finger:
                finger.move(message["x"], message["y"])
            elif kind == "lift" and finger:
                finger.lift()
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            pass  # not from our page

    def run(self, changed):
        """Until the connection or the settings change."""
        ws = WebSocket(self.settings["link"])
        screen = finger = None
        try:
            screen = Screen()
            if self.settings["touch"]:
                finger = Finger(screen.width, screen.height)
            log("connected; open the link in screen-mirror.cfg to see the screen")
            pinged = sent = next_look = time.monotonic()
            while True:
                now = time.monotonic()
                if finger:
                    finger.lift_forgotten()
                if now - pinged > 20:
                    pinged = now
                    ws.send(b"", 9)
                    if changed():
                        log("the settings changed")
                        return
                looking = self.viewers and (self.drawn or now - sent > 10)
                if not looking or now < next_look:
                    message = ws.receive(max(0, next_look - now) if looking else 1)
                    if message is not None:
                        self.handle(message, finger)
                    continue
                if self.start_over:
                    self.start_over = False
                    screen.forget()
                    ws.send(json.dumps({"t": "hello", "w": screen.width, "h": screen.height,
                                        "rotate": self.settings["rotate"], "touch": bool(finger)}))
                started = time.process_time()
                parts = screen.changes()
                for first, rows, packed in parts:
                    ws.send(struct.pack(">HH", first, rows) + packed)
                if parts:
                    ws.send('{"t":"end"}')
                    self.drawn = False
                    sent = time.monotonic()
                spent = time.process_time() - started
                next_look = time.monotonic() + max(FASTEST, spent * (1 / BUSY_PART - 1))
        finally:
            ws.close()
            if finger:
                finger.close()
            if screen:
                screen.close()


def main():
    os.nice(19)
    path = config_path()
    wait = 5
    said = None
    began = 0
    while True:
        try:
            settings = read_config(path)
            if not settings["link"]:
                if said != "off":
                    log("no link in %s: off" % path)
                said = "off"
                time.sleep(10)
                continue
            said = None
            began = time.monotonic()
            Mirror(settings).run(lambda: read_config(path) != settings)
            wait = 5
            continue
        except (Closed, OSError, RuntimeError, ValueError) as e:
            log("%s; trying again" % e)
        if time.monotonic() - began > 60:
            wait = 5
        time.sleep(wait)
        wait = min(wait * 2, 60)


if __name__ == "__main__":
    main()
