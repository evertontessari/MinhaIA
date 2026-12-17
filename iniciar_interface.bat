@echo off
setlocal

set "PROJECT_DIR=%~dp0"
set "PYTHONW=%PROJECT_DIR%.venv312\Scripts\pythonw.exe"
set "SCRIPT=%PROJECT_DIR%interface.py"

if not exist "%PYTHONW%" (
    echo Python 3.12 do ambiente .venv312 nao foi encontrado.
    echo Crie o ambiente com: py -3.12 -m venv .venv312
    pause
    exit /b 1
)

if not exist "%SCRIPT%" (
    echo O arquivo interface.py nao foi encontrado nesta pasta.
    pause
    exit /b 1
)

start "" /D "%PROJECT_DIR%" "%PYTHONW%" "%SCRIPT%"
endlocal
