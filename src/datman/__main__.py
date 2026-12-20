"""`python -m datman ...` is the `datman` command, for a shell that does not find the command itself."""

import sys

from .cli import main

sys.exit(main())
