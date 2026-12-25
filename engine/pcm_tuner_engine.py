"""Where the packaged engine starts. From source it is `python3 -m pcm_tuner.bridge`."""
import os
import sys

if hasattr(sys, "_MEIPASS"):         # the libusb that is packed with it, not one that may be installed
    os.environ["DYLD_LIBRARY_PATH"] = sys._MEIPASS

from pcm_tuner.bridge import main

if __name__ == "__main__":
    sys.exit(main())
