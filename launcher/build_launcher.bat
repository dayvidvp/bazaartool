@echo off
rem Builds "Bazaar Helper.exe" in the project root with the C# compiler that
rem ships with Windows (.NET Framework 4.x). No extra installs needed.
setlocal
cd /d "%~dp0.."

set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if not exist "%CSC%" (
    echo csc.exe niet gevonden. .NET Framework 4.x is nodig.
    exit /b 1
)

if not exist "assets\bazaar_helper.ico" (
    if exist ".venv\Scripts\python.exe" (
        ".venv\Scripts\python.exe" launcher\make_icon.py || exit /b 1
    ) else (
        echo assets\bazaar_helper.ico ontbreekt en .venv bestaat nog niet.
        exit /b 1
    )
)

"%CSC%" /nologo /target:winexe /platform:anycpu /optimize+ ^
    /win32icon:"assets\bazaar_helper.ico" ^
    /reference:System.Windows.Forms.dll ^
    /out:"Bazaar Helper.exe" ^
    launcher\BazaarHelper.cs || exit /b 1

echo Gebouwd: %CD%\Bazaar Helper.exe
endlocal
