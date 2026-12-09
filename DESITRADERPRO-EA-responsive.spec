# Incremental code-only rebuild; no new dependencies. Final source and runtime checks are required.
import ast
import sys
from pathlib import Path
from types import SimpleNamespace
cached=ast.literal_eval(Path('D:\\Codex\\task-work\\e8d5cdc81da738d7ece6f3f1a2ec36fd\\news-hunter-build\\DESITRADERPRO-EA\\Analysis-00.toc').read_text(encoding='utf-8'))
a=SimpleNamespace(pure=cached[14],scripts=cached[13],binaries=cached[15],datas=cached[18])
# Refresh asset inventory instead of retaining outdated hashed frontend names.
a.datas=[r for r in a.datas if not r[0].replace('\\','/').startswith(('web/dist/','native/'))]
for root in ('web/dist','native'):
    for path in Path(root).rglob('*'):
        if path.is_file():
            a.datas.append((path.as_posix(),str(path.resolve()),'DATA'))
# Qt on supported Windows uses the operating system's unsuffixed ICU API.
# Developer PATH may contain Poppler's incompatible, version-suffixed icuuc.dll.
# Do not ship that unrelated DLL ahead of the Windows system dependency.
a.binaries = [entry for entry in a.binaries if entry[0].lower() != 'icuuc.dll' and 'pyside6/qml/' not in entry[0].replace('\\', '/').lower()]
a.datas = [entry for entry in a.datas if 'pyside6/qml/' not in entry[0].replace('\\', '/').lower()]
# The Python extension must receive its own OpenSSL DLLs, not copies found in Poppler.
python_dlls = Path(sys.base_prefix) / 'DLLs'
a.binaries = [
    (name, str(python_dlls / name), kind)
    if name.lower() in ('libssl-3-x64.dll', 'libcrypto-3-x64.dll')
    and (python_dlls / name).is_file() else (name, path, kind)
    for name, path, kind in a.binaries
]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='DESITRADERPRO-EA',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['web/public/brand/app.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='DESITRADERPRO-EA',
)
