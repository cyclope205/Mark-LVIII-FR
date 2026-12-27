@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Désinstallation de Jarvis

echo ============================================
echo   Désinstallation de Jarvis (Mark LVIII FR)
echo ============================================
echo.
echo Ce programme va :
echo   - fermer Jarvis
echo   - supprimer le raccourci bureau "Jarvis"
echo   - supprimer ce dossier et tout son contenu,
echo     y compris votre clé Gemini et votre jeton
echo     Home Assistant enregistrés dedans.
echo.
echo Python restera installé sur l'ordinateur.
echo.
set /p CONFIRM=Tapez OUI puis Entrée pour désinstaller :
if /i not "%CONFIRM%"=="OUI" (
    echo Désinstallation annulée.
    pause
    exit /b 0
)

rem --- Fermer Jarvis ---
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | Where-Object { $_.CommandLine -like '*main.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
timeout /t 2 /nobreak >nul

rem --- Raccourci bureau ---
del /f /q "%USERPROFILE%\Desktop\Jarvis.lnk" 2>nul

rem --- Suppression du dossier via un script temporaire ---
set "CLEANER=%TEMP%\desinstalle-jarvis-%RANDOM%.bat"
> "%CLEANER%" echo @echo off
>> "%CLEANER%" echo timeout /t 2 /nobreak ^>nul
>> "%CLEANER%" echo rmdir /s /q "%~dp0"
>> "%CLEANER%" echo del /f /q "%%~f0"
start "" /min cmd /c "%CLEANER%"

echo Jarvis est désinstallé. Fermez cette fenêtre.
pause
exit /b 0
