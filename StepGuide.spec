# -*- mode: python ; coding: utf-8 -*-
"""StepGuide 步骤宝 PyInstaller 打包配置。

产出：dist/StepGuide/StepGuide.exe（目录模式，启动快、误报少）。
打包：  .venv\\Scripts\\python.exe -m PyInstaller StepGuide.spec --noconfirm
"""
import os
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None
ROOT = os.path.abspath(SPECPATH)

datas = [
    (os.path.join(ROOT, "app", "ui", "icons"), "app/ui/icons"),
    (os.path.join(ROOT, "app", "ui", "stepguide.ico"), "app/ui"),
]
# sounddevice 的 portaudio DLL、imageio-ffmpeg 的 ffmpeg.exe、vosk 的 libvosk
datas += collect_data_files("sounddevice")
datas += collect_data_files("imageio_ffmpeg")
datas += collect_data_files("vosk")
# v2.13 系统声音（WASAPI 回环）走 soundcard，它用 cffi 的 ABI 模式在运行时
# 读同目录下的 *.h 头文件做 declare。头文件是「数据文件」，不显式收集就会在
# 发行包里报 OSError: cannot open shared object / No such file *.h。
datas += collect_data_files("soundcard")

hiddenimports = (
    collect_submodules("app")
    + collect_submodules("dxcam")
    + [
        "pynput.keyboard._win32",
        "pynput.mouse._win32",
        "sounddevice",
        "dxcam",
        "comtypes",
        "imageio_ffmpeg",
        "vosk",
        "pptx",
        "reportlab",
        # v2.13：系统声音采集
        "soundcard",
        "soundcard.mediafoundation",
        "cffi",
        "_cffi_backend",
    ]
)

a = Analysis(
    ["main.py"],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter", "matplotlib", "PyQt5", "PyQt6", "PySide2",
        "scipy", "pandas", "IPython", "jupyter",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="StepGuide",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,                       # GUI 程序，不弹黑窗
    icon=os.path.join(ROOT, "app", "ui", "stepguide.ico"),
    version=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="StepGuide",
)
