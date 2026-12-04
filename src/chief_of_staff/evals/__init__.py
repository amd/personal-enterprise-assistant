# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Measuring retrieval, so that routing decisions are made on numbers.

Named ``evals`` rather than ``eval`` because the latter shadows a builtin, and
a module that shadows ``eval`` is the sort of thing that works until something
imports it at the wrong moment.
"""

from __future__ import annotations

from .corpus import SYNTHETIC, CorpusItem, SeedSet, build, check_against, load, materialise
from .harness import QueryScore, Report, SeedQuery, run, score_one

__all__ = [
    "SYNTHETIC",
    "CorpusItem",
    "QueryScore",
    "Report",
    "SeedQuery",
    "SeedSet",
    "build",
    "check_against",
    "load",
    "materialise",
    "run",
    "score_one",
]
