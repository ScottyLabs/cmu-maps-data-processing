"""Run the whole pipeline: python -m fmsmap [stage ...]."""
import sys

from . import export, extract, georef, join, review, validate

STAGES = {"extract": extract.main, "join": join.main, "georef": lambda: georef.main([]),
          "export": export.main, "validate": validate.main, "review": review.main}

if __name__ == "__main__":
    for name in (sys.argv[1:] or list(STAGES)):
        print(f"== {name}")
        rc = STAGES[name]()
        if rc:
            sys.exit(rc)
