@echo off
REM Gera dist\PoE2AutoPotion.exe (rode na mesma pasta de launcher.py e poe2_autopotion_gui.py)
py -m pip install --upgrade pyinstaller mss numpy
py -m PyInstaller --noconfirm --clean --onefile --noconsole --name PoE2AutoPotion ^
  --add-data "poe2_autopotion_gui.py;." --collect-submodules mss launcher.py
echo.
echo Pronto: dist\PoE2AutoPotion.exe
pause
