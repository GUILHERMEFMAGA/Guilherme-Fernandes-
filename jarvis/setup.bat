@echo off
rem Instalacao do JARVIS: ambiente Python, bibliotecas e modelos.
rem (Somente ASCII neste arquivo para o cmd.exe nao se confundir com acentos.)
setlocal
cd /d "%~dp0"
title Instalacao do JARVIS

echo ============================================
echo   Instalacao do JARVIS
echo   Precisa de internet so nesta etapa.
echo ============================================
echo.

rem ---- Python 3.11 de 64 bits -------------------------------------------
set "PYTHON="
py -3.11 -c "import sys; sys.exit(0 if sys.maxsize > 2**32 else 1)" >nul 2>&1 && set "PYTHON=py -3.11"
if not defined PYTHON (
    python -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) and sys.maxsize > 2**32 else 1)" >nul 2>&1 && set "PYTHON=python"
)
if not defined PYTHON goto no_python

rem ---- Ambiente virtual ---------------------------------------------------
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) else 1)" >nul 2>&1 || rmdir /s /q ".venv"
)
if not exist ".venv\Scripts\python.exe" (
    echo [1/4] Criando o ambiente virtual...
    %PYTHON% -m venv .venv
    if errorlevel 1 goto venv_failed
)

rem ---- Bibliotecas ----------------------------------------------------------
echo [2/4] Instalando as bibliotecas ^(alguns minutos^)...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto pip_failed

rem ---- Modelos ----------------------------------------------------------------
echo.
echo [3/4] Baixando os modelos...
".venv\Scripts\python.exe" setup_models.py
if errorlevel 1 goto failed

echo.
echo [4/4] Verificando a instalacao...
".venv\Scripts\python.exe" main.py --check
if errorlevel 1 goto check_failed

echo.
echo Pronto! De dois cliques em run.bat para abrir o JARVIS.
pause
exit /b 0

:no_python
echo ERRO: Python 3.11 de 64 bits nao encontrado.
echo.
echo Instale de um destes jeitos e rode o setup.bat de novo:
echo   1^) No terminal:  winget install -e --id Python.Python.3.11
echo   2^) Baixe em:     https://www.python.org/downloads/release/python-3119/
echo      e marque "Add python.exe to PATH" na instalacao.
goto failed

:venv_failed
echo ERRO: nao consegui criar o ambiente virtual .venv
goto failed

:pip_failed
echo ERRO: a instalacao das bibliotecas falhou. Verifique a internet e o
echo espaco em disco, e veja a mensagem de erro do pip acima.
goto failed

:check_failed
echo.
echo A verificacao encontrou problemas ^(linhas FALHA acima^).

:failed
echo.
echo A instalacao parou. Corrija o problema acima e rode o setup.bat de novo.
pause
exit /b 1
