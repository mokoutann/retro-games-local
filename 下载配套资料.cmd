@echo off
cd /d "%~dp0"
call "%~dp0bn.cmd" -m pip install UnityPy Pillow numpy msgpack
if errorlevel 1 goto end
call "%~dp0bn.cmd" resource_import/fetch_wiki.py
:end
pause
