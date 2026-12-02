"""Run the whole pipeline: python -m fmsmap [stage ...]."""
import sys
import time

from . import export, extract, georef, join, review, validate

STAGES = {"extract": extract.main, "join": join.main, "georef": lambda: georef.main([]),
          "export": export.main, "validate": validate.main, "review": review.main}

if __name__ == "__main__":
    t0 = time.perf_counter()
    for name in (sys.argv[1:] or list(STAGES)):
        print(f"== {name}")
        t = time.perf_counter()
        rc = STAGES[name]()
        print(f"== {name} done in {time.perf_counter() - t:.1f} s")
        if rc:
            sys.exit(rc)
    print(f"== all done in {time.perf_counter() - t0:.1f} s")
