"""从 Git 工作树收集源码和锁定的离线依赖。"""
import hashlib
from pathlib import Path
import subprocess
from datetime import datetime
from zipfile import ZipFile, ZIP_DEFLATED

root = Path(__file__).resolve().parents[1]
files = ['.gitignore', 'pytest.ini', 'requirements-dev.txt', 'requirements-dev.lock',
         'scripts/setup.cmd', 'scripts/update-wheels.cmd', 'scripts/package-offline.py',
         'OFFLINE.md']
tracked = subprocess.check_output(['git', 'ls-files', '-z', '--', 'promise_pi', 'tests', 'docs'], cwd=root)
files.extend(name for name in tracked.decode().split('\0')
             if name.endswith(('.py', '.md', '.png', '/requirements.txt')))
# Explicit additions only. Never collect arbitrary untracked files or personal configs.
required = [
    'promise_pi/runtime.py', 'promise_pi/clients/cli/banner.py',
    'promise_pi/clients/cli/console_input.py', 'promise_pi/clients/cli/pomi.py',
    'promise_pi/clients/cli/startup.py', 'tests/clients/test_banner.py',
    'tests/clients/test_startup.py', 'tests/integration/test_shell_progress.py',
    'tests/component_03_tools/test_baseline_fixes.py',
]
files.extend(name for name in required if name not in files)
expected = {line.split('--hash=sha256:')[1].strip()
            for line in (root / 'requirements-dev.lock').read_text().splitlines() if line.strip()}
for wheel in sorted((root / 'vendor/wheels').glob('*.whl')):
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    if digest in expected:
        expected.remove(digest)
        files.append(wheel.relative_to(root).as_posix())
if expected:
    raise SystemExit('Missing or damaged wheels. Run scripts/update-wheels.cmd first.')
for name in files:
    path = root / name
    if not path.is_file() or path.resolve() != path:
        raise SystemExit(f'Invalid package file: {name}')

out = root / 'dist' / f'promise-dev-win-x64-py312-{datetime.now():%Y%m%d-%H%M%S}.zip'
out.parent.mkdir(exist_ok=True)
with ZipFile(out, 'x', ZIP_DEFLATED) as archive:
    for name in files:
        archive.write(root / name, 'promise-baseline/' + name)
print(out.name, out.stat().st_size, 'bytes')
