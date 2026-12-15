"""Keep every test away from the user's real settings.

PAGEFLOW_DATA_DIR points PageFlow at a throwaway folder for the whole test run,
set at import time so it also covers timers and threads that fire after a
test's own monkeypatching has been undone.
"""

import os
import tempfile

os.environ["PAGEFLOW_DATA_DIR"] = tempfile.mkdtemp(prefix="pageflow-tests-")
