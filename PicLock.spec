# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['piclock.py'],
    pathex=[],
    binaries=[],
    datas=[('PicLock.ico', '.'), ('splash_100.bin', '.'), ('splash_150.bin', '.'), ('splash_200.bin', '.'), ('Windows.Devices.Midi2.dll', '.'), ('THIRD_PARTY_NOTICES.md', '.'), ('vendor/FFMPEG-COPYING.LGPLv2.1.txt', '.')],
    hiddenimports=['comtypes.stream',      # comtypes reads RX (piclock_rx)
        # Windows' text reading, for Pro Tools' Handle length (piclock_handle)
        'winrt.windows.media.ocr', 'winrt.windows.graphics.imaging', 'winrt.windows.foundation',
        'winrt.windows.foundation.collections', 'winrt.windows.globalization',
        'winrt.windows.storage.streams'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Pillow parts PicLock never uses (it only draws the glass look):
        # AVIF/WebP codecs, FreeType fonts, colour management - about 10 MB
        'PIL._avif', 'PIL.AvifImagePlugin', 'PIL._webp', 'PIL.WebPImagePlugin',
        'PIL._imagingft', 'PIL._imagingcms', 'PIL.ImageCms',
        'numpy',
    ],
    noarchive=False,
    optimize=0,
)
# Leave out Tcl's time-zone database and clock translations (736 files PicLock
# never uses): a one-file exe unpacks every file on each launch, so this makes
# startup much faster.
UNUSED_TCL = ('_tcl_data/tzdata/', '_tcl_data/msgs/')
a.datas = [d for d in a.datas if not d[0].replace('\\', '/').startswith(UNUSED_TCL)]

# x264 and x265 are GPL: a public PicLock.exe must never contain them
BAD = [n for n, _, _ in a.binaries + a.datas if 'x264' in n.lower() or 'x265' in n.lower()]
if BAD:
    raise SystemExit('GPL files in the build (use the av wheel in vendor): %s' % BAD)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='PicLock',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['PicLock.ico'],
)
