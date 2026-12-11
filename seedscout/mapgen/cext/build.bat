@echo off
rem Builds mapgen\cext\_mgfast.pyd (x64, MSVC 2022 Build Tools, CPython of the calling "python").
rem The .pyd is not committed (.gitignore); without it mapgen uses the pure-Python paths.
setlocal
set HERE=%~dp0
set VCVARS=%ProgramFiles(x86)%\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat
if exist "%VCVARS%" goto havevc
echo vcvars64.bat not found
exit /b 1
:havevc
for /f "delims=" %%i in ('python -c "import sysconfig;print(sysconfig.get_paths()['include'])"') do set PYINC=%%i
for /f "delims=" %%i in ('python -c "import sys,os;print(os.path.join(sys.base_prefix,'libs'))"') do set PYLIB=%%i
for /f "delims=" %%i in ('python -c "import sysconfig;print(sysconfig.get_config_var('EXT_SUFFIX'))"') do set SUFFIX=%%i
call "%VCVARS%" >nul || exit /b 1
if not exist "%HERE%obj" mkdir "%HERE%obj"
cl /nologo /O2 /W3 /MD /LD /DNDEBUG /I"%PYINC%" /Fo"%HERE%obj\\" /Fe"%HERE%_mgfast%SUFFIX%" "%HERE%_mgfast.c" ^
   /link /NOLOGO /LIBPATH:"%PYLIB%" /IMPLIB:"%HERE%obj\_mgfast.lib" /PDB:NONE || exit /b 1
echo built %HERE%_mgfast%SUFFIX%
