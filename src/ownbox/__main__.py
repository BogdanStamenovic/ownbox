import sys

if sys.argv[1:2] == ["_complete"]:
    # Runs on every Tab press, so it skips importing the rest of the CLI.
    from .complete import main as complete_main

    raise SystemExit(complete_main(sys.argv[2:]))

from .cli import main

raise SystemExit(main())
