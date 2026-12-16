@echo off
chcp 65001 >nul
title Tagconecta - teste local
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py) || (set PY=python)
%PY% --version >nul 2>nul || (
  echo Python nao encontrado. Instale em https://www.python.org/downloads/ marcando "Add Python to PATH" e abra este arquivo de novo.
  pause
  exit /b 1
)
echo Instalando o que falta (so demora na primeira vez)...
%PY% -m pip install --quiet -r requirements-dev.txt
if errorlevel 1 (
  echo Nao foi possivel instalar as bibliotecas. Confira a internet e tente de novo.
  pause
  exit /b 1
)
echo.
echo Este teste usa um banco em memoria: tudo o que voce cadastrar some ao fechar esta janela.
set /p SUPERADMIN_EMAIL=E-mail do administrador para o teste: 
set /p SUPERADMIN_SENHA=Senha do administrador (8 ou mais caracteres, com letras e numeros): 
set MONGODB_URI=memoria
set COOKIE_INSEGURO=true
echo.
echo Abrindo http://localhost:8000  (painel em http://localhost:8000/admin). Feche esta janela para encerrar.
start "" http://localhost:8000
%PY% -m uvicorn app.main:app --port 8000
pause
