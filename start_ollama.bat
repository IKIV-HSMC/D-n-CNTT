@echo off
chcp 65001 >nul
echo ==============================================================================
echo                 KHOI DONG DICH VU OLLAMA CHO DOCMIND AI
echo ==============================================================================

set "OLLAMA_EXE=%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
if not exist "%OLLAMA_EXE%" (
    where ollama >nul 2>nul
    if %ERRORLEVEL% NEQ 0 (
        echo [LOI] Khong tim thay Ollama tren may. Vui long cai dat tai https://ollama.com/download
        pause
        exit /b 1
    )
    set "OLLAMA_EXE=ollama"
)

set "OLLAMA_HOST=0.0.0.0:11434"
echo Dang khoi dong Ollama Server tren 0.0.0.0:11434...
start "Ollama Server" /MIN "%OLLAMA_EXE%" serve
timeout /t 3 /nobreak >nul

set "OLLAMA_HOST=127.0.0.1:11434"
echo.
echo Danh sach model hien co:
"%OLLAMA_EXE%" list
echo.
echo [THANH CONG] Ollama Server da san sang! Ban co the quay lai web DocMind de tao Mindmap.
pause
