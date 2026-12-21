@echo off
cd /d "C:\Users\halea\Kxko"
if not exist "C:\Users\halea\Kxko\logs" mkdir "C:\Users\halea\Kxko\logs"
py -3.14 -u "C:\Users\halea\Kxko\kxko.py" --loop >> "C:\Users\halea\Kxko\logs\kxko_loop.log" 2>&1
