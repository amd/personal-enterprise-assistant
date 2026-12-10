# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""PyInstaller entry for both console and windowless CLI executables."""

import multiprocessing

from chief_of_staff.bootstrap import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
