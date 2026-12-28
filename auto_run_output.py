#!/usr/bin/env python3
"""
自动化导出脚本：
用法示例:
    python auto_run_output.py -qq 你的QQ号 -lock_db_dir "你的数据库文件夹路径，一般在：你的QQ数据文件夹/QQ号/nt_qq/nt_db" -output_dir "输出文件夹" -c2c(私聊过滤器，示例: -c2c "[123456,654321]" 或 -c2c 123456,654321；不传或传空表示全部；-noc2c 表示不导出私聊) -group(群聊过滤器，示例: -group "[111,222]" 或 -group 111,222；不传或传空表示全部；-nogroup 表示不导出群聊) -format 格式，支持json/txt，逗号分隔

工作流：
 1. 调用 ./qq_dump_db/qq_dump_db.exe 提取所需密钥，并由 Python 按页解密数据库
 2. 校验并定位 ./output/<qq>/ 目录中的数据库文件（例如 nt_msg.db）
 3. 调用 copy_tables_from_corrupt.py 修复数据库，生成 *_copied.db
 4. 备份原始文件为 nt_msg_original_corrupt.db，替换为 nt_msg_copied.db
 5. 根据传入参数生成并写入仓库根目录下的 config.toml
 6. 调用 python main.py ./config.toml 执行导出

Android 本地导出：
    python auto_run_output.py -android -qq 你的QQ号 -lock_db_dir "android_dump" -output_dir "导出目录" -c2c -nogroup -format json
    使用 -android 启用，并复用 -qq、-lock_db_dir、-output_dir、-c2c、-group、-noc2c、-nogroup、
    -format、-withid、-nomedia、-continue、-keeptemp 等原有参数；只读取本地数据库目录，不调用 adb。
    -lock_db_dir 可传任意上级目录（如 android_dump 或备份根目录），程序会递归查找
    databases/nt_db/nt_qq_<hash>/nt_msg.db 和 files/uid/<QQ号>###<QUID>，并按 -qq 选择账号。
    QUID 自动从 files/uid 或 gpro 文件名识别，按安卓 QQ 包装头推导密钥、逐页解密并回放 -wal。

    Android 手动参数（适用于非 android_extract.py 标准提取的数据库，可直接附带密钥/口令）：
      -android_uid QUID               手动指定 QUID
      -android_token TOKEN            手动指定 8 字节 token（8 个 ASCII 字符或 16 位十六进制）
      -android_key KEY                原始 AES 密钥（64 位十六进制）或 SQLCipher 口令；可重复
                                      也支持 "数据库名=密钥" 形式
      -android_passphrase PASSWORD    所有数据库使用指定 SQLCipher 口令（PBKDF2-HMAC-SHA512）
      -android_key_map keys.json      密钥映射 JSON 文件（数据库名/库名/salt -> 原始密钥或口令）

    iOS 本地导出（iOS QQ 同为 NTQQ，库格式与密钥推导同 Android）：
        python auto_run_output.py -ios -qq 你的QQ号 -lock_db_dir "AppDomain-com.tencent.mqq" -output_dir "导出目录" -format json
        -lock_db_dir 可传任意上级目录（AppDomain-com.tencent.mqq、备份根目录等），程序会递归查找
        Documents\\QQNT\\DB\\nt_db\\nt_qq_<hash>\\nt_msg.db 和 Documents\\<QQ号>\\accountInfo.data，
        并根据 -qq 选择账号；未传 -ios 时若目录呈 iOS 结构也会自动识别。
        QUID 从 Documents\\<QQ号>\\accountInfo.data、contents\\<QQ号>\\OLSSimpleInfo\\currentInfo、
        Library\\Preferences\\com.tencent.mqq.plist 解析，也可用 -android_uid 手动指定。
        图片缓存可用 --ios-pic-source 指定额外目录（可多次）。
"""
import argparse
import ast
import csv
import ctypes
import hashlib
import json
import os
import re
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from contextlib import contextmanager, nullcontext
from pathlib import Path
import shutil
import logging
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from tqdm import tqdm

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

QQ_DUMP_KEY_TIMEOUT_SECONDS = 30
DATABASE_HEADER_SIZE = 1024
DATABASE_PAGE_SIZE = 4096
ANDROID_DB_MAGIC = b'QQ_NT DB'
ANDROID_DB_MAGIC_OFFSET = 32
ANDROID_TOKEN_OFFSET = 46
ANDROID_TOKEN_SIZE = 8
ANDROID_WAL_HEADER_SIZE = 32
ANDROID_WAL_FRAME_HEADER_SIZE = 24
ANDROID_GPRO_PREFIXES = ('gpro_v1-6_', 'en_gpro_v1-6_')
QUID_PATTERN = re.compile(r'u_[A-Za-z0-9_-]{22}')
QUID_FULL_PATTERN = re.compile(r'u_[A-Za-z0-9_-]{22}\Z')
IOS_DB_SUBPATHS = (
    ('Documents', 'QQNT', 'DB', 'nt_db'),
    ('QQNT', 'DB', 'nt_db'),
    ('DB', 'nt_db'),
    ('nt_db',),
)


@dataclass(frozen=True)
class DecryptResult:
    success: bool
    database: str
    stage: str = ''
    message: str = ''
    pages_processed: int = 0
    total_pages: int = 0


def escape_toml_path(p: Path) -> str:
    # 将 Windows 路径写入 toml 时用双反斜线以保持与现有示例一致
    s = str(p)
    return s.replace('\\', '\\\\')


def run_cmd(cmd, cwd=None, check=True):
    logging.info('运行命令: %s', ' '.join(map(str, cmd)))
    return subprocess.run(cmd, cwd=cwd, check=check)


@contextmanager
def qq_dump_compatible_db_dir(source_db_dir, workspace_dir):
    source_db_dir = source_db_dir.resolve()
    if str(source_db_dir).isascii():
        yield source_db_dir
        return

    temp_dir = None
    temp_roots = [workspace_dir, Path(tempfile.gettempdir())]
    system_root = os.environ.get('SystemRoot')
    if system_root:
        temp_roots.append(Path(system_root) / 'Temp')

    for temp_root in temp_roots:
        if not temp_root.is_dir() or not str(temp_root.resolve()).isascii():
            continue
        try:
            temp_dir = Path(tempfile.mkdtemp(prefix='_qqdb_', dir=temp_root))
            break
        except OSError:
            continue

    if temp_dir is None:
        raise RuntimeError('无法创建 ASCII 临时目录，不能为 qq_dump_db.exe 生成中文数据库路径的兼容入口')

    junction = temp_dir / 'source'
    powershell = shutil.which('powershell.exe')
    if not powershell and system_root:
        system_powershell = Path(system_root) / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
        if system_powershell.is_file():
            powershell = str(system_powershell)
    if not powershell:
        temp_dir.rmdir()
        raise RuntimeError('找不到 Windows PowerShell，无法为 qq_dump_db.exe 创建中文路径兼容入口')

    escaped_junction = str(junction).replace("'", "''")
    escaped_source = str(source_db_dir).replace("'", "''")
    command = (
        "$ErrorActionPreference = 'Stop'; "
        f"New-Item -ItemType Junction -Path '{escaped_junction}' "
        f"-Target '{escaped_source}' | Out-Null"
    )
    try:
        result = subprocess.run(
            [powershell, '-NoProfile', '-NonInteractive', '-Command', command],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            check=False,
        )
        if result.returncode:
            detail = result.stderr.strip() or result.stdout.strip()
            raise RuntimeError(f'创建中文数据库路径兼容入口失败: {detail}')
        if not junction.is_dir():
            raise RuntimeError(f'PowerShell 未创建数据库路径兼容入口: {junction}')
        logging.info('数据库路径包含非 ASCII 字符，使用临时 ASCII 联接路径: %s', junction)
        yield junction
    finally:
        if os.path.lexists(junction):
            junction.rmdir()
        temp_dir.rmdir()


def find_nt_msg_files(output_dir: Path):
    return list(output_dir.rglob('nt_msg.db'))


def key_map_has_required_databases(key_map_path, source_db_dir, required_names):
    try:
        key_map = json.loads(key_map_path.read_text(encoding='utf-8')).get('key_map', {})
    except (OSError, ValueError):
        return False

    found_names = set()
    keyed_names = set()
    for source_path in source_db_dir.rglob('*.db'):
        if source_path.name not in required_names:
            continue
        found_names.add(source_path.name)
        try:
            with source_path.open('rb') as source:
                source.seek(1024)
                salt = source.read(16).hex()
        except OSError:
            continue
        if salt in key_map:
            keyed_names.add(source_path.name)

    return 'nt_msg.db' in keyed_names and found_names.issubset(keyed_names)


def is_process_running(pid):
    synchronize = 0x00100000
    wait_timeout = 0x00000102
    handle = ctypes.windll.kernel32.OpenProcess(synchronize, False, pid)
    if not handle:
        return False
    try:
        return ctypes.windll.kernel32.WaitForSingleObject(handle, 0) == wait_timeout
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def is_plain_database(path):
    try:
        with path.open('rb') as database:
            return database.read(16) == b'SQLite format 3\x00'
    except OSError:
        return False


def validate_decrypted_database(path):
    connection = None
    try:
        connection = sqlite3.connect(str(path))
        has_tables = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1"
        ).fetchone() is not None
    except sqlite3.Error as error:
        return str(error)
    finally:
        if connection is not None:
            connection.close()

    if not has_tables:
        return 'SQLite 校验未发现任何数据表'
    return ''


def is_valid_plain_database(path):
    return is_plain_database(path) and not validate_decrypted_database(path)


def decrypt_database(source_path, output_path, key, progress, resume=False):
    temp_path = output_path.with_suffix(output_path.suffix + '.tmp')
    try:
        source_size = source_path.stat().st_size
    except OSError as error:
        return DecryptResult(
            False, source_path.name, '读取源数据库', str(error)
        )

    minimum_size = DATABASE_HEADER_SIZE + DATABASE_PAGE_SIZE
    if source_size < minimum_size:
        return DecryptResult(
            False,
            source_path.name,
            '检查输入数据库',
            f'文件过小：至少需要 {minimum_size} 字节，实际为 {source_size} 字节',
        )
    encrypted_size = source_size - DATABASE_HEADER_SIZE
    if encrypted_size % DATABASE_PAGE_SIZE:
        return DecryptResult(
            False,
            source_path.name,
            '检查输入数据库',
            f'加密数据长度 {encrypted_size} 不是 {DATABASE_PAGE_SIZE} 字节页的整数倍，文件可能不完整',
        )
    page_count = encrypted_size // DATABASE_PAGE_SIZE
    if len(key) != 32:
        return DecryptResult(
            False,
            source_path.name,
            '检查数据库密钥',
            f'密钥长度错误：需要 32 字节，实际为 {len(key)} 字节',
            total_pages=page_count,
        )

    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        return DecryptResult(
            False,
            source_path.name,
            '创建输出目录',
            str(error),
            total_pages=page_count,
        )

    completed_pages = 0
    try:
        if resume and temp_path.exists():
            temp_size = temp_path.stat().st_size
            completed_pages = min(temp_size // DATABASE_PAGE_SIZE, page_count)
            if completed_pages and not is_plain_database(temp_path):
                completed_pages = 0
    except OSError as error:
        return DecryptResult(
            False,
            source_path.name,
            '检查续跑文件',
            str(error),
            total_pages=page_count,
        )

    stage = '打开数据库文件'
    page_number = completed_pages + 1
    try:
        mode = 'r+b' if resume and temp_path.exists() else 'w+b'
        with source_path.open('rb') as source, temp_path.open(mode) as output:
            output.truncate(completed_pages * DATABASE_PAGE_SIZE)
            output.seek(completed_pages * DATABASE_PAGE_SIZE)
            source.seek(
                DATABASE_HEADER_SIZE + completed_pages * DATABASE_PAGE_SIZE
            )
            progress.update(completed_pages * DATABASE_PAGE_SIZE)
            for page_number in range(completed_pages + 1, page_count + 1):
                stage = f'读取第 {page_number}/{page_count} 页'
                page = source.read(DATABASE_PAGE_SIZE)
                if len(page) != DATABASE_PAGE_SIZE:
                    raise OSError('未能读取完整数据库页')

                stage = f'解密第 {page_number}/{page_count} 页'
                skip = 16 if page_number == 1 else 0
                data = page[skip:]
                encrypted = data[:-48]
                iv = data[-48:-32]
                decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
                decrypted = decryptor.update(encrypted) + decryptor.finalize()

                if page_number == 1:
                    plain_page = bytearray(DATABASE_PAGE_SIZE)
                    plain_page[:16] = b'SQLite format 3\x00'
                    plain_page[16:16 + len(decrypted)] = decrypted
                    plain_page[16:18] = DATABASE_PAGE_SIZE.to_bytes(2, 'big')
                else:
                    plain_page = decrypted + bytes(
                        DATABASE_PAGE_SIZE - len(decrypted)
                    )

                stage = f'写入第 {page_number}/{page_count} 页'
                if output.write(plain_page) != DATABASE_PAGE_SIZE:
                    raise OSError('未能完整写入解密页')
                progress.update(DATABASE_PAGE_SIZE)
        stage = '刷新临时数据库'
        with temp_path.open('rb+') as output:
            output.flush()
            os.fsync(output.fileno())

        stage = '校验解密后的 SQLite 数据库'
        validation_error = validate_decrypted_database(temp_path)
        if validation_error:
            raise sqlite3.DatabaseError(validation_error)

        stage = '替换解密数据库'
        temp_path.replace(output_path)
        return DecryptResult(
            True,
            source_path.name,
            pages_processed=page_count,
            total_pages=page_count,
        )
    except (OSError, ValueError, sqlite3.Error) as error:
        message = str(error)
        try:
            temp_path.unlink(missing_ok=True)
        except OSError as cleanup_error:
            message += f'；清理临时文件失败: {cleanup_error}'
        return DecryptResult(
            False,
            source_path.name,
            stage,
            message,
            pages_processed=max(completed_pages, page_number - 1),
            total_pages=page_count,
        )


def required_database_names(export_c2c, export_group):
    required = {'nt_msg.db'}
    if export_c2c:
        required.add('profile_info.db')
    if export_group:
        required.add('group_info.db')
    return required


def decrypt_databases(
    key_map_path,
    source_db_dir,
    dump_output_dir,
    export_c2c=True,
    export_group=True,
    resume=False,
):
    key_map = json.loads(key_map_path.read_text(encoding='utf-8')).get('key_map', {})
    required_names = required_database_names(export_c2c, export_group)
    jobs = []
    failures = []
    for source_path in source_db_dir.rglob('*.db'):
        if source_path.name not in required_names:
            continue
        try:
            with source_path.open('rb') as source:
                source.seek(DATABASE_HEADER_SIZE)
                salt_bytes = source.read(16)
        except OSError as error:
            failures.append(DecryptResult(
                False, source_path.name, '读取数据库盐值', str(error)
            ))
            continue
        if len(salt_bytes) != 16:
            failures.append(DecryptResult(
                False,
                source_path.name,
                '读取数据库盐值',
                '数据库头部不完整，无法读取 16 字节 salt',
            ))
            continue

        salt = salt_bytes.hex()
        if salt not in key_map:
            failures.append(DecryptResult(
                False,
                source_path.name,
                '匹配数据库密钥',
                '当前 key_map 中没有与该数据库 salt 匹配的密钥',
            ))
            continue

        try:
            key = bytes.fromhex(key_map[salt])
        except (TypeError, ValueError) as error:
            failures.append(DecryptResult(
                False, source_path.name, '解析数据库密钥', str(error)
            ))
            continue

        try:
            source_size = source_path.stat().st_size
        except OSError as error:
            failures.append(DecryptResult(
                False, source_path.name, '读取源数据库信息', str(error)
            ))
            continue
        page_bytes = max(
            0,
            (source_size - DATABASE_HEADER_SIZE)
            // DATABASE_PAGE_SIZE * DATABASE_PAGE_SIZE,
        )
        jobs.append((source_path, key, page_bytes))

    total_bytes = sum(page_bytes for _, _, page_bytes in jobs)
    succeeded = 0
    if not jobs and not failures:
        failures.append(DecryptResult(
            False,
            'nt_msg.db',
            '查找待解密数据库',
            '没有找到与当前筛选条件匹配且可解密的数据库文件',
        ))

    logging.info('找到 %d 个待解密数据库，总计 %.2f MiB', len(jobs), total_bytes / 1048576)
    initial_description = (
        f'解密数据库 {jobs[0][0].name}' if jobs else '解密数据库'
    )
    with tqdm(
        total=total_bytes,
        desc=initial_description,
        unit='B',
        unit_scale=True,
        unit_divisor=1024,
        leave=True,
        delay=0.5,
    ) as progress:
        for source_path, key, page_bytes in jobs:
            progress.set_description(
                f'解密数据库 {source_path.name}',
                refresh=False,
            )
            output_path = dump_output_dir / source_path.name
            position_before = progress.n
            output_error = (
                validate_decrypted_database(output_path)
                if resume and is_plain_database(output_path)
                else '数据库尚未解密'
            )
            if resume and is_plain_database(output_path) and not output_error:
                logging.info('复用已校验的解密数据库: %s', output_path.name)
                progress.update(page_bytes)
                succeeded += 1
            else:
                if resume and is_plain_database(output_path):
                    logging.warning(
                        '续跑数据库校验失败，将重新解密 %s: %s',
                        output_path.name,
                        output_error,
                    )
                page_count = page_bytes // DATABASE_PAGE_SIZE
                logging.info(
                    '开始解密 %s（%d 页）',
                    source_path.name,
                    page_count,
                )
                result = decrypt_database(
                    source_path, output_path, key, progress, resume
                )
                if result.success:
                    succeeded += 1
                    logging.info(
                        '解密并校验完成: %s（%d 页）',
                        source_path.name,
                        result.pages_processed,
                    )
                else:
                    failures.append(result)
                    logging.error(
                        '解密失败: %s；阶段=%s；已完成=%d/%d 页；原因=%s',
                        result.database,
                        result.stage,
                        result.pages_processed,
                        result.total_pages,
                        result.message,
                    )
            missing_bytes = page_bytes - (progress.n - position_before)
            if missing_bytes > 0:
                progress.update(missing_bytes)
    return succeeded, len(jobs), failures


def _decrypt_android_page(page, page_number, key):
    if len(page) != DATABASE_PAGE_SIZE:
        raise ValueError(
            f'{page_number} 号页长度错误：需要 {DATABASE_PAGE_SIZE} 字节，实际 {len(page)} 字节'
        )
    skip = 16 if page_number == 1 else 0
    data = page[skip:]
    if len(data) < 48:
        raise ValueError(f'{page_number} 号页缺少 IV/保留区')
    encrypted = data[:-48]
    iv = data[-48:-32]
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    decrypted = decryptor.update(encrypted) + decryptor.finalize()
    if page_number == 1:
        plain_page = bytearray(DATABASE_PAGE_SIZE)
        plain_page[:16] = b'SQLite format 3\x00'
        plain_page[16:16 + len(decrypted)] = decrypted
        plain_page[16:18] = DATABASE_PAGE_SIZE.to_bytes(2, 'big')
        return bytes(plain_page)
    return decrypted + bytes(DATABASE_PAGE_SIZE - len(decrypted))


def _read_android_body_salt(source_path):
    with source_path.open('rb') as source:
        source.seek(DATABASE_HEADER_SIZE)
        salt = source.read(16)
    if len(salt) != 16:
        raise ValueError('数据库正文不完整，无法读取 16 字节 salt')
    return salt


def derive_android_key_from_passphrase(source_path, passphrase):
    salt = _read_android_body_salt(source_path)
    return hashlib.pbkdf2_hmac(
        'sha512',
        passphrase.encode('utf-8'),
        salt,
        4000,
        dklen=32,
    )


def derive_android_database_key(source_path, quid, token_override=None):
    with source_path.open('rb') as source:
        header = source.read(ANDROID_TOKEN_OFFSET + ANDROID_TOKEN_SIZE)
        if token_override is None:
            if len(header) < ANDROID_TOKEN_OFFSET + ANDROID_TOKEN_SIZE:
                raise ValueError('数据库头部不完整，无法读取安卓 QQ 包装头')
            if header[ANDROID_DB_MAGIC_OFFSET:ANDROID_DB_MAGIC_OFFSET + len(ANDROID_DB_MAGIC)] != ANDROID_DB_MAGIC:
                actual = header[ANDROID_DB_MAGIC_OFFSET:ANDROID_DB_MAGIC_OFFSET + len(ANDROID_DB_MAGIC)]
                raise ValueError(f'包装头 32..40 字节不是 QQ_NT DB（实际: {actual!r}）')
            token = header[ANDROID_TOKEN_OFFSET:ANDROID_TOKEN_OFFSET + ANDROID_TOKEN_SIZE]
        else:
            token = token_override
    uid_hash = hashlib.md5(quid.encode('utf-8')).hexdigest()
    passphrase = hashlib.md5(uid_hash.encode('ascii') + token).hexdigest()
    return derive_android_key_from_passphrase(source_path, passphrase)


def parse_android_token(value):
    text = str(value).strip()
    if text.lower().startswith('0x'):
        text = text[2:]
    if len(text) == 16 and re.fullmatch(r'[0-9a-fA-F]{16}', text):
        return bytes.fromhex(text)
    raw = text.encode('utf-8')
    if len(raw) != 8:
        raise ValueError('token 必须为 8 个 ASCII 字符或 16 位十六进制字符串')
    return raw


def _parse_android_key_value(value):
    text = str(value).strip()
    if not text:
        raise ValueError('密钥/口令不能为空')
    if text.lower().startswith('raw:'):
        raw_hex = text[4:].strip()
        if raw_hex.lower().startswith('0x'):
            raw_hex = raw_hex[2:]
        raw_hex = re.sub(r'\s+', '', raw_hex)
        if len(raw_hex) != 64 or not re.fullmatch(r'[0-9a-fA-F]{64}', raw_hex):
            raise ValueError('raw: 后的原始 AES 密钥必须是 64 位十六进制（32 字节）')
        return bytes.fromhex(raw_hex), None
    if text.lower().startswith('pass:'):
        return None, text[5:]
    compact = re.sub(r'\s+', '', text)
    if compact.lower().startswith('0x'):
        compact = compact[2:]
    if len(compact) == 64 and re.fullmatch(r'[0-9a-fA-F]{64}', compact):
        return bytes.fromhex(compact), None
    return None, text


def load_android_key_map(paths):
    result = {}
    if not paths:
        return result
    if isinstance(paths, (str, os.PathLike)):
        paths = [paths]
    for raw_path in paths:
        path = Path(raw_path).expanduser()
        if not path.is_file():
            raise ValueError(f'找不到 Android 密钥映射文件: {path}')
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError) as error:
            raise ValueError(f'读取 Android 密钥映射失败 {path}: {error}') from error
        if isinstance(data, dict) and isinstance(data.get('key_map'), dict):
            data = data['key_map']
        if not isinstance(data, dict):
            raise ValueError(f'Android 密钥映射必须是 JSON 对象: {path}')
        for key, value in data.items():
            if not isinstance(value, str):
                raise ValueError(f'Android 密钥映射值必须是字符串: {path} -> {key}')
            result[str(key).strip()] = value.strip()
    return result


def _lookup_android_key_map(key_map, source_path, salt_bytes):
    if not key_map:
        return None
    salt_hex = salt_bytes.hex() if salt_bytes else ''
    candidates = [source_path.name, source_path.stem]
    if salt_hex:
        candidates.extend([salt_hex, salt_hex.upper()])
    for candidate in candidates:
        if candidate in key_map:
            return key_map[candidate]
    lowered = {str(key).lower(): value for key, value in key_map.items()}
    for candidate in [source_path.name.lower(), source_path.stem.lower()] + (
        [salt_hex.lower()] if salt_hex else []
    ):
        if candidate in lowered:
            return lowered[candidate]
    return None


def _android_page1_is_valid(source_path, key):
    try:
        with source_path.open('rb') as source:
            source.seek(DATABASE_HEADER_SIZE)
            page = source.read(DATABASE_PAGE_SIZE)
        if len(page) != DATABASE_PAGE_SIZE:
            return False
        data = page[16:]
        if len(data) < 48:
            return False
        decryptor = Cipher(algorithms.AES(key), modes.CBC(data[-48:-32])).decryptor()
        decrypted = decryptor.update(data[:-48]) + decryptor.finalize()
        if len(decrypted) < 8:
            return False
        if decrypted[0:2] != DATABASE_PAGE_SIZE.to_bytes(2, 'big'):
            return False
        if decrypted[2] not in (1, 2) or decrypted[3] not in (1, 2):
            return False
        return decrypted[5:8] == b'\x40\x20\x20'
    except Exception:
        return False


def find_android_uid_dir(nt_db_dir):
    for ancestor in [nt_db_dir, *nt_db_dir.parents]:
        candidate = ancestor / 'files' / 'uid'
        if candidate.is_dir():
            return candidate
    return None


def find_android_quid_candidates(nt_db_dir, qq_hint=None):
    uid_dir = find_android_uid_dir(nt_db_dir)
    uid_entries = []
    if uid_dir is not None:
        try:
            for entry in sorted(uid_dir.iterdir()):
                if '###' not in entry.name:
                    continue
                qq_part, quid = entry.name.split('###', 1)
                qq_part = qq_part.strip()
                quid = quid.strip()
                if quid:
                    uid_entries.append((qq_part, quid))
        except OSError as error:
            logging.warning('读取 files/uid 目录失败: %s', error)

    if qq_hint is not None:
        hint = str(qq_hint)
        ordered_entries = [entry for entry in uid_entries if entry[0] == hint]
        ordered_entries.extend(entry for entry in uid_entries if entry[0] != hint)
    else:
        ordered_entries = list(uid_entries)

    candidates = []
    derived_qq = None
    for qq_part, quid in ordered_entries:
        if derived_qq is None and qq_part:
            derived_qq = qq_part
        if quid not in candidates:
            candidates.append(quid)

    if nt_db_dir.is_dir():
        try:
            db_files = sorted(nt_db_dir.glob('*.db'))
        except OSError:
            db_files = []
        for path in db_files:
            match = re.match(r'^(?:en_)?gpro_v1-6_(.+?)\.db$', path.name)
            if not match:
                continue
            quid = match.group(1)
            if not QUID_FULL_PATTERN.fullmatch(quid):
                # iOS 的 gpro 文件名是 gpro_v1-6_<QQ号>.db，不是 QUID
                continue
            if quid not in candidates:
                candidates.append(quid)
    return candidates, derived_qq


ANDROID_DB_ROOT_CANDIDATES = (
    '',
    'extracted',
    'extracted/data/data/com.tencent.mobileqq/databases/nt_db',
    'data/data/com.tencent.mobileqq/databases/nt_db',
    'databases/nt_db',
    'nt_db',
    'com.tencent.mobileqq/databases/nt_db',
    'internal/com.tencent.mobileqq/databases/nt_db',
    'export/nt_db_enc/nt_db',
)


def _select_android_account_dir(nt_db_candidate, qq=None, manual_uid=None):
    if not nt_db_candidate.is_dir():
        return None
    if (nt_db_candidate / 'nt_msg.db').is_file():
        return nt_db_candidate

    account_dirs = []
    try:
        for child in sorted(nt_db_candidate.iterdir()):
            if (
                child.is_dir()
                and child.name.startswith('nt_qq_')
                and (child / 'nt_msg.db').is_file()
            ):
                account_dirs.append(child)
    except OSError:
        return None
    if not account_dirs:
        return None
    if len(account_dirs) == 1:
        return account_dirs[0]

    target_uids = set()
    if manual_uid:
        target_uids.add(str(manual_uid).strip())

    uid_dir = find_android_uid_dir(nt_db_candidate)
    if uid_dir is not None:
        try:
            for entry in uid_dir.iterdir():
                if '###' not in entry.name:
                    continue
                qq_part, quid = entry.name.split('###', 1)
                qq_part = qq_part.strip()
                quid = quid.strip()
                if not quid:
                    continue
                if qq is None or not str(qq_part) or str(qq_part) == str(qq):
                    target_uids.add(quid)
        except OSError as error:
            logging.warning('读取 files/uid 目录失败: %s', error)

    if not target_uids:
        return None

    matches = []
    for account_dir in account_dirs:
        account_uids = set()
        try:
            for gpro in account_dir.glob('gpro_v1-6_*.db'):
                match = re.match(r'^(?:en_)?gpro_v1-6_(.+?)\.db$', gpro.name)
                if match:
                    account_uids.add(match.group(1))
        except OSError:
            pass
        if account_uids & target_uids:
            matches.append(account_dir)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        logging.warning(
            '多个安卓账号目录都匹配当前 QUID，使用第一个: %s',
            matches[0],
        )
        return matches[0]
    return None


def resolve_android_database_dir(base_dir, qq=None, manual_uid=None):
    seen = set()
    for relative in ANDROID_DB_ROOT_CANDIDATES:
        candidate = base_dir if not relative else base_dir.joinpath(*relative.split('/'))
        candidate_key = str(candidate)
        if candidate_key in seen:
            continue
        seen.add(candidate_key)
        resolved = _select_android_account_dir(candidate, qq, manual_uid)
        if resolved is not None:
            return resolved
    return None


def _select_android_quid(nt_db_dir, candidates):
    if not candidates:
        return ''
    probe_names = ('nt_msg.db', 'profile_info.db', 'group_info.db')
    probe_path = None
    for name in probe_names:
        candidate = nt_db_dir / name
        if candidate.is_file():
            probe_path = candidate
            break
    if probe_path is not None:
        for quid in candidates:
            try:
                key = derive_android_database_key(probe_path, quid)
            except Exception:
                continue
            if _android_page1_is_valid(probe_path, key):
                return quid
    return candidates[0]


def replay_android_wal(db_path, wal_path, key):
    frame_size = ANDROID_WAL_FRAME_HEADER_SIZE + DATABASE_PAGE_SIZE
    with wal_path.open('rb') as wal:
        wal_header = wal.read(ANDROID_WAL_HEADER_SIZE)
        if len(wal_header) < ANDROID_WAL_HEADER_SIZE:
            return 0, None
        wal_salt = wal_header[16:24]
        wal.seek(0, os.SEEK_END)
        wal_size = wal.tell()
        frame_count = max(0, (wal_size - ANDROID_WAL_HEADER_SIZE) // frame_size)
        if frame_count == 0:
            return 0, None

        last_commit_index = -1
        last_dbsize = 0
        wal.seek(ANDROID_WAL_HEADER_SIZE)
        for index in range(frame_count):
            frame_header = wal.read(ANDROID_WAL_FRAME_HEADER_SIZE)
            if len(frame_header) < ANDROID_WAL_FRAME_HEADER_SIZE:
                break
            _, dbsize = struct.unpack('>II', frame_header[:8])
            frame_salt = frame_header[8:16]
            if frame_salt == wal_salt and dbsize != 0:
                last_commit_index = index
                last_dbsize = dbsize
            wal.seek(DATABASE_PAGE_SIZE, os.SEEK_CUR)

        if last_commit_index < 0 or last_dbsize <= 0:
            return 0, None

        applied_frames = 0
        final_dbsize = last_dbsize
        wal.seek(ANDROID_WAL_HEADER_SIZE)
        with db_path.open('r+b') as database:
            for index in range(last_commit_index + 1):
                frame_header = wal.read(ANDROID_WAL_FRAME_HEADER_SIZE)
                page = wal.read(DATABASE_PAGE_SIZE)
                if (
                    len(frame_header) < ANDROID_WAL_FRAME_HEADER_SIZE
                    or len(page) != DATABASE_PAGE_SIZE
                ):
                    break
                page_number, dbsize = struct.unpack('>II', frame_header[:8])
                frame_salt = frame_header[8:16]
                if frame_salt != wal_salt or page_number == 0:
                    continue
                plain_page = _decrypt_android_page(page, page_number, key)
                database.seek((page_number - 1) * DATABASE_PAGE_SIZE)
                database.write(plain_page)
                applied_frames += 1
                if dbsize:
                    final_dbsize = dbsize
            database.flush()
            database.truncate(final_dbsize * DATABASE_PAGE_SIZE)
            database.seek(28)
            database.write(struct.pack('>I', final_dbsize))
            database.flush()
            os.fsync(database.fileno())
        return applied_frames, final_dbsize


def decrypt_android_databases(
    source_db_dir,
    dump_output_dir,
    quid_candidates,
    export_c2c=True,
    export_group=True,
    resume=False,
    manual_token=None,
    manual_raw_key=None,
    manual_passphrase=None,
    key_map=None,
):
    required_names = required_database_names(export_c2c, export_group)
    failures = []
    key_map = key_map or {}
    selected_quid = _select_android_quid(source_db_dir, quid_candidates)
    has_manual_key = (
        manual_raw_key is not None
        or manual_passphrase is not None
        or bool(key_map)
    )
    if not selected_quid and not has_manual_key:
        failures.append(DecryptResult(
            False,
            'nt_msg.db',
            '查找 QUID',
            '未找到 QUID（Android: files/uid 或 gpro_v1-6_u_<QUID>.db；'
            'iOS: accountInfo.data / currentInfo / plist；也可使用 -android_uid 手动指定），'
            '且未提供 -android_key / -android_passphrase / -android_key_map',
        ))
        logging.error('找不到 QUID，且没有手动密钥参数，无法推导数据库密钥')
        return 0, 0, failures, selected_quid

    gpro_count = 0
    try:
        for db_path in source_db_dir.glob('*.db'):
            if db_path.name.startswith(ANDROID_GPRO_PREFIXES):
                gpro_count += 1
    except OSError:
        gpro_count = 0
    if gpro_count:
        logging.info('跳过 %d 个安卓 gpro 数据库（Guild DB 头，不是 QQ_NT DB）', gpro_count)

    jobs = []
    for name in sorted(required_names):
        source_path = source_db_dir / name
        if not source_path.is_file():
            failures.append(DecryptResult(
                False,
                name,
                '查找安卓数据库',
                f'未找到数据库文件: {source_path}',
            ))
            continue
        if name.startswith(ANDROID_GPRO_PREFIXES):
            logging.info('跳过安卓 gpro 数据库: %s', name)
            continue
        try:
            with source_path.open('rb') as source:
                header = source.read(54)
            source_size = source_path.stat().st_size
        except OSError as error:
            failures.append(DecryptResult(
                False, name, '读取安卓数据库', str(error)
            ))
            continue
        if len(header) >= 16 and header[:16] == b'SQLite format 3\x00':
            jobs.append((source_path, None, source_size, True))
            continue

        salt_bytes = b''
        try:
            salt_bytes = _read_android_body_salt(source_path)
        except (OSError, ValueError):
            pass
        map_value = _lookup_android_key_map(key_map, source_path, salt_bytes)
        raw_key = None
        passphrase = None
        key_origin = ''
        if map_value is not None:
            try:
                raw_key, passphrase = _parse_android_key_value(map_value)
            except ValueError as error:
                failures.append(DecryptResult(
                    False, name, '解析安卓手动密钥', str(error)
                ))
                continue
            key_origin = '-android_key_map'
        elif manual_raw_key is not None:
            raw_key = manual_raw_key
            key_origin = '-android_key'
        elif manual_passphrase is not None:
            passphrase = manual_passphrase
            key_origin = '-android_key / -android_passphrase'

        if raw_key is None and passphrase is None:
            token = manual_token
            if token is None:
                if len(header) < ANDROID_TOKEN_OFFSET + ANDROID_TOKEN_SIZE:
                    failures.append(DecryptResult(
                        False,
                        name,
                        '检查安卓数据库头',
                        '数据库缺少完整的 1024 字节包装头',
                    ))
                    continue
                magic = header[
                    ANDROID_DB_MAGIC_OFFSET:ANDROID_DB_MAGIC_OFFSET + len(ANDROID_DB_MAGIC)
                ]
                if magic != ANDROID_DB_MAGIC:
                    failures.append(DecryptResult(
                        False,
                        name,
                        '检查安卓数据库头',
                        f'包装头 32..40 字节不是 QQ_NT DB（实际: {magic!r}）',
                    ))
                    continue
                token = header[
                    ANDROID_TOKEN_OFFSET:ANDROID_TOKEN_OFFSET + ANDROID_TOKEN_SIZE
                ]
            if not selected_quid:
                failures.append(DecryptResult(
                    False,
                    name,
                    '查找安卓 QUID',
                    '未提供 QUID（可用 -android_uid 手动指定）',
                ))
                continue
            try:
                key = derive_android_database_key(
                    source_path,
                    selected_quid,
                    token_override=token,
                )
            except (OSError, ValueError) as error:
                failures.append(DecryptResult(
                    False, name, '推导安卓数据库密钥', str(error)
                ))
                continue
            key_origin = 'QUID+token'
        elif raw_key is not None:
            key = raw_key
        else:
            try:
                key = derive_android_key_from_passphrase(source_path, passphrase)
            except (OSError, ValueError) as error:
                failures.append(DecryptResult(
                    False, name, '推导安卓数据库密钥', str(error)
                ))
                continue
        if key_origin:
            logging.info('安卓数据库 %s 密钥来源: %s', name, key_origin)
        page_bytes = max(
            0,
            (source_size - DATABASE_HEADER_SIZE)
            // DATABASE_PAGE_SIZE * DATABASE_PAGE_SIZE,
        )
        jobs.append((source_path, key, page_bytes, False))

    if not jobs and not failures:
        failures.append(DecryptResult(
            False,
            'nt_msg.db',
            '查找安卓数据库',
            '没有找到可解密的安卓 QQ 数据库文件',
        ))

    logging.info(
        '找到 %d 个安卓待解密数据库，使用 QUID 候选数 %d',
        len(jobs),
        len(quid_candidates),
    )
    total_bytes = sum(page_bytes for _, _, page_bytes, _ in jobs)
    succeeded = 0
    dump_output_dir.mkdir(parents=True, exist_ok=True)
    initial_description = (
        f'解密数据库 {jobs[0][0].name}' if jobs else '解密数据库'
    )
    with tqdm(
        total=total_bytes,
        desc=initial_description,
        unit='B',
        unit_scale=True,
        unit_divisor=1024,
        leave=True,
        delay=0.5,
    ) as progress:
        for source_path, key, page_bytes, is_plain in jobs:
            progress.set_description(
                f'解密数据库 {source_path.name}',
                refresh=False,
            )
            output_path = dump_output_dir / source_path.name
            position_before = progress.n
            if is_plain:
                try:
                    shutil.copy2(source_path, output_path)
                    succeeded += 1
                    logging.info('复制已是明文的安卓数据库: %s', source_path.name)
                except OSError as error:
                    failures.append(DecryptResult(
                        False,
                        source_path.name,
                        '复制明文安卓数据库',
                        str(error),
                    ))
                    logging.error('复制明文安卓数据库失败: %s；原因=%s', source_path.name, error)
            else:
                page_count = page_bytes // DATABASE_PAGE_SIZE
                logging.info(
                    '开始解密 %s（%d 页）',
                    source_path.name,
                    page_count,
                )
                result = decrypt_database(
                    source_path, output_path, key, progress, resume
                )
                if not result.success:
                    failures.append(result)
                    logging.error(
                        '解密失败: %s；阶段=%s；已完成=%d/%d 页；原因=%s',
                        result.database,
                        result.stage,
                        result.pages_processed,
                        result.total_pages,
                        result.message,
                    )
                else:
                    wal_path = source_path.with_name(source_path.name + '-wal')
                    wal_failed = False
                    if wal_path.is_file():
                        try:
                            applied, dbsize = replay_android_wal(
                                output_path, wal_path, key
                            )
                            if applied:
                                logging.info(
                                    '回放 WAL 完成: %s（应用 %d 帧，数据库页数 %d）',
                                    wal_path.name,
                                    applied,
                                    dbsize,
                                )
                            else:
                                logging.info(
                                    'WAL 中没有可应用的提交帧，保留主数据库: %s',
                                    wal_path.name,
                                )
                        except Exception as error:
                            wal_failed = True
                            try:
                                output_path.unlink(missing_ok=True)
                            except OSError:
                                pass
                            failure = DecryptResult(
                                False,
                                source_path.name,
                                '回放安卓 WAL',
                                f'{type(error).__name__}: {error}',
                                pages_processed=result.pages_processed,
                                total_pages=result.total_pages,
                            )
                            failures.append(failure)
                            logging.error(
                                '回放 WAL 失败: %s；原因=%s',
                                wal_path.name,
                                failure.message,
                            )
                    if not wal_failed:
                        validation_error = validate_decrypted_database(output_path)
                        if validation_error:
                            try:
                                output_path.unlink(missing_ok=True)
                            except OSError:
                                pass
                            failure = DecryptResult(
                                False,
                                source_path.name,
                                '校验解密后的 SQLite 数据库',
                                validation_error,
                                pages_processed=result.pages_processed,
                                total_pages=result.total_pages,
                            )
                            failures.append(failure)
                            logging.error(
                                '解密校验失败: %s；原因=%s',
                                source_path.name,
                                validation_error,
                            )
                        else:
                            succeeded += 1
                            logging.info(
                                '解密并校验完成: %s（%d 页）',
                                source_path.name,
                                result.pages_processed,
                            )
            missing_bytes = page_bytes - (progress.n - position_before)
            if missing_bytes > 0:
                progress.update(missing_bytes)
    return succeeded, len(jobs), failures, selected_quid


def find_android_media_paths(nt_db_dir, qq):
    manifest = None
    for ancestor in [nt_db_dir, *nt_db_dir.parents]:
        candidate = ancestor / 'manifest.json'
        if not candidate.is_file():
            continue
        try:
            data = json.loads(candidate.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and ('media' in data or 'nt_db_dir' in data):
            manifest = data
            break

    pic_source_path = None
    voice_source_paths = []
    if manifest:
        media = manifest.get('media') or {}
        candidate_pic = media.get('pic_source_path')
        if not candidate_pic:
            pic_paths = media.get('pic_source_paths') or []
            candidate_pic = pic_paths[0] if pic_paths else None
        if candidate_pic and Path(candidate_pic).is_dir():
            pic_source_path = Path(candidate_pic)
        for candidate_voice in media.get('voice_source_paths') or []:
            voice_path = Path(candidate_voice)
            if voice_path.is_dir() and voice_path not in voice_source_paths:
                voice_source_paths.append(voice_path)

    extracted_root = None
    for ancestor in [nt_db_dir, *nt_db_dir.parents]:
        if (
            ancestor.name == 'com.tencent.mobileqq'
            and ancestor.parent.name == 'data'
            and ancestor.parent.parent.name == 'data'
        ):
            extracted_root = ancestor.parents[2]
            break

    bases = []
    if extracted_root is not None:
        package_root = extracted_root / 'data' / 'data' / 'com.tencent.mobileqq'
        storage_root = extracted_root / 'storage' / 'emulated' / '0'
        external_root = storage_root / 'Android' / 'data' / 'com.tencent.mobileqq'
        bases = [
            storage_root,
            external_root,
            external_root / 'files',
            package_root,
            package_root / 'files',
        ]
    for base in bases:
        if pic_source_path is None:
            chatpic = base / 'Tencent' / 'MobileQQ' / 'chatpic'
            if chatpic.is_dir():
                pic_source_path = chatpic
        mobileqq = base / 'Tencent' / 'MobileQQ'
        if mobileqq.is_dir():
            if qq:
                ptt = mobileqq / str(qq) / 'ptt'
                if ptt.is_dir() and ptt not in voice_source_paths:
                    voice_source_paths.append(ptt)
            else:
                for ptt in sorted(mobileqq.glob('*/ptt')):
                    if ptt.is_dir() and ptt not in voice_source_paths:
                        voice_source_paths.append(ptt)

    if pic_source_path is None:
        if bases:
            pic_source_path = bases[0] / 'Tencent' / 'MobileQQ' / 'chatpic'
        else:
            pic_source_path = nt_db_dir.parent.parent / 'Tencent' / 'MobileQQ' / 'chatpic'
    if not voice_source_paths and bases:
        default_mobileqq = bases[0] / 'Tencent' / 'MobileQQ'
        if qq:
            voice_source_paths.append(default_mobileqq / str(qq) / 'ptt')
    return pic_source_path, voice_source_paths


def _ios_is_account_dir(path):
    return path.is_dir() and (path / 'nt_msg.db').is_file()


def _ios_account_dirs(nt_db_dir):
    if not nt_db_dir.is_dir():
        return []
    result = []
    try:
        for child in sorted(nt_db_dir.iterdir()):
            if child.is_dir() and (child / 'nt_msg.db').is_file():
                result.append(child)
    except OSError:
        return []
    return result


def find_ios_appdomain_root(start_dir):
    start = Path(start_dir)
    nodes = [start, *start.parents]
    for node in nodes:
        if (
            (node / 'Documents' / 'QQNT').is_dir()
            or (
                (node / 'Documents').is_dir()
                and (node / 'Library').is_dir()
            )
            or (
                node.name.startswith('AppDomain-')
                and (node / 'Documents').is_dir()
            )
        ):
            return node
    if start.is_dir():
        try:
            for child in sorted(start.iterdir()):
                if child.is_dir() and child.name.startswith('AppDomain-'):
                    return child
        except OSError:
            pass
    return None


def looks_like_ios_path(path):
    path = Path(path)
    for node in [path, *path.parents]:
        if node.name.startswith('AppDomain-'):
            return True
        if (node / 'Documents' / 'QQNT' / 'DB' / 'nt_db').is_dir():
            return True
    if path.is_dir():
        try:
            for child in path.iterdir():
                if child.is_dir() and child.name.startswith('AppDomain-'):
                    return True
        except OSError:
            pass
    return False


def resolve_ios_nt_db_dir(base_dir):
    base = Path(base_dir)
    appdomain_root = find_ios_appdomain_root(base)
    if _ios_is_account_dir(base):
        return base, appdomain_root
    if _ios_account_dirs(base):
        return base, appdomain_root
    candidates = []

    def add_candidate(candidate):
        if candidate not in candidates:
            candidates.append(candidate)

    add_candidate(base)

    if appdomain_root is not None:
        add_candidate(appdomain_root / 'Documents' / 'QQNT' / 'DB' / 'nt_db')
    for relative in IOS_DB_SUBPATHS:
        add_candidate(base.joinpath(*relative))
    if base.is_dir():
        try:
            for child in sorted(base.iterdir()):
                if child.is_dir() and child.name.startswith('AppDomain-'):
                    add_candidate(child / 'Documents' / 'QQNT' / 'DB' / 'nt_db')
        except OSError:
            pass

    for candidate in candidates:
        if _ios_is_account_dir(candidate):
            return candidate, appdomain_root or find_ios_appdomain_root(candidate)
        if _ios_account_dirs(candidate):
            return candidate, appdomain_root or find_ios_appdomain_root(candidate)
    return None, appdomain_root


def _select_ios_account_dir(nt_db_dir, qq, quid_candidates):
    accounts = _ios_account_dirs(nt_db_dir)
    if len(accounts) == 1:
        return accounts[0]
    if not accounts:
        if _ios_is_account_dir(nt_db_dir):
            return nt_db_dir
        return None
    if qq:
        target_names = {
            f'gpro_v1-6_{qq}.db',
            f'en_gpro_v1-6_{qq}.db',
        }
        matches = [
            account for account in accounts
            if any((account / name).is_file() for name in target_names)
        ]
        if matches:
            if len(matches) > 1:
                logging.warning(
                    '多个 iOS 账号目录包含 gpro_v1-6_%s.db，使用第一个: %s',
                    qq,
                    matches[0],
                )
            return matches[0]
    for account in accounts:
        probe_path = account / 'nt_msg.db'
        for quid in quid_candidates:
            try:
                key = derive_android_database_key(probe_path, quid)
            except Exception:
                continue
            if _android_page1_is_valid(probe_path, key):
                return account
    return None


def _scan_ios_quid_file(path, candidates):
    try:
        data = Path(path).read_bytes()
    except OSError:
        return
    text = data.decode('latin-1', errors='ignore')
    for match in QUID_PATTERN.finditer(text):
        value = match.group(0)
        if value not in candidates:
            candidates.append(value)


def find_ios_quid_candidates(nt_db_dir, appdomain_root, qq, manual_uid=None):
    candidates = []
    if appdomain_root is not None:
        documents = appdomain_root / 'Documents'
        qq_keys = [str(qq)] if qq else []
        if not qq_keys and documents.is_dir():
            try:
                for entry in sorted(documents.iterdir()):
                    if entry.is_dir() and entry.name.isdigit():
                        qq_keys.append(entry.name)
            except OSError:
                pass
        for qq_key in qq_keys:
            _scan_ios_quid_file(
                documents / qq_key / 'accountInfo.data',
                candidates,
            )
            _scan_ios_quid_file(
                documents / 'contents' / qq_key / 'OLSSimpleInfo' / 'currentInfo',
                candidates,
            )
        _scan_ios_quid_file(
            appdomain_root / 'Library' / 'Preferences' / 'com.tencent.mqq.plist',
            candidates,
        )
    if manual_uid:
        manual_value = str(manual_uid).strip()
        if manual_value and manual_value not in candidates:
            candidates.append(manual_value)
    return candidates


def find_ios_media_paths(nt_db_dir, appdomain_root, qq, extra_pic_sources=()):
    pic_candidates = []
    voice_paths = []

    def add_pic(path):
        path = Path(path)
        if path not in pic_candidates:
            pic_candidates.append(path)

    documents = None
    if appdomain_root is not None:
        documents = appdomain_root / 'Documents'
        if qq:
            qq_dir = documents / str(qq)
            add_pic(qq_dir / 'Image')
            add_pic(qq_dir / 'image_thumbnail_flash')
            audio = qq_dir / 'Audio'
            if audio.is_dir() and audio not in voice_paths:
                voice_paths.append(audio)
        add_pic(documents / 'cache_url_image')
    elif nt_db_dir is not None:
        # 兼容目录结构不完整（缺少 AppDomain 根名）的情况
        for ancestor in [nt_db_dir, *nt_db_dir.parents]:
            candidate_docs = ancestor / 'Documents'
            if candidate_docs.is_dir():
                documents = candidate_docs
                break
        if documents is not None:
            if qq:
                qq_dir = documents / str(qq)
                add_pic(qq_dir / 'Image')
                add_pic(qq_dir / 'image_thumbnail_flash')
                audio = qq_dir / 'Audio'
                if audio.is_dir():
                    voice_paths.append(audio)
            add_pic(documents / 'cache_url_image')

    if documents is not None and documents.is_dir() and not qq:
        try:
            for entry in sorted(documents.iterdir()):
                if not entry.is_dir():
                    continue
                audio = entry / 'Audio'
                if audio.is_dir() and audio not in voice_paths:
                    voice_paths.append(audio)
        except OSError:
            pass

    for extra in extra_pic_sources or []:
        add_pic(Path(extra).expanduser())

    return pic_candidates, voice_paths


MOBILE_WALK_SKIP_DIRS = {
    'oat', 'lib', 'code_cache', 'library', '.vfs', '.vfs_wxa',
    'tencent', 'chatpic', 'chatvoice', 'audio', 'image', 'image_thumbnail_flash',
    'customface', 'customfacethumb', 'emotiondownload', 'filerecv', 'shortvideo',
    'cache', 'caches', '.cache', 'msf', 'qzone', 'qcircle', 'guildfeed',
    'qqstory', 'uploader', 'ilinklog', 'app_database', 'app_database_tool',
    'app_webview', 'app_webviewcache', 'app_tbs', 'app_tbs_64', 'app_storage',
    'app_plugin_info', 'app_midaslib_0', 'app_midaslib_1', 'app_midasplugins',
    'app_midasodex', 'app_dex', 'app_lib', 'app_libs', 'archive', 'archives',
}
MOBILE_MEDIA_WALK_SKIP_DIRS = (
    MOBILE_WALK_SKIP_DIRS - {'tencent'}
) | {'files', 'library', 'qqnt'}


@dataclass
class MobileTarget:
    account_dir: Path
    nt_db_dir: Path
    platform_root: Path | None
    kind: str
    qq: str
    quid_candidates: list


def _list_nt_db_account_dirs(nt_db_dir):
    if not nt_db_dir.is_dir():
        return []
    result = []
    try:
        for child in sorted(nt_db_dir.iterdir()):
            if child.is_dir() and (child / 'nt_msg.db').is_file():
                result.append(child)
    except OSError:
        pass
    return result


def _scan_mobile_layout_roots(base_dir, max_depth=12):
    base = Path(base_dir)
    nt_db_dirs = []
    uid_dirs = []
    seen_nt = set()
    seen_uid = set()

    def add_nt_db(path):
        path = Path(path)
        key = str(path).lower()
        if key in seen_nt or not path.is_dir():
            return
        if _list_nt_db_account_dirs(path):
            seen_nt.add(key)
            nt_db_dirs.append(path)

    def add_uid(path):
        path = Path(path)
        if path.is_dir():
            key = str(path).lower()
            if key not in seen_uid:
                seen_uid.add(key)
                uid_dirs.append(path)

    if (base / 'nt_msg.db').is_file():
        add_nt_db(base.parent)
    if base.name == 'nt_db':
        add_nt_db(base)
    if base.name == 'uid' and base.parent.name == 'files':
        add_uid(base)
    if base.name == 'files':
        add_uid(base / 'uid')
    if (base / 'QQNT' / 'DB' / 'nt_db').is_dir():
        add_nt_db(base / 'QQNT' / 'DB' / 'nt_db')
    if (base / 'DB' / 'nt_db').is_dir():
        add_nt_db(base / 'DB' / 'nt_db')

    base_depth = len(base.parts)
    for directory, dirnames, _ in os.walk(base, onerror=lambda error: None):
        current = Path(directory)
        depth = len(current.parts) - base_depth
        if depth > max_depth:
            dirnames[:] = []
            continue
        name = current.name
        if name == 'nt_db':
            add_nt_db(current)
            dirnames[:] = []
            continue
        if name == 'files':
            add_uid(current / 'uid')
            dirnames[:] = []
            continue
        if name == 'uid' and current.parent.name == 'files':
            add_uid(current)
            dirnames[:] = []
            continue
        if name == 'Documents':
            add_nt_db(current / 'QQNT' / 'DB' / 'nt_db')
            dirnames[:] = []
            continue
        pruned = []
        for dirname in dirnames:
            lower = dirname.lower()
            if lower in MOBILE_WALK_SKIP_DIRS:
                continue
            if dirname.startswith('app_') or dirname.startswith('.vfs'):
                continue
            pruned.append(dirname)
        dirnames[:] = pruned
    return nt_db_dirs, uid_dirs


def _detect_mobile_nt_db_kind(nt_db_dir):
    for node in [nt_db_dir, *nt_db_dir.parents]:
        if node.name.startswith('AppDomain-'):
            return 'ios'
    parts = {part.lower() for part in nt_db_dir.parts}
    if 'documents' in parts and 'qqnt' in parts:
        return 'ios'
    try:
        for account in _list_nt_db_account_dirs(nt_db_dir):
            for gpro in account.glob('gpro_v1-6_*.db'):
                match = re.match(r'^(?:en_)?gpro_v1-6_(.+?)\.db$', gpro.name)
                if not match:
                    continue
                token = match.group(1)
                if QUID_FULL_PATTERN.fullmatch(token):
                    return 'android'
                if token.isdigit():
                    return 'ios'
    except OSError:
        pass
    if nt_db_dir.parent.name == 'databases':
        return 'android'
    if nt_db_dir.parent.name.lower() == 'db':
        return 'ios'
    return 'unknown'


def _find_android_package_root_for_nt_db(nt_db_dir):
    for node in [nt_db_dir, *nt_db_dir.parents]:
        if (node / 'files' / 'uid').is_dir():
            return node
    if nt_db_dir.parent.name == 'databases':
        return nt_db_dir.parents[1]
    return None


def _find_ios_app_root_for_nt_db(nt_db_dir):
    for node in [nt_db_dir, *nt_db_dir.parents]:
        if node.name.startswith('AppDomain-'):
            return node
        if (
            (node / 'Documents' / 'QQNT').is_dir()
            or ((node / 'Documents').is_dir() and (node / 'Library').is_dir())
        ):
            return node
    for node in [nt_db_dir, *nt_db_dir.parents]:
        if node.name == 'Documents':
            return node.parent
    return None


def _read_uid_entries(uid_dirs):
    entries = []
    for uid_dir in uid_dirs:
        try:
            for entry in sorted(uid_dir.iterdir()):
                if '###' not in entry.name:
                    continue
                qq_part, quid = entry.name.split('###', 1)
                qq_part = qq_part.strip()
                quid = quid.strip()
                if quid:
                    entries.append((qq_part, quid, uid_dir))
        except OSError as error:
            logging.warning('读取 files/uid 目录失败 %s: %s', uid_dir, error)
    return entries


def _ios_quid_candidates_for_target(app_root, qq, manual_uid=None):
    candidates = []
    if manual_uid:
        value = str(manual_uid).strip()
        if value and value not in candidates:
            candidates.append(value)
    docs = None
    if app_root is not None:
        docs = app_root / 'Documents'
        if not docs.is_dir() and app_root.name == 'Documents':
            docs = app_root
    if docs is not None and docs.is_dir():
        qq_keys = [str(qq)] if qq else []
        if not qq_keys:
            try:
                qq_keys = sorted(
                    entry.name
                    for entry in docs.iterdir()
                    if entry.is_dir() and entry.name.isdigit()
                )
            except OSError:
                qq_keys = []
        for qq_key in qq_keys:
            _scan_ios_quid_file(
                docs / qq_key / 'accountInfo.data',
                candidates,
            )
            _scan_ios_quid_file(
                docs / 'contents' / qq_key / 'OLSSimpleInfo' / 'currentInfo',
                candidates,
            )
        if app_root is not None:
            _scan_ios_quid_file(
                app_root / 'Library' / 'Preferences' / 'com.tencent.mqq.plist',
                candidates,
            )
    return candidates


def _android_quid_candidates_for_target(account_dir, package_root, qq, uid_entries, manual_uid=None):
    candidates = []

    def add(value):
        value = str(value).strip()
        if value and value not in candidates:
            candidates.append(value)

    if manual_uid:
        add(manual_uid)

    def same_package(uid_dir):
        if package_root is None:
            return True
        try:
            return (
                uid_dir == package_root / 'files' / 'uid'
                or package_root in uid_dir.parents
            )
        except Exception:
            return True

    if qq is not None:
        for qq_part, quid, uid_dir in uid_entries:
            if str(qq_part) == str(qq) and same_package(uid_dir):
                add(quid)
        for qq_part, quid, uid_dir in uid_entries:
            if str(qq_part) == str(qq):
                add(quid)
    for _, quid, _ in uid_entries:
        add(quid)

    if account_dir.is_dir():
        try:
            for gpro in sorted(account_dir.glob('*.db')):
                match = re.match(r'^(?:en_)?gpro_v1-6_(.+?)\.db$', gpro.name)
                if not match:
                    continue
                token = match.group(1)
                if QUID_FULL_PATTERN.fullmatch(token):
                    add(token)
        except OSError:
            pass
    return candidates


def _account_has_quid(account_dir, quid):
    if not quid:
        return False
    try:
        for gpro in account_dir.glob('gpro_v1-6_*.db'):
            if f'_{quid}.db' in gpro.name:
                return True
    except OSError:
        pass
    probe = account_dir / 'nt_msg.db'
    if probe.is_file():
        try:
            key = derive_android_database_key(probe, quid)
        except Exception:
            return False
        return _android_page1_is_valid(probe, key)
    return False


def _ios_account_qq_numbers(account_dir):
    result = []
    try:
        for gpro in account_dir.glob('gpro_v1-6_*.db'):
            match = re.match(r'^(?:en_)?gpro_v1-6_(\d+)\.db$', gpro.name)
            if match and match.group(1) not in result:
                result.append(match.group(1))
    except OSError:
        pass
    return result


def _collect_ios_qq_quid_maps(app_roots):
    qq_map = {}
    global_quids = []
    seen_docs = set()

    def add_quid(bucket, value):
        if value and value not in bucket:
            bucket.append(value)

    for root in app_roots:
        if root is None:
            continue
        docs = root / 'Documents'
        if not docs.is_dir() and root.name == 'Documents':
            docs = root
        if not docs.is_dir():
            continue
        docs_key = str(docs).lower()
        if docs_key in seen_docs:
            continue
        seen_docs.add(docs_key)

        try:
            entries = sorted(docs.iterdir())
        except OSError:
            entries = []
        for entry in entries:
            if not (entry.is_dir() and entry.name.isdigit()):
                continue
            quids = []
            _scan_ios_quid_file(entry / 'accountInfo.data', quids)
            bucket = qq_map.setdefault(entry.name, [])
            for quid in quids:
                add_quid(bucket, quid)

        contents = docs / 'contents'
        if contents.is_dir():
            try:
                content_entries = sorted(contents.iterdir())
            except OSError:
                content_entries = []
            for entry in content_entries:
                if not (entry.is_dir() and entry.name.isdigit()):
                    continue
                quids = []
                _scan_ios_quid_file(
                    entry / 'OLSSimpleInfo' / 'currentInfo',
                    quids,
                )
                bucket = qq_map.setdefault(entry.name, [])
                for quid in quids:
                    add_quid(bucket, quid)

        if root is not None:
            plist_quids = []
            _scan_ios_quid_file(
                root / 'Library' / 'Preferences' / 'com.tencent.mqq.plist',
                plist_quids,
            )
            for quid in plist_quids:
                add_quid(global_quids, quid)

    return qq_map, global_quids


def _probe_mobile_account_quids(account_dir, kind, candidate_quids, cache):
    known = []

    def add(value):
        if value and value not in known:
            known.append(value)

    if kind == 'android' and account_dir.is_dir():
        try:
            for gpro in sorted(account_dir.glob('*.db')):
                match = re.match(r'^(?:en_)?gpro_v1-6_(.+?)\.db$', gpro.name)
                if match and QUID_FULL_PATTERN.fullmatch(match.group(1)):
                    add(match.group(1))
        except OSError:
            pass

    for quid in candidate_quids:
        if not quid:
            continue
        cache_key = (str(account_dir).lower(), quid)
        if cache_key not in cache:
            cache[cache_key] = _account_has_quid(account_dir, quid)
        if cache[cache_key]:
            add(quid)
    return known


def resolve_mobile_export_target(base_dir, qq, manual_uid=None, prefer_kind=None):
    base = Path(base_dir)
    nt_db_dirs, uid_dirs = _scan_mobile_layout_roots(base)
    uid_entries = _read_uid_entries(uid_dirs)
    info = {
        'base': base,
        'nt_db_dirs': nt_db_dirs,
        'uid_dirs': uid_dirs,
        'uid_entries': uid_entries,
        'candidates': [],
    }
    if not nt_db_dirs:
        return None, info

    prepared = []
    for nt_db_dir in sorted(nt_db_dirs, key=lambda path: str(path).lower()):
        detected = _detect_mobile_nt_db_kind(nt_db_dir)
        kind = detected if detected in ('android', 'ios') else (prefer_kind or 'android')
        if prefer_kind and kind != prefer_kind:
            prepared.append((nt_db_dir, kind, False))
            continue
        prepared.append((nt_db_dir, kind, True))
    preferred = [item for item in prepared if item[2]]
    if prefer_kind and preferred:
        prepared = preferred
    elif prefer_kind:
        logging.warning(
            '???? -%s ?????????????????????',
            prefer_kind,
        )

    ios_app_roots = []
    for nt_db_dir, kind, _ in prepared:
        if kind != 'ios':
            continue
        root = _find_ios_app_root_for_nt_db(nt_db_dir)
        if root is not None and all(str(root).lower() != str(existing).lower() for existing in ios_app_roots):
            ios_app_roots.append(root)
    ios_qq_map, ios_global_quids = _collect_ios_qq_quid_maps(ios_app_roots)

    qq_quid_map = {}

    def add_qq_quid(qq_value, quid):
        if not qq_value or not quid:
            return
        bucket = qq_quid_map.setdefault(str(qq_value), [])
        if quid not in bucket:
            bucket.append(quid)

    for qq_part, quid, _ in uid_entries:
        add_qq_quid(qq_part, quid)
    for qq_value, quids in ios_qq_map.items():
        for quid in quids:
            add_qq_quid(qq_value, quid)

    all_quids = []

    def add_global(quid):
        if quid and quid not in all_quids:
            all_quids.append(quid)

    if manual_uid:
        add_global(manual_uid)
    for quids in qq_quid_map.values():
        for quid in quids:
            add_global(quid)
    for quid in ios_global_quids:
        add_global(quid)

    probe_cache = {}
    accounts = []
    qq_str = str(qq) if qq is not None else ''
    for nt_db_dir, kind, _ in prepared:
        account_dirs = _list_nt_db_account_dirs(nt_db_dir)
        for account_dir in account_dirs:
            platform_root = (
                _find_ios_app_root_for_nt_db(nt_db_dir)
                if kind == 'ios'
                else _find_android_package_root_for_nt_db(nt_db_dir)
            )
            if kind == 'ios':
                seed_qq_numbers = _ios_account_qq_numbers(account_dir)
                seed_candidates = _ios_quid_candidates_for_target(
                    platform_root,
                    qq,
                    manual_uid or None,
                )
            else:
                seed_qq_numbers = []
                seed_candidates = _android_quid_candidates_for_target(
                    account_dir,
                    platform_root,
                    qq,
                    uid_entries,
                    manual_uid or None,
                )

            probe_candidates = []
            for quid in list(seed_candidates) + list(all_quids):
                if quid and quid not in probe_candidates:
                    probe_candidates.append(quid)
            account_quids = _probe_mobile_account_quids(
                account_dir,
                kind,
                probe_candidates,
                probe_cache,
            )

            account_qqs = set(seed_qq_numbers)
            for qq_value, quids in qq_quid_map.items():
                if any(quid in account_quids for quid in quids):
                    account_qqs.add(str(qq_value))

            ordered_quids = []
            if account_quids:
                source_quids = account_quids
            else:
                source_quids = seed_candidates + probe_candidates
            for quid in source_quids:
                if quid and quid not in ordered_quids:
                    ordered_quids.append(quid)
            if manual_uid and manual_uid not in ordered_quids:
                ordered_quids.insert(0, manual_uid)

            target = MobileTarget(
                account_dir=account_dir,
                nt_db_dir=nt_db_dir,
                platform_root=platform_root,
                kind=kind,
                qq=qq_str,
                quid_candidates=ordered_quids,
            )
            accounts.append((target, sorted(account_qqs), account_quids))

    for target, qq_numbers, account_quids in accounts:
        info['candidates'].append({
            'account_dir': target.account_dir,
            'kind': target.kind,
            'platform_root': target.platform_root,
            'qq_numbers': qq_numbers,
            'quid_candidates': target.quid_candidates,
            'account_quids': account_quids,
        })

    if not accounts:
        return None, info

    def account_mtime(entry):
        try:
            return (entry[0].account_dir / 'nt_msg.db').stat().st_mtime
        except OSError:
            return 0.0

    selected = []
    if manual_uid:
        for entry in accounts:
            target, _, account_quids = entry
            if manual_uid in account_quids:
                selected.append(entry)

    if not selected and qq_str:
        for entry in accounts:
            target, qq_numbers, _ = entry
            if qq_str in qq_numbers:
                selected.append(entry)

    if not selected and not qq_str and len(accounts) == 1:
        selected = accounts[:1]

    if len(selected) > 1:
        selected = sorted(selected, key=account_mtime, reverse=True)
        logging.warning(
            'QQ %s ??????????????????? nt_msg.db: %s???: %s?',
            qq_str or manual_uid or '??',
            selected[0][0].account_dir,
            ', '.join(str(item[0].account_dir) for item in selected[1:]),
        )
        selected = selected[:1]
    elif len(selected) == 1:
        target, qq_numbers, account_quids = selected[0]
        logging.info(
            '??????: -qq=%s?????=%s?QQ=%s?QUID=%s',
            qq_str,
            target.account_dir,
            ', '.join(qq_numbers) or '??',
            ', '.join(account_quids) or '??',
        )

    if selected:
        return selected[0][0], info

    # ????????????????????????????
    if len(accounts) == 1:
        target, qq_numbers, account_quids = accounts[0]
        logging.warning(
            '??? QQ %s ????????????????????: %s????? QQ=%s?QUID=%s?',
            qq_str,
            target.account_dir,
            ', '.join(qq_numbers) or '??',
            ', '.join(account_quids) or '??',
        )
        return target, info
    return None, info


def _walk_mobile_media_dirs(base_dir, qq, max_depth=10):
    base = Path(base_dir)
    chatpic_dirs = []
    ptt_dirs = []
    ios_pic_dirs = []
    ios_audio_dirs = []
    seen = set()

    def add(bucket, path):
        path = Path(path)
        key = str(path).lower()
        if path.is_dir() and key not in seen:
            seen.add(key)
            bucket.append(path)

    base_depth = len(base.parts)
    for directory, dirnames, _ in os.walk(base, onerror=lambda error: None):
        current = Path(directory)
        depth = len(current.parts) - base_depth
        if depth > max_depth:
            dirnames[:] = []
            continue
        name = current.name
        if name == 'MobileQQ':
            add(chatpic_dirs, current / 'chatpic')
            if qq:
                add(ptt_dirs, current / str(qq) / 'ptt')
            else:
                try:
                    for ptt in sorted(current.glob('*/ptt')):
                        add(ptt_dirs, ptt)
                except OSError:
                    pass
            dirnames[:] = []
            continue
        if name == 'Tencent':
            dirnames[:] = [dirname for dirname in dirnames if dirname == 'MobileQQ']
            continue
        if name == 'Documents':
            if qq:
                qq_dir = current / str(qq)
                add(ios_pic_dirs, qq_dir / 'Image')
                add(ios_pic_dirs, qq_dir / 'image_thumbnail_flash')
                add(ios_audio_dirs, qq_dir / 'Audio')
            add(ios_pic_dirs, current / 'cache_url_image')
            dirnames[:] = []
            continue
        pruned = []
        for dirname in dirnames:
            lower = dirname.lower()
            if lower in MOBILE_MEDIA_WALK_SKIP_DIRS:
                continue
            if dirname.startswith('app_') or dirname.startswith('.vfs'):
                continue
            pruned.append(dirname)
        dirnames[:] = pruned
    return chatpic_dirs, ptt_dirs, ios_pic_dirs, ios_audio_dirs


def run_qq_dump(
    cmd,
    pid,
    cwd,
    dump_output_dir,
    source_db_dir,
    on_confirmed,
    required_names,
    export_c2c=True,
    export_group=True,
    resume=False,
):
    output_lines = []
    try:
        process = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
        )
    except OSError as error:
        failure = DecryptResult(
            False, 'qq_dump_db.exe', '启动解密程序', str(error)
        )
        return 127, str(error), [failure]

    def collect_output():
        for line in process.stdout:
            output_lines.append(line)

    output_thread = threading.Thread(target=collect_output, daemon=True)
    output_thread.start()
    target_was_running = True
    required_keys_found = False
    last_key_map_signature = None
    scan_started_at = time.monotonic()
    while process.poll() is None:
        key_map_path = dump_output_dir / 'key_map.json'
        try:
            stat = key_map_path.stat()
            key_map_signature = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            key_map_signature = None
        if key_map_signature is not None and key_map_signature != last_key_map_signature:
            last_key_map_signature = key_map_signature
            required_keys_found = key_map_has_required_databases(
                key_map_path,
                source_db_dir,
                required_names,
            )
        if required_keys_found:
            on_confirmed()
            tqdm.write('已获取所需数据库密钥，停止扫描并开始解密。')
            process.terminate()
            break
        if time.monotonic() - scan_started_at >= QQ_DUMP_KEY_TIMEOUT_SECONDS:
            logging.warning(
                '扫描 QQ 进程 PID %d 超过 %d 秒仍未找到所需密钥，停止本次扫描并尝试下一个进程',
                pid,
                QQ_DUMP_KEY_TIMEOUT_SECONDS,
            )
            process.terminate()
            break
        if target_was_running and not is_process_running(pid):
            target_was_running = False
            logging.info('目标 QQ 进程 PID %d 已退出，继续解密数据库', pid)
            process.terminate()
            break
        time.sleep(0.5)
    returncode = process.wait()
    output_thread.join()
    key_map_path = dump_output_dir / 'key_map.json'
    decrypt_failures = []
    if not required_keys_found:
        required_keys_found = key_map_has_required_databases(
            key_map_path,
            source_db_dir,
            required_names,
        )
    if required_keys_found and key_map_path.exists():
        succeeded, total, decrypt_failures = decrypt_databases(
            key_map_path,
            source_db_dir,
            dump_output_dir,
            export_c2c,
            export_group,
            resume,
        )
        nt_msg_path = dump_output_dir / 'nt_msg.db'
        nt_msg_error = (
            validate_decrypted_database(nt_msg_path)
            if is_plain_database(nt_msg_path)
            else '输出文件不存在，或没有有效的 SQLite 文件头'
        )
        if nt_msg_error and not any(
            failure.database == 'nt_msg.db' for failure in decrypt_failures
        ):
            decrypt_failures.append(DecryptResult(
                False,
                'nt_msg.db',
                '校验主消息数据库',
                nt_msg_error,
            ))

        logging.info(
            'Python 流式解密结束: %d/%d 个数据库成功，%d 个失败',
            succeeded,
            total,
            len(decrypt_failures),
        )
        returncode = (
            0
            if succeeded == total and total > 0
            and not nt_msg_error and not decrypt_failures
            else 1
        )
    return returncode, ''.join(output_lines), decrypt_failures


def database_log(output):
    marker = '========================================================================\nRESULTS:'
    marker_index = output.find(marker)
    if marker_index >= 0:
        output = output[marker_index:]

    output = re.sub(
        r'(->\s*)[0-9a-f]{16,64}(?:\.\.)?',
        r'\1<已隐藏>',
        output,
    )
    return output.strip()


def find_qq_main_pids():
    try:
        qq_result = subprocess.run(
            ['tasklist', '/FI', 'IMAGENAME eq QQ.exe', '/FO', 'CSV', '/NH'],
            capture_output=True,
            text=True,
            errors='replace',
            check=False,
        )
        module_result = subprocess.run(
            ['tasklist', '/M', 'wrapper.node', '/FO', 'CSV', '/NH'],
            capture_output=True,
            text=True,
            errors='replace',
            check=False,
        )

        memory_by_pid = {}
        for row in csv.reader(qq_result.stdout.splitlines()):
            if len(row) < 5 or row[0].lower() != 'qq.exe' or not row[1].isdigit():
                continue
            memory_by_pid[int(row[1])] = int(''.join(char for char in row[4] if char.isdigit()) or 0)

        wrapper_pids = set()
        for row in csv.reader(module_result.stdout.splitlines()):
            if len(row) >= 2 and row[0].lower() == 'qq.exe' and row[1].isdigit():
                wrapper_pids.add(int(row[1]))

        candidates = wrapper_pids or set(memory_by_pid)
        return sorted(candidates, key=lambda pid: memory_by_pid.get(pid, 0), reverse=True)
    except OSError:
        return []


def main():
    parser = argparse.ArgumentParser(description='自动运行导出流程')
    parser.add_argument('-qq', help='QQ号（桌面流程、Android/iOS 模式均必填；Android/iOS 用于命名和媒体路径）')
    parser.add_argument(
        '-lock_db_dir',
        help='原始数据库路径（桌面流程必填；Android/iOS 模式传入任意上级目录，'
             '程序会递归查找 nt_db 与 files/uid / accountInfo.data 并根据 -qq 选择账号；'
             '支持 E:\\path 或 E:/path）',
    )
    parser.add_argument(
        '-android',
        '--android',
        dest='android',
        nargs='?',
        const='',
        default=None,
        metavar='NT_DB_DIR',
        help='启用 Android 本地导出；需配合 -qq 与 -lock_db_dir（兼容旧用法：也可在此直接给出 nt_db 目录）；不调用 adb',
    )
    parser.add_argument(
        '-ios',
        '--ios',
        dest='ios',
        action='store_true',
        help='启用 iOS 本地导出（iOS QQ 同为 NTQQ；也可自动识别 AppDomain-com.tencent.mqq / Documents\\QQNT\\DB\\nt_db）',
    )
    parser.add_argument(
        '--ios-pic-source',
        '-ios_pic_source',
        dest='ios_pic_sources',
        action='append',
        default=None,
        help='iOS 图片缓存源目录（可多次指定，例如 AppGroup / Library\\Caches 中的图片缓存目录）',
    )
    parser.add_argument(
        '-android_uid',
        '--android-uid',
        '-android_quid',
        '--android-quid',
        dest='android_uid',
        help='Android 手动指定 QUID（跳过 files/uid 与 gpro 文件名识别；适用于非标准提取目录）',
    )
    parser.add_argument(
        '-android_token',
        '--android-token',
        dest='android_token',
        help='Android 手动指定 8 字节 token（8 个 ASCII 字符或 16 位十六进制）；覆盖数据库头 token',
    )
    parser.add_argument(
        '-android_key',
        '--android-key',
        dest='android_keys',
        action='append',
        help='Android 手动密钥：64 位十六进制原始 AES 密钥，或其他字符串作为 SQLCipher 口令；'
             '也支持 "数据库名=密钥" 形式；可重复指定',
    )
    parser.add_argument(
        '-android_passphrase',
        '--android-passphrase',
        dest='android_passphrase',
        help='Android 手动指定所有数据库的 SQLCipher 口令（PBKDF2-HMAC-SHA512，4000 次迭代）',
    )
    parser.add_argument(
        '-android_key_map',
        '--android-key-map',
        dest='android_key_maps',
        action='append',
        help='Android 手动密钥映射 JSON 文件；键可为数据库文件名、库名或 body salt，值可为原始密钥或口令；可重复',
    )
    parser.add_argument('-output_dir', required=True, help='导出路径（写入 config.toml 的 output_path）')
    parser.add_argument('-keeptemp', action='store_true', help='保留解密临时目录和自动生成的 config.toml')
    parser.add_argument('-withid', action='store_true', help='在聊天记录文件名中添加 QQ 号/群号')
    parser.add_argument('-nomedia', action='store_true', help='不导出图片、文件、语音、视频和表情信息，也不创建媒体目录')
    parser.add_argument(
        '-continue',
        '--continue',
        dest='continue_run',
        action='store_true',
        help='从上次中断处继续，复用已解密数据库并从临时分页文件恢复',
    )
    c2c_group = parser.add_mutually_exclusive_group()
    c2c_group.add_argument('-c2c', nargs='?', const='[]', default=None,
                           help='私聊过滤器，示例: -c2c "[123456,654321]" 或 -c2c 123456,654321；不传或传空表示全部')
    c2c_group.add_argument('-noc2c', action='store_true', help='不导出私聊记录')
    group_group = parser.add_mutually_exclusive_group()
    group_group.add_argument('-group', nargs='?', const='[]', default=None,
                             help='群聊过滤器，示例: -group "[111,222]" 或 -group 111,222；不传或传空表示全部')
    group_group.add_argument('-nogroup', action='store_true', help='不导出群聊记录')
    parser.add_argument('-format', required=True, help='导出格式，逗号分隔（如 json 或 txt,json）')
    args = parser.parse_args()

    repo_root = Path(__file__).parent.resolve()
    output_dir = Path(args.output_dir).resolve()
    formats = [f.strip() for f in args.format.split(',') if f.strip()]

    def parse_filter_arg(val):
        # 返回列表（可能为空），支持多种输入格式
        if val is None:
            return []
        s = str(val).strip()
        if s == '[]' or s == '':
            return []
        # 尝试解析为 Python 列表文字
        try:
            parsed = ast.literal_eval(s)
            if isinstance(parsed, (list, tuple)):
                return list(parsed)
        except Exception:
            pass
        # 否则按逗号分割
        parts = [p.strip() for p in s.split(',') if p.strip()]
        return parts

    c2c_filters_arg = parse_filter_arg(args.c2c)
    group_filters_arg = parse_filter_arg(args.group)
    export_c2c = not args.noc2c
    export_group = not args.nogroup

    if not export_c2c and not export_group:
        parser.error('-noc2c 和 -nogroup 不能同时使用')

    android_mode = args.android is not None
    detected_ios = (
        not android_mode
        and bool(args.lock_db_dir)
        and looks_like_ios_path(Path(args.lock_db_dir))
    )
    ios_mode = bool(args.ios or detected_ios)
    if android_mode and ios_mode:
        parser.error('-android 与 -ios 不能同时使用')
    if args.ios_pic_sources and not (android_mode or ios_mode):
        parser.error('--ios-pic-source 只能与 -ios 一起使用')
    android_manual_given = any((
        args.android_uid,
        args.android_token,
        args.android_keys,
        args.android_passphrase,
        args.android_key_maps,
    ))
    if android_manual_given and not (android_mode or ios_mode):
        parser.error('安卓/iOS 手动密钥参数只能与 -android 或 -ios 一起使用')

    pic_source_paths = []
    if android_mode or ios_mode:
        if not args.qq:
            parser.error('Android/iOS 模式需要 -qq 指定 QQ 号')
        qq = str(args.qq)
        if args.lock_db_dir:
            raw_android_dir = Path(args.lock_db_dir)
            if args.android:
                logging.warning(
                    '-android 同时给出了旧式路径 %s，将使用 -lock_db_dir 指定的目录',
                    args.android,
                )
        elif args.android:
            raw_android_dir = Path(args.android)
        else:
            parser.error(
                'Android/iOS 模式需要 -lock_db_dir 指定数据目录（会递归查找 nt_db 与 QUID）'
            )
        if not raw_android_dir.is_dir():
            logging.error('移动端数据目录不存在或不可访问: %s', raw_android_dir)
            raise SystemExit(2)
        manual_uid = (args.android_uid or '').strip()
        prefer_kind = 'ios' if ios_mode else 'android'
        target, target_info = resolve_mobile_export_target(
            raw_android_dir,
            qq,
            manual_uid or None,
            prefer_kind,
        )
        if target is None:
            if not target_info['nt_db_dirs']:
                if not ios_mode:
                    part_file = raw_android_dir / 'qq_android_full.tar.part'
                    tar_file = raw_android_dir / 'qq_android_full.tar'
                    if part_file.is_file():
                        logging.error(
                            '检测到未完成的 Android 提取断点 %s，但尚未解出数据库目录；'
                            '请先重新运行 python android_extract.py -o "%s" 完成提取',
                            part_file,
                            raw_android_dir,
                        )
                    elif tar_file.is_file():
                        logging.error(
                            '检测到完整的 tar 归档 %s，但尚未解出数据库目录；'
                            '请先运行 python android_extract.py -o "%s" 解出文件',
                            tar_file,
                            raw_android_dir,
                        )
                logging.error(
                    '未在 %s 下递归找到移动端数据库目录：需要 Android 的 '
                    'databases\\nt_db\\nt_qq_<hash>\\nt_msg.db 或 iOS 的 '
                    'Documents\\QQNT\\DB\\nt_db\\nt_qq_<hash>\\nt_msg.db',
                    raw_android_dir,
                )
            else:
                logging.error(
                    '在 %s 下找到移动端数据库目录，但无法根据 -qq %s 确定要导出的账号。',
                    raw_android_dir,
                    qq,
                )
                for candidate in target_info['candidates']:
                    logging.error(
                        '  账号目录: %s；平台: %s；QQ: %s；已确认 QUID: %s',
                        candidate['account_dir'],
                        candidate['kind'],
                        ', '.join(candidate['qq_numbers']) or '未知',
                        ', '.join(candidate.get('account_quids') or candidate['quid_candidates']) or '未知',
                    )
                logging.error(
                    '请确认 -qq 是否正确，或在缺失 QUID 材料时使用 -android_uid 手动指定 QUID'
                )
            raise SystemExit(2)

        android_dir = target.account_dir
        platform_kind = target.kind
        ios_mode = platform_kind == 'ios'
        ios_appdomain_root = target.platform_root if ios_mode else None
        if android_dir != raw_android_dir:
            logging.info('已自动识别 %s 数据库目录: %s', platform_kind, android_dir)
        logging.info(
            '%s 本地导出模式: QQ=%s，账号目录=%s',
            platform_kind,
            qq,
            android_dir,
        )
        if ios_appdomain_root is not None:
            logging.info('iOS AppDomain 根目录: %s', ios_appdomain_root)
        elif target.nt_db_dir != android_dir:
            logging.info('数据库 nt_db 目录: %s', target.nt_db_dir)

        quid_candidates = target.quid_candidates
        if not quid_candidates:
            logging.warning('未找到 QUID 候选；可使用 -android_uid 手动指定')
        else:
            logging.info('QUID 候选: %s', ', '.join(quid_candidates))

        manual_token = None
        if args.android_token:
            try:
                manual_token = parse_android_token(args.android_token)
            except ValueError as error:
                logging.error('无效的 -android_token: %s', error)
                raise SystemExit(2)

        manual_raw_key = None
        manual_passphrase = None
        inline_key_map = {}
        for item in args.android_keys or []:
            if '=' in item:
                map_key, map_value = item.split('=', 1)
                map_key = map_key.strip()
                map_value = map_value.strip()
                if not map_key or not map_value:
                    logging.error('无效的 -android_key 映射: %s', item)
                    raise SystemExit(2)
                inline_key_map[map_key] = map_value
                continue
            try:
                raw_key, passphrase = _parse_android_key_value(item)
            except ValueError as error:
                logging.error('无效的 -android_key: %s', error)
                raise SystemExit(2)
            if raw_key is not None:
                manual_raw_key = raw_key
                manual_passphrase = None
            else:
                manual_passphrase = passphrase
                manual_raw_key = None
        if args.android_passphrase:
            if manual_raw_key is not None:
                parser.error('-android_key（原始密钥）与 -android_passphrase 不能同时使用')
            manual_passphrase = args.android_passphrase

        key_map = {}
        try:
            key_map.update(load_android_key_map(args.android_key_maps))
        except ValueError as error:
            logging.error('读取 -android_key_map 失败: %s', error)
            raise SystemExit(2)
        key_map.update(inline_key_map)

        dump_output_dir = repo_root / 'output' / qq
        succeeded, total, failures, _selected_quid = decrypt_android_databases(
            android_dir,
            dump_output_dir,
            quid_candidates,
            export_c2c,
            export_group,
            args.continue_run,
            manual_token=manual_token,
            manual_raw_key=manual_raw_key,
            manual_passphrase=manual_passphrase,
            key_map=key_map,
        )
        logging.info(
            '%s 数据库解密结束: %d/%d 个数据库成功，%d 个失败',
            'iOS' if ios_mode else 'Android',
            succeeded,
            total,
            len(failures),
        )
        for failure in failures:
            logging.error(
                '%s：阶段=%s；已完成=%d/%d 页；原因=%s',
                failure.database,
                failure.stage,
                failure.pages_processed,
                failure.total_pages,
                failure.message,
            )
        nt_msg_path = dump_output_dir / 'nt_msg.db'
        nt_files = [nt_msg_path] if is_valid_plain_database(nt_msg_path) else []
        if not nt_files:
            logging.error(
                '%s 数据库解密失败：未生成通过 SQLite 校验的 nt_msg.db',
                'iOS' if ios_mode else 'Android',
            )
            raise SystemExit(4)

        discovered_chatpic, discovered_ptt, discovered_ios_pic, discovered_ios_audio = (
            _walk_mobile_media_dirs(raw_android_dir, qq)
        )
        if ios_mode:
            pic_source_paths, voice_source_paths = find_ios_media_paths(
                android_dir,
                ios_appdomain_root,
                qq,
                args.ios_pic_sources or (),
            )
            for path in discovered_ios_pic:
                if path not in pic_source_paths:
                    pic_source_paths.append(path)
            for path in discovered_ios_audio:
                if path not in voice_source_paths:
                    voice_source_paths.append(path)
            if pic_source_paths:
                pic_source_path = next(
                    (path for path in pic_source_paths if path.is_dir()),
                    pic_source_paths[0],
                )
            else:
                fallback_docs = (
                    ios_appdomain_root / 'Documents'
                    if ios_appdomain_root is not None else android_dir
                )
                pic_source_path = fallback_docs / str(qq) / 'Image'
                pic_source_paths = [pic_source_path]
            logging.info('iOS 解密数据库目录: %s', dump_output_dir)
            logging.info(
                'iOS 图片源候选目录: %s',
                ', '.join(map(str, pic_source_paths)),
            )
            existing_pic_sources = [path for path in pic_source_paths if path.is_dir()]
            if existing_pic_sources:
                logging.info(
                    'iOS 已存在的图片源目录: %s',
                    ', '.join(map(str, existing_pic_sources)),
                )
            else:
                logging.warning(
                    '未找到 iOS 图片缓存目录；如需导出图片，可用 --ios-pic-source 指定 '
                    'AppGroup/Caches 等图片缓存目录'
                )
            if voice_source_paths:
                logging.info(
                    'iOS 语音源目录: %s',
                    ', '.join(map(str, voice_source_paths)),
                )
            else:
                logging.warning('未找到 iOS 语音源目录（Documents\\<QQ号>\\Audio）')
        else:
            pic_source_path, voice_source_paths = find_android_media_paths(android_dir, qq)
            all_chatpic = discovered_chatpic + [pic_source_path]
            pic_source_paths = []
            for path in all_chatpic:
                if path not in pic_source_paths:
                    pic_source_paths.append(path)
            existing_chatpic = [path for path in pic_source_paths if path.is_dir()]
            pic_source_path = existing_chatpic[0] if existing_chatpic else pic_source_paths[0]
            for path in discovered_ptt:
                if path not in voice_source_paths:
                    voice_source_paths.append(path)
            logging.info('Android 解密数据库目录: %s', dump_output_dir)
            logging.info('Android 图片源目录: %s', ', '.join(map(str, pic_source_paths)))
            if voice_source_paths:
                logging.info('Android 语音源目录: %s', ', '.join(map(str, voice_source_paths)))
            else:
                logging.warning('未找到 Android 语音源目录（Tencent/MobileQQ/<QQ号>/ptt）')
    else:
        if not args.qq:
            parser.error('桌面流程需要 -qq；Android/iOS 本地导出请使用 -android / -ios')
        if not args.lock_db_dir:
            parser.error('桌面流程需要 -lock_db_dir；Android/iOS 本地导出请使用 -android / -ios')
        qq = args.qq
        lock_db_dir = Path(args.lock_db_dir)
        if not lock_db_dir.is_dir():
            logging.error('原始数据库目录不存在或不可访问: %s', lock_db_dir)
            raise SystemExit(2)

        # 1. 调用 qq_dump_db.exe
        qq_dump_exe = repo_root / 'qq_dump_db' / ('qq_dump_db.exe')
        if not qq_dump_exe.exists():
            logging.error('找不到 qq_dump_db 可执行文件: %s', qq_dump_exe)
            raise SystemExit(2)

        dump_output_dir = repo_root / 'output' / qq
        key_map_path = dump_output_dir / 'key_map.json'
        possible_dump_dirs = [
            repo_root / 'qq_dump_db' / 'output' / qq,
            dump_output_dir,
            output_dir / qq,
        ]
        logging.info('解密数据库输出目录: %s', ', '.join(map(str, possible_dump_dirs)))
        nt_files = []
        required_names = required_database_names(export_c2c, export_group)
        if args.continue_run:
            if key_map_path.exists() and key_map_has_required_databases(
                key_map_path,
                lock_db_dir,
                required_names,
            ):
                succeeded, total, failures = decrypt_databases(
                    key_map_path,
                    lock_db_dir,
                    dump_output_dir,
                    export_c2c,
                    export_group,
                    resume=True,
                )
                logging.info(
                    '续跑解密结束: %d/%d 个数据库成功，%d 个失败',
                    succeeded,
                    total,
                    len(failures),
                )
            cached_databases_ready = all(
                is_valid_plain_database(dump_output_dir / name)
                for name in required_names
            )
            if cached_databases_ready:
                nt_files = find_nt_msg_files(dump_output_dir)
                logging.info('已找到可续用的解密数据库，无需重新提取密钥')

        qq_main_pids = [] if nt_files else find_qq_main_pids()
        if not nt_files and not qq_main_pids:
            logging.error(
                '未检测到可扫描的 QQ 主进程。请确认 QQ 已启动并登录；'
                '如需恢复上次中断的解密，请使用 -continue。'
            )
            raise SystemExit(1)

        dump_attempts = []
        db_dir_context = (
            qq_dump_compatible_db_dir(lock_db_dir, repo_root)
            if qq_main_pids else nullcontext(lock_db_dir.resolve())
        )
        with db_dir_context as qq_dump_db_dir:
            with tqdm(
                total=len(qq_main_pids),
                desc='自动确认 QQ 主进程并提取数据库密钥',
                unit='个',
                leave=False,
            ) as pid_progress:
                for attempt_number, pid in enumerate(qq_main_pids, 1):
                    logging.info(
                        '尝试 QQ 主进程 PID %d（%d/%d）',
                        pid,
                        attempt_number,
                        len(qq_main_pids),
                    )
                    if dump_output_dir.exists() and not args.continue_run:
                        shutil.rmtree(dump_output_dir)

                    cmd = [
                        str(qq_dump_exe), '--qq', qq, '--pid', str(pid),
                        '--db-dir', str(qq_dump_db_dir),
                    ]
                    dump_started_at = time.time()
                    pid_confirmed = False

                    def mark_pid_confirmed():
                        nonlocal pid_confirmed
                        pid_confirmed = True
                        pid_progress.n = pid_progress.total
                        pid_progress.refresh()
                        pid_progress.close()

                    returncode, qq_dump_output, decrypt_failures = run_qq_dump(
                        cmd,
                        pid,
                        repo_root,
                        dump_output_dir,
                        lock_db_dir,
                        mark_pid_confirmed,
                        required_names,
                        export_c2c,
                        export_group,
                        args.continue_run,
                    )
                    dump_attempts.append(
                        (pid, returncode, qq_dump_output, decrypt_failures)
                    )
                    if not pid_confirmed:
                        pid_progress.update(1)
                    nt_files = [
                        path for path in find_nt_msg_files(dump_output_dir)
                        if is_valid_plain_database(path)
                        and (args.continue_run or path.stat().st_mtime >= dump_started_at - 1)
                    ]
                    if nt_files:
                        print(database_log(qq_dump_output), flush=True)
                        logging.info('已从 QQ 进程 PID %d 提取数据库密钥', pid)
                        break

        # 2. 只接受本次解密新生成的数据库，禁止复用上次残留产物
        if not nt_files:
            logging.error(
                '数据库解密失败：未生成通过 SQLite 校验的 nt_msg.db；'
                '已尝试 %d 个 QQ 主进程。',
                len(dump_attempts),
            )
            for pid, returncode, qq_dump_output, failures in dump_attempts:
                logging.error(
                    'PID %d 解密流程未完成（qq_dump_db 退出码 %d）',
                    pid,
                    returncode,
                )
                diagnostics = database_log(qq_dump_output)
                if diagnostics:
                    logging.error('PID %d 的解密程序输出:\n%s', pid, diagnostics)
                for failure in failures:
                    logging.error(
                        '%s：阶段=%s；已完成=%d/%d 页；原因=%s',
                        failure.database,
                        failure.stage,
                        failure.pages_processed,
                        failure.total_pages,
                        failure.message,
                    )
                if not diagnostics and not failures:
                    logging.error(
                        'PID %d 未生成可用密钥或数据库；请检查 QQ 登录状态、'
                        '数据库目录和 qq_dump_db.exe 是否能正常启动。',
                        pid,
                    )
            raise SystemExit(4)
        logging.info('本次解密数据库目录: %s', dump_output_dir)

    # 3. 对每个找到的 nt_msg.db 执行修复脚本并替换
    for nt in nt_files:
        logging.info('处理数据库: %s', nt)
        logging.info('正在从解密数据库恢复可读聊天记录并重建数据库。')
        repair_cmd = [sys.executable, str(repo_root / 'copy_tables_from_corrupt.py'), str(nt)]
        if not export_c2c:
            repair_cmd.append('--skip-c2c')
        if not export_group:
            repair_cmd.append('--skip-group')
        if export_group and group_filters_arg:
            repair_cmd.extend(['--groups', ','.join(map(str, group_filters_arg))])
        try:
            run_cmd(repair_cmd, cwd=repo_root)
        except subprocess.CalledProcessError:
            logging.error('copy_tables_from_corrupt.py 失败，已停止以避免使用不完整数据库: %s', nt)
            raise

        copied = nt.with_name(nt.stem + '_copied' + nt.suffix)
        if not copied.exists():
            logging.error('修复后文件不存在: %s', copied)
            continue

        # 4. 备份原始并替换
        original_backup = nt.with_name(nt.stem + '_original_corrupt' + nt.suffix)
        logging.info('备份 %s -> %s', nt, original_backup)
        shutil.copy2(nt, original_backup)

        logging.info('用 %s 替换 %s', copied, nt)
        # 覆盖原文件
        shutil.copy2(copied, nt)
        logging.info('替换完成')

    # 5. 生成 config.toml
    # 确保输出路径存在
    output_dir.mkdir(parents=True, exist_ok=True)
    pic_path = output_dir / 'chatpic'
    if not args.nomedia:
        pic_path.mkdir(parents=True, exist_ok=True)
    voice_path = output_dir / 'chatvoice'
    if not android_mode and not ios_mode:
        pic_source_path = lock_db_dir.parent / 'nt_data' / 'Pic'
        pic_source_paths = [pic_source_path]
        voice_source_paths = [
            lock_db_dir.parent / 'nt_data' / 'Ptt',
            lock_db_dir.parents[1] / 'Audio',
        ]

    config_path = repo_root / 'config.toml'
    toml_lines = []
    toml_lines.append('# 自动生成的 config.toml，由 auto_run_output.py 创建')
    toml_lines.append('')
    toml_lines.append('# 解密后的数据库目录路径')
    toml_lines.append(f'db_path = "{escape_toml_path(dump_output_dir)}"')
    toml_lines.append('')
    toml_lines.append('# chatpic目录路径')
    toml_lines.append(f'pic_path = "{escape_toml_path(pic_path)}"')
    toml_lines.append(f'pic_source_path = "{escape_toml_path(pic_source_path)}"')
    if (android_mode or ios_mode) and pic_source_paths:
        pic_sources = ','.join(
            f'"{escape_toml_path(path)}"' for path in pic_source_paths
        )
        toml_lines.append(f'pic_source_paths = [{pic_sources}]')
    toml_lines.append(f'voice_path = "{escape_toml_path(voice_path)}"')
    voice_sources = ','.join(f'"{escape_toml_path(path)}"' for path in voice_source_paths)
    toml_lines.append(f'voice_source_paths = [{voice_sources}]')
    toml_lines.append('')
    toml_lines.append('# 导出路径')
    toml_lines.append(f'output_path = "{escape_toml_path(output_dir)}"')
    toml_lines.append(f'with_id = {str(args.withid).lower()}')
    toml_lines.append(f'export_media = {str(not args.nomedia).lower()}')
    toml_lines.append('')
    # c2c/group filters
    toml_lines.append('# c2c_filters: 为空数组表示导出全部私聊；可填写 QQ 列表')
    def fmt_filter_list(items):
        # 将 items 转为 toml 列表表示，数字不加引号
        out = []
        for it in items:
            try:
                out.append(str(int(it)))
            except Exception:
                out.append(f'"{str(it)}"')
        return '[' + ','.join(out) + ']'

    toml_lines.append(f'c2c_filters = {fmt_filter_list(c2c_filters_arg)}')
    toml_lines.append(f'export_c2c = {str(export_c2c).lower()}')
    toml_lines.append('')
    toml_lines.append('# group_filters: 为空数组表示导出全部群聊；可填写 群号 列表')
    toml_lines.append(f'group_filters = {fmt_filter_list(group_filters_arg)}')
    toml_lines.append(f'export_group = {str(export_group).lower()}')
    toml_lines.append('')
    # 输出格式
    fmt_list = ','.join([f'"{f}"' for f in formats])
    toml_lines.append('# 需要导出的文件格式')
    toml_lines.append(f'output_format = [{fmt_list}]')

    logging.info('写入配置文件: %s', config_path)
    config_path.write_text('\n'.join(toml_lines), encoding='utf-8')

    # 6. 运行 main.py
    try:
        run_cmd([sys.executable, str(repo_root / 'main.py'), str(config_path)], cwd=repo_root)
    except subprocess.CalledProcessError as e:
        logging.error('运行 main.py 导出失败: %s', e)
        raise

    logging.info('全部流程完成，导出文件位于: %s', output_dir)

    # 清理临时输出目录和生成的 config.toml
    if args.keeptemp:
        logging.info('已保留临时输出目录和配置文件')
    else:
        try:
            if dump_output_dir and dump_output_dir.exists():
                logging.info('删除临时输出目录: %s', dump_output_dir)
                shutil.rmtree(dump_output_dir)
            if config_path.exists():
                logging.info('删除临时配置文件: %s', config_path)
                config_path.unlink()
        except Exception as e:
            logging.warning('清理失败: %s', e)


if __name__ == '__main__':
    main()
