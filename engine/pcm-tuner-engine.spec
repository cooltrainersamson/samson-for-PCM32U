# PyInstaller recipe for dist/pcm-tuner-engine: the engine with a Python and everything else it needs, in one folder.
# scripts/build-engine.mjs runs it. The result is for the system and the kind of processor that it was built on.
import os

try:
    import libusb_package
    LIBUSB = str(libusb_package.get_library_path())          # this one also runs on systems older than the one here
except ImportError:
    LIBUSB = next((p for p in ("/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib", "/usr/local/opt/libusb/lib/libusb-1.0.dylib")
                   if os.path.exists(p)), None)
if not LIBUSB:
    raise SystemExit("libusb was not found: python3 -m pip install libusb-package")

OWN_USE = os.environ.get("SAMSON_OWN_USE") == "1"           # with a flash program that may not be passed on

a = Analysis(
    ["pcm_tuner_engine.py"],
    pathex=[".", "topdon_x3"],
    binaries=[(LIBUSB, ".")],
    datas=[
        ("topdon_x3/x3_templates.json", "."),
        ("topdon_x3/x3_crc_tables.json", "."),
        ("flash-program/stage1.bin", "flash-program"),
        ("flash-program/samson_flash.bin", "flash-program"),
        *([("flash-program/pcm32u_write_kernel.bin", "flash-program")] if OWN_USE else []),
    ],
    hiddenimports=[
        # imported inside functions, or by the driver's modules from each other
        "pcm_tuner.checksum", "pcm_tuner.dtc", "pcm_tuner.formats", "pcm_tuner.layouts", "pcm_tuner.live",
        "pcm_tuner.serial_adapter", "pcm_tuner.tabledefs", "pcm_tuner.transport",
        "tech2_flash_kernel", "tech2_process", "native_x3_channel", "topdon_x3_driver", "mode_download", "x3_crc", "shift_crc",
        "crc_bits", "seedkey", "serial", "serial.tools.list_ports", "usb.core", "usb.util", "usb.backend.libusb1",
    ],
    excludes=["tkinter", "pytest", "PyInstaller", "unicorn", "capstone", "numpy", "libusb_package",
              "ssl", "_ssl", "_hashlib"],                    # hashlib does without OpenSSL
)
exe = EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True, name="pcm-tuner-engine", console=True, upx=False)
COLLECT(exe, a.binaries, a.datas, name="pcm-tuner-engine", upx=False)
