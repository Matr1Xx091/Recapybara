@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Создаю виртуальное окружение...
    python -m venv .venv || goto :error
)
set "PY=%~dp0.venv\Scripts\python.exe"
"%PY%" -m pip install --upgrade pip >nul
"%PY%" -m pip install -r requirements.txt pyinstaller || goto :error

"%PY%" -m PyInstaller --noconfirm --clean --distpath "%~dp0." --workpath "%TEMP%\recapybara2-build" Recapybara.spec || goto :error

echo.
echo Готово: Recapybara 2.0.exe
exit /b 0

:error
echo.
echo Сборка не удалась, смотрите сообщения выше.
exit /b 1
