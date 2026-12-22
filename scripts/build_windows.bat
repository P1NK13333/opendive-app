@echo off
REM Build the OpenDive installer and the portable zip on a Windows PC. Needs Python 3.12 (python.org) and Inno Setup 6 (jrsoftware.org).
cd /d "%~dp0\.."
if not exist .build-venv py -3.12 -m venv .build-venv
.build-venv\Scripts\pip install -q -r requirements.txt pyinstaller huggingface_hub || goto :err
.build-venv\Scripts\python scripts\fetch_models.py || goto :err
.build-venv\Scripts\python scripts\third_party_notices.py || goto :err
.build-venv\Scripts\pyinstaller --noconfirm opendive.spec || goto :err
for /f "tokens=2 delims==" %%v in ('findstr /r "__version__" opendive\__init__.py') do set V=%%~v
set V=%V: =%
set V=%V:"=%
"%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" /DAppVersion=%V% packaging\windows\OpenDive.iss || goto :err
.build-venv\Scripts\python packaging\windows\make_portable.py dist\OpenDive dist\OpenDive-%V%-Windows-Portable.zip || goto :err
explorer dist
exit /b 0
:err
echo Build failed.
pause
exit /b 1
