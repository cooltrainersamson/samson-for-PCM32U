"""Where the packaged engine starts. From source it is `python3 -m pcm_tuner.bridge`."""
import sys

from pcm_tuner.bridge import main

if __name__ == "__main__":
    sys.exit(main())
