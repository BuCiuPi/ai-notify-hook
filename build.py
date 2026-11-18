"""Build AINotifyHook.exe and its installer.

    python build.py

Makes a build venv with PyInstaller on first run (.venv-build), draws the icon
(build/icon.ico), freezes ai_notify_hook.py into the folder dist/AINotifyHook/ (it starts fast,
which matters as Codex and Antigravity run it once per hook event), then runs
Inno Setup (installer.iss) to make dist/AINotifyHook-Setup-<version>.exe.
Needs Inno Setup 6: winget install JRSoftware.InnoSetup
"""

import ctypes
import glob
import os
import re
import struct
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
VENV_PY = os.path.join(HERE, ".venv-build", "Scripts", "python.exe")
ICON = os.path.join(HERE, "build", "icon.ico")
VERSION = re.search(r'__version__ = "([^"]+)"',
                    open(os.path.join(HERE, "ai_notify_hook.py"), encoding="utf-8").read()).group(1)


def run(*cmd):
    print(">", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=HERE)


def icon_png(size, color=0xFF58A6FF):
    """The tray icon's ring-and-dot, drawn with GDI+ and returned as PNG bytes."""
    gdip = ctypes.windll.gdiplus
    token = ctypes.c_size_t()

    class StartupInput(ctypes.Structure):
        _fields_ = [("version", ctypes.c_uint32), ("cb", ctypes.c_void_p),
                    ("nobg", ctypes.c_int), ("nocodecs", ctypes.c_int)]

    gdip.GdiplusStartup(ctypes.byref(token), ctypes.byref(StartupInput(1)), None)
    bmp, g, pen, brush = (ctypes.c_void_p() for _ in range(4))
    F = ctypes.c_float
    gdip.GdipCreateBitmapFromScan0(size, size, 0, 0x0026200A, None, ctypes.byref(bmp))  # 32bppARGB
    gdip.GdipGetImageGraphicsContext(bmp, ctypes.byref(g))
    gdip.GdipSetSmoothingMode(g, 4)
    w = size / 8
    gdip.GdipCreatePen1(ctypes.c_uint32(color), F(w), 2, ctypes.byref(pen))
    gdip.GdipDrawEllipse(g, pen, F(w), F(w), F(size - 2 * w - 1), F(size - 2 * w - 1))
    gdip.GdipCreateSolidFill(ctypes.c_uint32(color), ctypes.byref(brush))
    c = size * 0.32
    gdip.GdipFillEllipse(g, brush, F(c), F(c), F(size - 2 * c - 1), F(size - 2 * c - 1))
    gdip.GdipDeletePen(pen)
    gdip.GdipDeleteBrush(brush)
    gdip.GdipDeleteGraphics(g)
    path = os.path.join(HERE, "build", f"icon{size}.png")
    png_clsid = (ctypes.c_byte * 16).from_buffer_copy(
        bytes.fromhex("06F47C55041AD3119A730000F81EF32E"))  # {557CF406-1A04-11D3-9A73-0000F81EF32E}
    gdip.GdipSaveImageToFile(bmp, ctypes.c_wchar_p(path), ctypes.byref(png_clsid), None)
    gdip.GdipDisposeImage(bmp)
    data = open(path, "rb").read()
    os.remove(path)
    return data


def make_icon():
    """An .ico holding PNG images at the usual sizes."""
    os.makedirs(os.path.dirname(ICON), exist_ok=True)
    sizes = [16, 24, 32, 48, 64, 256]
    pngs = [icon_png(s) for s in sizes]
    out = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    for s, png in zip(sizes, pngs):
        out += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
    open(ICON, "wb").write(out + b"".join(pngs))


def iscc():
    for pattern in [os.path.expandvars(r"%LOCALAPPDATA%\Programs\Inno Setup*\ISCC.exe"),
                    r"C:\Program Files*\Inno Setup*\ISCC.exe"]:
        found = glob.glob(pattern)
        if found:
            return found[0]
    sys.exit("Inno Setup not found: winget install JRSoftware.InnoSetup")


def main():
    if not os.path.exists(VENV_PY):
        run(sys.executable, "-m", "venv", ".venv-build")
    run(VENV_PY, "-m", "pip", "install", "-q", "pyinstaller", "bleak")  # bleak: ESP32 panel over BLE
    make_icon()
    run(VENV_PY, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--windowed",
        "--name", "AINotifyHook", "--icon", ICON, "--workpath", "build/pyinstaller", "--specpath", "build",
        "--hidden-import", "install_hooks", "--hidden-import", "hook_forward", "--hidden-import", "device_panel",
        "--collect-all", "bleak", "--collect-submodules", "winrt", "ai_notify_hook.py")
    run(iscc(), f"/DAppVersion={VERSION}", "/Qp", "installer.iss")
    print(f"\nBuilt dist/AINotifyHook/ and dist/AINotifyHook-Setup-{VERSION}.exe")


if __name__ == "__main__":
    main()
