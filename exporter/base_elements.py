from ast import literal_eval
from functools import lru_cache
import os
from pathlib import Path
import re
import shutil
import tempfile
from lxml import etree as lxml_etree

from humanize import naturalsize
from unicodedata import category

from emojis import emojis

pic_path = ""
pic_source_path = ""
pic_source_paths = ()
voice_path = ""
voice_source_paths = ()
output_root = None
export_media = True
MEDIA_ELEMENT_TYPES = {2, 3, 4, 5, 6}
EXPORT_BATCH_SIZE = 500
image_cache_stats = {'images': 0, 'hits': 0, 'misses': 0}
voice_cache_stats = {'voices': 0, 'hits': 0, 'misses': 0}
video_path_stats = {'videos': 0, 'with_path': 0, 'without_path': 0}

__all__ = [
    "should_export_element",
    "BaseText",
    "BaseImage",
    "BaseFile",
    "BaseVoice",
    "BaseVideo",
    "BaseEmoji",
    "BaseNotice",
    "BaseRedPacket",
    "BaseApplication",
    "BaseCall",
    "BaseFeed",
    "relative_media_path",
]


def should_export_element(element_type):
    return export_media or element_type not in MEDIA_ELEMENT_TYPES


def readable_file_size(file_size):
    """
    Returns a human-readable file size.
    """
    return naturalsize(file_size, binary=True, format="%.2f") if file_size else None


def _raise_walk_error(error):
    raise error


@lru_cache(maxsize=1)
def _qq_crc64_table():
    table = [0] * 256
    for index in range(256):
        value = index
        for _ in range(8):
            value = value >> 1 ^ -7661587058870466123 if value & 1 else value >> 1
        table[index] = value
    return tuple(table)


def _qq_crc64(value):
    table = _qq_crc64_table()
    result = -1
    for char in value:
        result = table[(ord(char) ^ result) & 255] ^ result >> 8
    return result


def _legacy_image_cache_path(source_path, folder, md5_value):
    cache_name = f"Cache_{_qq_crc64(f'{folder}:{md5_value.upper()}'):x}"
    return source_path / folder / cache_name[-3:] / cache_name


def _copy_media_file(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file() and destination.stat().st_size == source.stat().st_size:
        return

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
    )
    os.close(descriptor)
    temporary_path = Path(temporary_name)
    try:
        shutil.copy2(source, temporary_path)
        temporary_path.replace(destination)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise


def relative_media_path(path):
    path = Path(path)
    if not output_root:
        return path.as_posix()
    try:
        return Path(os.path.relpath(str(path), str(output_root))).as_posix()
    except (OSError, ValueError):
        return path.as_posix()


def _detect_image_extension(path):
    try:
        with Path(path).open("rb") as file:
            header = file.read(32)
    except OSError:
        return ""
    if header.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return ".webp"
    if header.startswith(b"BM"):
        return ".bmp"
    if len(header) >= 12 and header[4:8] == b"ftyp":
        brand = header[8:12]
        if brand in (b"heic", b"heix", b"hevc", b"hevx"):
            return ".heic"
        if brand in (b"mif1", b"msf1"):
            return ".heif"
        if brand in (b"avif", b"avis"):
            return ".avif"
    if header.startswith(b"\x00\x00\x01\x00"):
        return ".ico"
    if header.startswith((b"II*\x00", b"MM\x00*")):
        return ".tiff"
    return ""


def _image_file_extension(path):
    detected = _detect_image_extension(path)
    if detected:
        return detected
    suffix = Path(path).suffix.lower()
    if suffix:
        return suffix
    return ".bin"


class BaseText:
    def __init__(self, element):
        self.text = element.text

        self.content = self._get_content()

    def _get_content(self):
        pass


class BaseImage:
    def __init__(self, element):
        self.text = element.imageText
        self.file_name = element.fileName
        self.readable_size = readable_file_size(element.fileSize)
        self.file_path = element.imageFilePath
        self.file_url = (
            element.imageUrlOrigin
            or element.imageUrlHigh
            or element.imageUrlLow
        )
        if self.file_url:
            self.file_url = self.file_url.strip()
            if self.file_url.startswith('/download?appid='):
                self.file_url = (
                    'https://multimedia.nt.qq.com.cn' + self.file_url
                )
            elif self.file_url.startswith('download?appid='):
                self.file_url = (
                    'https://multimedia.nt.qq.com.cn/' + self.file_url
                )

        md5_candidates = self._get_md5_candidates(element)
        source_paths = tuple(Path(path) for path in pic_source_paths)
        if not source_paths:
            fallback_source = (
                Path(pic_source_path) if pic_source_path else Path(pic_path)
            )
            source_paths = (fallback_source,)
        self.cache_path = self._get_cache_path(
            element.original,
            tuple(md5_candidates),
            source_paths,
            Path(pic_path),
        )
        if export_media:
            image_cache_stats['images'] += 1
            image_cache_stats['hits' if self.cache_path else 'misses'] += 1

        self.content = self._get_content()

    @staticmethod
    @lru_cache(maxsize=4096)
    def _get_cache_path(original, md5_candidates, source_paths, output_path):
        for source_path in source_paths:
            if not source_path.is_dir():
                continue
            for md5_value in md5_candidates:
                # QQ's legacy cache path is deterministic, so check it before
                # building an index of the entire media cache.
                folder = "chatimg" if original else "chatraw"
                legacy_path = _legacy_image_cache_path(source_path, folder, md5_value)
                if legacy_path.is_file() and legacy_path.stat().st_size:
                    destination = output_path / f"{legacy_path.name}{_image_file_extension(legacy_path)}"
                    _copy_media_file(legacy_path, destination)
                    return destination

                cached_file = BaseImage._find_modern_cache_file(source_path, md5_value)
                if cached_file:
                    destination = output_path / f"{md5_value}{_image_file_extension(cached_file)}"
                    _copy_media_file(cached_file, destination)
                    return destination

        return None

    @staticmethod
    def _get_md5_candidates(element):
        candidates = []
        raw_md5 = bytes(element.md5HexStr)
        if raw_md5:
            candidates.append(raw_md5.hex())
            try:
                candidates.append(raw_md5.decode('ascii'))
            except UnicodeDecodeError:
                pass
        candidates.extend([
            element.originImageMd5,
            element.fileName,
            element.imageFilePath,
            element.imageUrlOrigin,
        ])

        result = []
        for value in candidates:
            for match in re.findall(r'(?i)(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])', str(value)):
                normalized = match.lower()
                if normalized not in result:
                    result.append(normalized)
        return result

    @staticmethod
    @lru_cache(maxsize=8192)
    def _find_modern_cache_file(source_path, md5_value):
        return BaseImage._get_modern_cache_index(source_path).get(md5_value)

    @staticmethod
    @lru_cache(maxsize=16)
    def _get_modern_cache_index(source_path):
        if not source_path.is_dir():
            return {}

        candidates = {}
        for directory, _, filenames in os.walk(
            source_path, onerror=_raise_walk_error, followlinks=False
        ):
            base_path = Path(directory)
            for filename in filenames:
                if filename.endswith('.tmp'):
                    continue
                match = re.search(
                    r'(?i)(?<![0-9a-f])([0-9a-f]{32})(?![0-9a-f])',
                    filename,
                )
                if not match:
                    continue
                path = base_path / filename
                try:
                    if path.stat().st_size == 0:
                        continue
                except OSError:
                    continue
                md5_value = match.group(1).lower()
                current = candidates.get(md5_value)
                if current is None or BaseImage._cache_file_rank(path, md5_value) < BaseImage._cache_file_rank(current, md5_value):
                    candidates[md5_value] = path
        return candidates

    @staticmethod
    def _cache_file_rank(path, md5_value):
        parts = {part.lower() for part in path.parts}
        return (
            'ori' not in parts,
            not any('thumb' in part for part in parts),
            path.stem.lower() != md5_value,
        )

    def _get_content(self):
        pass


class BaseFile:
    def __init__(self, element):
        self.file_name = element.fileName
        self.readable_size = readable_file_size(element.fileSize)

        self.content = self._get_content()

    def _get_content(self):
        pass


class BaseVoice:
    def __init__(self, element):
        self.voice_text = element.voiceText
        self.voice_len = element.voiceLen
        self.file_name = element.fileName
        self.readable_size = readable_file_size(element.fileSize)
        self.cache_path = self._export_voice_file(self.file_name)
        if export_media:
            voice_cache_stats['voices'] += 1
            voice_cache_stats['hits' if self.cache_path else 'misses'] += 1

        self.content = self._get_content()

    @staticmethod
    @lru_cache(maxsize=4096)
    def _export_voice_file(file_name):
        if not file_name or not voice_path:
            return None
        index = BaseVoice._get_voice_index(
            tuple(Path(path) for path in voice_source_paths)
        )
        name = Path(file_name).name
        source = index.get(name.lower())
        if source is None:
            source = index.get(Path(name).stem.lower())
        if source is None:
            return None

        destination_dir = Path(voice_path)
        if BaseVoice._is_silk(source):
            suffix = '.silk'
        else:
            suffix = source.suffix.lower() or '.silk'
        destination = destination_dir / f'{source.stem}{suffix}'
        _copy_media_file(source, destination)
        return destination

    @staticmethod
    @lru_cache(maxsize=4)
    def _get_voice_index(source_paths):
        index = {}
        for source_path in source_paths:
            if not source_path.is_dir():
                continue
            for directory, _, filenames in os.walk(
                source_path, onerror=_raise_walk_error, followlinks=False
            ):
                base_path = Path(directory)
                for filename in filenames:
                    path = base_path / filename
                    try:
                        if not path.is_file() or path.stat().st_size <= 0:
                            continue
                    except OSError:
                        continue
                    index.setdefault(filename.lower(), path)
                    stem = Path(filename).stem.lower()
                    if stem != filename.lower():
                        index.setdefault(stem, path)
        return index

    @staticmethod
    def _is_silk(path):
        with path.open('rb') as file:
            header = file.read(10)
        return header.startswith(b'#!SILK_V3') or header.startswith(b'\x02#!SILK_V3')

    def _get_content(self):
        pass


class BaseVideo:
    def __init__(self, element):
        self.formated_video_len = self._seconds_to_hms(element.videoLen)
        self.file_name = element.fileName
        self.readable_size = readable_file_size(element.fileSize)
        self.path = element.videoPath
        if export_media:
            video_path_stats['videos'] += 1
            video_path_stats['with_path' if self.path else 'without_path'] += 1

        self.content = self._get_content()

    @staticmethod
    def _seconds_to_hms(seconds):
        hours, remainder = divmod(seconds, 3600)
        minutes, seconds = divmod(remainder, 60)

        return f"{hours:02}:{minutes:02}:{seconds:02}"

    def _get_content(self):
        pass


class BaseEmoji:
    def __init__(self, element):
        self.emoji_id = element.emojiId
        self.text = element.emojiText or emojis.get(self.emoji_id, "未知表情")

        self.content = self._get_content()

    def _get_content(self):
        pass


class BaseNotice:
    def __init__(self, element):
        self.info = element.noticeInfo
        self.info2 = element.noticeInfo2

        self.content = self._get_content()

    def _parse_info(self):
        if not self.info and not self.info2:
            return "[提示]", None
        elif self.info:
            self.info = self.info.replace(r'\/', '/').replace('\u3000', ' ')
            self.info = ''.join(char for char in self.info if category(char) not in ('Cf', 'Cc'))

            recover_parser = lxml_etree.XMLParser(recover=True)
            try:
                root = lxml_etree.fromstring(self.info)
            except lxml_etree.XMLSyntaxError:
                # 尝试使用恢复模式重新解析
                root = lxml_etree.fromstring(self.info.encode("utf-8"), parser=recover_parser)
            texts = [
                elem.get('txt')
                for elem in root.findall('.//nor')
                if elem.get('txt')
            ]
        elif self.info2:
            info2_dict = literal_eval(self.info2.replace(r"\/", "/"))
            texts = [item.get("txt", "")
                     for item
                     in info2_dict["items"]]

        return " ".join(texts)

    def _get_content(self):
        pass


class BaseRedPacket:
    def __init__(self, element):
        self.prompt = element.redPacket.prompt
        self.summary = element.redPacket.summary

        self.content = self._get_content()

    def _get_content(self):
        pass


class BaseApplication:
    def __init__(self, element):
        self.raw = element.applicationMessage

        self.content = self._get_content()

    def _get_content(self):
        pass


class BaseCall:
    def __init__(self, element):
        self.status = element.callStatus
        self.text = element.callText

        self.content = self._get_content()

    def _get_content(self):
        pass

class BaseFeed:
    def __init__(self, element):
        self.title = element.feedTitle.text
        self.feed_content = element.feedContent.text
        self.url = element.feedUrl

        self.content = self._get_content()

    def _get_content(self):
        pass
