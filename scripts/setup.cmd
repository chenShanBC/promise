@echo off
setlocal
pushd "%~dp0.." || exit /b 1
set "PY=py -3.12"
py -3.12 -V >nul 2>&1 || set "PY=python"
%PY% -I -c "import sys,sysconfig;sys.exit(sys.version_info[:2]!=(3,12) or sysconfig.get_platform()!='win-amd64')" || (
    echo Windows x64 Python 3.12 is required.
    goto fail
)
set "PIP_CONFIG_FILE=nul"
if not exist vendor\wheels\*.whl (
    echo Missing wheels. Run scripts\update-wheels.cmd online first.
    goto fail
)
if not exist .venv (
    %PY% -I -m venv .venv || goto fail
)
set "VENV_PY=.venv\Scripts\python.exe"
%VENV_PY% -I -c "import sys,sysconfig,pathlib;sys.exit(sys.prefix==sys.base_prefix or pathlib.Path(sys.prefix).resolve()!=pathlib.Path('.venv').resolve() or sys.version_info[:2]!=(3,12) or sysconfig.get_platform()!='win-amd64')" || goto fail
%VENV_PY% -I -m pip --isolated install --no-index --no-cache-dir --only-binary=:all: --find-links=vendor\wheels --require-hashes -r requirements-dev.lock || goto fail
%VENV_PY% -I -m pip --isolated check || goto fail
%VENV_PY% -I -m pytest -q tests || goto fail
echo Ready. Run .venv\Scripts\python.exe -m promise_pi
if /i not "%~1"=="--no-pause" pause
popd
exit /b 0
:fail
popd
echo Failed. See the message above.
if /i not "%~1"=="--no-pause" pause
exit /b 1
