@echo off
setlocal
set "PYTHONDONTWRITEBYTECODE=1"
where py.exe >nul 2>&1
if errorlevel 1 goto try_python
py -3 -c "import sys, PyQt6; assert sys.version_info >= (3, 10)" >nul 2>&1
if errorlevel 1 goto try_python
py -3 -X utf8 "%~dp0src\app.py" %*
if errorlevel 1 pause
exit /b

:try_python
python.exe -c "import sys, PyQt6; assert sys.version_info >= (3, 10)" >nul 2>&1
if errorlevel 1 goto missing
python.exe -X utf8 "%~dp0src\app.py" %*
if errorlevel 1 pause
exit /b

:missing
echo Python 3.10+ with PyQt6 is required.
echo Or run the standalone EXE directly without installing Python.
pause
exit /b 1
