"""支持 `python -m ai_client_switch` 直接运行。"""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
