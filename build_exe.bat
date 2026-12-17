@echo off
setlocal
cd /d "%~dp0"
REM Gera dist\PoE2AutoPotion.exe (rode na mesma pasta de launcher.py e poe2_autopotion_gui.py)

if not exist launcher.py (echo Falta o launcher.py nesta pasta. & goto :erro)
if not exist poe2_autopotion_gui.py (echo Falta o poe2_autopotion_gui.py nesta pasta. & goto :erro)
if not exist poe2ap\version.py (echo Falta a pasta poe2ap nesta pasta. & goto :erro)

set PY=
for %%C in (py python python3) do (
  if not defined PY (
    %%C -c "import sys" >nul 2>nul && set PY=%%C
  )
)
if not defined PY (
  echo Python nao encontrado. Instale em python.org e marque "Add python.exe to PATH".
  goto :erro
)
echo Usando: %PY%

%PY% -m pip install --upgrade pyinstaller mss numpy || goto :erro
%PY% -m PyInstaller --noconfirm --clean --onefile --noconsole --name PoE2AutoPotion --add-data "poe2_autopotion_gui.py;." --add-data "poe2ap;poe2ap" --collect-submodules mss launcher.py || goto :erro
if not exist dist\PoE2AutoPotion.exe goto :erro

echo.
echo Pronto: dist\PoE2AutoPotion.exe
pause
exit /b 0

:erro
echo.
echo ERRO ao gerar o executavel. Veja as mensagens acima.
pause
exit /b 1
