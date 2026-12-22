@echo off
rem 補抓雲端（海外 IP）連不上的通路，合併到最新資料後推送；推送後 GitHub Actions 會自動重新部署網站。
rem 建議在雲端每日更新之後執行（排程常延遲到中午），例如以工作排程器每天 14:00 執行一次。
chcp 65001 >nul
cd /d "%~dp0"
set LOG=data\local-refresh.log
rem 累加不覆寫，才查得到前幾次的中斷原因（每次約 0.5 KB）；只有開頭、沒有 OK 或 FAILED 的就是中途被中斷
echo ==== %date% %time% >> %LOG%

rem 上次若中途被中斷，會留下未完成的 rebase 或未提交的資料檔，不清掉就再也 pull 不了（只還原程式產生的資料）
git rebase --abort >nul 2>&1
git checkout -q HEAD -- site/data data/state.json >> %LOG% 2>&1 || goto fail
git pull -q --rebase -X theirs origin main >> %LOG% 2>&1 || goto fail
rem 資料一律以雲端最新版為底（本機尚未推送的提交若帶著舊資料，rebase 時不能蓋掉雲端的更新）
git checkout origin/main -- site/data data/state.json >> %LOG% 2>&1 || goto fail
.venv\Scripts\python -u -m tracker --only myacg --merge --no-news >> %LOG% 2>&1 || goto fail
.venv\Scripts\python -c "import json; [json.load(open(f, encoding='utf-8')) for f in ('site/data/items.json', 'site/data/meta.json', 'data/state.json')]" >> %LOG% 2>&1 || goto fail

git add site/data data/state.json
git diff --cached --quiet && goto done
git commit -q -m "chore(data): local refresh %date:~-10%" >> %LOG% 2>&1 || goto fail
for /l %%i in (1,1,3) do (
  git pull -q --rebase -X theirs origin main >> %LOG% 2>&1 && git push -q origin HEAD:main >> %LOG% 2>&1 && goto done
  git rebase --abort >nul 2>&1
  timeout /t 15 /nobreak >nul
)
goto fail

:done
echo OK %time% >> %LOG%
exit /b 0

:fail
echo FAILED %time% >> %LOG%
exit /b 1
