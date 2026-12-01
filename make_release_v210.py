# -*- coding: utf-8 -*-
"""把 dist_v210/StepGuide 组装成 release 安装包并打 ZIP。

结构（与 v2.6 包一致）：
  StepGuide安装包/
    ├─ install.ps1
    ├─ 安装.bat
    ├─ 安装说明.txt
    └─ StepGuide/  (PyInstaller onedir 产物)
"""
import os
import shutil
import subprocess
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "dist_v210b", "StepGuide")
REL = os.path.join(ROOT, "release")
STAGE = os.path.join(REL, "StepGuide安装包_v2.10")
ZIP = os.path.join(REL, "StepGuide_安装包_v2.10_20261026.zip")
TOP = "StepGuide安装包"

if not os.path.isfile(os.path.join(SRC, "StepGuide.exe")):
    sys.exit("缺 dist_v210/StepGuide/StepGuide.exe，先跑 PyInstaller")

t0 = time.time()
stage_app = os.path.join(STAGE, "StepGuide")
os.makedirs(STAGE, exist_ok=True)
if os.path.isdir(stage_app):
    # 已存在就增量覆盖（robocopy /E：只写不删，避免批量删除被安全策略拦下）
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
