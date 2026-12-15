@echo off
chcp 65001 >nul
title Tagconecta Ponte USB
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py) || (set PY=python)
%PY% --version >nul 2>nul || (
  echo Python nao encontrado. Instale em https://www.python.org/downloads/ marcando "Add Python to PATH" e abra este arquivo de novo.
  pause
  exit /b 1
)
echo Conferindo as bibliotecas (so demora na primeira vez)...
%PY% -m pip install --quiet --upgrade pyscard websockets
if errorlevel 1 (
  echo Nao foi possivel instalar as bibliotecas. Confira a internet e tente de novo.
  pause
  exit /b 1
)
%PY% tagconecta_ponte.py %*
pause
