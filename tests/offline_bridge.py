"""The fake CLI is only injected by this test entrypoint."""
from pathlib import Path
import sys
base = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(base))
import freehand_pi as app
app.FREEHAND = [sys.executable, '-I', '-B', str(base / 'tests' / 'fake_freehand.py')]
app.main()
