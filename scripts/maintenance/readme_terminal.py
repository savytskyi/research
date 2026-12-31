"""Render the Savytskyi Research README animation with Python and FFmpeg."""

import argparse
import math
import shutil
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path

WIDTH, HEIGHT = 320, 140
SCALE, FPS, FRAMES = 2, 20, 200
CANDLE_STEP, CANDLE_FRAMES = 5, 5
# A closed series in cents. The final candle opens into the first.
CRUDE = (
    7808,
    7804,
    7816,
    7822,
    7825,
    7820,
    7810,
    7806,
    7798,
    7794,
    7801,
    7808,
    7823,
    7817,
    7830,
    7841,
    7847,
    7840,
    7843,
    7854,
    7861,
    7858,
    7848,
    7841,
    7833,
    7838,
    7820,
    7810,
    7800,
    7788,
    7782,
    7774,
    7779,
    7769,
    7784,
    7789,
    7796,
    7804,
    7814,
    7806,
)
BIDS = (20, 34, 27, 39, 31, 16, 13, 8)
ASKS = (13, 21, 32, 25, 37, 22, 16, 10)
FEED_START, FLOW_START, FLOW_END, REWIND = 18, 72, 132, 188
DITHER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))


def book_levels(frame):
    phase = math.tau * (frame // 3 * 3) / FRAMES
    return tuple(
        (
            bid + round(5 * math.sin(phase * 5 + i)),
            ask + round(6 * math.cos(phase * 4 - i)),
        )
        for i, (bid, ask) in enumerate(zip(BIDS, ASKS))
    )


def bid_share():
    levels = [
        level for frame in range(FLOW_START, FLOW_END) for level in book_levels(frame)
    ]
    return round(
        100 * sum(bid for bid, _ in levels) / sum(bid + ask for bid, ask in levels)
    )


FLOW_RESULT = f"BID MIX {bid_share()}%"


@dataclass(frozen=True)
class MarketFrame:
    frame: int

    @property
    def phase(self):
        return math.tau * self.frame / FRAMES

    @property
    def feed_opacity(self):
        return max(
            0, min(16, 2 * (self.frame - FEED_START), 2 * (FRAMES - 1 - self.frame))
        )

    @property
    def candle_index(self):
        return self.frame // CANDLE_FRAMES

    @property
    def candle_age(self):
        return self.frame % CANDLE_FRAMES

    def crude(self, index):
        start = CRUDE[index % len(CRUDE)]
        end = CRUDE[(index + 1) % len(CRUDE)]
        if index == self.candle_index:
            end = start + (end - start) * (self.candle_age + 1) // CANDLE_FRAMES
        return start, end

    @property
    def wti(self):
        return f"{self.crude(self.candle_index)[1] / 100:.2f}"

    @property
    def equity(self):
        return (
            572138 + round(190 * math.sin(self.phase) + 32 * math.cos(self.phase * 4))
        ) / 100

    @property
    def yield_rate(self):
        return f"{(426 + round(2 * math.sin(self.phase * 2))) / 100:.2f}%"

    @property
    def eth(self):
        return f"{3426 + round(9 * math.cos(self.phase * 2) + 3 * math.sin(self.phase * 5))}"

    @property
    def open_interest(self):
        return f"+{1.4 + 0.3 * math.sin(self.phase):.1f}%"


# Original 5-by-7 bitmap alphabet. Each hexadecimal digit pair is one row.
FONT = {
    key: bytes.fromhex(rows)
    for key, rows in (
        ("A", "0e11111f111111"),
        ("B", "1e11111e11111e"),
        ("C", "0f10101010100f"),
        ("D", "1e11111111111e"),
        ("E", "1f10101e10101f"),
        ("F", "1f10101e101010"),
        ("G", "0f10101711110f"),
        ("H", "1111111f111111"),
        ("I", "0e04040404040e"),
        ("J", "0702020212120c"),
        ("K", "11121418141211"),
        ("L", "1010101010101f"),
        ("M", "111b1515111111"),
        ("N", "11191915131311"),
        ("O", "0e11111111110e"),
        ("P", "1e11111e101010"),
        ("Q", "0e11111115120d"),
        ("R", "1e11111e141211"),
        ("S", "0f10100e01011e"),
        ("T", "1f040404040404"),
        ("U", "1111111111110e"),
        ("V", "11111111110a04"),
        ("W", "11111115151b11"),
        ("X", "11110a040a1111"),
        ("Y", "11110a04040404"),
        ("Z", "1f01020408101f"),
        ("0", "0e11131519110e"),
        ("1", "040c040404040e"),
        ("2", "0e11010204081f"),
        ("3", "1e01010601111e"),
        ("4", "02060a121f0202"),
        ("5", "1f10101e01011e"),
        ("6", "0608101e11110e"),
        ("7", "1f010204080808"),
        ("8", "0e11110e11110e"),
        ("9", "0e11110f01020c"),
        (" ", "00000000000000"),
        (".", "00000000000606"),
        (":", "00060600060600"),
        ("-", "0000001f000000"),
        ("+", "0004041f040400"),
        (">", "10080402040810"),
        ("/", "01010204081010"),
        ("%", "191a0204080b13"),
        ("|", "04040404040404"),
        ("=", "00001f001f0000"),
        ("[", "0e08080808080e"),
        ("]", "0e02020202020e"),
    )
}

# Background, panel, phosphor shadow, frame, text, highlight, rise, fall,
# secondary data, deep raster, mid raster, bright raster, and dark fall.
PALETTE = (
    "080911",
    "11121e",
    "272539",
    "625672",
    "e5b55d",
    "ffe59a",
    "a6dc83",
    "f08677",
    "7cc8ca",
    "1a2038",
    "2b3552",
    "514168",
    "623b46",
    "0c0e18",
    "181b2b",
    "fff2c2",
)


class Screen:
    def __init__(self):
        self.palette = [bytes.fromhex(color) for color in PALETTE]
        self.pixels = bytearray(WIDTH * HEIGHT)

    def pixel(self, x, y, ink):
        if 0 <= x < WIDTH and 0 <= y < HEIGHT:
            self.pixels[y * WIDTH + x] = ink

    def fill(self, x, y, w, h, ink):
        left, right = max(0, x), min(WIDTH, x + w)
        if left >= right:
            return
        stripe = bytes([ink]) * (right - left)
        for row in range(max(0, y), min(HEIGHT, y + h)):
            start = row * WIDTH + left
            self.pixels[start : start + len(stripe)] = stripe

    def line(self, x0, y0, x1, y1, ink, every=1):
        dx, dy = abs(x1 - x0), -abs(y1 - y0)
        step_x = 1 if x0 < x1 else -1
        step_y = 1 if y0 < y1 else -1
        error, step = dx + dy, 0
        while True:
            if step % every == 0:
                self.pixel(x0, y0, ink)
            if (x0, y0) == (x1, y1):
                return
            twice_error = 2 * error
            if twice_error >= dy:
                error += dy
                x0 += step_x
            if twice_error <= dx:
                error += dx
                y0 += step_y
            step += 1

    def text(self, x, y, words, ink, scale_x=1, scale_y=1, clip=(0, WIDTH)):
        for char in words:
            for row, mask in enumerate(FONT[char]):
                for col in range(5):
                    left = x + col * scale_x
                    if clip[0] <= left < clip[1] and mask & (16 >> col):
                        self.fill(left, y + row * scale_y, scale_x, scale_y, ink)
            x += 6 * scale_x

    def panel(self, x, y, w, h, label, accent=5):
        self.fill(x, y, w, h, 1)
        self.fill(x, y, w, 1, 3)
        self.fill(x, y + h - 1, w, 1, 3)
        self.fill(x, y + 1, 1, h - 2, 3)
        self.fill(x + w - 1, y + 1, 1, h - 2, 3)
        self.fill(x, y, 3, 3, accent)
        self.fill(x + w - 3, y + h - 3, 3, 3, 3)
        self.text(x + 5, y + 4, label, accent)

    def gif_frame(self):
        """Return an exact 2x nearest-neighbour PAL8 frame for FFmpeg."""
        stride = WIDTH * SCALE
        pixels = bytearray(stride * HEIGHT * SCALE)
        row = bytearray(stride)
        for y in range(HEIGHT):
            source = self.pixels[y * WIDTH : (y + 1) * WIDTH]
            row[::2] = source
            row[1::2] = source
            start = y * stride * SCALE
            pixels[start : start + stride * SCALE] = row * SCALE
        # The unused palette entries are transparent for GIF delta encoding.
        colors = [0xFF000000 | int.from_bytes(color, "big") for color in self.palette]
        return pixels + struct.pack("=256I", *colors, *([0] * (256 - len(colors))))


def backdrop(screen):
    for y in range(3, HEIGHT - 1, 2):
        screen.line(4, y, 315, y, 13)
    for y in (2, 137):
        screen.line(3, y, 316, y, 3)
        screen.fill(3, y, 8, 1, 5)
        screen.fill(309, y, 8, 1, 5)


def masthead(screen):
    screen.fill(7, 7, 28, 15, 5)
    screen.text(10, 11, "S/R", 1)
    screen.text(42, 7, "SAVYTSKYI RESEARCH", 5, 1, 2)
    screen.text(224, 7, "SYNTHETIC FEED", 8)
    screen.text(224, 17, "LOCAL TERMINAL", 4)


def ticker(screen, y, market):
    screen.fill(7, y, 306, 13, 14)
    screen.fill(7, y, 306, 1, 3)
    screen.fill(7, y + 12, 306, 1, 3)
    screen.fill(8, y + 1, 13, 11, 5)
    screen.text(12, y + 3, ">", 1)
    entries = (
        (f"SPX {int(market.equity)}", 6),
        (f"CL {market.wti}", 7),
        (f"10Y {market.yield_rate}", 8),
        (f"ETH {market.eth}", 6),
        (f"OI {market.open_interest}", 4),
    )
    pitch = sum((len(label) + 2) * 6 for label, _ in entries)
    x = 26 - (market.frame * pitch // FRAMES) % pitch
    while x < 309:
        for label, ink in entries:
            if x + len(label) * 6 > 24:
                screen.text(x, y + 3, label, ink, clip=(24, 309))
            x += (len(label) + 2) * 6


def candles(screen, x, y, w, h, market):
    def price_row(cents):
        return y + h - 1 - (cents - 7760) * (h - 1) // 110

    for value in (7860, 7810, 7770):
        row = price_row(value)
        screen.line(x, row, x + w - 1, row, 3, every=3)
    for guide in range(x + 2, x + w, 19):
        screen.line(guide, y, guide, y + h - 1, 2, every=2)

    count = w // CANDLE_STEP + 1
    newest = x + w - 2 - market.candle_age
    for age in range(count):
        center = newest - age * CANDLE_STEP
        if not x + 1 <= center < x + w - 1:
            continue
        index = market.candle_index - age
        start, end = market.crude(index)
        low = min(start, end) - 2 - index % len(CRUDE) % 4
        high = max(start, end) + 2 + index % len(CRUDE) % 3
        top, bottom = sorted((price_row(start), price_row(end)))
        ink = 6 if end >= start else 7
        screen.line(center, price_row(high), center, price_row(low), ink)
        screen.fill(center - 1, top, 3, bottom - top + 1, ink)


def depth(screen, x, y, w, h, market):
    middle = x + w // 2
    step = h // 8
    for i, (bid, ask) in enumerate(book_levels(market.frame)):
        row = y + i * step
        left = round(bid * (w // 2 - 2) / 45)
        right = round(ask * (w // 2 - 2) / 45)
        screen.fill(x, row, w, max(1, step - 1), 2)
        screen.fill(middle - left, row, left, max(1, step - 1), 6 if i in (0, 3) else 3)
        screen.fill(middle + 1, row, right, max(1, step - 1), 7 if i in (0, 4) else 12)
        screen.pixel(middle, row, 8)


def globe(screen, cx, cy, rx, ry, spin, front=4):
    def projected(latitude, longitude):
        lat, lon = math.radians(latitude), math.radians(longitude) + spin
        x = math.cos(lat) * math.sin(lon)
        y = math.sin(lat)
        z = math.cos(lat) * math.cos(lon)
        tilt = 0.30
        return (
            round(cx + rx * x),
            round(cy - ry * (y * math.cos(tilt) + z * math.sin(tilt))),
            z * math.cos(tilt) - y * math.sin(tilt),
        )

    arcs = [
        [projected(lat, lon) for lon in range(0, 361, 6)] for lat in range(-60, 61, 20)
    ] + [
        [projected(lat, lon) for lat in range(-90, 91, 6)] for lon in range(0, 360, 30)
    ]
    marker = [projected(lat, 60) for lat in range(-90, 91, 6)]
    for near in (False, True):
        for arc in (*arcs, marker):
            ink = 15 if arc is marker else front
            for (x0, y0, z0), (x1, y1, z1) in zip(arc, arc[1:]):
                if ((z0 + z1) >= 0) == near:
                    screen.line(
                        x0, y0, x1, y1, ink if near else 3, every=1 if near else 2
                    )


def progress(screen, x, y, length, active):
    for i in range(length):
        screen.fill(
            x + i * 4, y, 3, 5, (5 if i == active - 1 else 4) if i < active else 2
        )


def status(screen, y, market):
    frame = market.frame
    if frame < FEED_START:
        message, marker, active = "INIT LOCAL TERMINAL", "BOOT", frame // 4
        message = message[: frame * 2]
    elif frame < FLOW_START:
        message, marker, active = (
            "PROCESSING MARKET DATA",
            "COVERAGE OK",
            (frame - FEED_START) * 11 // (FLOW_START - FEED_START),
        )
    elif frame < FLOW_END:
        message, marker, active = (
            "ANALYZING ORDER FLOW",
            "DEPTH REPLAY",
            10 + (frame - FLOW_START) * 6 // (FLOW_END - FLOW_START),
        )
    elif frame < 164:
        message, marker, active = "RESEARCH COMPLETE", FLOW_RESULT, 16
    elif frame < REWIND:
        message, marker, active = "MONITORING FEEDS", "BUFFER READY", 16
    else:
        message, marker, active = (
            "REPLAY BUFFER",
            "REWIND",
            (FRAMES - frame) * 16 // (FRAMES - REWIND),
        )

    screen.fill(7, y, 306, 15, 14)
    screen.fill(7, y, 306, 1, 3)
    screen.fill(7, y + 14, 306, 1, 3)
    screen.text(12, y + 4, ">", 5)
    screen.text(24, y + 4, message, 5)
    if frame // 8 % 2 == 0:
        screen.fill(25 + len(message) * 6, y + 4, 4, 7, 4)
    progress(screen, 163, y + 5, 16, active)
    screen.text(237, y + 4, marker, 8)


def raster(screen, x, y, w, h, phase):
    for row in range(h):
        band = (row + round(4 * math.sin(phase))) % 12
        if band in (0, 11):
            continue
        ink = 2 if 4 <= band <= 7 else 9
        inset = int(w * 0.13 * (1 + math.sin(row / 9 + math.sin(phase))))
        screen.fill(x + inset, y + row, w - inset * 2, 1, ink)
        if row % 2:
            for col in range(x + inset + row % 4, x + w - inset, 4):
                screen.pixel(col, y + row, 1)


def packets(screen, market, routes):
    if not FEED_START <= market.frame < REWIND:
        return
    for index, (left, right, y) in enumerate(routes):
        screen.line(left, y, right, y, 3, every=3)
        # Each packet disappears into a panel before the next packet emerges.
        phase = (market.frame + index * 13) % 40
        if phase < 32:
            x = left + (right - left) * phase // 32
            screen.fill(max(left, x - 5), y, min(5, x - left), 1, 4)
            screen.fill(x, y - 1, 2, 2, 5)


def workstation(screen, market, feed):
    screen.panel(7, 42, 124, 70, "CL / 1 MIN")
    screen.panel(136, 42, 98, 34, "MARKET DATA", accent=8)
    screen.panel(136, 80, 98, 32, "ETH ORDER BOOK", accent=7)
    screen.panel(239, 42, 74, 70, "DATA GRID", accent=8)
    raster(screen, 243, 56, 65, 42, market.phase)
    screen.line(275, 56, 275, 99, 3, every=2)
    screen.line(245, 77, 306, 77, 3, every=2)
    globe(screen, 275, 77, 24, 18, market.phase + 0.46, front=8)
    if not feed:
        return

    screen.text(94, 46, market.wti, 5)
    candles(screen, 12, 58, 114, 39, market)
    screen.text(12, 101, "WTI FUTURES", 8)
    change = (float(market.wti) / 78.25 - 1) * 100
    screen.text(96, 101, f"{change:+.1f}%", 6 if change >= 0 else 7)
    screen.text(141, 54, f"SPX     {market.equity:7.2f}", 6)
    screen.text(141, 64, f"US10Y    {market.yield_rate:>6}", 5)
    depth(screen, 141, 93, 88, 16, market)
    screen.text(244, 101, f"OI {market.open_interest}", 6)
    packets(screen, market, ((69, 183, 114), (184, 275, 114)))


def render(frame):
    market = MarketFrame(frame)
    screen = Screen()
    backdrop(screen)
    masthead(screen)
    ticker_y = 26
    opacity = market.feed_opacity
    if opacity == 16:
        ticker(screen, ticker_y, market)
        workstation(screen, market, feed=True)
    else:
        ticker(screen, ticker_y, market)
        screen.fill(23, ticker_y + 1, 288, 11, 14)
        screen.text(26, ticker_y + 3, "WAITING FOR SYNTHETIC FEED", 4)
        workstation(screen, market, feed=False)
        if opacity:
            standby = screen.pixels[:]
            ticker(screen, ticker_y, market)
            workstation(screen, market, feed=True)
            for y in range(ticker_y, 117):
                for x in range(7, 313):
                    if DITHER[y % 4][x % 4] >= opacity:
                        index = y * WIDTH + x
                        screen.pixels[index] = standby[index]
    status(screen, 118, market)
    return screen


def export_gif(ffmpeg, path):
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pixel_format",
        "pal8",
        "-video_size",
        f"{WIDTH * SCALE}x{HEIGHT * SCALE}",
        "-framerate",
        str(FPS),
        "-i",
        "pipe:0",
        "-loop",
        "0",
        "-gifflags",
        "+offsetting+transdiff",
        str(path),
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
        assert encoder.stdin is not None
        try:
            for frame in range(FRAMES):
                encoder.stdin.write(render(frame).gif_frame())
        finally:
            encoder.stdin.close()
        if encoder.wait() != 0:
            raise subprocess.CalledProcessError(encoder.returncode, command)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("docs/images"))
    args = parser.parse_args()
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        parser.error("FFmpeg must be installed and on PATH")
    args.output.mkdir(parents=True, exist_ok=True)
    path = args.output / "research-terminal-ansi.gif"
    export_gif(ffmpeg, path)
    print(f"{path} ({path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
