"""`python -m engine.ui` 入口。"""

from __future__ import annotations

import sys

from engine.ui.server import main

if __name__ == "__main__":
    sys.exit(main())
