@echo off
rem Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
rem SPDX-License-Identifier: MIT

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0diagnostics.ps1" -Action Install %*
pause
