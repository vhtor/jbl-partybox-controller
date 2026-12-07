@echo off
setlocal
cd /d "%~dp0\.."

if not exist ".venv\Scripts\python.exe" (
    echo Criando ambiente virtual Python...
    py -3 -m venv .venv || python -m venv .venv
)

echo Instalando dependencias...
".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
".venv\Scripts\python.exe" -m pip install --quiet -r windows-tray\requirements-windows.txt
".venv\Scripts\python.exe" -m pip install --quiet -e .

echo Iniciando JBL PartyBox Controller na bandeja do sistema...
start "" ".venv\Scripts\pythonw.exe" windows-tray\partybox_tray.py
