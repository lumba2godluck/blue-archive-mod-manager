@echo off
REM Builds BlueArchiveModManager.exe (put icon.ico next to this file to use a custom icon)
cd /d "%~dp0"

for %%F in (main.py system_utils.py config_manager.py mod_engine.py mod_updater.py mod_previewer.py mod_converter.py mod_organizer.py platform_check.py ba_style.py character_names.py crc_utils.py requirements.txt BlueArchiveModManager.spec) do (
  if not exist "%%F" (
    echo Missing file: %%F
    echo Put ALL project files in this folder, then run build.bat again.
    goto :err
  )
)

pip install -U -r requirements.txt pyinstaller || goto :err

pyinstaller --noconfirm --clean BlueArchiveModManager.spec || goto :err

echo.
echo Done: dist\BlueArchiveModManager.exe
pause
exit /b 0
:err
echo Build failed.
pause
exit /b 1
