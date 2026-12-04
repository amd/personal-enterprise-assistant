# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Run `cos serve` on this worktree's ports, for the VS Code debugger.

launch.json cannot read the ports scripts/instance.py writes, so this does.
"""

import os

from instance import backend_port, vite_port

api, vite = backend_port(), vite_port()
if api is None or vite is None:
    raise SystemExit("Could not read ports from desktop/src/lib/api.ts or desktop/vite.config.ts")

# Must be set before chief_of_staff.api.security is imported; it reads this at import time.
os.environ["COS_DEV_VITE_PORT"] = str(vite)

from chief_of_staff.bootstrap import main  # noqa: E402

main(["serve", "--port", str(api)])
