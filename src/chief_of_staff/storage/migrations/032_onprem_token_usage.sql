-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- `placement` says whether a call left this device. This says whether it stayed
-- on the organization's own servers, which the chat model name alone cannot show.
ALTER TABLE token_usage ADD COLUMN onprem INTEGER NOT NULL DEFAULT 0;
UPDATE token_usage SET onprem = 1 WHERE placement = 'cloud' AND route_to LIKE 'amdonprem.%';
