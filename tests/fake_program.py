"""A stand-in for a borrowed command-line program."""

import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
if args == ["--help"]:
    print("\x1b[1mUsage:\x1b[0m cheese [options]")
elif args[:1] == ["make"]:
    Path(args[1]).parent.mkdir(parents=True, exist_ok=True)
    Path(args[1]).write_text("cheese")
elif args[:1] == ["environment"]:
    print(json.dumps(dict(os.environ)))
elif args[:1] == ["long"]:
    print("word " * 20_000)
elif args[:1] == ["check"]:
    print("line 3: too much cheese")
    sys.exit(1)
elif args[:1] == ["fail"]:
    sys.exit("out of cheese")
elif args[:1] == ["sleep"]:
    time.sleep(60)
elif args[:1] == ["echo"]:
    print(json.dumps(args[1:]))
else:
    print(sys.stdin.read().upper(), end="")
