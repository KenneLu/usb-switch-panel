@echo off
rem ---------------------------------------------------------------------------
rem usb-switch-panel local release build: gates -> icon -> PyInstaller -> verify
rem
rem ASCII-only on purpose: cmd.exe parses .bat with the machine ANSI code page.
rem Usage: scripts\build.bat [release] [norun] [nopause] [clean] [--force]
rem Version single source of truth: src\app_params.py (VERSION = "x.y.z").
rem ---------------------------------------------------------------------------
setlocal EnableExtensions
cd /d "%~dp0.."

set "USB_SWITCH_PANEL_DATA_DIR=%CD%\build\test-data"
set "DIY_TOOL_NO_DIALOG=1"

set RUN_AFTER=1
set NOPAUSE=
set CLEAN_ONLY=
set FORCE_CLEAN=
set RELEASE_FLAG=
set BUILD_ARGS=%*
if not defined BUILD_ARGS goto :args_done
for %%a in (%BUILD_ARGS%) do (
  if /i "%%a"=="release" set RELEASE_FLAG=--release
  if /i "%%a"=="norun" set RUN_AFTER=
  if /i "%%a"=="nopause" set NOPAUSE=1
  if /i "%%a"=="clean" set CLEAN_ONLY=1
  if /i "%%a"=="--force" set FORCE_CLEAN=1
)
:args_done

set "IDENT_REV=(no git)"
for /f "usebackq delims=" %%r in (`git -C "%CD%" rev-parse --short HEAD 2^>nul`) do set "IDENT_REV=%%r"
set "IDENT_DIRTY=no"
for /f "usebackq delims=" %%s in (`git -C "%CD%" status --porcelain 2^>nul`) do set "IDENT_DIRTY=yes"
set "IDENT_SHA=?"
for /f "usebackq delims=" %%h in (`%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -Command "(Get-FileHash -Algorithm SHA256 src\main.py).Hash" 2^>nul`) do set "IDENT_SHA=%%h"
echo [IDENT] rev=%IDENT_REV% dirty=%IDENT_DIRTY% src\main.py sha256=%IDENT_SHA%

set "PY=%PYTHON_EXE%"
if defined PY if not exist "%PY%" set "PY="
if not defined PY (
  python -c "import sys" >nul 2>nul && set "PY=python"
)
if not defined PY (
  for /f "usebackq delims=" %%p in (`py -3 -c "import sys; print(sys.executable)" 2^>nul`) do set "PY=%%p"
)
if not defined PY set "PY=python"
"%PY%" -c "import sys" >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python not found. Set PYTHON_EXE or add python to PATH.
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)

rem Two-step VERSION parse from src\app_params.py (handles trailing comments safely).
set VERSION=
for /f "tokens=2 delims==" %%a in ('%SystemRoot%\System32\findstr.exe /b /c:"VERSION = " src\app_params.py') do set VERSION=%%a
if defined VERSION for /f "tokens=1" %%a in ("%VERSION:"=%") do set VERSION=%%a
if not defined VERSION (
  echo [ERROR] Cannot read VERSION from src\app_params.py.
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)

set APPNAME=usb-switch-panel
set PACKAGE=%APPNAME%-%VERSION%
set RELEASE_DIR=release\%PACKAGE%
set FROZEN_EXE=%RELEASE_DIR%\%APPNAME%.exe
set BUILD_CACHE=.cache
set STAGING=%BUILD_CACHE%\dist
set WRK=%BUILD_CACHE%\work
set SPEC=%BUILD_CACHE%\spec
set VENV=%BUILD_CACHE%\venv
set VERSION_INFO=%CD%\%BUILD_CACHE%\version_info.txt

echo [VERSION] %VERSION%  release: %RELEASE_DIR%

if defined CLEAN_ONLY goto :clean

if exist "%RELEASE_DIR%" (
  echo [INFO] %RELEASE_DIR% exists - will be removed and rebuilt from scratch.
)

rem Running-instance guard: refuse ONLY when an instance runs FROM target RELEASE_DIR.
set "RUNNING_EXE="
for /f "usebackq delims=" %%p in (`%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -Command "$t = [System.IO.Path]::GetFullPath('%CD%\%RELEASE_DIR%').TrimEnd('\'); Get-Process -Name '%APPNAME%' -ErrorAction SilentlyContinue | Where-Object { $_.Path } | ForEach-Object { $d = [System.IO.Path]::GetDirectoryName($_.Path).TrimEnd('\'); if ($d -ieq $t) { $_.Path } } | Select-Object -First 1"`) do set "RUNNING_EXE=%%p"
if defined RUNNING_EXE (
  echo [ERROR] A %APPNAME% instance is running FROM %RELEASE_DIR%: %RUNNING_EXE%
  echo [ERROR] Exit it before rebuilding this directory.
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)

if exist "%RELEASE_DIR%" (
  echo [INFO] removing %RELEASE_DIR% - rebuild from scratch ...
  rmdir /s /q "%RELEASE_DIR%"
)
if exist "%RELEASE_DIR%" (
  echo [ERROR] could not remove %RELEASE_DIR% - it is locked.
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)

call :mktools
if errorlevel 1 (
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)

if not exist "..\my-diy-tool-template\sync_check.py" goto :sync_skip
echo [GATE] template sync check ...
"%PY%" ..\my-diy-tool-template\sync_check.py --roots %APPNAME%
if errorlevel 1 goto :sync_fail
goto :sync_done
:sync_skip
echo [SKIP] template sync check: my-diy-tool-template not present (CI single-repo checkout)
goto :sync_done
:sync_fail
echo [ERROR] template drift detected.
if not defined NOPAUSE pause
call :drop_data_dir
exit /b 1
:sync_done

echo [GATE] temp-dir self-check ...
"%PY%" tests\temp_gate_selfcheck.py
if errorlevel 1 (
  echo [ERROR] temp check self-verification failed.
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)

"%PY%" tests\temp_gate.py --save
if errorlevel 1 (
  echo [ERROR] temp baseline save failed.
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)

echo [TEST] tests suite (glob tests\test_*.py) ...
set "TESTFAIL=0"
for %%t in (tests\test_*.py) do (
  "%PY%" "%%t"
  if errorlevel 1 (
    echo [ERROR] test failed: %%t
    set "TESTFAIL=1"
  )
)
if not "%TESTFAIL%"=="0" goto :test_failed

echo [TEST] local OTA acceptance (template ota_test) ...
"%PY%" src\template\ota_test\run_local_ota_test.py --app-id %APPNAME%
if errorlevel 1 (
  echo [ERROR] local OTA acceptance test failed.
  goto :test_failed
)

"%PY%" tests\temp_gate.py
if errorlevel 1 (
  echo [ERROR] temp-dir leak: scratch root gained NEW entries during tests.
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)

if exist "%STAGING%" rmdir /s /q "%STAGING%"

echo [BUILD] icon ...
"%PY%" src\main.py --make-icon
if errorlevel 1 (
  echo [ERROR] icon generation failed.
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)

echo [BUILD] version metadata (PE FileVersion/ProductVersion) ...
"%PY%" src\template\build_release\version_file.py "%VERSION_INFO%" %VERSION% %APPNAME% KenneLu
if errorlevel 1 (
  echo [ERROR] version metadata generation failed.
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)

echo [BUILD] PyInstaller onedir noconsole ...
"%PY%" -m PyInstaller --noconfirm --clean --onedir --noconsole ^
  --name %APPNAME% ^
  --version-file "%VERSION_INFO%" ^
  --icon "%CD%\%APPNAME%-taskbar.ico" ^
  --add-data "%CD%\%APPNAME%.ico;." ^
  --add-data "%CD%\%APPNAME%-taskbar.ico;." ^
  --add-data "%CD%\docs;docs" ^
  --add-data "%CD%\locales;locales" ^
  --add-data "%CD%\resources;resources" ^
  --exclude-module numpy ^
  --exclude-module numpy.core ^
  --exclude-module PIL._avif ^
  --exclude-module PIL._webp ^
  --exclude-module unittest ^
  --exclude-module doctest ^
  --exclude-module pydoc ^
  --exclude-module pdb ^
  --distpath "%STAGING%" ^
  --workpath "%WRK%" ^
  --paths src ^
  --specpath "%SPEC%" ^
  "%CD%\src\main.py" ^
  --collect-all psutil ^
  --collect-all tkinter ^
  --hidden-import serial ^
  --hidden-import serial.tools.list_ports ^
  --hidden-import serial.tools.list_ports_windows ^
  --hidden-import pystray ^
  --hidden-import pystray._win32 ^
  --hidden-import PIL.ImageDraw ^
  --hidden-import PIL.ImageTk
if errorlevel 1 (
  echo [ERROR] PyInstaller failed.
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)

echo [PACK] assembling %RELEASE_DIR% ...
if not exist "%RELEASE_DIR%" mkdir "%RELEASE_DIR%"
%SystemRoot%\System32\Robocopy.exe "%STAGING%\%APPNAME%" "%RELEASE_DIR%" /E /R:1 /W:1 /NFL /NDL /NP >nul
if errorlevel 8 (
  echo [ERROR] Package copy failed.
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)

copy /y README.md "%RELEASE_DIR%\README.md" >nul
copy /y README.zh-CN.md "%RELEASE_DIR%\README.zh-CN.md" >nul
copy /y LICENSE "%RELEASE_DIR%\LICENSE" >nul
copy /y CHANGELOG.md "%RELEASE_DIR%\CHANGELOG.md" >nul
if not exist "%RELEASE_DIR%\README.md" goto :pack_missing
if not exist "%RELEASE_DIR%\README.zh-CN.md" goto :pack_missing
if not exist "%RELEASE_DIR%\LICENSE" goto :pack_missing
if not exist "%RELEASE_DIR%\CHANGELOG.md" goto :pack_missing

%SystemRoot%\System32\Robocopy.exe "docs" "%RELEASE_DIR%\docs" /E /R:1 /W:1 /NFL /NDL /NP >nul
if errorlevel 8 (
  echo [ERROR] docs copy failed.
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)

"%PY%" scripts\make_release_config.py "%RELEASE_DIR%\config.json"
if errorlevel 1 (
  echo [ERROR] make_release_config.py failed.
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)

if not exist "%FROZEN_EXE%" goto :pack_missing
if not exist "%RELEASE_DIR%\_internal\base_library.zip" goto :pack_missing
if not exist "%RELEASE_DIR%\_internal\_tkinter.pyd" goto :pack_missing
if not exist "%RELEASE_DIR%\_internal\tcl86t.dll" goto :pack_missing
if not exist "%RELEASE_DIR%\_internal\_tcl_data" goto :pack_missing
if not exist "%RELEASE_DIR%\docs\zh\help.md" goto :pack_missing
if not exist "%RELEASE_DIR%\docs\en\help.md" goto :pack_missing
if not exist "%RELEASE_DIR%\docs\zh\setup.md" goto :pack_missing
if not exist "%RELEASE_DIR%\docs\en\setup.md" goto :pack_missing
if not exist "%RELEASE_DIR%\_internal\%APPNAME%-taskbar.ico" goto :pack_missing

rem Dual-env isolation for all packaged self-checks.
set "USB_SWITCH_PANEL_CONFIG=%CD%\%RELEASE_DIR%\config.json"
set "USB_SWITCH_PANEL_DATA_DIR=%CD%\build\test-data"

echo [TEST] frozen --smoke ...
"%FROZEN_EXE%" --smoke
if errorlevel 1 goto :smoke_failed
if exist "%RELEASE_DIR%\log\smoke.log" type "%RELEASE_DIR%\log\smoke.log"
echo.

echo [TEST] frozen --ui-check ...
"%FROZEN_EXE%" --ui-check
if errorlevel 1 goto :ui_failed
if exist "%RELEASE_DIR%\log\ui-check.log" type "%RELEASE_DIR%\log\ui-check.log"
echo.

echo [TEST] frozen --make-icon ...
"%FROZEN_EXE%" --make-icon >nul
if errorlevel 1 (
  echo [ERROR] Packaged icon generation failed.
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)
if exist "%RELEASE_DIR%\%APPNAME%.ico" del /q "%RELEASE_DIR%\%APPNAME%.ico"
if exist "%RELEASE_DIR%\%APPNAME%-taskbar.ico" del /q "%RELEASE_DIR%\%APPNAME%-taskbar.ico"
if exist "%RELEASE_DIR%\resources\icons" rmdir /s /q "%RELEASE_DIR%\resources\icons"
if exist "%RELEASE_DIR%\resources" rmdir "%RELEASE_DIR%\resources" 2>nul

if not defined RELEASE_FLAG goto :release_done
echo [TEST] frozen --release ...
"%FROZEN_EXE%" --release
if errorlevel 1 goto :release_failed
if exist "%RELEASE_DIR%\log\release.log" type "%RELEASE_DIR%\log\release.log"
echo.

:release_done
if exist "%RELEASE_DIR%\log" rmdir /s /q "%RELEASE_DIR%\log"
if exist "log" rmdir /s /q "log"

call :drop_data_dir
if defined DROP_DATA_FAILED (
  echo [ERROR] Isolated build test directories could not be removed.
  if not defined NOPAUSE pause
  exit /b 1
)

echo [DONE] release: %FROZEN_EXE%
set "USB_SWITCH_PANEL_CONFIG="
set "USB_SWITCH_PANEL_DATA_DIR="
set "DIY_TOOL_NO_DIALOG="
if defined RUN_AFTER (
  echo [RUN] starting %APPNAME%.exe ...
  start "" "%FROZEN_EXE%"
)
if not defined NOPAUSE pause
exit /b 0

:pack_missing
echo [ERROR] Deliverable check failed in %RELEASE_DIR%.
if not defined NOPAUSE pause
call :drop_data_dir
exit /b 1

:test_failed
"%PY%" tests\temp_gate.py
if not defined NOPAUSE pause
call :drop_data_dir
exit /b 1

:smoke_failed
echo [ERROR] Smoke test failed.
if exist "%RELEASE_DIR%\log\smoke.log" type "%RELEASE_DIR%\log\smoke.log"
if not defined NOPAUSE pause
call :drop_data_dir
exit /b 1

:ui_failed
echo [ERROR] UI check failed.
if exist "%RELEASE_DIR%\log\ui-check.log" type "%RELEASE_DIR%\log\ui-check.log"
if not defined NOPAUSE pause
call :drop_data_dir
exit /b 1

:release_failed
echo [ERROR] Release check failed.
if exist "%RELEASE_DIR%\log\release.log" type "%RELEASE_DIR%\log\release.log"
if not defined NOPAUSE pause
call :drop_data_dir
exit /b 1

:drop_data_dir
set "DROP_DATA_FAILED="
set "BUILD_TEST_DATA=%CD%\build\test-data"
if not exist "%BUILD_TEST_DATA%" goto :drop_data_dir_parent
rmdir /s /q "%BUILD_TEST_DATA%" 2>nul
if not exist "%BUILD_TEST_DATA%" goto :drop_data_dir_parent
echo [WARN] %BUILD_TEST_DATA% survived the delete.
set "DROP_DATA_FAILED=1"
:drop_data_dir_parent
if exist "%CD%\build\temp-baseline.txt" del /q "%CD%\build\temp-baseline.txt" 2>nul
if exist "%CD%\build" rmdir "%CD%\build" 2>nul
goto :eof

:clean
if exist "%BUILD_CACHE%" rmdir /s /q "%BUILD_CACHE%"
echo [CLEAN] removed %BUILD_CACHE%
if not defined FORCE_CLEAN (
  echo [CLEAN] kept release - add --force to delete built releases too
  goto :clean_done
)
set "CLEAN_RUNNING_EXE="
for /f "usebackq delims=" %%p in (`%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -Command "$r = [System.IO.Path]::GetFullPath('%CD%\release'); Get-Process -Name '%APPNAME%' -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($r, [System.StringComparison]::OrdinalIgnoreCase) } | Select-Object -First 1 -ExpandProperty Path"`) do set "CLEAN_RUNNING_EXE=%%p"
if defined CLEAN_RUNNING_EXE (
  echo [ERROR] A %APPNAME% instance is running from release\: %CLEAN_RUNNING_EXE%
  if not defined NOPAUSE pause
  call :drop_data_dir
  exit /b 1
)
if exist release rmdir /s /q release
echo [CLEAN] removed release
:clean_done
call :drop_data_dir
if not defined NOPAUSE pause
exit /b 0

:mktools
"%PY%" -c "import PyInstaller" >nul 2>nul
if not errorlevel 1 exit /b 0
if exist "%VENV%\Scripts\python.exe" goto :mktools_use
echo [SETUP] PyInstaller missing - creating %VENV% ...
"%PY%" -m venv "%VENV%"
if errorlevel 1 (
  echo [ERROR] Could not create build venv.
  call :drop_data_dir
  exit /b 1
)
:mktools_use
"%VENV%\Scripts\python.exe" -m pip install --disable-pip-version-check --quiet --upgrade pip
"%VENV%\Scripts\python.exe" -m pip install --disable-pip-version-check --quiet -r requirements.txt
"%VENV%\Scripts\python.exe" -m pip install --disable-pip-version-check --quiet pyinstaller
if errorlevel 1 (
  echo [ERROR] pip install failed.
  call :drop_data_dir
  exit /b 1
)
set PY=%VENV%\Scripts\python.exe
exit /b 0
