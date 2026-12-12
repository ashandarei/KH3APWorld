from __future__ import annotations

import sys
from pathlib import Path


SCRIPT_PATH = Path(__file__).resolve()
REPO_ROOT = SCRIPT_PATH.parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from worlds.kh3.export_ap_kh3_randomized_options import *  # noqa: F401,F403
from worlds.kh3.export_ap_kh3_randomized_options.__main__ import (
    export_randomized_options as export_randomized_options,
    main,
)


if __name__ == "__main__":
    raise SystemExit(main())
