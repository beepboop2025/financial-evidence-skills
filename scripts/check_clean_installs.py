#!/usr/bin/env python3
"""Install every published package in a fresh E2B sandbox and run its first commands.

  E2B_API_KEY=... python3 scripts/check_clean_installs.py --out report.json
  python3 scripts/check_clean_installs.py --local --targets noisefloor   # no sandbox, no key
"""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from financial_evidence.e2b.clean_install import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
