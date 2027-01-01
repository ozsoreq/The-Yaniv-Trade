"""Changes with the code that makes the numbers. What another version learned is not mixed with those of this one."""

import hashlib
from pathlib import Path

_MADE_BY = ("features.py", "funds.py", "ideas.py", "moments.py", "night.py", "ranker.py", "weights.py")
CODE = hashlib.sha256(b"".join((Path(__file__).parent / n).read_bytes() for n in _MADE_BY)).hexdigest()[:12]
