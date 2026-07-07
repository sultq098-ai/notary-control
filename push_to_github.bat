@echo off
setlocal
cd /d "%~dp0"

set "GIT=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\native\git\cmd\git.exe"
set "LOGIN=sultq098-ai"

if not exist "%GIT%" (
  set "GIT=git"
)

echo.
echo This script will create a GitHub repository and upload this project.
echo Local database and uploaded documents will NOT be uploaded.
echo.

set /p REPO=Repository name [notary-control]: 
if "%REPO%"=="" set "REPO=notary-control"

set /p TOKEN=Paste GitHub token: 
if "%TOKEN%"=="" (
  echo Token is empty.
  pause
  exit /b 1
)

"%GIT%" --version >nul 2>&1
if errorlevel 1 (
  echo Git was not found.
  echo Install Git from https://git-scm.com/downloads or run this from Codex again.
  pause
  exit /b 1
)

echo.
echo Creating GitHub repository if it does not exist...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$token=$env:TOKEN; $repo=$env:REPO; $body=@{name=$repo; private=$true} | ConvertTo-Json; try { Invoke-RestMethod -Method Post -Uri 'https://api.github.com/user/repos' -Headers @{Authorization='Bearer '+$token; Accept='application/vnd.github+json'; 'X-GitHub-Api-Version'='2022-11-28'} -Body $body -ContentType 'application/json' | Out-Null; Write-Host 'Repository created.' } catch { if ($_.Exception.Response.StatusCode.value__ -eq 422) { Write-Host 'Repository already exists.' } else { Write-Host $_.Exception.Message; exit 1 } }"
if errorlevel 1 (
  echo Could not create repository. Check token permissions.
  pause
  exit /b 1
)

echo.
echo Preparing local Git repository...
"%GIT%" rev-parse --is-inside-work-tree >nul 2>&1
if errorlevel 1 (
  if exist ".git" rmdir /s /q ".git" >nul 2>&1
  "%GIT%" init
)

"%GIT%" config user.name "%LOGIN%"
"%GIT%" config user.email "%LOGIN%@users.noreply.github.com"

"%GIT%" add app.py static README.md PRD.md start.bat .gitignore push_to_github.bat requirements.txt Procfile render.yaml
"%GIT%" commit -m "Initial notary control service"
if errorlevel 1 (
  echo Commit was not created. This is okay if there are no new changes.
)

"%GIT%" branch -M main
"%GIT%" remote remove origin >nul 2>&1
"%GIT%" remote add origin "https://%LOGIN%:%TOKEN%@github.com/%LOGIN%/%REPO%.git"

echo.
echo Uploading to GitHub...
"%GIT%" push -u origin main
if errorlevel 1 (
  "%GIT%" remote set-url origin "https://github.com/%LOGIN%/%REPO%.git" >nul 2>&1
  set "TOKEN="
  echo Upload failed. Check token permissions and repository name.
  pause
  exit /b 1
)

"%GIT%" remote set-url origin "https://github.com/%LOGIN%/%REPO%.git"
set "TOKEN="

echo.
echo Done.
echo Open: https://github.com/%LOGIN%/%REPO%
pause
