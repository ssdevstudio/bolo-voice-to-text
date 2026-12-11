# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec — single source of truth for the build.
# Invoke via build.ps1 (which just calls `pyinstaller Bolo.spec`).

import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None

# Packages that ship runtime data files (JSON / themes / model assets) which
# PyInstaller's static analysis won't catch — bundle them explicitly.
_extra_datas = []
for pkg in (
    'indic_transliteration',  # sanscript schemes JSON
    'customtkinter',          # default themes + assets
    'pystray',                # platform icons
    'speech_recognition',     # bundled flac binaries
    'faster_whisper',         # tokenizer assets
    'huggingface_hub',        # constants / templates
):
    try:
        _extra_datas += collect_data_files(pkg)
    except Exception as e:
        print(f"[Bolo.spec] WARN: collect_data_files({pkg!r}) failed: {e}")

# Drop data Bolo never uses: PocketSphinx offline models (~31 MB) and the
# Linux/macOS flac binaries — Windows only needs flac-win32.exe.
_extra_datas = [
    (src, dst) for (src, dst) in _extra_datas
    if 'pocketsphinx-data' not in src.replace('\\', '/')
    and not os.path.basename(src).startswith(('flac-linux', 'flac-mac'))
]

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('src/icon.ico', 'src'), ('src/hinglish_data.json', 'src'), ('src/i18n_hi.json', 'src')] + _extra_datas,
    hiddenimports=[
        'faster_whisper',
        'ctranslate2',
        'ctranslate2.converters',
        'speech_recognition',
        'pystray',
        'pystray._win32',
        'PIL',
        'PIL.Image',
        'PIL.ImageDraw',
        'keyboard',
        'customtkinter',
        'numpy',
        'scipy',
        'scipy.signal',
        'huggingface_hub',
        'pyperclip',
        'psutil',
        'win32api',
        'win32con',
        'win32clipboard',
        'pyaudiowpatch',
        'PIL.ImageGrab',
        'PIL.ImageTk',
        'src.onboarding',
        'src.annotate',
        'src.hinglish_models',
        'src.local_api',
        'src.updates',
        'src.mcp_server',
    ] + collect_submodules('indic_transliteration'),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'torch', 'torchvision', 'torchaudio',
        'transformers',
        'matplotlib', 'pandas', 'tensorflow',
        'jupyter', 'IPython', 'notebook',
        'pytest', 'tests',
        # Pulled in by unrelated packages in the build env; Bolo never imports them.
        'numba', 'llvmlite', 'librosa', 'whisper', 'pymatting', 'sklearn',
        'grpc', 'pocketsphinx', 'kokoro_onnx', 'sympy', 'networkx',
    ],
    noarchive=False,
    optimize=0,
)
# PyInstaller's own speech_recognition hook also adds these — filter the final list.
a.datas = [d for d in a.datas
           if 'pocketsphinx-data' not in d[0].replace('\\', '/')
           and not os.path.basename(d[0]).startswith(('flac-linux', 'flac-mac'))]
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

# One-folder build: no unpack step at every launch, so Bolo opens much faster.
# The installer (installer/Bolo.iss) ships this folder.
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Bolo',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['src\\icon.ico'],
    version='build/version_info.txt',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='Bolo',
)


# ── bolo-cli.exe: small console exe (standard library only) ───────────────
# transcribe/status/dictation talk to the running Bolo through its local API;
# `bolo-cli mcp` and `meetings list/show/search` read local files directly.
# History/meetings are DPAPI-encrypted (ctypes), and conda's _ctypes.pyd needs
# libffi, which PyInstaller doesn't pick up for this small onefile exe by itself.
import sys as _sys
_ffi = [(p, '.') for p in (os.path.join(_sys.base_prefix, 'Library', 'bin', n)
                           for n in ('ffi.dll', 'ffi-8.dll', 'ffi-7.dll')) if os.path.exists(p)]
cli_a = Analysis(
    ['cli.py'],
    pathex=[],
    binaries=_ffi,
    datas=[],
    hiddenimports=['src.mcp_server', 'src.history'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'numpy', 'scipy', 'torch', 'faster_whisper', 'ctranslate2', 'customtkinter',
        'tkinter', 'PIL', 'pyaudio', 'pyaudiowpatch', 'keyboard', 'pystray',
        'speech_recognition', 'huggingface_hub', 'indic_transliteration', 'av',
        'matplotlib', 'pandas', 'pytest',
    ],
    noarchive=False,
    optimize=0,
)
cli_pyz = PYZ(cli_a.pure, cli_a.zipped_data, cipher=block_cipher)
cli_exe = EXE(
    cli_pyz,
    cli_a.scripts,
    cli_a.binaries,
    cli_a.datas,
    [],
    name='bolo-cli',
    debug=False,
    strip=False,
    upx=True,
    console=True,
    icon=['src\\icon.ico'],
)
