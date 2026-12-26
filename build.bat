@echo off
rem Thin wrapper: real build script lives in scripts\build.bat.
rem
rem   build.bat                  tests + icon + package + verify, then start it
rem   build.bat release          same, plus packaged --release gate
rem   build.bat nopause          unattended (no "press any key"); used by CI
rem   build.bat clean --force    remove build cache and built releases
call "%~dp0scripts\build.bat" %*
