# -*- coding: utf-8 -*-
"""语音识别：vosk 离线中文模型（本机运行，不联网、不上传）。

模型放在 ~/.stepguide/models/vosk-model-small-cn-0.22/，
首次使用需下载一次（约 42MB），之后永久离线可用。

对外接口：
  status()                   -> (ok: bool, 说明文字)
  ensure_model(progress)     -> 下载并解压模型（阻塞，放线程里跑）
  transcribe_file(path)      -> 文本；自动确保模型已加载
  TranscribeWorker           -> Qt 线程工作者，批量转写多段录音
"""
import os
import shutil
import threading
import zipfile

from PySide6.QtCore import QObject, Signal

MODEL_NAME = "vosk-model-small-cn-0.22"
MODEL_SIZE_MB = 42
# 先走镜像（国内速度快 10~20 倍），失败再回落到官方源
MODEL_URLS = [
    "https://hf-mirror.com/guloooovoooo/vosk-model-small-cn/resolve/main/vosk-model-small-cn.zip",
    "https://alphacephei.com/vosk/models/vosk-model-small-cn-0.22.zip",
]

_MODEL = None
_MODEL_LOCK = threading.Lock()


def models_root() -> str:
    from . import storage
    d = os.path.join(storage.default_root(), "models")
    os.makedirs(d, exist_ok=True)
    return d


def model_dir() -> str:
    return os.path.join(models_root(), MODEL_NAME)


def has_vosk() -> bool:
    try:
        import vosk  # noqa: F401
        return True
    except Exception:
        return False


def has_model() -> bool:
    d = model_dir()
    return os.path.isdir(d) and os.path.isfile(os.path.join(d, "am", "final.mdl"))


def status():
    """(ready, 文案)。ready 表示「现在就能转写」。"""
    if not has_vosk():
        return False, "未安装语音识别引擎（vosk）。在软件目录执行：" \
                      "　.venv\\Scripts\\pip install vosk"
    if not has_model():
        return False, "已装引擎，还缺中文模型（约 %dMB），点右侧按钮下载一次即可。" % MODEL_SIZE_MB
    return True, "已就绪：离线中文识别（vosk %s）" % MODEL_NAME


def _download(url, dest, progress=None):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "StepGuide/1.3"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as f:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(262144)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total, "下载中文模型")
    if os.path.getsize(dest) < 8 * 1024 * 1024:
        raise RuntimeError("下载不完整（%d 字节）" % os.path.getsize(dest))


def ensure_model(progress=None):
    """下载并解压模型；progress(done_bytes, total_bytes, phase)。

    先试国内镜像，失败自动回落官方源。压缩包里的顶层目录名不一定等于
    MODEL_NAME（镜像上是 vosk-model-small-cn），解压后统一改名。
    """
    if has_model():
        return model_dir()
    root = models_root()
    zpath = os.path.join(root, MODEL_NAME + ".zip")
    tmp = zpath + ".part"

    if not (os.path.isfile(zpath) and os.path.getsize(zpath) > 8 * 1024 * 1024):
        last = None
        for url in MODEL_URLS:
            try:
                _download(url, tmp, progress)
                os.replace(tmp, zpath)
                break
            except Exception as exc:
                last = exc
                print("[model] 下载源失败 %s: %s" % (url, exc))
        else:
            raise RuntimeError("所有下载源都失败了：%s" % last)

    if progress:
        size = os.path.getsize(zpath)
        progress(size, size, "解压模型")

    with zipfile.ZipFile(zpath) as zf:
        tops = {n.split("/")[0] for n in zf.namelist()
                if n and not n.startswith("__MACOSX")}
        zf.extractall(root)
    # 压缩包顶层目录（例如 vosk-model-small-cn）改成标准名
    for top in tops:
        src = os.path.join(root, top)
        if top != MODEL_NAME and os.path.isdir(src) and not has_model():
            dst = model_dir()
            if os.path.isdir(dst):
                shutil.rmtree(dst, ignore_errors=True)
            os.rename(src, dst)
    for junk in ("__MACOSX",):
        p = os.path.join(root, junk)
        if os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True)
    if not has_model():
        raise RuntimeError("模型解压后目录结构不对：%s" % model_dir())
    try:
        os.remove(zpath)
    except Exception:
        pass
    return model_dir()


def get_model():
    """加载并缓存模型（首次加载 1~3 秒）。"""
    global _MODEL
    with _MODEL_LOCK:
        if _MODEL is not None:
            return _MODEL
        from vosk import Model, SetLogLevel
        SetLogLevel(-1)
        _MODEL = Model(model_dir())
        return _MODEL


def transcribe_file(path: str) -> str:
    """同步转写一段 wav（16k 单声道）。"""
    from .voice import transcribe_wav
    return transcribe_wav(path, get_model())


class TranscribeWorker(QObject):
    """批量转写：一次加载模型，逐段出结果。

    jobs: [(key, wav_path), ...]  key 由调用方定义（编辑器用行号）
    fn:   可替换的单段识别函数（外部大模型识别时传 asr.transcribe，
          这时不需要本机模型，也不受「模型没下载」阻挡）
    """

    one_done = Signal(object, str)   # (key, text)
    progress = Signal(int, int, str)  # (当前, 总数, 文案)
    finished = Signal(int)           # 成功条数
    failed = Signal(str)

    def __init__(self, jobs, parent=None, fn=None):
        super().__init__(parent)
        self.jobs = list(jobs or [])
        self._stop = False
        self._fn = fn

    def stop(self):
        self._stop = True

    def run(self):
        if not self.jobs:
            self.finished.emit(0)
            return
        fn = self._fn
        if fn is None:
            try:
                get_model()
            except Exception as exc:
                self.failed.emit("语音模型加载失败：%s" % exc)
                return
            fn = transcribe_file
        ok = 0
        n = len(self.jobs)
        last_err = ""
        for i, (key, path) in enumerate(self.jobs, 1):
            if self._stop:
                break
            self.progress.emit(i - 1, n, "识别第 %d / %d 段…" % (i, n))
            try:
                txt = fn(path)
            except Exception as exc:
                print("[speech] 转写失败", path, exc)
                last_err = str(exc)
                txt = ""
            if txt:
                ok += 1
                self.one_done.emit(key, txt)
        if last_err and ok == 0:
            self.failed.emit(last_err)
        self.progress.emit(n, n, "识别完成")
        self.finished.emit(ok)
