"""Start a Hungarian case-law runner detached, with no console window (CREATE_NO_WINDOW, not DETACHED_PROCESS).

  python launch.py eakta.py all
  python launch.py ab.py all
Output goes to <work>/<lane>/runner.out; progress to <work>/<lane>/progress.log. Prints the child pid."""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import WORK  # noqa: E402

script = sys.argv[1]
lane = Path(script).stem
(WORK / lane).mkdir(parents=True, exist_ok=True)
out = open(WORK / lane / 'runner.out', 'ab')
flags = 0x08000000 | 0x00000200  # NO_WINDOW | NEW_PROCESS_GROUP (BELOW_NORMAL starved the runner on this busy machine)
p = subprocess.Popen([sys.executable, '-u', str(Path(__file__).resolve().parent / script)] + sys.argv[2:],
                     stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags,
                     cwd=str(WORK / lane), env=dict(__import__('os').environ, PYTHONIOENCODING='utf-8'))
print(p.pid)
