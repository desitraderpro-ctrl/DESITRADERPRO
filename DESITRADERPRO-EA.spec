# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all
from pathlib import Path
import ssl
import sys

datas = [('web/dist', 'web/dist'), ('web/public/brand', 'web/public/brand'), ('native', 'native')]
datas.append(('THIRD_PARTY_ORDERFLOW.md', '.'))
datas.append(('THIRD_PARTY_NEWSHUNTER.md', '.'))
# The official Terminal owns its market connections. The obsolete independent
# Node feed and local reconstruction remain in source archives, not this runtime.
# The optional review subprocess uses a separate interpreter and the original
# source package. Include the two small application adapters as importable
# sources; frozen PYZ modules are not importable by an external Python process.
review_sources = (
    'desitraderpro/__init__.py', 'desitraderpro/institutional/__init__.py',
    'desitraderpro/institutional/tradingagents_runner.py',
    'desitraderpro/institutional/tradingagents_worker.py',
)
for relative in review_sources:
    datas.append((relative, str(Path(relative).parent)))
for relative in ('vendor/tradingagents-runtime.json', 'vendor/tradingagents-requirements.lock',
                 'vendor/TradingAgents/LICENSE', 'vendor/TradingAgents/pyproject.toml'):
    datas.append((relative, str(Path(relative).parent)))
for source in Path('vendor/TradingAgents/tradingagents').rglob('*'):
    if source.is_file() and '__pycache__' not in source.parts:
        datas.append((str(source), str(source.parent)))
# This optional certificate policy is part of the bundled build interpreter's ssl.py.
# Preserve it verbatim when present; stock CPython installations do not require it.
runtime_certificate_policy = Path(ssl.__file__).with_name('codex-rejected-cas.pem')
if runtime_certificate_policy.is_file():
    datas.append((str(runtime_certificate_policy), '.'))
binaries = []
hiddenimports = ['MetaTrader5', 'numpy', 'websockets', 'pandas', 'pyarrow', 'pyarrow.parquet',
                 'uvicorn.protocols.websockets.websockets_impl']
# MT5 imports NumPy from its extension; Uvicorn selects its WebSocket driver dynamically.
for package in ('MetaTrader5', 'websockets', 'tzdata', 'pyarrow', 'windows_capture'):
    tmp_ret = collect_all(package)
    datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['launch_desktop.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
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
