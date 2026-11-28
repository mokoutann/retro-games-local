@echo off
call "%~dp0bn.cmd" join.py %*
if errorlevel 1 pause
