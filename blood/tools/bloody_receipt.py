#!/usr/bin/env python3
"""Animate the Blood-themed Keep Receipts terminal artwork.

On a TTY this loops an ANSI animation: the receipt prints, counters tick to
the giant-probe totals, and blood drips down the frame into a growing pool.
Press Ctrl-C to exit. Use --once for a static snapshot, or --color never for
plain ASCII animation controls without color.
"""
from __future__ import annotations

import argparse
import math
import os
import pathlib
import shutil
import sys
import time
from dataclasses import dataclass

ART = pathlib.Path(__file__).parent.parent / "art" / "receipts-are-bloody.txt"
CANVAS_W = 68
CANVAS_H = 24
LEFT = 8
RIGHT = 59
TOP = 1
BOTTOM = 16
CONTENT_X = LEFT + 2
CONTENT_W = RIGHT - LEFT - 3
POOL_Y = 21
PRINT_START = 0.10
PRINT_STEP = 0.065
PRINT_SPEED = 240.0
BLOOD_START = 0.55
INTRO_DONE = 1.25
FINAL_PREVIEW_TIME = 3.2

PALETTE: dict[str, tuple[int, int, int, int]] = {
    "paper": (232, 225, 213, 255),
    "bone": (206, 192, 173, 223),
    "dim": (128, 120, 111, 245),
    "faint": (78, 72, 68, 240),
    "bright": (255, 42, 42, 196),
    "blood": (210, 18, 28, 160),
    "dark": (122, 8, 18, 124),
    "deep": (72, 4, 10, 52),
    "amber": (214, 160, 60, 178),
}

SPATTER: tuple[tuple[int, int, str, float], ...] = (
    (2, 0, "*", 0.3),
    (6, 0, ".", 1.4),
    (12, 0, ".", 2.1),
    (20, 0, "*", 0.8),
    (27, 0, ".", 2.8),
    (35, 0, "*", 1.9),
    (43, 0, ".", 0.5),
    (51, 0, ".", 2.4),
    (57, 0, "*", 1.1),
    (64, 0, ".", 3.1),
    (2, 4, ".", 1.7),
    (4, 9, "*", 2.6),
    (2, 14, "'", 0.2),
    (5, 19, ".", 2.2),
    (64, 3, ".", 0.9),
    (66, 8, "*", 2.0),
    (65, 13, "'", 1.2),
    (63, 19, ".", 2.9),
    (1, 21, ".", 1.5),
    (66, 22, "*", 0.6),
)


@dataclass(frozen=True)
class Row:
    kind: str
    text: str = ""
    label: str = ""
    value: int | str = ""
    count: bool = False


ROWS: tuple[Row, ...] = (
    Row("title", text="KEEP RECEIPTS / BLOOD CORE"),
    Row("status"),
    Row("sep"),
    Row("stat", label="SPANS IN", value=611, count=True),
    Row("stat", label="KEPT", value=172, count=True),
    Row("stat", label="TOMBSTONED", value=439, count=True),
    Row("stat", label="RECEIPT RUNS", value=77, count=True),
    Row("stat", label="RESTORE", value="EXACT"),
    Row("stat", label="NETWORK", value="NONE"),
    Row("stat", label="API KEYS", value="NONE"),
    Row("stat", label="REDACTION GATE", value="PYTHON"),
    Row("sep"),
    Row("footer", text="* TOMBSTONED / RESTORABLE *"),
    Row("sub", text="CONTEXT RESTS HERE"),
)


@dataclass(frozen=True)
class Drip:
    x: int
    offset: float
    speed: float
    cycle: float
    trail: int


DRIPS: tuple[Drip, ...] = (
    Drip(4, 0.1, 5.0, 4.7, 4),
    Drip(LEFT, 0.9, 4.2, 5.6, 3),
    Drip(RIGHT, 2.5, 4.5, 5.8, 4),
    Drip(63, 2.9, 6.6, 5.1, 6),
)


class Canvas:
    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height
        self._chars = [[" "] * width for _ in range(height)]
        self._colors: list[list[str | None]] = [
            [None] * width for _ in range(height)
        ]

    def put(self, x: int, y: int, char: str, color: str | None) -> None:
        if 0 <= x < self.width and 0 <= y < self.height:
            self._chars[y][x] = char
            self._colors[y][x] = color

    def render(self, codes: dict[str, str]) -> str:
        lines: list[str] = []
        for y in range(self.height):
            if not codes:
                lines.append("".join(self._chars[y]).rstrip())
                continue
            parts: list[str] = []
            active: str | None = None
            for x in range(self.width):
                color = self._colors[y][x]
                if color != active:
                    if color is None:
                        parts.append("\x1b[0m")
                    else:
                        parts.append(codes[color])
                    active = color
                parts.append(self._chars[y][x])
            if active is not None:
                parts.append("\x1b[0m")
            lines.append("".join(parts).rstrip())
        return "\n".join(lines)


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def ease_out_cubic(value: float) -> float:
    remaining = 1.0 - clamp(value)
    return 1.0 - remaining * remaining * remaining


def smoothstep(value: float) -> float:
    value = clamp(value)
    return value * value * (3.0 - 2.0 * value)


def color_codes(mode: str, truecolor: bool) -> dict[str, str]:
    if mode == "never":
        return {}
    if truecolor:
        return {
            name: f"\x1b[38;2;{red};{green};{blue}m"
            for name, (red, green, blue, _) in PALETTE.items()
        }
    return {
        name: f"\x1b[38;5;{index}m"
        for name, (_, _, _, index) in PALETTE.items()
    }


def status_text(t: float) -> str:
    if t < INTRO_DONE:
        dots = "." * (1 + int(t * 7) % 3)
        return f"( PRINTING{dots} )"
    return "( OFFLINE )"


def build_row(row: Row, index: int, t: float) -> tuple[str, str, dict[int, str]]:
    if row.kind == "title":
        text = row.text.center(CONTENT_W)
        start = text.find("BLOOD CORE")
        pulse = 0.5 + 0.5 * math.sin(t * 4.2)
        tone = "bright" if pulse > 0.76 else "blood"
        overrides = {
            position: tone
            for position in range(start, start + len("BLOOD CORE"))
        }
        return text, "bone", overrides

    if row.kind == "status":
        text = status_text(t).center(CONTENT_W)
        return text, "dim" if t < INTRO_DONE else "blood", {}

    if row.kind == "sep":
        return "-" * CONTENT_W, "dark", {}

    if row.kind == "stat":
        if row.count:
            row_start = PRINT_START + index * PRINT_STEP
            progress = clamp((t - row_start - 0.16) / 0.72)
            value = str(int(round(int(row.value) * ease_out_cubic(progress))))
        else:
            value = str(row.value)
        label = row.label
        spaces = max(1, CONTENT_W - len(label) - len(value))
        text = label + " " * spaces + value
        if len(text) > CONTENT_W:
            text = text[:CONTENT_W]
        value_start = CONTENT_W - len(value)
        pulse = 0.5 + 0.5 * math.sin(t * 3.2)
        if label == "TOMBSTONED":
            value_color = "bright" if pulse > 0.55 else "blood"
        elif label == "RESTORE":
            value_color = "bright" if pulse > 0.65 else "blood"
        elif label == "REDACTION GATE":
            value_color = "amber"
        elif label in ("NETWORK", "API KEYS"):
            value_color = "dim"
        else:
            value_color = "bright"
        overrides = {
            position: value_color
            for position in range(value_start, CONTENT_W)
        }
        label_color = "dim" if label in ("NETWORK", "API KEYS") else "bone"
        return text, label_color, overrides

    if row.kind == "footer":
        text = row.text.center(CONTENT_W)
        pulse = 0.5 + 0.5 * math.sin(t * 5.0 + 0.6)
        color = "bright" if pulse > 0.55 else "blood"
        return text, color, {}

    return row.text.center(CONTENT_W), "paper", {}


def draw_rows(canvas: Canvas, t: float) -> None:
    for index, row in enumerate(ROWS):
        row_start = PRINT_START + index * PRINT_STEP
        visible = int(clamp(
            (t - row_start) * PRINT_SPEED,
            0.0,
            float(CONTENT_W),
        ))
        if visible <= 0:
            continue
        text, base_color, overrides = build_row(row, index, t)
        visible = min(visible, len(text))
        for position in range(visible):
            color = overrides.get(position, base_color)
            canvas.put(
                CONTENT_X + position,
                TOP + 1 + index,
                text[position],
                color,
            )


def draw_border(canvas: Canvas, t: float) -> None:
    top_progress = clamp(t / 0.30)
    side_progress = clamp((t - 0.08) / 0.35)
    bottom_progress = clamp((t - 0.50) / 0.35)
    if t < BLOOD_START:
        border_color = "bone"
    else:
        pulse = 0.5 + 0.5 * math.sin(t * 4.5)
        if pulse > 0.82:
            border_color = "bright"
        elif pulse > 0.30:
            border_color = "blood"
        else:
            border_color = "dark"

    top_count = int((RIGHT - LEFT + 1) * top_progress)
    for offset in range(top_count):
        x = LEFT + offset
        char = "+" if x in (LEFT, RIGHT) else "-"
        canvas.put(x, TOP, char, border_color)

    side_rows = BOTTOM - TOP - 1
    side_count = int(side_rows * side_progress)
    for offset in range(side_count):
        y = TOP + 1 + offset
        canvas.put(LEFT, y, "|", border_color)
        canvas.put(RIGHT, y, "|", border_color)

    bottom_count = int((RIGHT - LEFT + 1) * bottom_progress)
    for offset in range(bottom_count):
        x = LEFT + offset
        char = "+" if x in (LEFT, RIGHT) else "-"
        canvas.put(x, BOTTOM, char, border_color)

    if t >= BLOOD_START:
        pulse = 0.5 + 0.5 * math.sin(t * 5.0)
        notch_color = "bright" if pulse > 0.5 else "blood"
        for x in (23, 33, 43):
            canvas.put(x, TOP, "v", notch_color)


def draw_pool(canvas: Canvas, t: float) -> None:
    grow = clamp((t - 0.9) / 1.35)
    if grow <= 0:
        return
    half = int(23 * smoothstep(grow))
    if half <= 0:
        return
    center = CANVAS_W // 2

    bottom_half = half + 7
    for x in range(center - bottom_half, center + bottom_half + 1):
        wave = math.sin(t * 2.4 + x * 0.37)
        if wave > 0:
            char = "'"
        elif wave > -0.5:
            char = "."
        else:
            char = "_"
        color = "deep" if wave < 0.65 else "dark"
        canvas.put(x, POOL_Y + 2, char, color)

    for x in range(center - half, center + half + 1):
        wave = math.sin(t * 3.0 + x * 0.52)
        char = "~" if wave > -0.15 else "="
        color = "blood" if wave > 0.35 else "dark"
        canvas.put(x, POOL_Y + 1, char, color)

    top_half = max(1, int(half * 0.72))
    for x in range(center - top_half, center + top_half + 1):
        wave = math.sin(t * 3.6 + x * 0.65)
        if wave < -0.55 and abs(x - center) > top_half - 3:
            continue
        if wave > -0.2:
            char = "~"
        else:
            char = "-"
        if wave > 0.78:
            color = "bright"
        elif wave > 0.1:
            color = "blood"
        else:
            color = "dark"
        if wave > 0.96:
            char = "*"
        canvas.put(x, POOL_Y, char, color)


def draw_spatter(canvas: Canvas, t: float) -> None:
    if t < 0.35:
        return
    fade = clamp((t - 0.35) / 0.5)
    for x, y, char, phase in SPATTER:
        wave = math.sin(t * 2.7 + phase)
        level = wave * 0.5 + 0.5
        if level <= (1.0 - fade) * 0.9:
            continue
        if wave > 0.72:
            color = "bright"
            glyph = char
        elif wave > 0.15:
            color = "blood"
            glyph = "," if char == "'" else char
        else:
            color = "dark"
            glyph = "." if char == "*" else "'"
        canvas.put(x, y, glyph, color)


def draw_drips(canvas: Canvas, t: float) -> None:
    elapsed = t - BLOOD_START
    if elapsed < 0:
        return
    for drip in DRIPS:
        start_y = TOP + 1 if drip.x in (LEFT, RIGHT) else TOP
        travel_distance = POOL_Y - start_y
        local = (elapsed + drip.offset) % drip.cycle
        travel = travel_distance / drip.speed
        if local < travel:
            head = int(start_y + local * drip.speed)
            tail = max(start_y, head - drip.trail)
            for y in range(tail, head):
                distance = head - y
                if distance <= 1:
                    char = "|"
                    color = "bright"
                elif distance <= 3:
                    char = "|"
                    color = "blood"
                else:
                    char = ":"
                    color = "dark"
                canvas.put(drip.x, y, char, color)
            canvas.put(drip.x, min(head, POOL_Y), "o", "bright")
            if int(local * 8) % 2 == 0:
                canvas.put(drip.x, TOP - 1, "*", "blood")
            else:
                canvas.put(drip.x, TOP - 1, ".", "dark")
        elif local < travel + 0.42:
            splash = (local - travel) / 0.42
            canvas.put(
                drip.x,
                POOL_Y - 1,
                "*" if splash < 0.5 else ".",
                "bright",
            )
            if splash < 0.75:
                canvas.put(drip.x - 1, POOL_Y - 2, ".", "blood")
                canvas.put(drip.x + 1, POOL_Y - 2, "'", "blood")
                canvas.put(drip.x, POOL_Y - 3, "'", "dark")


def render_frame(t: float, mode: str, truecolor: bool) -> str:
    canvas = Canvas(CANVAS_W, CANVAS_H)
    draw_pool(canvas, t)
    draw_spatter(canvas, t)
    draw_border(canvas, t)
    draw_rows(canvas, t)
    draw_drips(canvas, t)
    return canvas.render(color_codes(mode, truecolor))


def resolve_color_mode(requested: str) -> tuple[str, bool]:
    if requested == "never":
        return "never", False
    if requested == "auto":
        if (
            not sys.stdout.isatty()
            or "NO_COLOR" in os.environ
            or os.environ.get("TERM") == "dumb"
        ):
            return "never", False
    truecolor = os.environ.get("COLORTERM", "").lower() in (
        "truecolor",
        "24bit",
    )
    return "color", truecolor


def frame_payload(frame: str) -> str:
    lines = frame.split("\n")
    return "\x1b[H" + "\n".join(line + "\x1b[K" for line in lines)


def run_animation(
    mode: str,
    truecolor: bool,
    fps: float,
    frames: int,
) -> int:
    interactive = sys.stdout.isatty()
    if interactive:
        size = shutil.get_terminal_size((80, 24))
        if size.columns < CANVAS_W or size.lines < CANVAS_H:
            print(
                f"Resize terminal to at least {CANVAS_W}x{CANVAS_H} "
                "to run the animation."
            )
            return 2
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J")

    started = time.monotonic()
    frame_index = 0
    try:
        while frames == 0 or frame_index < frames:
            t = frame_index / fps
            frame = render_frame(t, mode, truecolor)
            sys.stdout.write(frame_payload(frame))
            sys.stdout.flush()
            frame_index += 1
            if frames and frame_index >= frames:
                break
            delay = started + frame_index / fps - time.monotonic()
            if delay > 0:
                time.sleep(delay)
    except KeyboardInterrupt:
        return 0
    except BrokenPipeError:
        return 0
    finally:
        if interactive:
            sys.stdout.write("\x1b[0m\x1b[?25h\x1b[?1049l")
            sys.stdout.flush()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--color",
        choices=["auto", "always", "never"],
        default="auto",
        help="ANSI color mode (default: auto)",
    )
    parser.add_argument(
        "--fps",
        type=float,
        default=24.0,
        help="animation frames per second (default: 24)",
    )
    parser.add_argument(
        "--frames",
        type=int,
        default=0,
        help="stop after N frames (default: loop until Ctrl-C)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="print one final frame and exit",
    )
    args = parser.parse_args()
    if args.fps <= 0:
        parser.error("--fps must be positive")
    if args.frames < 0:
        parser.error("--frames cannot be negative")

    mode, truecolor = resolve_color_mode(args.color)
    if args.once or (not sys.stdout.isatty() and args.frames == 0):
        sys.stdout.write(
            render_frame(FINAL_PREVIEW_TIME, mode, truecolor) + "\n"
        )
        return 0
    return run_animation(mode, truecolor, args.fps, args.frames)


if __name__ == "__main__":
    raise SystemExit(main())
