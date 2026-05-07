@echo off
REM Uruchamia ALPR w tle (bez okna): czeka na GTA5.exe, potem słucha skrótu z config.ini.
REM Po wyjściu z gry proces się kończy — dodaj ten plik do autostartu albo jeden przycisk Stream Deck „Otwórz plik”.
REM Drugi przycisk Stream Deck: akcja „Hotkey” = np. F13 (jak w config.ini).

cd /d "%~dp0"

where pythonw >nul 2>&1
if %errorlevel%==0 (
  start "" pythonw "%~dp0alpr_service.py" --background
  exit /b 0
)

where py >nul 2>&1
if %errorlevel%==0 (
  start "" py -3 "%~dp0alpr_service.py" --background
  exit /b 0
)

echo Brak pythonw w PATH.
pause
exit /b 1
