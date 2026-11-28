@echo off
call "%~dp0bn.cmd" play.py %*
if errorlevel 1 pause
