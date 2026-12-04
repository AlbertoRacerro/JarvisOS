from __future__ import annotations

import sys

from scripts.benchmarks.agent_eval.runner import main
from scripts.benchmarks.agent_eval.standard import report_main

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "report":
        sys.exit(report_main(sys.argv[2:]))
    sys.exit(main())
