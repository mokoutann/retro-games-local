@echo off
call "%~dp0bn.cmd" panel.py %*
if errorlevel 1 pause
