#!/usr/bin/env python3
"""
Android QQ 原始数据提取脚本（仅使用标准库）。

职责：
 1. 通过 adb exec-out tar 流式提取 Android QQ 的原始数据到本地。
 2. 生成普通目录、全量 tar 归档与 manifest.json。
 3. 不做任何解密、数据库解析或密钥推导；后续解密导出由 auto_run_output.py --android 完成。

需要设备已开启 USB 调试并具备 root 权限。找不到 adb 时会自动下载 Google 官方
platform-tools 到脚本所在目录下的 platform-tools/。

提取前会提示：提取期间将临时禁用 QQ 应用（桌面图标会消失，后台进程会被暂停/停止），
需输入 accept 确认；tar 传输完成后自动重新启用 QQ。传入 -disable_qq 可跳过确认直接禁用 QQ；
传入 -enable_qq 可随时重新启用 QQ，并通知正在运行的提取任务停止传输。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

PACKAGE = "com.tencent.mobileqq"
APP_DATA_PATH = f"/data/data/{PACKAGE}"
EXTERNAL_APP_DATA_PATH = f"/storage/emulated/0/Android/data/{PACKAGE}"
MEDIA_ROOT_PATH = "/storage/emulated/0/Tencent/MobileQQ"
ARCHIVE_NAME = "qq_android_full.tar"
PLATFORM_TOOLS_URLS = {
    "Windows": "https://dl.google.com/android/repository/platform-tools-latest-windows.zip",
    "Darwin": "https://dl.google.com/android/repository/platform-tools-latest-darwin.zip",
    "Linux": "https://dl.google.com/android/repository/platform-tools-latest-linux.zip",
}


def executable_name(name: str) -> str:
    return f"{name}.exe" if os.name == "nt" else name


def script_platform_tools_dir() -> Path:
    return Path(__file__).resolve().parent / "platform-tools"


def script_adb_path() -> Path:
    return script_platform_tools_dir() / executable_name("adb")


def _download_file(url: str, destination: Path) -> None:
    logging.info("正在下载: %s", url)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 QQNT-CHLExport-platform-tools"},
    )
    downloaded = 0
    last_logged = 0
    with urllib.request.urlopen(request, timeout=120) as response, destination.open("wb") as output:
        total_header = response.headers.get("Content-Length")
        total_size = int(total_header) if total_header and total_header.isdigit() else 0
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            output.write(chunk)
            downloaded += len(chunk)
            if downloaded - last_logged >= 16 * 1024 * 1024:
                last_logged = downloaded
                if total_size:
                    logging.info(
                        "platform-tools 下载进度: %.1f/%.1f MiB",
                        downloaded / 1048576,
                        total_size / 1048576,
                    )
                else:
                    logging.info("platform-tools 已下载 %.1f MiB", downloaded / 1048576)
    if downloaded == 0:
        raise RuntimeError("下载 platform-tools 失败：文件为空")
    logging.info("platform-tools 下载完成: %.1f MiB", downloaded / 1048576)


def _extract_zip_safely(zip_path: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    destination_root = destination.resolve()
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            name = info.filename
            if not name or name.startswith("/") or name.startswith("\\"):
                raise RuntimeError(f"platform-tools 压缩包包含非法路径: {name!r}")
            target = (destination_root / name).resolve()
            if target != destination_root and destination_root not in target.parents:
                raise RuntimeError(f"platform-tools 压缩包路径越界: {name!r}")
        archive.extractall(destination)


def download_platform_tools() -> str:
    system = platform.system()
    url = PLATFORM_TOOLS_URLS.get(system)
    if not url:
        raise RuntimeError(
            f"当前系统 {system} 没有对应的 platform-tools 下载地址，请手动安装 adb 并加入 PATH"
        )
    project_dir = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="qq-android-platform-tools-") as temp_dir:
        zip_path = Path(temp_dir) / "platform-tools-latest.zip"
        _download_file(url, zip_path)
        _extract_zip_safely(zip_path, project_dir)
    adb_path = script_adb_path()
    if not adb_path.is_file():
        raise RuntimeError(f"platform-tools 解压后未找到 adb: {adb_path}")
    if os.name != "nt":
        try:
            adb_path.chmod(0o755)
        except OSError:
            pass
    logging.info("已准备 adb: %s", adb_path)
    return str(adb_path)


def resolve_adb(explicit_path: str | None) -> str:
    if explicit_path:
        candidate = Path(explicit_path).expanduser()
        if candidate.is_file():
            return str(candidate.resolve())
        found = shutil.which(explicit_path)
        if found:
            return found
        raise RuntimeError(f"指定的 adb 不存在或不可执行: {explicit_path}")

    found = shutil.which("adb")
    if found:
        return found

    for env_name in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        env_value = os.environ.get(env_name)
        if not env_value:
            continue
        candidate = Path(env_value) / "platform-tools" / executable_name("adb")
        if candidate.is_file():
            return str(candidate)

    local_adb = script_adb_path()
    if local_adb.is_file():
        return str(local_adb)

    logging.info("未检测到 adb，将自动下载官方 platform-tools")
    return download_platform_tools()


def run_adb_capture(adb_path: str, args: list[str], timeout: float | None = 60):
    return subprocess.run(
        [adb_path, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=timeout,
    )


def get_adb_version(adb_path: str) -> str:
    try:
        result = run_adb_capture(adb_path, ["version"], timeout=15)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"无法运行 adb: {error}") from error
    text = (result.stdout or result.stderr or "").strip()
    return text.splitlines()[0] if text else "unknown"


def _device_display_name(serial: str, line: str) -> str:
    fields = {}
    for token in line.split()[2:]:
        if ":" in token:
            key, value = token.split(":", 1)
            fields[key] = value
    model = fields.get("model") or fields.get("device") or fields.get("product")
    if model:
        return f"{model.replace('_', ' ')} ({serial})"
    return serial


def _format_device_list(devices) -> str:
    lines = []
    for index, (device_serial, state, line) in enumerate(devices, 1):
        name = _device_display_name(device_serial, line)
        state_suffix = "" if state == "device" else f" [{state}]"
        lines.append(f"{index}. {name}{state_suffix}")
    return "\n".join(lines) or "无设备"


def choose_device(adb_path: str, serial: str | None) -> str:
    try:
        result = run_adb_capture(adb_path, ["devices", "-l"], timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"运行 adb devices 失败: {error}") from error
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"adb devices 执行失败（退出码 {result.returncode}）: {detail}")

    devices = []
    for line in (result.stdout or "").splitlines()[1:]:
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            devices.append((parts[0], parts[1], line))

    if serial:
        for device_serial, state, line in devices:
            if device_serial == serial:
                if state != "device":
                    raise RuntimeError(
                        f"指定设备 {serial} 当前状态为 {state}，请检查 USB 调试授权或设备连接"
                    )
                return serial
        listing = "; ".join(line for _, _, line in devices) or "无设备"
        raise RuntimeError(f"未找到指定设备 {serial}，当前设备: {listing}")

    ready = [entry for entry in devices if entry[1] == "device"]
    if not devices:
        raise RuntimeError(
            "未找到 Android 设备。请确认已开启 USB 调试并连接设备。"
        )
    if not ready:
        raise RuntimeError(
            "未找到已授权的 Android 设备。请确认已开启 USB 调试并在设备上允许调试授权。\n"
            f"当前设备:\n{_format_device_list(devices)}"
        )
    if len(devices) == 1:
        return ready[0][0]

    print(f"检测到多个 Android 设备，请选择要提取的设备编号:\n{_format_device_list(devices)}", flush=True)
    while True:
        try:
            choice = input(f"请输入设备编号 (1-{len(devices)}): ").strip()
        except (EOFError, KeyboardInterrupt):
            raise RuntimeError(
                "未选择 Android 设备；可使用 --serial 指定设备序列号"
            )
        if not choice.isdigit():
            print(f"输入无效，请输入 1-{len(devices)} 之间的数字。", flush=True)
            continue
        index = int(choice)
        if index < 1 or index > len(devices):
            print(f"输入无效，请输入 1-{len(devices)} 之间的数字。", flush=True)
            continue
        device_serial, state, _ = devices[index - 1]
        if state != "device":
            print(
                f"设备 {device_serial} 当前状态为 {state}，无法提取，请重新选择。",
                flush=True,
            )
            continue
        print(f"已选择设备: {device_serial}", flush=True)
        return device_serial


class AdbClient:
    def __init__(self, adb_path: str, serial: str):
        self.adb_path = adb_path
        self.serial = serial
        self.base = [adb_path, "-s", serial]

    def run(self, args: list[str], timeout: float | None = 60):
        return subprocess.run(
            self.base + args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=timeout,
        )

    def shell(self, command: str, timeout: float | None = 60):
        return self.run(["shell", command], timeout=timeout)


def detect_root_mode(adb: AdbClient) -> str:
    def current_uid() -> str:
        try:
            result = adb.shell("id -u", timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            return ""
        return (result.stdout or "").strip()

    if current_uid() == "0":
        return "shell"

    try:
        root_result = adb.run(["root"], timeout=20)
        root_output = ((root_result.stdout or "") + (root_result.stderr or "")).strip()
        logging.info("尝试 adb root: %s", root_output or f"退出码 {root_result.returncode}")
        try:
            adb.run(["wait-for-device"], timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            pass
        time.sleep(0.5)
    except (OSError, subprocess.TimeoutExpired) as error:
        logging.info("adb root 不可用: %s", error)

    if current_uid() == "0":
        return "shell"

    try:
        su_result = adb.shell("su -c id", timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        su_result = None
    if su_result is not None:
        su_output = (su_result.stdout or "") + (su_result.stderr or "")
        if "uid=0" in su_output:
            return "su"

    raise RuntimeError(
        "需要 root 权限：当前 adb shell 不是 root，adb root 失败，且未检测到可用的 su。"
        "请确认设备已 root 并允许 adb/su 提权。"
    )


def root_shell_command(root_mode: str, inner: str) -> str:
    if root_mode == "shell":
        return inner
    return "su -c " + shlex.quote(inner)


def run_root_shell(adb: AdbClient, root_mode: str, inner: str, timeout: float | None = 60):
    return adb.shell(root_shell_command(root_mode, inner), timeout=timeout)


class TransferStopped(RuntimeError):
    pass


def _run_pm_command(adb: AdbClient, root_mode: str | None, command: str, timeout: float = 30):
    if root_mode:
        result = run_root_shell(adb, root_mode, command, timeout=timeout)
    else:
        result = adb.shell(command, timeout=timeout)
    output = ((result.stdout or "") + (result.stderr or "")).strip()
    return result.returncode, output


def is_qq_disabled(adb: AdbClient, root_mode: str | None) -> bool:
    try:
        returncode, output = _run_pm_command(adb, root_mode, "pm list packages -d")
    except (OSError, subprocess.TimeoutExpired):
        return False
    if returncode != 0:
        return False
    for line in output.splitlines():
        package = line.strip()
        if package.startswith("package:"):
            package = package[len("package:"):]
        if package == PACKAGE:
            return True
    return False


def disable_qq_package(adb: AdbClient, root_mode: str) -> None:
    _run_pm_command(adb, root_mode, f"am force-stop {PACKAGE}")
    commands = [
        f"pm disable-user --user 0 {PACKAGE}",
        f"pm disable-user {PACKAGE}",
        f"pm disable {PACKAGE}",
    ]
    last_output = ""
    for command in commands:
        returncode, output = _run_pm_command(adb, root_mode, command)
        last_output = output or last_output
        time.sleep(0.3)
        if is_qq_disabled(adb, root_mode):
            _run_pm_command(adb, root_mode, f"am force-stop {PACKAGE}")
            logging.info(
                "已禁用 QQ 应用 %s：桌面图标会消失，后台进程已暂停/停止",
                PACKAGE,
            )
            return
    raise RuntimeError(
        "禁用 QQ 应用失败，为避免数据库在 QQ 写入时损坏已停止提取；"
        f"最后输出: {last_output}"
    )


def enable_qq_package(adb: AdbClient, root_mode: str | None) -> None:
    commands = [
        f"pm enable --user 0 {PACKAGE}",
        f"pm enable {PACKAGE}",
    ]
    last_output = ""
    for command in commands:
        returncode, output = _run_pm_command(adb, root_mode, command)
        last_output = output or last_output
        time.sleep(0.3)
        if not is_qq_disabled(adb, root_mode):
            logging.info("已重新启用 QQ 应用 %s，桌面图标和后台进程将恢复", PACKAGE)
            return
    raise RuntimeError(
        f"重新启用 QQ 应用失败，请运行 python android_extract.py -enable_qq 恢复；最后输出: {last_output}"
    )


def confirm_disable_qq(direct: bool = False) -> bool:
    if direct:
        logging.warning(
            "已指定 -disable_qq：将跳过 accept 确认，直接禁用 QQ 并开始提取；"
            "提示：仍无法绝对保证数据库完整性。"
        )
        return True
    print(
        "\n================ Android QQ 数据提取安全提示 ================\n"
        "QQ 运行时可能持续向数据库写入数据，直接提取可能导致数据库损坏。\n"
        "提取期间将临时禁用 QQ 应用：\n"
        "  - QQ 桌面图标会消失\n"
        "  - QQ 后台进程会被暂停/停止\n"
        "tar 传输完成后会自动重新启用 QQ，桌面图标和后台进程将恢复。\n"
        "如同意，请输入 accept 并回车；输入其他内容将取消提取。\n"
        "==============================================================\n",
        flush=True,
    )
    try:
        answer = input("请输入 accept 继续: ").strip()
    except (EOFError, KeyboardInterrupt):
        print("未确认，已取消提取，QQ 状态未改变。", flush=True)
        return False
    if answer.lower() != "accept":
        print("未输入 accept，已取消提取，QQ 状态未改变。", flush=True)
        return False
    return True


def discover_targets(adb: AdbClient, root_mode: str, include_media: bool = True) -> list[str]:
    candidates = [APP_DATA_PATH, EXTERNAL_APP_DATA_PATH]
    if include_media:
        candidates.append(f"{MEDIA_ROOT_PATH}/chatpic")
    quoted_candidates = " ".join(shlex.quote(path) for path in candidates)
    parts = [
        f'for p in {quoted_candidates}; do [ -d "$p" ] && printf "%s\\n" "$p"; done'
    ]
    if include_media:
        parts.append(
            f'for p in {shlex.quote(MEDIA_ROOT_PATH)}/*/ptt; do [ -d "$p" ] && printf "%s\\n" "$p"; done'
        )
    result = run_root_shell(adb, root_mode, "; ".join(parts) + "; true", timeout=30)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        logging.warning("探测设备目录返回退出码 %d: %s", result.returncode, detail)

    target_list = []
    for line in (result.stdout or "").splitlines():
        path = line.strip().rstrip("/")
        if not path.startswith("/"):
            continue
        if path not in target_list:
            target_list.append(path)

    if APP_DATA_PATH not in target_list:
        raise RuntimeError(
            f"设备上不存在或无法访问 {APP_DATA_PATH}；请确认已安装 QQ 且当前 shell 具有 root 权限"
        )
    if EXTERNAL_APP_DATA_PATH not in target_list:
        logging.warning("设备上未发现 %s，可能该目录不存在或无权访问", EXTERNAL_APP_DATA_PATH)
    return target_list


def build_tar_command(targets: list[str], skip_bytes: int = 0) -> str:
    relative_targets = [target.lstrip("/") for target in targets]
    quoted_targets = " ".join(shlex.quote(path) for path in relative_targets)
    command = f"cd / && tar -cf - {quoted_targets}"
    if skip_bytes > 0:
        command += f" | tail -c +{skip_bytes + 1}"
    return command


def _human_bytes(value: float) -> str:
    value = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1024
    return f"{value:.2f} TiB"


class ConsoleProgress:
    def __init__(self, description: str, total: int | None = None):
        self.description = description
        self.total = total if total and total > 0 else None
        self.current = 0
        self.start = time.monotonic()
        self.last_draw = 0.0
        self.last_log = 0.0
        self.last_length = 0
        self.is_tty = bool(getattr(sys.stdout, "isatty", lambda: False)())
        self.draw(force=True)

    def update(self, current: int | None = None, increment: int | None = None) -> None:
        if current is not None:
            self.current = max(0, int(current))
        if increment is not None:
            self.current = max(0, self.current + int(increment))
        now = time.monotonic()
        if now - self.last_draw >= 0.15:
            self.draw()

    def draw(self, force: bool = False) -> None:
        now = time.monotonic()
        elapsed = max(now - self.start, 1e-6)
        rate = self.current / elapsed
        try:
            columns = shutil.get_terminal_size((80, 20)).columns or 80
        except OSError:
            columns = 80
        width = max(10, min(30, columns - len(self.description) - 32))
        if self.total:
            ratio = min(1.0, max(0.0, self.current / self.total))
            filled = int(width * ratio)
            bar = "#" * filled + "-" * (width - filled)
            line = (
                f"{self.description}: {ratio * 100:5.1f}%|{bar}| "
                f"{_human_bytes(self.current)}/{_human_bytes(self.total)} "
                f"{_human_bytes(rate)}/s"
            )
        else:
            position = int(now * 4) % (width * 2)
            if position >= width:
                position = width * 2 - position - 1
            bar = "-" * max(0, position) + ">" + "-" * max(0, width - position - 1)
            line = (
                f"{self.description}: |{bar}| {_human_bytes(self.current)} "
                f"{_human_bytes(rate)}/s"
            )
        if not self.is_tty:
            if force or now - self.last_log >= 5:
                self.last_log = now
                logging.info(line)
            return
        padding = " " * max(0, self.last_length - len(line))
        sys.stdout.write("\r" + line + padding)
        sys.stdout.flush()
        self.last_length = len(line)
        self.last_draw = now

    def close(self) -> None:
        self.draw(force=True)
        if self.is_tty:
            sys.stdout.write("\n")
            sys.stdout.flush()


class _TrackedFile:
    def __init__(self, fileobj, progress: ConsoleProgress):
        self._fileobj = fileobj
        self._progress = progress

    def read(self, size: int = -1):
        data = self._fileobj.read(size)
        if data:
            self._progress.update(current=self._fileobj.tell())
        return data

    def seek(self, offset: int, whence: int = 0):
        result = self._fileobj.seek(offset, whence)
        self._progress.update(current=self._fileobj.tell())
        return result

    def tell(self):
        return self._fileobj.tell()

    def __getattr__(self, name):
        return getattr(self._fileobj, name)


def query_total_bytes(adb: AdbClient, root_mode: str, targets: list[str]) -> int | None:
    relative_targets = " ".join(shlex.quote(target.lstrip("/")) for target in targets)
    inner = f"cd / && du -sk {relative_targets}"
    try:
        result = run_root_shell(adb, root_mode, inner, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    total = 0
    for line in (result.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].isdigit():
            total += int(parts[0]) * 1024
    return total if total > 0 else None


def fetch_archive(
    adb: AdbClient,
    root_mode: str,
    targets: list[str],
    archive_path: Path,
    stderr_log_path: Path,
    resume: bool = True,
    total_bytes: int | None = None,
    stop_signal_path: Path | None = None,
) -> tuple[int, str]:
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    temp_archive = archive_path.with_name(archive_path.name + ".part")
    if resume and temp_archive.exists():
        resume_offset = temp_archive.stat().st_size
    else:
        resume_offset = 0
        temp_archive.unlink(missing_ok=True)

    offsets = [resume_offset] if resume_offset > 0 else [0]
    if resume_offset > 0:
        offsets.append(0)
    last_error = ""

    for attempt_index, skip_bytes in enumerate(offsets):
        if skip_bytes > 0:
            logging.info(
                "检测到未完成的 tar 归档，从 %s 处断点续传: %s",
                _human_bytes(skip_bytes),
                temp_archive,
            )
        elif attempt_index > 0:
            logging.warning("断点续传未成功，改为从头重新提取 tar")
            temp_archive.unlink(missing_ok=True)

        remote_command = root_shell_command(
            root_mode,
            build_tar_command(targets, skip_bytes),
        )
        logging.info("开始通过 adb exec-out tar 流式提取: %s", archive_path)
        logging.info("设备侧提取目标: %s", ", ".join(targets))
        mode = "ab" if skip_bytes > 0 else "wb"
        progress = ConsoleProgress("拉取 tar", total_bytes)
        progress.update(current=skip_bytes)
        process = None
        streamed = 0
        try:
            with temp_archive.open(mode) as stdout_file, stderr_log_path.open("wb") as stderr_file:
                process = subprocess.Popen(
                    adb.base + ["exec-out", remote_command],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=stderr_file,
                )
                assert process.stdout is not None
                while True:
                    if stop_signal_path is not None and stop_signal_path.exists():
                        raise TransferStopped(
                            "检测到 -enable_qq 请求：已启用 QQ 并停止传输，"
                            f"断点已保留: {temp_archive}"
                        )
                    chunk = process.stdout.read(1024 * 1024)
                    if not chunk:
                        break
                    if stop_signal_path is not None and stop_signal_path.exists():
                        raise TransferStopped(
                            "检测到 -enable_qq 请求：已启用 QQ 并停止传输，"
                            f"断点已保留: {temp_archive}"
                        )
                    stdout_file.write(chunk)
                    streamed += len(chunk)
                    progress.update(current=skip_bytes + streamed)
                returncode = process.wait()
        except TransferStopped:
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            progress.close()
            logging.warning(
                "检测到 -enable_qq 请求：停止传输并保留断点文件 %s；"
                "QQ 将被重新启用",
                temp_archive,
            )
            raise
        except KeyboardInterrupt:
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            progress.close()
            logging.warning(
                "提取已中断，已保留断点文件: %s（重新运行即可续传，使用 -return 可从头重来）",
                temp_archive,
            )
            raise
        except OSError:
            if process is not None and process.poll() is None:
                process.terminate()
            progress.close()
            if skip_bytes == 0:
                temp_archive.unlink(missing_ok=True)
            raise
        finally:
            if process is not None and process.stdout is not None:
                try:
                    process.stdout.close()
                except OSError:
                    pass
        if total_bytes:
            progress.update(current=max(skip_bytes + streamed, total_bytes))
        progress.close()

        size = temp_archive.stat().st_size if temp_archive.exists() else 0
        stderr_text = ""
        try:
            stderr_text = stderr_log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass

        if skip_bytes > 0 and streamed == 0:
            if returncode == 0 and size == skip_bytes:
                logging.info("断点文件已达完整大小，将直接校验并使用")
            else:
                last_error = (
                    f"断点续传未收到数据（退出码 {returncode}）: "
                    f"{stderr_text.strip()[-1500:]}"
                )
                logging.warning(last_error)
                continue

        if size == 0:
            temp_archive.unlink(missing_ok=True)
            last_error = (
                f"adb exec-out tar 未输出任何数据（退出码 {returncode}）: "
                f"{stderr_text.strip()[-1500:]}"
            )
            continue

        temp_archive.replace(archive_path)
        logging.info(
            "tar 流式提取结束: %s（%.2f MiB，退出码 %d）",
            archive_path,
            size / 1048576,
            returncode,
        )
        if returncode != 0:
            tail = stderr_text.strip()[-1500:]
            logging.warning(
                "设备侧 tar 返回非零退出码 %d；部分无法读取的条目仍保留在全量归档中，详见 %s\n%s",
                returncode,
                stderr_log_path,
                tail,
            )
        return returncode, stderr_text

    raise RuntimeError(last_error or "adb exec-out tar 未能生成归档")


def _safe_extract_path(extracted_root: Path, member_name: str) -> Path | None:
    name = member_name.replace("\\", "/")
    while name.startswith("./"):
        name = name[2:]
    if not name or name.startswith("/"):
        return None
    if len(name) >= 2 and name[1] == ":":
        return None
    parts = []
    for part in name.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return None
        parts.append(part)
    if not parts:
        return None
    target = extracted_root.joinpath(*parts)
    try:
        root_resolved = extracted_root.resolve()
        target_resolved = target.resolve()
    except OSError:
        return None
    if target_resolved != root_resolved and root_resolved not in target_resolved.parents:
        return None
    return target


def extract_archive(archive_path: Path, extracted_root: Path, resume: bool = True) -> dict:
    if not resume and extracted_root.exists():
        shutil.rmtree(extracted_root)
    extracted_root.mkdir(parents=True, exist_ok=True)

    extracted_files = 0
    extracted_bytes = 0
    resumed_files = 0
    resumed_bytes = 0
    skipped_count = 0
    skipped_by_reason: dict[str, int] = {}
    skipped_examples: list[dict[str, str]] = []
    member_count = 0

    def record_skip(name: str, reason: str) -> None:
        nonlocal skipped_count
        skipped_count += 1
        reason_key = reason
        if reason.startswith(("extract_error:", "member_error:")):
            reason_key = ":".join(reason.split(":", 2)[:2])
        skipped_by_reason[reason_key] = skipped_by_reason.get(reason_key, 0) + 1
        if len(skipped_examples) < 50:
            skipped_examples.append({"name": name, "reason": reason[:500]})

    archive_size = archive_path.stat().st_size
    progress = ConsoleProgress("解出归档", archive_size)
    try:
        with archive_path.open("rb") as raw_file:
            tracked_file = _TrackedFile(raw_file, progress)
            with tarfile.open(fileobj=tracked_file, mode="r:") as archive:
                for member in archive:
                    member_count += 1
                    target = _safe_extract_path(extracted_root, member.name)
                    if target is None:
                        record_skip(member.name, "unsafe_path")
                        continue
                    try:
                        if member.isdir():
                            target.mkdir(parents=True, exist_ok=True)
                            continue
                        if not member.isfile():
                            record_skip(member.name, "non_regular_member")
                            continue
                        target.parent.mkdir(parents=True, exist_ok=True)
                        if (
                            resume
                            and target.is_file()
                            and target.stat().st_size == member.size
                        ):
                            resumed_files += 1
                            resumed_bytes += member.size
                            continue
                        source = archive.extractfile(member)
                        if source is None:
                            record_skip(member.name, "missing_member_data")
                            continue
                        try:
                            with source, target.open("wb") as output:
                                shutil.copyfileobj(source, output, 1024 * 1024)
                        except Exception as error:
                            try:
                                target.unlink(missing_ok=True)
                            except OSError:
                                pass
                            record_skip(
                                member.name,
                                f"extract_error:{type(error).__name__}:{error}",
                            )
                            continue
                        extracted_files += 1
                        extracted_bytes += member.size
                    except Exception as error:
                        record_skip(
                            member.name,
                            f"member_error:{type(error).__name__}:{error}",
                        )
    except (tarfile.TarError, OSError, EOFError) as error:
        raise RuntimeError(
            f"解析 tar 归档失败: {error}；若上次为断点续传，可使用 -return 从头重新提取"
        ) from error
    finally:
        progress.close()

    logging.info(
        "归档解出完成: 新解出文件 %d 个（%.2f MiB），续用已存在文件 %d 个（%.2f MiB）；跳过 %d 个条目（保留在 tar 中）",
        extracted_files,
        extracted_bytes / 1048576,
        resumed_files,
        resumed_bytes / 1048576,
        skipped_count,
    )
    return {
        "root": str(extracted_root),
        "members": member_count,
        "files": extracted_files,
        "bytes": extracted_bytes,
        "resumed_files": resumed_files,
        "resumed_bytes": resumed_bytes,
        "skipped": {
            "count": skipped_count,
            "by_reason": skipped_by_reason,
            "examples": skipped_examples,
        },
    }


def _media_bases(extracted_root: Path) -> list[Path]:
    package_root = extracted_root / "data" / "data" / PACKAGE
    storage_root = extracted_root / "storage" / "emulated" / "0"
    external_root = storage_root / "Android" / "data" / PACKAGE
    bases = [
        storage_root,
        external_root,
        external_root / "files",
        package_root,
        package_root / "files",
    ]
    result = []
    for base in bases:
        if base not in result:
            result.append(base)
    return result


def discover_media_paths(extracted_root: Path) -> tuple[list[Path], list[Path]]:
    pic_paths: list[Path] = []
    voice_paths: list[Path] = []
    for base in _media_bases(extracted_root):
        mobileqq = base / "Tencent" / "MobileQQ"
        chatpic = mobileqq / "chatpic"
        if chatpic.is_dir() and chatpic not in pic_paths:
            pic_paths.append(chatpic)
        if mobileqq.is_dir():
            try:
                ptt_dirs = sorted(path for path in mobileqq.glob("*/ptt") if path.is_dir())
            except OSError:
                ptt_dirs = []
            for ptt in ptt_dirs:
                if ptt not in voice_paths:
                    voice_paths.append(ptt)
    return pic_paths, voice_paths


def getprop(adb: AdbClient, name: str) -> str | None:
    try:
        result = adb.shell(f"getprop {shlex.quote(name)}", timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = (result.stdout or "").strip()
    return value or None


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="提取 Android QQ 原始数据（需要 adb 与 root，仅使用标准库）"
    )
    parser.add_argument(
        "-o",
        "--output",
        default="android_dump",
        help="本地输出目录（默认: android_dump）",
    )
    parser.add_argument("-s", "--serial", help="指定 Android 设备序列号")
    parser.add_argument("--adb", help="指定 adb 可执行文件路径；未提供时自动查找或下载")
    parser.add_argument(
        "--no-media",
        action="store_true",
        help="不额外提取 /storage/emulated/0/Tencent/MobileQQ 下的 chatpic 与 ptt 媒体目录",
    )
    parser.add_argument(
        "-return",
        "--return",
        dest="return_restart",
        action="store_true",
        help="忽略已有断点/归档，从头重新提取（默认自动断点续传）",
    )
    parser.add_argument(
        "-disable_qq",
        "--disable-qq",
        dest="disable_qq",
        action="store_true",
        help="跳过 accept 确认，直接临时禁用 QQ 后开始提取（提示：仍无法保证数据库完整性）",
    )
    parser.add_argument(
        "-enable_qq",
        "--enable-qq",
        dest="enable_qq",
        action="store_true",
        help="立即重新启用设备上的 QQ；若检测到正在提取，会通知其停止传输并保留断点",
    )
    return parser.parse_args(argv)


def main(argv=None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
    )
    args = parse_args(argv)
    output_dir = Path(args.output).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    state_file = output_dir / ".android_extract_running.json"
    stop_signal_path = output_dir / ".enable_qq_request"

    if args.enable_qq:
        if args.disable_qq:
            raise RuntimeError("-enable_qq 与 -disable_qq 不能同时使用")
        adb_path = resolve_adb(args.adb)
        adb_version = get_adb_version(adb_path)
        logging.info("使用 adb: %s（%s）", adb_path, adb_version)
        serial = choose_device(adb_path, args.serial)
        adb = AdbClient(adb_path, serial)
        try:
            enable_qq_package(adb, None)
        except RuntimeError as direct_error:
            logging.warning("直接通过 adb shell 启用 QQ 失败，尝试 su: %s", direct_error)
            try:
                enable_qq_package(adb, "su")
            except RuntimeError as su_error:
                logging.warning("通过 su 启用 QQ 失败，尝试检测 root 模式: %s", su_error)
                root_mode = detect_root_mode(adb)
                enable_qq_package(adb, root_mode)
        if state_file.is_file():
            try:
                stop_signal_path.write_text(str(time.time()), encoding="utf-8")
                logging.warning("已重新启用 QQ，并通知正在运行的提取任务停止传输")
            except OSError as error:
                logging.warning("已重新启用 QQ，但写入停止信号失败: %s", error)
        else:
            logging.info("已重新启用 QQ；未检测到正在运行的提取任务")
        return 0

    archive_path = output_dir / ARCHIVE_NAME
    temp_archive = output_dir / (ARCHIVE_NAME + ".part")
    stderr_log_path = output_dir / "qq_android_tar.stderr.log"
    extracted_root = output_dir / "extracted"
    manifest_path = output_dir / "manifest.json"

    existing_manifest = {}
    if not args.return_restart and manifest_path.is_file():
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                existing_manifest = data
        except (OSError, ValueError):
            existing_manifest = {}

    if args.return_restart:
        logging.info("已指定 -return：忽略已有断点与归档，从头重新提取")
        archive_path.unlink(missing_ok=True)
        temp_archive.unlink(missing_ok=True)
        if extracted_root.exists():
            shutil.rmtree(extracted_root)
        existing_manifest = {}

    archive_complete = (
        not args.return_restart
        and archive_path.is_file()
        and archive_path.stat().st_size > 0
    )
    resuming_part = (
        not args.return_restart
        and not archive_complete
        and temp_archive.is_file()
        and temp_archive.stat().st_size > 0
    )

    adb = None
    serial = None
    adb_path = None
    adb_version = None
    root_mode = None
    targets = []
    device_info = {}

    if archive_complete:
        logging.info("检测到已完成的全量 tar 归档，跳过设备提取: %s", archive_path)
        old_device = existing_manifest.get("device")
        if isinstance(old_device, dict):
            device_info = old_device
            serial = device_info.get("serial")
        old_adb = existing_manifest.get("adb")
        if isinstance(old_adb, dict):
            adb_path = old_adb.get("path")
            adb_version = old_adb.get("version")
        root_mode = existing_manifest.get("root_mode")
        old_targets = existing_manifest.get("remote_targets")
        if isinstance(old_targets, list):
            targets = [str(item) for item in old_targets]
        old_archive = existing_manifest.get("archive")
        tar_returncode = (
            old_archive.get("tar_returncode", 0)
            if isinstance(old_archive, dict)
            else 0
        )
    else:
        adb_path = resolve_adb(args.adb)
        adb_version = get_adb_version(adb_path)
        logging.info("使用 adb: %s（%s）", adb_path, adb_version)
        serial = choose_device(adb_path, args.serial)
        adb = AdbClient(adb_path, serial)
        root_mode = detect_root_mode(adb)
        logging.info("设备 %s 已获得 root（模式: %s）", serial, root_mode)

        targets = discover_targets(adb, root_mode, include_media=not args.no_media)
        if resuming_part:
            logging.info(
                "检测到未完成断点文件 %s（%s），将尝试断点续传；"
                "若需从头重来请加 -return",
                temp_archive,
                _human_bytes(temp_archive.stat().st_size),
            )
        if not confirm_disable_qq(args.disable_qq):
            return 1

        stopped_by_enable_qq = False
        try:
            stop_signal_path.unlink(missing_ok=True)
            try:
                state_file.write_text(
                    json.dumps(
                        {
                            "pid": os.getpid(),
                            "serial": serial,
                            "output_dir": str(output_dir),
                            "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            except OSError as error:
                logging.warning("写入提取状态文件失败: %s", error)
            disable_qq_package(adb, root_mode)
            if stop_signal_path.exists():
                raise TransferStopped(
                    "检测到 -enable_qq 请求：已停止提取并保留断点，QQ 将被重新启用"
                )

            logging.info("正在统计设备端待提取数据大小...")
            total_bytes = query_total_bytes(adb, root_mode, targets)
            if total_bytes:
                logging.info("设备端数据大小约 %s", _human_bytes(total_bytes))
            else:
                logging.warning("无法获取设备端数据总大小，进度条将显示已传输大小和速度")
            tar_returncode, _ = fetch_archive(
                adb,
                root_mode,
                targets,
                archive_path,
                stderr_log_path,
                resume=not args.return_restart,
                total_bytes=total_bytes,
                stop_signal_path=stop_signal_path,
            )
            device_info = {
                "serial": serial,
                "model": getprop(adb, "ro.product.model"),
                "android_version": getprop(adb, "ro.build.version.release"),
            }
        except TransferStopped as error:
            logging.warning("%s", error)
            stopped_by_enable_qq = True
        finally:
            try:
                enable_qq_package(adb, root_mode)
            except Exception as error:
                logging.error(
                    "重新启用 QQ 失败: %s；请运行 python android_extract.py -enable_qq 恢复 QQ",
                    error,
                )
            for path in (state_file, stop_signal_path):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        if stopped_by_enable_qq:
            logging.info("传输已停止，未完成的归档保留在断点文件中；重新运行即可续传")
            return 0

    if not device_info:
        old_device = existing_manifest.get("device")
        device_info = old_device if isinstance(old_device, dict) else {"serial": serial}

    extracted_stats = extract_archive(
        archive_path,
        extracted_root,
        resume=not args.return_restart,
    )

    package_root = extracted_root / "data" / "data" / PACKAGE
    expected_nt_db_dir = package_root / "databases" / "nt_db"
    uid_dir = package_root / "files" / "uid"
    external_data_dir = (
        extracted_root / "storage" / "emulated" / "0" / "Android" / "data" / PACKAGE
    )
    pic_paths, voice_paths = discover_media_paths(extracted_root)

    nt_db_dir = expected_nt_db_dir if expected_nt_db_dir.is_dir() else None
    manifest = {
        "success": nt_db_dir is not None,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "platform": platform.system(),
        "device": device_info,
        "adb": {"path": adb_path, "version": adb_version},
        "root_mode": root_mode,
        "remote_targets": targets,
        "archive": {
            "path": str(archive_path),
            "size": archive_path.stat().st_size if archive_path.exists() else 0,
            "tar_returncode": tar_returncode,
            "stderr_log": str(stderr_log_path),
            "reused_complete_archive": archive_complete,
        },
        "extracted": extracted_stats,
        "nt_db_dir": str(nt_db_dir) if nt_db_dir else None,
        "expected_nt_db_dir": str(expected_nt_db_dir),
        "uid_dir": str(uid_dir) if uid_dir.is_dir() else None,
        "external_data_dir": str(external_data_dir) if external_data_dir.is_dir() else None,
        "media": {
            "pic_source_path": str(pic_paths[0]) if pic_paths else None,
            "pic_source_paths": [str(path) for path in pic_paths],
            "voice_source_paths": [str(path) for path in voice_paths],
        },
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    logging.info("已写入清单: %s", manifest_path)

    if nt_db_dir is None:
        logging.error("归档已保存，但未解出 nt_db 目录: %s", expected_nt_db_dir)
        logging.error("请检查设备是否已安装并登录 QQ，以及 root 权限是否可读取 databases/nt_db")
        return 1

    logging.info("普通目录已生成: %s", nt_db_dir)
    logging.info("全量 tar 归档: %s", archive_path)
    logging.info(
        '下一步导出示例: python auto_run_output.py -android -qq "你的QQ号" -lock_db_dir "%s" -output_dir "导出目录" -format json',
        output_dir,
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        logging.error("用户已中断提取")
        sys.exit(130)
    except Exception as error:
        logging.error("Android 数据提取失败: %s", error)
        sys.exit(1)
