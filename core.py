# -*- coding: utf-8 -*-
"""磁盘清理助手 - 核心逻辑: 全盘清点 / 分类 / 移入回收站.

设计要点:
  * 全量清点: 不再只列"推荐删除项", 而是把磁盘上的内容按类别列全.
  * 分类: 文件夹单独成一类; 文件按用途分(启动项/配置/日志/安装包/视频...).
  * 小文件: 低于 MIN_INDIVIDUAL 的默认按"文件夹+类别"聚合成一行, 并给出数量与大小;
    勾选「逐个列出所有文件」后每个文件都会单独成行.
  * 只读. 删除一律走回收站; 系统关键文件标记 locked, 界面里不可勾选.
  * 不联网、不写日志、不收集信息.
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

# ---------------------------------------------------------------- 参数

LARGE_MB = 500                     # 单个文件超过多少 MB 标记为"大文件"
FOLDER_MIN_MB = 1                  # 文件夹总大小低于多少 MB 不单独成行(并入父级统计)
MIN_INDIVIDUAL = 256 * 1024        # 小于此体积的文件默认按 (文件夹, 类别) 聚合
MAX_FILES = 3_000_000              # 文件数上限, 防止极端情况拖垮内存
MAX_DIRS = 600_000
BIG_DIR_BUDGET = 30.0              # 每个磁盘的最长扫描秒数(超出则标记不完整)

INSTALLER_OLD_DAYS = 90
INSTALLER_MIN_BYTES = 20 * 1024 * 1024
DUP_MIN_BYTES = 50 * 1024 * 1024

# ---------------------------------------------------------------- 分类表

EXT_CATEGORY = {
    # 安装包 / 镜像
    ".exe": "安装包与可执行", ".msi": "安装包与可执行", ".msix": "安装包与可执行",
    ".appx": "安装包与可执行", ".iso": "安装包与可执行", ".img": "安装包与可执行",
    ".dmg": "安装包与可执行", ".pkg": "安装包与可执行", ".deb": "安装包与可执行",
    ".rpm": "安装包与可执行", ".apk": "安装包与可执行", ".bat": "安装包与可执行",
    ".cmd": "安装包与可执行", ".ps1": "安装包与可执行",
    # 压缩包
    ".zip": "压缩包", ".rar": "压缩包", ".7z": "压缩包", ".tar": "压缩包",
    ".gz": "压缩包", ".xz": "压缩包", ".bz2": "压缩包", ".cab": "压缩包",
    ".tgz": "压缩包", ".zst": "压缩包",
    # 视频
    ".mp4": "视频", ".mkv": "视频", ".avi": "视频", ".mov": "视频", ".wmv": "视频",
    ".flv": "视频", ".webm": "视频", ".m4v": "视频", ".ts": "视频", ".rmvb": "视频",
    # 音频
    ".mp3": "音频", ".wav": "音频", ".flac": "音频", ".aac": "音频", ".m4a": "音频",
    ".ogg": "音频", ".wma": "音频", ".aiff": "音频",
    # 图片
    ".jpg": "图片", ".jpeg": "图片", ".png": "图片", ".gif": "图片", ".bmp": "图片",
    ".webp": "图片", ".tif": "图片", ".tiff": "图片", ".svg": "图片", ".ico": "图片",
    ".heic": "图片", ".psd": "图片", ".ai": "图片", ".raw": "图片",
    # 文档
    ".pdf": "文档", ".doc": "文档", ".docx": "文档", ".xls": "文档", ".xlsx": "文档",
    ".ppt": "文档", ".pptx": "文档", ".txt": "文档", ".md": "文档", ".rtf": "文档",
    ".epub": "文档", ".mobi": "文档", ".csv": "文档", ".odt": "文档",
    # 代码 / 工程
    ".py": "代码与工程", ".c": "代码与工程", ".cpp": "代码与工程", ".h": "代码与工程",
    ".hpp": "代码与工程", ".js": "代码与工程", ".ts": "代码与工程",
    ".jsx": "代码与工程", ".tsx": "代码与工程", ".java": "代码与工程",
    ".cs": "代码与工程", ".go": "代码与工程", ".rs": "代码与工程",
    ".php": "代码与工程", ".rb": "代码与工程", ".kt": "代码与工程",
    ".swift": "代码与工程", ".m": "代码与工程", ".asm": "代码与工程",
    ".v": "代码与工程", ".sv": "代码与工程", ".vhdl": "代码与工程",
    ".qpf": "代码与工程", ".qsf": "代码与工程", ".xpr": "代码与工程",
    ".ipynb": "代码与工程", ".sln": "代码与工程", ".vcxproj": "代码与工程",
    ".cmake": "代码与工程", ".gradle": "代码与工程", ".m": "代码与工程",
    # 配置
    ".ini": "配置文件", ".cfg": "配置文件", ".conf": "配置文件",
    ".config": "配置文件", ".json": "配置文件", ".yaml": "配置文件",
    ".yml": "配置文件", ".toml": "配置文件", ".xml": "配置文件",
    ".properties": "配置文件", ".env": "配置文件", ".reg": "配置文件",
    ".plist": "配置文件", ".service": "配置文件", ".desktop": "配置文件",
    # 日志 / 转储
    ".log": "日志与转储", ".dmp": "日志与转储", ".etl": "日志与转储",
    ".trace": "日志与转储", ".evtx": "日志与转储", ".mdmp": "日志与转储",
    # 数据库
    ".db": "数据库", ".sqlite": "数据库", ".sqlite3": "数据库",
    ".mdf": "数据库", ".ldf": "数据库", ".mdb": "数据库", ".sql": "数据库",
    # 字体
    ".ttf": "字体", ".otf": "字体", ".ttc": "字体", ".woff": "字体",
    ".woff2": "字体", ".fon": "字体",
    # 虚拟机 / 磁盘镜像
    ".vmdk": "虚拟机与磁盘镜像", ".vdi": "虚拟机与磁盘镜像",
    ".vhd": "虚拟机与磁盘镜像", ".vhdx": "虚拟机与磁盘镜像",
    ".qcoow": "虚拟机与磁盘镜像", ".qcow2": "虚拟机与磁盘镜像",
    ".ova": "虚拟机与磁盘镜像", ".ovf": "虚拟机与磁盘镜像",
    # Office 临时文件
    ".tmp": "临时文件", ".temp": "临时文件", ".bak": "备份文件",
    ".old": "备份文件", ".backup": "备份文件", ".swp": "临时文件",
}

# 目录名命中这些 → 该目录里的文件视为缓存/临时, 建议"安全"
CACHE_DIR_MARKERS = {
    "cache", "caches", "temp", "tmp", "temporary", "temporary internet files",
    "inetcache", "code cache", "gpucache", "shadercache", "thumbnails",
    "crashdumps", "logs", "log", "__pycache__", ".cache", "cache2",
    "blob_storage", "service worker", "cachestorage",
}

# 扫描时跳过的目录(不进入), 这些目录本身会作为"文件夹"记录大小
WALK_SKIP = {
    "$recycle.bin", "system volume information", "config.msi",
    "$windows.~bt", "$windows.~ws", "$getcurrent", "recovery",
}

CATEGORY_ORDER = [
    "启动项", "可清理的缓存", "文件夹", "安装包与可执行", "压缩包", "视频",
    "音频", "图片", "文档", "代码与工程", "配置文件", "日志与转储", "数据库",
    "字体", "虚拟机与磁盘镜像", "备份文件", "临时文件", "小文件（聚合）",
    "其他文件", "系统文件（不可删）",
]

# 只展示不可勾选的系统文件
LOCKED_FILES = {
    "pagefile.sys": "虚拟内存文件。调整方法：设置 → 系统 → 关于 → 高级系统设置 →"
                    " 性能 → 高级 → 更改虚拟内存。",
    "hiberfil.sys": "休眠 / 快速启动文件。想释放它，以管理员身份运行：powercfg -h off",
    "swapfile.sys": "系统交换文件，由系统管理，不要手动删除。",
    "dumpstack.log.tmp": "系统崩溃转储日志，由系统管理。",
}

RISK_SAFE = "safe"
RISK_CAUTION = "caution"
RISK_INFO = "info"
RISK_DANGER = "danger"


# ---------------------------------------------------------------- 数据结构

@dataclass
class FileItem:
    path: str
    size: int
    mtime: float
    category: str
    risk: str = RISK_INFO
    note: str = ""
    locked: bool = False
    drive: str = ""

    @property
    def name(self) -> str:
        return os.path.basename(self.path)


@dataclass
class FolderItem:
    path: str
    size: int
    file_count: int
    category: str = "文件夹"
    risk: str = RISK_INFO
    note: str = ""
    drive: str = ""
    nested: bool = False      # True = 该目录已被父目录统计过, 不计入类别合计

    @property
    def name(self) -> str:
        return os.path.basename(self.path.rstrip("\\")) or self.path[:2]


@dataclass
class SmallAgg:
    """同一文件夹内、同类别的若干小文件."""
    parent: str
    category: str
    count: int
    size: int
    drive: str = ""
    risk: str = RISK_INFO
    note: str = ""

    @property
    def name(self) -> str:
        return f"{self.count:,} 个小文件"


AnyItem = object


@dataclass
class ScanResult:
    files: List[FileItem] = field(default_factory=list)
    folders: List[FolderItem] = field(default_factory=list)
    aggs: List[SmallAgg] = field(default_factory=list)
    locked: List[FileItem] = field(default_factory=list)
    usage: Dict[str, Tuple[float, float]] = field(default_factory=dict)
    stats: Dict[str, Tuple[int, int]] = field(default_factory=dict)  # cat -> (count, size)
    elapsed: float = 0.0
    truncated: bool = False
    cancelled: bool = False

    def total_size(self) -> int:
        """磁盘实际已用总量(来自系统), 用它做总量比把各类相加准确."""
        used = sum(max(0.0, t - f) for f, t in self.usage.values())
        return int(used)

    def listed_size(self) -> int:
        """各类相加 - 仅供参考, 文件夹与其内容会重叠."""
        return (sum(f.size for f in self.files)
                + sum(f.size for f in self.folders)
                + sum(a.size for a in self.aggs))


def fmt_size(n: float) -> str:
    n = max(n, 0.0)
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.2f} GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n:.0f} B"


def normalize_drive(drive: str) -> str:
    d = drive.strip().rstrip("\\")
    if not d.endswith(":"):
        d += ":"
    return d.upper() + "\\"


# ---------------------------------------------------------------- 磁盘

DRIVE_REMOVABLE = 2
DRIVE_FIXED = 3
DRIVE_REMOTE = 4


def available_drives(include_removable: bool = False) -> List[str]:
    drives: List[str] = []
    try:
        mask = ctypes.windll.kernel32.GetLogicalDrives()
    except Exception:
        return [normalize_drive(os.environ.get("SystemDrive", "C:"))]
    for i in range(26):
        if not (mask >> i) & 1:
            continue
        root = f"{chr(65 + i)}:\\"
        try:
            dtype = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
        except Exception:
            continue
        if dtype == DRIVE_FIXED or (include_removable and dtype == DRIVE_REMOVABLE):
            drives.append(root)
    return drives or [normalize_drive(os.environ.get("SystemDrive", "C:"))]


def drive_space(drive: str) -> Tuple[float, float]:
    root = normalize_drive(drive)
    free = ctypes.c_ulonglong(0)
    total = ctypes.c_ulonglong(0)
    ok = ctypes.windll.kernel32.GetDiskFreeSpaceExW(
        ctypes.c_wchar_p(root), None, ctypes.byref(total), ctypes.byref(free))
    if not ok:
        return 0.0, 0.0
    return float(free.value), float(total.value)


# ---------------------------------------------------------------- 分类

def _ext(path: str) -> str:
    return os.path.splitext(path)[1].lower()


def classify_file(path: str) -> str:
    name = os.path.basename(path).lower()
    if name in ("pagefile.sys", "hiberfil.sys", "swapfile.sys"):
        return "系统文件（不可删）"
    if _ext(path) in (".tmp", ".temp", ".dmp", ".mdmp"):
        return "临时文件"
    cat = EXT_CATEGORY.get(_ext(path))
    if cat:
        return cat
    # 无扩展名或未知扩展
    if "." not in name:
        return "其他文件"
    return "其他文件"


def is_in_cache_dir(path: str) -> bool:
    parts = path.lower().split(os.sep)
    return any(p in CACHE_DIR_MARKERS for p in parts[:-1])


def risk_of_file(item: FileItem, now: float) -> str:
    if item.locked:
        return RISK_DANGER
    low = item.path.lower()
    if is_in_cache_dir(low):
        return RISK_SAFE
    if item.category in ("临时文件",):
        return RISK_SAFE
    if item.category == "日志与转储" and ("\\windows\\" in low or "crashdump" in low):
        return RISK_SAFE
    if item.category == "安装包与可执行":
        age = (now - item.mtime) / 86400 if item.mtime else 0
        if _ext(low) in (".exe", ".msi", ".msix", ".iso", ".zip", ".rar", ".7z") \
                and age >= INSTALLER_OLD_DAYS and item.size >= INSTALLER_MIN_BYTES:
            return RISK_CAUTION
    if item.size >= LARGE_MB * 1024 ** 2:
        return RISK_CAUTION
    return RISK_INFO


def risk_of_folder(item: FolderItem) -> str:
    low = item.path.lower()
    if item.category == "系统文件（不可删）":
        return RISK_DANGER
    if any(m in low for m in ("\\temp", "\\tmp", "\\cache", "\\thumbnails",
                              "crashdumps", "\\logs")):
        return RISK_SAFE
    return RISK_INFO


# ---------------------------------------------------------------- 扫描

class ScanCancelled(Exception):
    pass


class Scanner:
    def __init__(self, drives: Optional[Iterable[str]] = None,
                 cancel_event: Optional[threading.Event] = None,
                 list_all_files: bool = False,
                 include_system_dirs: bool = True):
        self.drives = [normalize_drive(d) for d in (drives or available_drives())]
        self.cancel = cancel_event or threading.Event()
        self.list_all = list_all_files
        self.include_system = include_system_dirs

        self.files: List[FileItem] = []
        self.folders: List[FolderItem] = []
        self._stat_folders: List[FolderItem] = []
        self.locked: List[FileItem] = []
        self._agg: Dict[Tuple[str, str, str], List[int]] = {}
        self._truncated = False
        self._file_count = 0
        self._dir_count = 0

    # ---- 基础
    def _stopped(self) -> None:
        if self.cancel.is_set():
            raise ScanCancelled()

    def _safe_scandir(self, path: str):
        try:
            return list(os.scandir(path))
        except (OSError, PermissionError):
            return []

    @staticmethod
    def _is_reparse(entry) -> bool:
        try:
            st = entry.stat(follow_symlinks=False)
            return bool(getattr(st, "st_file_attributes", 0) & 0x400)
        except OSError:
            return False

    def _stat(self, entry):
        try:
            return entry.stat(follow_symlinks=False)
        except OSError:
            return None

    # ---- 全盘遍历
    def scan_drive(self, drive: str, progress: Optional[Callable[[str], None]] = None) -> None:
        """遍历一个磁盘: 记录每个目录的总大小与文件数, 并按规则收集文件行."""
        t0 = time.time()
        dir_totals: Dict[str, List[int]] = {}   # path -> [size, count]
        stack: List[str] = [drive]
        while stack:
            self._stopped()
            if time.time() - t0 > BIG_DIR_BUDGET:
                self._truncated = True
                break
            cur = stack.pop()
            self._dir_count += 1
            if self._dir_count > MAX_DIRS:
                self._truncated = True
                break
            total = 0
            count = 0
            for e in self._safe_scandir(cur):
                self._stopped()
                name_low = e.name.lower()
                try:
                    if e.is_dir(follow_symlinks=False):
                        if self._is_reparse(e):
                            continue
                        if name_low in WALK_SKIP:
                            total += self._dir_size_quick(e.path)
                            continue
                        stack.append(e.path)
                        continue
                    if not e.is_file(follow_symlinks=False):
                        continue
                except OSError:
                    continue

                st = self._stat(e)
                if st is None:
                    continue
                size = st.st_size
                total += size
                count += 1

                if name_low in LOCKED_FILES:
                    self.locked.append(FileItem(
                        path=e.path, size=size, mtime=st.st_mtime,
                        category="系统文件（不可删）", risk=RISK_DANGER,
                        note=LOCKED_FILES[name_low], locked=True,
                        drive=drive[0]))
                    continue

                cat = classify_file(e.path)
                if self.list_all or size >= MIN_INDIVIDUAL or cat == "启动项":
                    self._file_count += 1
                    if self._file_count > MAX_FILES:
                        self._truncated = True
                        continue
                    self.files.append(FileItem(
                        path=e.path, size=size, mtime=st.st_mtime,
                        category=cat, drive=drive[0]))
                else:
                    key = (drive[0], cur, cat)
                    slot = self._agg.setdefault(key, [0, 0])
                    slot[0] += size
                    slot[1] += 1

            dir_totals[cur] = [total, count]
            if progress:
                progress(f"遍历 {cur}")

        # 目录总大小自底向上汇总
        for path in sorted(dir_totals, key=lambda p: p.count("\\"), reverse=True):
            parent = os.path.dirname(path)
            if parent in dir_totals and parent != path:
                dir_totals[parent][0] += dir_totals[path][0]
                dir_totals[parent][1] += dir_totals[path][1]

        # 只保留"互不包含"的文件夹做统计(否则父子相加会重复计算同一个文件);
        # 但完整列表仍然保留, 方便在界面上逐层查看子目录.
        candidates = []
        for path, (size, count) in dir_totals.items():
            if path == drive or size < FOLDER_MIN_MB * 1024 ** 2:
                continue
            candidates.append((size, count, path))
        candidates.sort(key=lambda x: -x[0])
        chosen: List[str] = []
        for size, count, path in candidates:
            low = path.lower() + "\\"
            top = not any(low.startswith(pre) for pre in chosen)
            item = FolderItem(path=path, size=size, file_count=count,
                              drive=drive[0], nested=not top)
            self.folders.append(item)
            if top:
                chosen.append(low)
                self._stat_folders.append(item)

    def _dir_size_quick(self, path: str) -> int:
        """为跳过目录(如回收站)快速估个总量, 不展开上层显示."""
        total = 0
        stack = [path]
        while stack:
            self._stopped()
            cur = stack.pop()
            for e in self._safe_scandir(cur):
                try:
                    if e.is_dir(follow_symlinks=False):
                        if not self._is_reparse(e):
                            stack.append(e.path)
                    else:
                        st = self._stat(e)
                        if st:
                            total += st.st_size
                except OSError:
                    continue
        return total

    # ---- 启动项
    def scan_startup(self) -> None:
        now = time.time()
        # 注册表 Run / RunOnce
        try:
            import winreg  # type: ignore
            roots = [
                (winreg.HKEY_CURRENT_USER, "HKCU", ""),
                (winreg.HKEY_LOCAL_MACHINE, "HKLM", r"\SOFTWARE\Microsoft\Windows\CurrentVersion\Run"),
                (winreg.HKEY_LOCAL_MACHINE, "HKLM(WOW64)",
                 r"\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Run"),
            ]
            for hive, label, sub in roots:
                key_path = (sub if sub else
                            r"\SOFTWARE\Microsoft\Windows\CurrentVersion\Run")
                for suffix in ("", "Once"):
                    try:
                        key = winreg.OpenKey(hive, key_path + suffix)
                    except OSError:
                        continue
                    i = 0
                    while True:
                        try:
                            name, value, _ = winreg.EnumValue(key, i)
                        except OSError:
                            break
                        i += 1
                        exe = self._exe_from_cmd(str(value))
                        size = 0
                        mtime = now
                        if exe and os.path.isfile(exe):
                            try:
                                st = os.stat(exe)
                                size, mtime = st.st_size, st.st_mtime
                                exe_path = exe
                            except OSError:
                                exe_path = exe
                        else:
                            exe_path = exe or str(value)
                        self.files.append(FileItem(
                            path=exe_path, size=size, mtime=mtime,
                            category="启动项", risk=RISK_CAUTION,
                            note=f"开机自启（{label}\\...\\Run{suffix}）：{name} = {value}",
                            drive=exe_path[0] if exe_path and exe_path[1:2] == ":" else ""))
                    try:
                        winreg.CloseKey(key)
                    except Exception:
                        pass
        except Exception:
            pass

        # 启动文件夹
        starts = [
            os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"),
            os.path.expandvars(r"%PROGRAMDATA%\Microsoft\Windows\Start Menu\Programs\Startup"),
        ]
        for d in starts:
            if not os.path.isdir(d):
                continue
            for e in self._safe_scandir(d):
                try:
                    if not e.is_file(follow_symlinks=False):
                        continue
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                self.files.append(FileItem(
                    path=e.path, size=st.st_size, mtime=st.st_mtime,
                    category="启动项", risk=RISK_CAUTION,
                    note="启动文件夹中的项目，登录时自动运行。",
                    drive=e.path[0]))

    @staticmethod
    def _exe_from_cmd(cmd: str) -> Optional[str]:
        cmd = cmd.strip()
        if not cmd:
            return None
        if cmd[0] == '"':
            end = cmd.find('"', 1)
            if end > 0:
                return cmd[1:end]
        parts = cmd.split()
        if parts and parts[0].lower().endswith(".exe"):
            return parts[0]
        return None

    # ---- 主流程
    def run(self, progress: Optional[Callable[[str], None]] = None) -> ScanResult:
        t0 = time.time()
        def say(msg: str) -> None:
            if progress:
                progress(msg)

        say("扫描启动项…")
        try:
            self.scan_startup()
        except ScanCancelled:
            raise
        except Exception:
            pass

        budget = BIG_DIR_BUDGET * max(1, len(self.drives))
        deadline = time.time() + budget
        for drive in self.drives:
            self._stopped()
            say(f"清点 {drive[0]} 盘…")
            try:
                self.scan_drive(drive, progress=None)
            except ScanCancelled:
                raise
            except Exception:
                pass
            if time.time() > deadline:
                self._truncated = True
                break

        now = time.time()
        for f in self.files:
            if f.category != "启动项":
                f.risk = risk_of_file(f, now)
        for f in self.locked:
            f.risk = RISK_DANGER
        for fo in self.folders:
            fo.risk = risk_of_folder(fo)

        aggs: List[SmallAgg] = []
        for (drv, parent, cat), (size, count) in self._agg.items():
            aggs.append(SmallAgg(parent=parent, category=cat, count=count,
                                 size=size, drive=drv,
                                 risk=RISK_SAFE if is_in_cache_dir(parent) or cat in
                                 ("临时文件", "日志与转储") else RISK_INFO,
                                 note=f"{parent} 内 {count:,} 个 {cat}类小文件"))

        usage: Dict[str, Tuple[float, float]] = {}
        for drive in self.drives:
            try:
                usage[drive[0]] = drive_space(drive)
            except Exception:
                usage[drive[0]] = (0.0, 0.0)

        stats: Dict[str, Tuple[int, int]] = {}
        for f in self.files + self.locked:
            c, s = stats.get(f.category, (0, 0))
            stats[f.category] = (c + 1, s + f.size)
        for a in aggs:
            c, s = stats.get("小文件（聚合）", (0, 0))
            stats["小文件（聚合）"] = (c + a.count, s + a.size)
        # 文件夹已按"互不包含"筛选过, 这里只累加顶层份额
        for fo in self._stat_folders:
            c, s = stats.get("文件夹", (0, 0))
            stats["文件夹"] = (c + 1, s + fo.size)

        return ScanResult(files=self.files, folders=self.folders, aggs=aggs,
                          locked=self.locked, usage=usage, stats=stats,
                          elapsed=time.time() - t0, truncated=self._truncated)


def dir_totals_to_folder_unused() -> None:
    """占位: 早期版本遗留, 保留为空函数以免误调用."""
    return None


# ---------------------------------------------------------------- 删除(回收站)

class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p),
                ("wFunc", ctypes.c_uint),
                ("pFrom", ctypes.c_wchar_p),
                ("pTo", ctypes.c_wchar_p),
                ("fFlags", ctypes.c_ushort),
                ("fAnyOperationsAborted", ctypes.c_int),
                ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", ctypes.c_wchar_p)]


FO_DELETE = 3
FOF_ALLOWUNDO = 0x0040
FOF_NOCONFIRMATION = 0x0010
FOF_NOERRORUI = 0x0400
FOF_WANTNUKEWARNING = 0x4000


class ShellOpFailed(Exception):
    pass


def shell_delete(paths: List[str], batch: int = 200) -> Tuple[int, List[str]]:
    """批量移入回收站. 返回 (最后一个错误码, 仍然存在的路径)."""
    existing = [p for p in paths if os.path.exists(p)]
    if not existing:
        return 0, []
    last_code = 0
    for i in range(0, len(existing), batch):
        chunk = existing[i:i + batch]
        blob = "\0".join(chunk) + "\0\0"
        flags = (FOF_ALLOWUNDO | FOF_WANTNUKEWARNING
                 | FOF_NOCONFIRMATION | FOF_NOERRORUI)
        op = SHFILEOPSTRUCTW(None, FO_DELETE, blob, None, flags, 0, None, None)
        last_code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if op.fAnyOperationsAborted:
            raise ShellOpFailed("你在系统的确认提示里选择了取消，操作已中止。")
    remaining = [p for p in existing if os.path.exists(p)]
    return last_code, remaining


def empty_recycle(drive: str) -> None:
    root = normalize_drive(drive)
    ctypes.windll.shell32.SHEmptyRecycleBinW(
        None, ctypes.c_wchar_p(root), 0x1 | 0x2 | 0x4)


def expand_agg(agg: SmallAgg) -> List[str]:
    """展开聚合行 → 实际文件路径列表(用于删除)."""
    out: List[str] = []
    try:
        with os.scandir(agg.parent) as it:
            for e in it:
                try:
                    if not e.is_file(follow_symlinks=False):
                        continue
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if st.st_size >= MIN_INDIVIDUAL:
                    continue
                if classify_file(e.path) != agg.category:
                    continue
                out.append(e.path)
        return out
    except OSError:
        return out


def paths_for(items: List[object], include_folder_contents: bool = False) -> List[str]:
    """把界面上的勾选项转换成要交给回收站的路径列表."""
    out: List[str] = []
    for it in items:
        if isinstance(it, FileItem):
            out.append(it.path)
        elif isinstance(it, FolderItem):
            if include_folder_contents:
                out.append(it.path)
        elif isinstance(it, SmallAgg):
            out.extend(expand_agg(it))
    return out
