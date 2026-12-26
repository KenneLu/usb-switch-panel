@echo off
rem ---------------------------------------------------------------------------
rem usb-switch-panel release: tag the current commit and push the tag.
rem Pushing v* triggers .github/workflows/release.yml to build and publish.
rem
rem Usage: release.bat            tag and push (asks to confirm)
rem        release.bat --dry-run  show what would happen, change nothing
rem ---------------------------------------------------------------------------
setlocal EnableExtensions
cd /d "%~dp0"

set "RELEASE_BRANCH=main"
if defined USB_SWITCH_RELEASE_BRANCH set "RELEASE_BRANCH=%USB_SWITCH_RELEASE_BRANCH%"

set DRY_RUN=
if /i "%~1"=="--dry-run" set DRY_RUN=1

rem Two-step VERSION parse from src\app_params.py.
set VERSION=
for /f "tokens=2 delims==" %%a in ('%SystemRoot%\System32\findstr.exe /b /c:"VERSION = " src\app_params.py') do set VERSION=%%a
if defined VERSION for /f "tokens=1" %%a in ("%VERSION:"=%") do set VERSION=%%a
if not defined VERSION (
  echo [ERROR] Cannot read VERSION from src\app_params.py.
  exit /b 1
)
set TAG=v%VERSION%
echo [VERSION] %VERSION%   [TAG] %TAG%

git diff --quiet 2>nul
if errorlevel 1 (
  echo [ERROR] Working tree has uncommitted changes. Commit or stash them first.
  exit /b 1
)
git diff --cached --quiet 2>nul
if errorlevel 1 (
  echo [ERROR] Staged but uncommitted changes present. Commit them first.
  exit /b 1
)

for /f "delims=" %%b in ('git rev-parse --abbrev-ref HEAD') do set BRANCH=%%b
if /i not "%BRANCH%"=="%RELEASE_BRANCH%" (
  echo [ERROR] On branch %BRANCH%, not %RELEASE_BRANCH%.
  exit /b 1
)
for /f "delims=" %%l in ('git rev-parse HEAD') do set LOCAL_SHA=%%l
for /f "delims=" %%r in ('git rev-parse @{u}') do set REMOTE_SHA=%%r
if not defined REMOTE_SHA (
  echo [ERROR] %RELEASE_BRANCH% has no upstream. Push first.
  exit /b 1
)
if not "%LOCAL_SHA%"=="%REMOTE_SHA%" (
  echo [ERROR] Local %RELEASE_BRANCH% differs from upstream. Push or pull first.
  exit /b 1
)

git rev-parse -q --verify "refs/tags/%TAG%" >nul 2>nul
if not errorlevel 1 (
  echo [WARN] Tag %TAG% already exists.
  if not defined DRY_RUN (
    set /p ANSWER=Delete and recreate it? [y/N] 
    if /i not "%ANSWER%"=="y" (
      echo [STOP] Keeping existing tag.
      exit /b 1
    )
    git tag -d "%TAG%" || exit /b 1
  )
)

if defined DRY_RUN (
  echo [DRY-RUN] would run: git tag %TAG%
  echo [DRY-RUN] would run: git push origin %TAG%
  echo [DRY-RUN] CI would build usb-switch-panel-%VERSION%-windows-x64.zip
  exit /b 0
)

git tag "%TAG%"
if errorlevel 1 (
  echo [ERROR] Failed to create tag %TAG%.
  exit /b 1
)
echo [OK] Tag %TAG% created.

git push origin "%TAG%"
if errorlevel 1 (
  echo [ERROR] Failed to push %TAG%. Check git remote -v.
  exit /b 1
)
echo [OK] Tag %TAG% pushed - CI is building the release.
echo      Watch it at: https://github.com/KenneLu/usb-switch-panel/actions
