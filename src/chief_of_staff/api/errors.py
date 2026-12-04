# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Mapping the calendar gate's refusals to HTTP status codes.

Shared by every route that can call into ``CalendarGate``, so a refusal reads
the same way regardless of which door it came through: 409 for "the state
does not allow it", 422 for "the arguments do not", 403 for "not yours", 404
for "never seen". Each of these is a decision the gate made deliberately, and
a 500 would report the refusal as a malfunction rather than the answer it is.
"""

from __future__ import annotations

from fastapi import HTTPException, status

from ..errors import ApprovalRequired, CosError, NotOrganizer, ProposalRejected, UnknownEvent

GATE_ERRORS = {
    ApprovalRequired: status.HTTP_409_CONFLICT,
    ProposalRejected: status.HTTP_422_UNPROCESSABLE_CONTENT,
    NotOrganizer: status.HTTP_403_FORBIDDEN,
    UnknownEvent: status.HTTP_404_NOT_FOUND,
}


def as_http(exc: CosError) -> HTTPException:
    code = GATE_ERRORS.get(type(exc), status.HTTP_400_BAD_REQUEST)
    return HTTPException(code, str(exc))
