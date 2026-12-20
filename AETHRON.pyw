import sys
import traceback
from pathlib import Path
from datetime import datetime

ROOT = Path(__file__).resolve().parent
LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)

sys.path.insert(0, str(ROOT))

log = open(LOG_DIR / "aethron_runtime.log", "a", encoding="utf-8", buffering=1)
sys.stdout = log
sys.stderr = log

print("\n" + "=" * 50)
print("AETHRON SESSION:", datetime.now().isoformat())

try:
    from core.voice_assistant import run_voice_assistant
    run_voice_assistant()
except BaseException:
    traceback.print_exc()
finally:
    print("AETHRON session ended:", datetime.now().isoformat())
    log.close()
