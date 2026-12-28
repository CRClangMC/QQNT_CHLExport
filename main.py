import logging
import tomllib

from sys import argv
from pathlib import Path

import db
from exporter import base_elements
from exporter.json import JsonExportManager
from exporter.txt import TxtExportManager
from exporter.html import HtmlExportManager

logging.basicConfig(
    level=logging.INFO,  # 设置默认日志级别
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[logging.StreamHandler()]
)

exporter_map = {
    "txt": TxtExportManager,
    "json": JsonExportManager,
    "html": HtmlExportManager
}


def mk_output_path(path, export_c2c=True, export_group=True):
    c2c_path = path / "c2c" if export_c2c else None
    group_path = path / "group" if export_group else None

    if c2c_path and not c2c_path.exists():
        c2c_path.mkdir(parents=True)
    if group_path and not group_path.exists():
        group_path.mkdir(parents=True)

    return c2c_path, group_path


def run_single(task_type, queries, Exporter, path, dbman, with_id=False):
    logging.info(f"开始解析并写入{task_type}消息")
    Exporter(dbman,queries, path, task_type, with_id).process()

    logging.info(f"成功解析并写入{task_type}消息")


def main():
    config_path = Path(argv[1])
    with open(config_path, "rb") as f:
        config = tomllib.load(f)

    db_path = Path(config["db_path"])
    base_elements.export_media = config.get("export_media", True)

    pic_path = Path(config["pic_path"])
    base_elements.pic_path = pic_path
    base_elements.pic_source_path = Path(config.get("pic_source_path", pic_path))
    pic_source_paths = config.get("pic_source_paths") or [base_elements.pic_source_path]
    base_elements.pic_source_paths = tuple(Path(path) for path in pic_source_paths)
    base_elements.voice_source_paths = tuple(
        Path(path) for path in config.get("voice_source_paths", [])
    )

    if not config["output_path"]:
        output_path = Path(db_path).parent / "output"
    else:
        output_path = Path(config["output_path"])

    base_elements.voice_path = Path(config.get("voice_path", output_path / "chatvoice"))
    base_elements.output_root = output_path

    export_c2c = config.get("export_c2c", True)
    export_group = config.get("export_group", True)
    with_id = config.get("with_id", False)
    c2c_path, group_path = mk_output_path(output_path, export_c2c, export_group)

    c2c_filters = config["c2c_filters"]
    group_filters = config["group_filters"]

    dbman = db.DatabaseManager(db_path)

    c2c_queries = dbman.c2c_messages(c2c_filters) if export_c2c else None
    group_queries = dbman.group_messages(group_filters) if export_group else None

    for output_type in config["output_format"]:
        base_elements.image_cache_stats.update(images=0, hits=0, misses=0)
        base_elements.voice_cache_stats.update(voices=0, hits=0, misses=0)
        base_elements.video_path_stats.update(videos=0, with_path=0, without_path=0)
        c2c_exporter = exporter_map[output_type]
        group_exporter = exporter_map[output_type]

        if export_c2c:
            run_single("c2c", c2c_queries, c2c_exporter, c2c_path, dbman, with_id)
        if export_group:
            run_single("group", group_queries, group_exporter, group_path, dbman, with_id)

        logging.info(f"成功导出{output_type}格式")
        if base_elements.export_media:
            stats = base_elements.image_cache_stats
            if stats['images'] and not stats['hits']:
                logging.warning(
                    '图片缓存未命中: %d/%d 个图片消息未找到本地文件；源目录=%s；'
                    '未命中的图片只能保留数据库提供的路径或 URL',
                    stats['misses'],
                    stats['images'],
                    ', '.join(str(path) for path in base_elements.pic_source_paths),
                )
            elif stats['images'] and stats['misses']:
                logging.info(
                    '图片导出状态: 本地缓存成功导出 %d 个图片消息，未找到 %d 个',
                    stats['hits'],
                    stats['misses'],
                )
            elif stats['hits']:
                logging.info(
                    '图片导出状态: 本地缓存成功导出 %d 个图片消息',
                    stats['hits'],
                )

            voice_stats = base_elements.voice_cache_stats
            if voice_stats['voices']:
                logging.info(
                    '语音导出状态: 本地文件已导出 %d/%d 个语音消息，未找到 %d 个',
                    voice_stats['hits'],
                    voice_stats['voices'],
                    voice_stats['misses'],
                )

            video_stats = base_elements.video_path_stats
            if video_stats['videos']:
                logging.info(
                    '视频导出状态: %d/%d 个视频消息保留了数据库路径，%d 个没有路径；'
                    '当前导出仅保留路径，不复制视频文件',
                    video_stats['with_path'],
                    video_stats['videos'],
                    video_stats['without_path'],
                )
        else:
            logging.info('媒体导出状态: 已禁用')


if __name__ == '__main__':
    main()
