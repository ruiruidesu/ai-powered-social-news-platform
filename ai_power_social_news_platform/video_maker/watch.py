"""Child process for `dreamina.regenerations`: reads the person's Dreamina tabs with a time limit."""

from .dreamina import _watch_main

if __name__ == "__main__":
    raise SystemExit(_watch_main())
