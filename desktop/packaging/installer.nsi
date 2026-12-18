; YUKTEVA NSIS installer (per-user, no elevation required).
;
; Built by desktop/scripts/build_installer.py after `tauri build --no-bundle`
; has produced the release executable and staged the runtime sidecar in
; src-tauri/resources/runtime/. This script intentionally uses only stock NSIS
; instructions (NSIS 3.13 + MUI2) and no third-party NSIS plugins.

Unicode true
ManifestDPIAware true

!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"
!include "x64.nsh"

!ifndef PRODUCT_VERSION
  !define PRODUCT_VERSION "1.0.0"
!endif
!ifndef OUTFILE
  !define OUTFILE "..\runtime-build\installer\YUKTEVA_${PRODUCT_VERSION}_x64-setup.exe"
!endif
!ifndef APP_EXE
  !define APP_EXE "..\src-tauri\target\release\yukteva.exe"
!endif
!ifndef RUNTIME_DIR
  !define RUNTIME_DIR "..\src-tauri\resources\runtime"
!endif
!ifndef ICON_FILE
  !define ICON_FILE "..\src-tauri\icons\icon.ico"
!endif

!define PRODUCT_NAME "YUKTEVA"
!define PRODUCT_PUBLISHER "YUKTEVA"
!define PRODUCT_IDENTIFIER "com.yukteva.desktop"
!define MAIN_EXE "yukteva.exe"
!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${PRODUCT_IDENTIFIER}"
!define APP_LOCAL_DATA "$LOCALAPPDATA\${PRODUCT_IDENTIFIER}"
!define APP_ROAMING_DATA "$APPDATA\${PRODUCT_IDENTIFIER}"

Name "${PRODUCT_NAME} ${PRODUCT_VERSION}"
OutFile "${OUTFILE}"
InstallDir "$LOCALAPPDATA\${PRODUCT_NAME}"
InstallDirRegKey HKCU "${UNINSTALL_KEY}" "InstallLocation"
RequestExecutionLevel user
SetCompressor /SOLID lzma
ShowInstDetails show
ShowUninstDetails show
BrandingText "${PRODUCT_NAME}"

VIProductVersion "${PRODUCT_VERSION}.0"
VIAddVersionKey "ProductName" "${PRODUCT_NAME}"
VIAddVersionKey "ProductVersion" "${PRODUCT_VERSION}"
VIAddVersionKey "FileVersion" "${PRODUCT_VERSION}"
VIAddVersionKey "CompanyName" "${PRODUCT_PUBLISHER}"
VIAddVersionKey "FileDescription" "YUKTEVA installer"
VIAddVersionKey "LegalCopyright" "${PRODUCT_PUBLISHER}"

Icon "${ICON_FILE}"
UninstallIcon "${ICON_FILE}"

!define MUI_ICON "${ICON_FILE}"
!define MUI_UNICON "${ICON_FILE}"
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_NOAUTOCLOSE
!define MUI_FINISHPAGE_RUN "$INSTDIR\${MAIN_EXE}"
!define MUI_FINISHPAGE_RUN_TEXT "Launch ${PRODUCT_NAME}"
!define MUI_FINISHPAGE_SHOWREADME
!define MUI_FINISHPAGE_SHOWREADME_TEXT "Create a desktop shortcut"
!define MUI_FINISHPAGE_SHOWREADME_FUNCTION CreateDesktopShortcut

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

; ---------------------------------------------------------------------------
; Running process check (stock tasklist/taskkill via nsExec, no plugins)
; ---------------------------------------------------------------------------
!macro CHECK_APP_RUNNING PREFIX
Function ${PREFIX}IsAppRunning
  nsExec::ExecToStack 'cmd /c tasklist /FI "IMAGENAME eq ${MAIN_EXE}" /NH | findstr /I /C:"${MAIN_EXE}" >nul'
  Pop $0
  Pop $1
  ${If} $0 == 0
    StrCpy $R9 "1"
  ${Else}
    StrCpy $R9 "0"
  ${EndIf}
FunctionEnd

Function ${PREFIX}CloseRunningApp
  Call ${PREFIX}IsAppRunning
  ${If} $R9 == "1"
    IfSilent ${PREFIX}force_close
    MessageBox MB_OKCANCEL|MB_ICONEXCLAMATION "${PRODUCT_NAME} is running. It must be closed before continuing. Close it now?" IDOK ${PREFIX}force_close
    Abort
    ${PREFIX}force_close:
      nsExec::ExecToStack 'taskkill /F /T /IM ${MAIN_EXE}'
      Pop $0
      Pop $1
      Sleep 500
  ${EndIf}
FunctionEnd
!macroend

!insertmacro CHECK_APP_RUNNING ""
!insertmacro CHECK_APP_RUNNING "un."

Function .onInit
  Call CloseRunningApp
FunctionEnd

Function un.onInit
  Call un.CloseRunningApp
FunctionEnd

Function CreateDesktopShortcut
  SetShellVarContext current
  CreateShortcut "$DESKTOP\${PRODUCT_NAME}.lnk" "$INSTDIR\${MAIN_EXE}" "" "$INSTDIR\${MAIN_EXE}" 0
FunctionEnd

; ---------------------------------------------------------------------------
; Install
; ---------------------------------------------------------------------------
Section "Install ${PRODUCT_NAME}" SEC01
  SectionIn RO
  SetShellVarContext current
  SetOutPath "$INSTDIR"
  File "/oname=${MAIN_EXE}" "${APP_EXE}"

  ; The runtime is a PyInstaller onedir build: keep _internal next to the exe.
  ; The repository placeholder .gitkeep is not part of the installed runtime.
  SetOutPath "$INSTDIR\runtime"
  File /r /x .gitkeep "${RUNTIME_DIR}\*.*"

  WriteUninstaller "$INSTDIR\uninstall.exe"

  CreateDirectory "$SMPROGRAMS\${PRODUCT_NAME}"
  CreateShortcut "$SMPROGRAMS\${PRODUCT_NAME}\${PRODUCT_NAME}.lnk" "$INSTDIR\${MAIN_EXE}" "" "$INSTDIR\${MAIN_EXE}" 0
  CreateShortcut "$SMPROGRAMS\${PRODUCT_NAME}\Uninstall ${PRODUCT_NAME}.lnk" "$INSTDIR\uninstall.exe"

  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "${PRODUCT_NAME}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${PRODUCT_VERSION}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "Publisher" "${PRODUCT_PUBLISHER}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "$INSTDIR\${MAIN_EXE}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${UNINSTALL_KEY}" "QuietUninstallString" '"$INSTDIR\uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1

  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  IntFmt $0 "0x%08X" $0
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "EstimatedSize" "$0"
SectionEnd

; ---------------------------------------------------------------------------
; Uninstall
; ---------------------------------------------------------------------------
Section "Uninstall"
  SetShellVarContext current
  Call un.CloseRunningApp

  Delete "$SMPROGRAMS\${PRODUCT_NAME}\${PRODUCT_NAME}.lnk"
  Delete "$SMPROGRAMS\${PRODUCT_NAME}\Uninstall ${PRODUCT_NAME}.lnk"
  RMDir "$SMPROGRAMS\${PRODUCT_NAME}"
  Delete "$DESKTOP\${PRODUCT_NAME}.lnk"

  RMDir /r "$INSTDIR\runtime"
  Delete "$INSTDIR\${MAIN_EXE}"
  Delete "$INSTDIR\uninstall.exe"
  RMDir "$INSTDIR"

  DeleteRegKey HKCU "${UNINSTALL_KEY}"

  ; Local data (journal, logs, WebView profile, window state) lives outside
  ; the install directory. Keep it unless the user explicitly opts in.
  IfSilent keep_data
  MessageBox MB_YESNO|MB_ICONQUESTION "Also delete ${PRODUCT_NAME} local data (journal, logs, window state and settings)?" IDNO keep_data
  RMDir /r "${APP_LOCAL_DATA}"
  RMDir /r "${APP_ROAMING_DATA}"
  keep_data:
SectionEnd
