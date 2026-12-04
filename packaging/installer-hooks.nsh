; Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
; SPDX-License-Identifier: MIT

; Captured at include time: __FILEDIR__ inside a macro can refer to its caller.
!define COS_PACKAGING_DIR "${__FILEDIR__}"

!macro COS_LIFECYCLE STAGE SCRIPT
  nsExec::ExecToStack '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "${SCRIPT}" -InstallDir "$INSTDIR" -Stage "${STAGE}"'
  Pop $0
  Pop $1
  ${If} $0 != 0
    DetailPrint "$1"
    MessageBox MB_OK|MB_ICONSTOP "Could not stop this installation safely. Close the app and retry. $1"
    Abort
  ${EndIf}
!macroend

!macro NSIS_HOOK_PREINSTALL
  ReadRegStr $0 HKCU "Software\AMD\ChiefOfStaff\Installer" "Type"
  ${If} $0 == "msi"
    MessageBox MB_OK|MB_ICONSTOP "An MSI installation already exists. Uninstall it before using the EXE. Your local data will be kept."
    Abort
  ${EndIf}
  InitPluginsDir
  File /oname=$PLUGINSDIR\cos-lifecycle.ps1 "${COS_PACKAGING_DIR}\lifecycle.ps1"
  !insertmacro COS_LIFECYCLE prepare "$PLUGINSDIR\cos-lifecycle.ps1"
!macroend

!macro NSIS_HOOK_POSTINSTALL
  nsExec::ExecToStack '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$INSTDIR\setup\install.ps1" -Package "$INSTDIR\setup" -FrozenRuntime "$INSTDIR\backend" -SkipApp'
  Pop $0
  Pop $1
  ${If} $0 != 0
    DetailPrint "$1"
    MessageBox MB_OK|MB_ICONSTOP "Setup could not finish. Your data has been kept. Re-run the installer. $1"
    Abort
  ${EndIf}
  WriteRegStr HKCU "Software\AMD\ChiefOfStaff\Installer" "Type" "nsis"
  WriteRegStr HKCU "Software\AMD\ChiefOfStaff\Installer" "InstallDir" "$INSTDIR"
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro COS_LIFECYCLE uninstall "$INSTDIR\setup\lifecycle.ps1"
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  ReadRegStr $0 HKCU "Software\AMD\ChiefOfStaff\Installer" "Type"
  ${If} $0 == "nsis"
    DeleteRegValue HKCU "Software\AMD\ChiefOfStaff\Installer" "Type"
    DeleteRegValue HKCU "Software\AMD\ChiefOfStaff\Installer" "InstallDir"
    DeleteRegKey /ifempty HKCU "Software\AMD\ChiefOfStaff\Installer"
  ${EndIf}
!macroend
