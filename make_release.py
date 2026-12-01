# -*- coding: utf-8 -*-
"""把 PyInstaller onedir 产物组装成 release 安装包并打 ZIP（通用版）。

用法：
    python make_release.py                 # 默认取 StepGuide.spec 里的版本约定
    python make_release.py v2.10.1 dist_v2101 20261026

结构（与旧包一致）：
  StepGuide安装包/
    ├─ install.ps1
    ├─ 安装.bat
    ├─ 安装说明.txt
    └─ StepGuide/  (PyInstaller onedir 产物)

注意：stage 目录已存在时用 robocopy /E 增量覆盖（只写不删）——沙箱对一次性
删除几十上百个文件会拦下来（SAFE_DELETE_BULK_CONFIRM_REQUIRED）。
"""
import os
import shutil
import subprocess
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))

ver = sys.argv[1] if len(sys.argv) > 1 else "v2.10.1"
dist = sys.argv[2] if len(sys.argv) > 2 else "dist_v2101"
stamp = sys.argv[3] if len(sys.argv) > 3 else time.strftime("%Y%m%d")

SRC = os.path.join(ROOT, dist, "StepGuide")
REL = os.path.join(ROOT, "release")
STAGE = os.path.join(REL, "StepGuide安装包_%s" % ver)
ZIP = os.path.join(REL, "StepGuide_安装包_%s_%s.zip" % (ver, stamp))
TOP = "StepGuide安装包"

if not os.path.isfile(os.path.join(SRC, "StepGuide.exe")):
    sys.exit("缺 %s/StepGuide.exe，先跑 PyInstaller" % dist)

t0 = time.time()
stage_app = os.path.join(STAGE, "StepGuide")
os.makedirs(STAGE, exist_ok=True)
if os.path.isdir(stage_app):
    print("增量更新程序目录 …")
    rc = subprocess.call(["robocopy", SRC, stage_app, "/E", "/NFL", "/NDL",
                          "/NJH", "/NJS", "/NP"])
    if rc > 7:
        sys.exit("robocopy 失败，返回码 %d" % rc)
else:
    print("复制程序目录 …")
    shutil.copytree(SRC, stage_app)
print("  完成 %.1fs" % (time.time() - t0))

for name in ("install.ps1", "安装.bat", "安装说明.txt"):
    shutil.copy2(os.path.join(ROOT, "installer", name),
                 os.path.join(STAGE, name))
print("壳文件已就位")

if os.path.isfile(ZIP):
    os.remove(ZIP)

n = 0
with zipfile.ZipFile(ZIP, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
    for dirpath, _dirnames, filenames in os.walk(STAGE):
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, STAGE)
            z.write(full, os.path.join(TOP, rel))
            n += 1
print("ZIP 完成：%d 个文件，%.1f MB，用时 %.1fs"
      % (n, os.path.getsize(ZIP) / 1048576.0, time.time() - t0))
print(ZIP)
