@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
title Installation de Jarvis

echo ============================================
echo   Installation de Jarvis (Mark LVIII FR)
echo ============================================
echo.

rem --- Chercher un Python 3.11 a 3.13 ---
set "PY="
for %%V in (3.12 3.11 3.13) do (
    if not defined PY (
        py -%%V -c "import sys" >nul 2>&1 && set "PY=py -%%V"
    )
)
if not defined PY (
    python -c "import sys; raise SystemExit(0 if (3,11) <= sys.version_info[:2] <= (3,13) else 1)" >nul 2>&1 && set "PY=python"
)

rem --- Installer Python si absent ---
if not defined PY (
    echo Python introuvable. Installation de Python 3.12...
    winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
    if errorlevel 1 (
        echo.
        echo Echec de l'installation automatique de Python.
        echo Installez Python 3.12 depuis https://www.python.org/downloads/
        echo en cochant "Add python.exe to PATH", puis relancez ce fichier.
        pause
        exit /b 1
    )
    set "PY=py -3.12"
)

echo Python utilise : %PY%
%PY% --version
echo.

rem --- Dependances ---
echo Installation des dependances, plusieurs minutes...
%PY% setup.py
if errorlevel 1 (
    echo.
    echo L'installation des dependances a echoue. Verifiez votre connexion
    echo internet, puis relancez ce fichier.
    pause
    exit /b 1
)

rem --- Raccourci bureau ---
echo Creation du raccourci bureau "Jarvis"...
powershell -NoProfile -Command ^
  "$pyw = (& %PY% -c \"import sys,pathlib; print(pathlib.Path(sys.executable).with_name('pythonw.exe'))\");" ^
  "$ws = New-Object -ComObject WScript.Shell;" ^
  "$lnk = $ws.CreateShortcut([Environment]::GetFolderPath('Desktop') + '\Jarvis.lnk');" ^
  "$lnk.TargetPath = $pyw;" ^
  "$lnk.Arguments = 'main.py';" ^
  "$lnk.WorkingDirectory = '%~dp0';" ^
  "$ico = '%~dp0config\jarvis.ico'; if (Test-Path $ico) { $lnk.IconLocation = $ico };" ^
  "$lnk.Save()"

echo.
echo ============================================
echo   Jarvis est installe !
echo   Au premier lancement, collez votre cle
echo   Gemini gratuite : https://aistudio.google.com/apikey
echo ============================================
echo.
echo Lancement de Jarvis...
for /f "delims=" %%I in ('%PY% -c "import sys,pathlib; print(pathlib.Path(sys.executable).with_name('pythonw.exe'))"') do set "PYW=%%I"
start "" "%PYW%" main.py
exit /b 0
