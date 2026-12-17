import sys
from pathlib import Path

# The CI helper tools (mask.py, check_workflows.py, plan_stats.py, pr_comment.py) are plain scripts in
# tools/, not a package: put the folder on the import path.
TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
