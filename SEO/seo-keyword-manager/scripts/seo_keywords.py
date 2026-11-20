"""Run the bundled SEO Keyword Manager with an explicit configuration file."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from seo_keyword_manager.run import main

if __name__ == "__main__":
    raise SystemExit(main())
