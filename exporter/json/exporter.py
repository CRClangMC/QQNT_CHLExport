from pathlib import Path
from json import dump
from tqdm import tqdm

from exporter.base_elements import EXPORT_BATCH_SIZE, relative_media_path, should_export_element
from exporter.txt.elements import *
from ..__init__ import conversation_filename, format_message_time

__all__ = ["JsonExportManager"]


class JsonImage(Image):
    def _get_content(self):
        local_path = None
        if self.cache_path:
            local_path = (
                f"{self.text}{relative_media_path(self.cache_path)} "
                f"{self.readable_size}"
            )
        return "[图片]", "\n".join(
            part for part in [
                local_path,
                self.file_path,
                self.file_url
            ] if part
        )


class JsonVoice(Voice):
    def _get_content(self):
        return "[语音]", "\n".join(
            part for part in [
                f"{self.voice_len}″ {self.voice_text}",
                relative_media_path(self.cache_path) if self.cache_path else self.file_name,
                self.readable_size
            ] if part
        )


class JsonExportManager:
    def __init__(self, dbman, queries, output_path, task_type, with_id=False):
        self.dbman = dbman
        self.queries = queries
        self.output_path = output_path
        self.task_type = task_type
        self.with_id = with_id

    def process(self):
        Exporter = C2cJsonExporter if self.task_type == "c2c" else GroupJsonExporter
        task_total = len(self.queries)
        total_exported_messages = 0
        with tqdm(
            total=task_total,
            desc='导出会话',
            unit='个',
            bar_format='{desc}: {percentage:3.0f}%|{bar}| {n_fmt}/{total_fmt} {unit} {postfix}',
        ) as task_progress:
            for interlocutor_uid, query in self.queries.items():
                task_progress.set_postfix_str(
                    f'已导出消息数：{total_exported_messages:08d}',
                    refresh=False,
                )
                if self.task_type == "c2c":
                    profile_info = self.dbman.profile_info(interlocutor_uid)
                    nickname = profile_info.nickname if profile_info else None
                    remark = profile_info.remark if profile_info else None
                    if profile_info:
                        filename = (
                            profile_info.remark
                            or profile_info.nickname
                            or getattr(profile_info, 'qq_num', None)
                            or getattr(profile_info, 'uid', None)
                        )
                        if filename is None:
                            filename = interlocutor_uid
                    elif query.first().mapping:
                        filename = query.first().mapping.qq_num
                    else:
                        filename = query.first().interlocutor_num
                    identifier = (
                        getattr(profile_info, 'qq_num', None)
                        if profile_info else None
                    ) or (
                        query.first().mapping.qq_num
                        if query.first().mapping else query.first().interlocutor_num
                    )
                else:
                    group_info = self.dbman.group_info(query.first().mixed_group_num)
                    nickname = group_info.name if group_info else None
                    remark = group_info.remark if group_info else None
                    if group_info:
                        filename = (
                            group_info.remark
                            or group_info.name
                            or getattr(group_info, 'group_number', None)
                        )
                        if filename is None:
                            filename = query.first().mixed_group_num
                    else:
                        filename = query.first().mixed_group_num
                    identifier = (
                        getattr(group_info, 'group_number', None)
                        if group_info else None
                    ) or query.first().mixed_group_num

                filename = conversation_filename(
                    filename,
                    self.with_id,
                    identifier,
                    nickname,
                    remark,
                )
                json_path = self.output_path / f"{filename}.json"
                temp_path = json_path.with_suffix(".json.tmp")
                with temp_path.open(mode="w", encoding="utf-8") as file:
                    file.write("[")
                    first_message = True
                    for message in query.yield_per(EXPORT_BATCH_SIZE):
                        if first_message:
                            first_message = False
                        else:
                            file.write(",")
                        file.write("\n")
                        dump(Exporter(message).content_dict, file, ensure_ascii=False, indent=2)
                        total_exported_messages += 1
                        if total_exported_messages % 50 == 0:
                            task_progress.set_postfix_str(
                                f'已导出消息数：{total_exported_messages:08d}',
                                refresh=True,
                            )
                    if not first_message:
                        file.write("\n")
                    file.write("]")
                temp_path.replace(json_path)
                task_progress.set_postfix_str(
                    f'已导出消息数：{total_exported_messages:08d}',
                    refresh=False,
                )
                task_progress.update(1)


class BaseExporter:
    def __init__(self, message):
        self.message = message
        self.readable_time = format_message_time(message.time)
        self.contents = []
        self.elements_map = {
            1: Text,
            2: JsonImage,
            3: File,
            4: JsonVoice,
            5: Video,
            6: Emoji,
            8: Notice,
            9: RedPacket,
            10: Application,
            21: Call,
            26: Feed
        }
        self.content_dict = self._content_dict()

    def _extract(self):
        for element in self.message.elements.elements:
            if not should_export_element(element.type):
                continue
            self.contents.append(self._extract_single(element))

    def _extract_single(self, element):
        if element.type in self.elements_map:
            if not should_export_element(element.type):
                return None, None
            return self.elements_map[element.type](element).content
        elif element.type == 7:
            result = self._extract_single(element.quotedElement)
            if result[0]:
                result = ("[被引用的消息]" + result[0], result[1])
            else:
                result = ("[被引用的消息]", result[1])
            return result
        return None, None

    def _content_dict(self):
        pass


class C2cJsonExporter(BaseExporter):
    def __init__(self, message):
        super().__init__(message)

    def _content_dict(self):
        self._extract()
        if self.message.sender_flag == 0:
            direction = "收"
        elif self.message.sender_flag in (1, 2):
            direction = "发"
        elif self.message.sender_flag == 8:
            direction = "转发"
        else:
            direction = "未知"

        return {
            "time": self.readable_time,
            "direction": direction,
            "contents": self.contents,
        }


class GroupJsonExporter(BaseExporter):
    def __init__(self, message):
        super().__init__(message)

    def _content_dict(self):
        self._extract()
        if self.message.group_name_card:
            display_identity = self.message.group_name_card
        elif self.message.nickname:
            display_identity = self.message.nickname
        elif self.message.sender_profile:
            display_identity = self.message.sender_profile.group_name_card or self.message.sender_profile.nickname or self.message.sender_profile.qq_num
        else:
            display_identity = self.message.sender_num

        return {
            "time": self.readable_time,
            "sender": display_identity,
            "sender_qq": self.message.sender_num,
            "contents": self.contents,
        }
