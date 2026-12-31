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
%PY% -I -m pip --isolated download --disable-pip-version-check --only-binary=:all: --require-hashes -r requirements-dev.lock -d vendor\wheels || goto fail
popd
exit /b 0
:fail
popd
echo Failed. See the message above.
if /i not "%~1"=="--no-pause" pause
exit /b 1
