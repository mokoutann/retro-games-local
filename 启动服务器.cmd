@echo off
call "%~dp0bn.cmd" solo_server.py %*
if errorlevel 1 pause
