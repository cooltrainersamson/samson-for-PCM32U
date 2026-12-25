# PyInstaller recipe for dist/pcm-tuner-engine: the engine and everything it needs in one file. Run ./build.sh.
#
# It runs on the kind of processor it was built on, because libusb and numpy do.
import glob
import os

LIBUSB = os.environ.get("LIBUSB") or next(
    (p for p in ("/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib", "/usr/local/opt/libusb/lib/libusb-1.0.dylib")
     if os.path.exists(p)), None)
if LIBUSB is None:
    raise SystemExit("libusb was not found: brew install libusb, or set LIBUSB to the file of the library")

FLASH_PROGRAM = os.environ.get("SAMSON_FLASH_PROGRAM")       # only set by ./build.sh --own-use

a = Analysis(
    ["pcm_tuner_engine.py"],
    pathex=[".", "topdon_x3"],
    binaries=[(LIBUSB, ".")],
    datas=[
        ("topdon_x3/x3_templates.json", "."),
        ("topdon_x3/crc_const_len40.txt", "."),
        *((f, ".") for f in glob.glob("topdon_x3/crc_F_len*.npy")),
        ("flash-program/stage1.bin", "flash-program"),
        *([(FLASH_PROGRAM, "flash-program")] if FLASH_PROGRAM else []),
    ],
    hiddenimports=[
        # imported inside functions, or by the driver's modules from each other
        "pcm_tuner.checksum", "pcm_tuner.dtc", "pcm_tuner.formats", "pcm_tuner.live", "pcm_tuner.serial_adapter",
        "pcm_tuner.tabledefs", "pcm_tuner.transport",
        "tech2_flash_kernel", "tech2_process", "native_x3_channel", "topdon_x3_driver", "mode_download", "x3_crc", "shift_crc",
        "seedkey", "serial", "serial.tools.list_ports", "usb.core", "usb.util", "usb.backend.libusb1",
    ],
    excludes=["tkinter", "matplotlib", "scipy", "PIL", "pytest", "PyInstaller", "unicorn", "capstone"],
)
exe = EXE(PYZ(a.pure), a.scripts, a.binaries, a.datas, [], name="pcm-tuner-engine", console=True, upx=False)
