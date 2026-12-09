# Verified existing application graph plus Department C model dependencies.
import ast
import sys
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace
cached=ast.literal_eval(Path('D:\\Codex\\task-work\\e8d5cdc81da738d7ece6f3f1a2ec36fd\\news-hunter-build\\DESITRADERPRO-EA\\Analysis-00.toc').read_text(encoding='utf-8'))

dependency_graph = ast.literal_eval(Path(r'D:\Codex\task-work\e8d5cdc81da738d7ece6f3f1a2ec36fd\department-c-dependencies\department-c-dependencies\Analysis-00.toc').read_text(encoding='utf-8'))
def merge_inventory(base, additional):
    result = {row[0]: row for row in base}
    for row in additional:
        result.setdefault(row[0], row)
    return list(result.values())
pure = merge_inventory(cached[14], dependency_graph[14])
pure.append(('desitraderpro.performance',str(Path('desitraderpro/performance.py').resolve()),'PYMODULE'))
pure.append(('desitraderpro.market_cache',str(Path('desitraderpro/market_cache.py').resolve()),'PYMODULE'))
pure.append(('desitraderpro.event_transport',str(Path('desitraderpro/event_transport.py').resolve()),'PYMODULE'))
pure.append(('desitraderpro.basket.live',str(Path('desitraderpro/basket/live.py').resolve()),'PYMODULE'))
pure.append(('desitraderpro.basket.futures',str(Path('desitraderpro/basket/futures.py').resolve()),'PYMODULE'))
pure.append(('desitraderpro.basket.futures_execution',str(Path('desitraderpro/basket/futures_execution.py').resolve()),'PYMODULE'))
pure.append(('desitraderpro.basket.pairs',str(Path('desitraderpro/basket/pairs.py').resolve()),'PYMODULE'))
for module in ('binance_client', 'binance_accounts', 'binance_spot_orders'):
    pure.append(('desitraderpro.' + module, str(Path('desitraderpro', module + '.py').resolve()), 'PYMODULE'))
for source in Path('desitraderpro/department_c').glob('*.py'):
    module = 'desitraderpro.department_c' + ('' if source.name == '__init__.py' else '.'+source.stem)
    pure.append((module, str(source.resolve()), 'PYMODULE'))
existing_hooks = {row[0] for row in cached[13]}
hooks = [row for row in dependency_graph[13] if row[0].startswith('pyi_rth_') and row[0] not in existing_hooks]
a=SimpleNamespace(pure=pure, scripts=cached[13][:-1]+hooks+cached[13][-1:],
    binaries=merge_inventory(cached[15], dependency_graph[15]),
    datas=merge_inventory(cached[18], dependency_graph[18]))
assert {'lightgbm', 'scipy', 'desitraderpro.department_c.service'} <= {row[0] for row in a.pure}
for package in ('lightgbm', 'scipy'):
    distribution = metadata.distribution(package)
    for file in distribution.files:
        if '.dist-info/' in file.as_posix():
            a.datas.append((file.as_posix(), str(distribution.locate_file(file)), 'DATA'))
a.datas = merge_inventory([], a.datas)
a.datas.append(('THIRD_PARTY_DEPARTMENT_C.md', str(Path('THIRD_PARTY_DEPARTMENT_C.md').resolve()), 'DATA'))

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
