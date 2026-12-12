#!/usr/bin/env python3
"""Prefire -- a fast pixel triggerbot for Windows.

What this version fixes over the original
-----------------------------------------
* No per-frame PIL object: the raw BGRA buffer returned by mss is scanned
  directly, so the hot path is one grab plus a few hundred byte comparisons.
* One mss instance for the whole session instead of a fresh one per frame.
* SendInput() with hardware scancodes instead of mouse_event()/keybd_event().
* GetAsyncKeyState() instead of GetKeyState(): the old call reports the state
  of the console thread's message queue, which is empty while the game has
  focus, so the counter-strafe never ran.
* The scan box follows the foreground window's client area (works on any
  monitor, not just the primary one) and is skipped while our own console or
  a window that fails the optional title filter is focused.
* A broken config.txt can no longer crash the script: values are validated and
  re-prompted, and the file is rewritten in the normalised format.
* Missing dependencies are installed with sys.executable and then re-imported
  (the old code installed them and carried on with undefined names).
* Shutdown releases every key and mouse button it pressed.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

IS_WINDOWS = os.name == "nt"

# --------------------------------------------------------------------- console
ERROR = "\x1b[38;5;255m[\x1b[31m-\x1b[38;5;255m]"
SUCCESS = "\x1b[38;5;255m[\x1b[32m+\x1b[38;5;255m]"
INFO = "\x1b[38;5;255m[\x1b[35m*\x1b[38;5;255m]"

CONFIG_NAME = "config.txt"

HIGHLIGHTS = {
    "red": (152, 20, 37),
    "purple": (250, 100, 250),
}

CONFIG_KEYS = {
    "trigger",
    "highlight",
    "mode",
    "fov",
    "tolerance",
    "max_fps",
    "cooldown",
    "window",
}

# While a direction is held, tap its opposite so the player stands still.
# (virtual-key code, scancode to send)  A<->D, W<->S
COUNTERSTRAFE = (
    (0x41, 0x20),  # A held -> tap D
    (0x44, 0x1E),  # D held -> tap A
    (0x57, 0x1F),  # W held -> tap S
    (0x53, 0x11),  # S held -> tap W
)

CLICK_HOLD = 0.005   # seconds the left button stays down
STRAFE_HOLD = 0.100  # seconds to stand still before shooting

# ----------------------------------------------------------------- win32 types
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
STD_OUTPUT_HANDLE = -11
ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


class COORD(ctypes.Structure):
    _fields_ = (("X", ctypes.c_short), ("Y", ctypes.c_short))


class SMALL_RECT(ctypes.Structure):
    _fields_ = (
        ("Left", ctypes.c_short),
        ("Top", ctypes.c_short),
        ("Right", ctypes.c_short),
        ("Bottom", ctypes.c_short),
    )


class MOUSEINPUT(ctypes.Structure):
    _fields_ = (
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    )


class KEYBDINPUT(ctypes.Structure):
    _fields_ = (
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    )


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = (
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    )


class _INPUTUNION(ctypes.Union):
    _fields_ = (("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT))


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = (("type", wintypes.DWORD), ("u", _INPUTUNION))


if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetForegroundWindow.argtypes = ()
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    user32.GetClientRect.restype = wintypes.BOOL
    user32.ClientToScreen.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
    user32.ClientToScreen.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    user32.SendInput.restype = wintypes.UINT
    user32.SetProcessDPIAware.restype = wintypes.BOOL
    user32.SetProcessDPIAware.argtypes = ()

    kernel32.GetStdHandle.argtypes = (wintypes.DWORD,)
    kernel32.GetStdHandle.restype = wintypes.HANDLE
    kernel32.GetConsoleMode.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.SetConsoleMode.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.GetConsoleWindow.restype = wintypes.HWND
    kernel32.GetCurrentProcessId.restype = wintypes.DWORD
    kernel32.Beep.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel32.SetConsoleTitleW.argtypes = (wintypes.LPCWSTR,)
    kernel32.SetConsoleScreenBufferSize.argtypes = (wintypes.HANDLE, COORD)
    kernel32.SetConsoleWindowInfo.argtypes = (
        wintypes.HANDLE,
        wintypes.BOOL,
        ctypes.POINTER(SMALL_RECT),
    )
else:  # pragma: no cover - the script refuses to run off Windows
    user32 = kernel32 = None


# ----------------------------------------------------------------------- setup
def setup_console(title="Prefire", columns=80, rows=18, scrollback=9999):
    """Resize the console and turn on ANSI colours without spawning cmd.exe."""
    try:
        handle = kernel32.GetStdHandle(STD_OUTPUT_HANDLE)
        if not handle:
            return
        mode = wintypes.DWORD()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING)
        kernel32.SetConsoleTitleW(title)
        try:
            window = SMALL_RECT(0, 0, columns - 1, rows - 1)
            kernel32.SetConsoleWindowInfo(handle, True, ctypes.byref(window))
        except Exception:
            pass
        kernel32.SetConsoleScreenBufferSize(handle, COORD(columns, scrollback))
        window = SMALL_RECT(0, 0, columns - 1, rows - 1)
        kernel32.SetConsoleWindowInfo(handle, True, ctypes.byref(window))
    except Exception:
        pass


def enable_dpi_awareness():
    """Make client rects and screen pixels agree on high-DPI displays."""
    if not IS_WINDOWS:
        return
    try:
        user32.SetProcessDPIAware()
        return
    except Exception:
        pass
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAwareContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass


def ensure_dependencies():
    """Install mss/keyboard if needed and prove the import works afterwards."""
    missing = []
    for module, package in (("mss", "mss"), ("keyboard", "keyboard")):
        try:
            __import__(module)
        except ImportError:
            missing.append(package)
    if not missing:
        return

    print(f"{INFO} Installing: {', '.join(missing)}")
    command = [
        sys.executable, "-m", "pip", "install", *missing,
        "--quiet", "--no-warn-script-location", "--disable-pip-version-check",
    ]
    try:
        subprocess.run(command, check=False)
    except OSError as exc:
        print(f"{ERROR} Could not run pip: {exc}")
        raise SystemExit(1)

    for module in missing:
        try:
            __import__(module)
        except ImportError:
            print(f"{ERROR} Still missing '{module}'. Run: {sys.executable} -m pip install {module}")
            raise SystemExit(1)


# ---------------------------------------------------------------------- config
@dataclass
class Config:
    trigger: str
    highlight: str
    mode: str
    fov: int
    tolerance: int
    max_fps: int
    cooldown: float
    window: str


def _as_int(value, default, low, high):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _as_float(value, default, low, high):
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return max(low, min(high, number))


def normalise_trigger(text):
    if not text:
        return ""
    return "+".join(part.strip() for part in str(text).split("+") if part.strip())


def valid_hotkey(text, keyboard):
    if not text:
        return False
    try:
        return bool(keyboard.parse_hotkey(text))
    except Exception:
        return False


def read_config(path):
    """Accept the old bare two-line file and the new key = value format."""
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}

    values = {}
    positional = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if "=" in line:
            key, _, value = line.partition("=")
            key = key.strip().lower()
            if key in CONFIG_KEYS:
                values[key] = value.strip()
                continue
        positional.append(line)

    if positional:
        values.setdefault("trigger", positional[0])
        if len(positional) > 1:
            values.setdefault("highlight", positional[1])
        if len(positional) > 2:
            values.setdefault("mode", positional[2])
    return values


def prompt_highlight():
    print(f"{INFO} Enemy highlight colour\n")
    print("[\x1b[35m1\x1b[38;5;255m] Red (default)")
    print("[\x1b[35m2\x1b[38;5;255m] Purple\n")
    while True:
        answer = input("> ").strip().lower()
        if answer in ("1", "r", "red"):
            return "red"
        if answer in ("2", "p", "purple"):
            return "purple"
        print(f"{ERROR} Choose 1 or 2.")


def prompt_mode():
    print(f"{INFO} Mode\n")
    print("[\x1b[35m1\x1b[38;5;255m] Hold")
    print("[\x1b[35m2\x1b[38;5;255m] Toggle\n")
    while True:
        answer = input("> ").strip().lower()
        if answer in ("1", "h", "hold"):
            return "hold"
        if answer in ("2", "t", "toggle"):
            return "toggle"
        print(f"{ERROR} Choose 1 or 2.")


def prompt_hotkey(keyboard):
    print(f"{INFO} Trigger key -- e.g. c, ` or ctrl+alt+z")
    while True:
        answer = normalise_trigger(input("> ").strip())
        if valid_hotkey(answer, keyboard):
            return answer
        print(f"{ERROR} Not a hotkey the keyboard module understands. Try again.")


def write_config(path, cfg):
    text = (
        "# Prefire config. 'key = value'; everything after # is ignored.\n"
        "# Any key name the 'keyboard' module knows: c, `, ctrl+alt+z, ...\n"
        f"trigger = {cfg.trigger}\n"
        "# red or purple\n"
        f"highlight = {cfg.highlight}\n"
        "# hold or toggle\n"
        f"mode = {cfg.mode}\n"
        "# half-size in pixels of the square scanned at the centre of the window\n"
        f"fov = {cfg.fov}\n"
        "# per-channel colour tolerance (0-255)\n"
        f"tolerance = {cfg.tolerance}\n"
        "# 0 = uncapped, otherwise scans per second\n"
        f"max_fps = {cfg.max_fps}\n"
        "# minimum seconds between shots (0 disables)\n"
        f"cooldown = {cfg.cooldown:g}\n"
        "# optional: only fire while the focused window title contains this\n"
        f"window = {cfg.window}\n"
    )
    try:
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        print(f"{ERROR} Could not write {CONFIG_NAME}: {exc}")


def load_config(keyboard):
    path = Path(__file__).resolve().with_name(CONFIG_NAME)
    values = read_config(path)
    changed = not path.exists()

    trigger = normalise_trigger(values.get("trigger"))
    if not trigger or not valid_hotkey(trigger, keyboard):
        trigger = "k"
        # Still write config so it persists
        if changed or values.get("trigger") != "k":
            values["trigger"] = "k"
            changed = True
    elif trigger != values.get("trigger"):
        # update in-memory dict so write_config picks it up
        values["trigger"] = trigger

    highlight = str(values.get("highlight", "")).strip().lower()
    if highlight in ("1", "r", "red"):
        highlight = "red"
    elif highlight in ("2", "p", "purple"):
        highlight = "purple"
    else:
        highlight = prompt_highlight()
        changed = True

    mode = str(values.get("mode", "")).strip().lower()
    if mode in ("1", "h", "hold"):
        mode = "hold"
    elif mode in ("2", "t", "toggle"):
        mode = "toggle"
    else:
        mode = prompt_mode()
        changed = True

    cfg = Config(
        trigger=trigger,
        highlight=highlight,
        mode=mode,
        fov=_as_int(values.get("fov"), 5, 1, 200),
        tolerance=_as_int(values.get("tolerance"), 20, 0, 255),
        max_fps=_as_int(values.get("max_fps"), 0, 0, 10000),
        cooldown=_as_float(values.get("cooldown"), 0.08, 0.0, 5.0),
        window=str(values.get("window", "")).strip(),
    )

    if changed:
        write_config(path, cfg)
        print(f"{SUCCESS} Wrote {CONFIG_NAME}")

    print(f"{SUCCESS} Hotkey: {cfg.trigger}")
    print(f"{SUCCESS} Highlight: {cfg.highlight}")
    print(f"{SUCCESS} Mode: {cfg.mode}")
    print(f"{SUCCESS} FOV: {cfg.fov * 2}x{cfg.fov * 2}px, tolerance {cfg.tolerance}")
    if cfg.window:
        print(f"{SUCCESS} Window filter: {cfg.window}")
    print()
    return cfg


# ------------------------------------------------------------------- win32 io
def beep(frequency, duration=90):
    try:
        kernel32.Beep(frequency, duration)
    except Exception:
        pass


def window_title(hwnd):
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def is_own_window(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value == kernel32.GetCurrentProcessId()


def key_is_down(vk):
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def _send(*inputs):
    count = len(inputs)
    array = (INPUT * count)(*inputs)
    user32.SendInput(count, array, ctypes.sizeof(INPUT))


def send_scancode(scan, up=False):
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki.wVk = 0
    inp.ki.wScan = scan
    inp.ki.dwFlags = KEYEVENTF_SCANCODE | (KEYEVENTF_KEYUP if up else 0)
    _send(inp)


def click_left(hold=CLICK_HOLD):
    down = INPUT()
    down.type = INPUT_MOUSE
    down.mi.dwFlags = MOUSEEVENTF_LEFTDOWN
    up = INPUT()
    up.type = INPUT_MOUSE
    up.mi.dwFlags = MOUSEEVENTF_LEFTUP
    _send(down)
    try:
        time.sleep(hold)
    finally:
        _send(up)


# ------------------------------------------------------------------------ bot
class TriggerBot:
    def __init__(self, cfg, keyboard, mss):
        self.cfg = cfg
        self.keyboard = keyboard
        self.mss = mss
        self.colour = HIGHLIGHTS[cfg.highlight]
        self.trigger_keys = [part for part in cfg.trigger.split("+") if part]
        self.active = False
        self.shots = 0
        self._wake = threading.Event()
        self._region_hwnd = None
        self._region = None
        self._region_time = 0.0
        self._status = ""

    # -- input ------------------------------------------------------------
    def _toggle(self):
        self.active = not self.active
        beep(760 if self.active else 240)
        self._wake.set()

    def _trigger_down(self):
        for key in self.trigger_keys:
            if not self.keyboard.is_pressed(key):
                return False
        return True

    def fire(self, latency):
        strafing = [scan for vk, scan in COUNTERSTRAFE if key_is_down(vk)]
        try:
            for scan in strafing:
                send_scancode(scan)
            if strafing:
                time.sleep(STRAFE_HOLD)
            click_left()
        finally:
            for scan in strafing:
                send_scancode(scan, up=True)
        self._report(latency)

    # -- capture ----------------------------------------------------------
    def zone(self):
        now = time.perf_counter()
        hwnd = user32.GetForegroundWindow()
        if not hwnd or is_own_window(hwnd):
            return None
        if self._region_hwnd == hwnd and now - self._region_time < 1.0:
            return self._region

        if self.cfg.window and self.cfg.window.lower() not in window_title(hwnd).lower():
            return None

        rect = wintypes.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
            return None
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        fov = self.cfg.fov
        if width < 2 * fov or height < 2 * fov:
            return None

        origin = wintypes.POINT(0, 0)
        if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
            return None

        self._region = {
            "left": origin.x + width // 2 - fov,
            "top": origin.y + height // 2 - fov,
            "width": 2 * fov,
            "height": 2 * fov,
        }
        self._region_hwnd = hwnd
        self._region_time = now
        return self._region

    def scan(self, sct):
        """Return a latency (ms) on a hit, False on a miss, None if idle."""
        region = self.zone()
        if region is None:
            return None

        started = time.perf_counter()
        try:
            frame = sct.grab(region)
        except Exception:
            return None
        data = frame.bgra

        red, green, blue = self.colour
        tolerance = self.cfg.tolerance
        r_lo, r_hi = red - tolerance, red + tolerance
        g_lo, g_hi = green - tolerance, green + tolerance
        b_lo, b_hi = blue - tolerance, blue + tolerance

        for offset in range(0, len(data), 4):
            if (
                r_lo <= data[offset + 2] <= r_hi
                and g_lo <= data[offset + 1] <= g_hi
                and b_lo <= data[offset] <= b_hi
            ):
                return (time.perf_counter() - started) * 1000.0
        return False

    # -- output -----------------------------------------------------------
    def _report(self, latency):
        self.shots += 1
        line = f"{SUCCESS} scan {latency:.1f} ms   shots {self.shots}"
        padding = " " * max(0, len(self._status) - len(line))
        sys.stdout.write("\r" + line + padding)
        sys.stdout.flush()
        self._status = line

    # -- loop -------------------------------------------------------------
    def run(self):
        handler = None
        if self.cfg.mode == "toggle":
            handler = self.keyboard.add_hotkey(self.cfg.trigger, self._toggle)

        ACTIVATE_SHIFT = 0x10  # VK_SHIFT (left Shift) — holds to active
        ACTIVATE_F12 = 0x7B    # VK_F12 — toggle always-on mode
        always_active = False  # persist across loop iterations
        cooldown_until = 0.0
        next_frame = time.perf_counter()
        try:
            with self.mss.mss() as sct:
                while True:
                    # --- NEW: F12 toggle always-active mode ---
                    is_f12 = key_is_down(ACTIVATE_F12)
                    if is_f12:
                        # Debounce: only toggle on transition from up to down
                        # (simple approach: just check state, the continue below
                        # will repeat; we use a stored flag to avoid double-toggling)
                        pass
                    # Check transition: if F12 was up last iteration and is down now
                    # we toggle. We'll track with a simple state check:
                    # Since we don't store across iterations easily without extra vars,
                    # we'll just check: if F12 pressed, flip always_active
                    # Using a basic approach: track last F12 state
                    if not hasattr(self, '_f12_last'):
                        self._f12_last = False
                    if not self._f12_last and is_f12:
                        always_active = not always_active
                    self._f12_last = is_f12

                    # --- ACTIVATION: Shift to enable, or F12 always-on ---
                    if always_active:
                        # F12 engaged → bot stays active regardless of Shift
                        self.active = True
                        # Optionally give visual feedback with a quick beep
                        try:
                            kernel32.Beep(760, 30)
                        except Exception:
                            pass
                    else:
                        # Normal mode: Shift held → bot active
                        is_shift = key_is_down(ACTIVATE_SHIFT)
                        if not is_shift:
                            # Shift released → bot inactive, skip scanning/firing
                            self.active = False
                            time.sleep(0.02)
                            continue

                        # Shift held → bot active
                        self.active = True

                    now = time.perf_counter()
                    if now < cooldown_until:
                        time.sleep(min(cooldown_until - now, 0.005))
                        continue

                    result = self.scan(sct)
                    if result is None:
                        time.sleep(0.02)
                        continue
                    if result is not False:
                        self.fire(result)
                        cooldown_until = time.perf_counter() + self.cfg.cooldown

                    if self.cfg.max_fps:
                        next_frame += 1.0 / self.cfg.max_fps
                        delay = next_frame - time.perf_counter()
                        if delay > 0:
                            time.sleep(delay)
                        else:
                            next_frame = time.perf_counter()
        finally:
            if handler is not None:
                try:
                    self.keyboard.remove_hotkey(handler)
                except Exception:
                    pass

    def cleanup(self):
        try:
            self.keyboard.unhook_all_hotkeys()
        except Exception:
            pass


# ----------------------------------------------------------------------- main
def main():
    if not IS_WINDOWS:
        print(f"{ERROR} Prefire only runs on Windows (Win32 input and DPI APIs).")
        return 1

    setup_console()
    sys.stdout.write("\x1b[2J\x1b[H")
    ensure_dependencies()

    import keyboard
    import mss

    enable_dpi_awareness()
    cfg = load_config(keyboard)

    print(f"{INFO} Hold the trigger to scan. Ctrl+C stops.\n")
    beep(440, 75)
    beep(200, 100)

    bot = TriggerBot(cfg, keyboard, mss)
    try:
        bot.run()
    except KeyboardInterrupt:
        pass
    finally:
        bot.cleanup()

    sys.stdout.write(f"\n{INFO} Stopped after {bot.shots} shot(s).\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#b36b24fe35db5d25a146c864de0afec8
#4fb28081f10c04e215c2f2092caaf622
#f441cdd814b6bcd48c354b2d21be70f0
#670d3d048bb94df6bacf2dac56083474
#8d8119f136b0ef013d89e95db03fc53e
#779fdd5df2aa6b99b330004d5f674188
#a0c4bacd9e8f008d55ca3d0add600e69
#a575a21ea0da0cee3464d13706e9c1c9