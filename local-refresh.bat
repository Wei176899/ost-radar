@echo off
rem Refresh the shops the cloud runner (overseas IP) cannot reach, merge into the latest data and push; the push redeploys the site.
rem Runs in a private clone (.refresh): never touches files being edited, never pushes unfinished code.
chcp 65001 >nul
cd /d "%~dp0"
set LOG=%CD%\data\local-refresh.log
set PY=%CD%\.venv\Scripts\python
rem Log is appended. An entry with neither OK nor FAILED was interrupted.
echo ==== %date% %time% >> "%LOG%"

if not exist .refresh\.git (
  for /f "delims=" %%u in ('git remote get-url origin') do git clone -q "%%u" .refresh >> "%LOG%" 2>&1 || goto fail
)
for /f "delims=" %%n in ('git config user.name') do git -C .refresh config user.name "%%n"
for /f "delims=" %%n in ('git config user.email') do git -C .refresh config user.email "%%n"
cd .refresh || goto fail

rem A rejected push means the cloud updated meanwhile: start over from the newest data instead of merging text.
for /l %%i in (1,1,3) do (
  call :refresh && goto done
  timeout /t 15 /nobreak >nul
)

:fail
echo FAILED %time% >> "%LOG%"
exit /b 1

:done
echo OK %time% >> "%LOG%"
exit /b 0

:refresh
del /q .git\index.lock 2>nul
git fetch -q origin main >> "%LOG%" 2>&1 || exit /b 1
git reset -q --hard origin/main >> "%LOG%" 2>&1 || exit /b 1
"%PY%" -u -m tracker --only myacg --merge --no-news >> "%LOG%" 2>&1 || exit /b 1
git add site/data data/state.json
git diff --cached --quiet && exit /b 0
git commit -q -m "chore(data): local refresh %date:~-10%" >> "%LOG%" 2>&1 || exit /b 1
git push -q origin HEAD:main >> "%LOG%" 2>&1
exit /b %errorlevel%
