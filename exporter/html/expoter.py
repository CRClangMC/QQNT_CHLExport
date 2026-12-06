from tqdm import tqdm

from exporter.base_elements import EXPORT_BATCH_SIZE, should_export_element
from .elements import *
from ..__init__ import conversation_filename, format_message_time

from jinja2 import Environment, FileSystemLoader

env = Environment(loader=FileSystemLoader('.'))
template = env.get_template('template/template.html')

class HtmlExportManager:
    def __init__(self,dbman,queries, output_path, task_type, with_id=False):
        self.dbman = dbman
        self.queries = queries
        self.output_path = output_path
        self.task_type = task_type
        self.with_id = with_id

    def process(self):
        Exporter = C2cHtmlExporter if self.task_type == "c2c" else GroupHtmlExporter
        for interlocutor_uid,query in self.queries.items():
            if self.task_type == "c2c":
                profile_info = self.dbman.profile_info(interlocutor_uid)
                nickname = profile_info.nickname if profile_info else None
                remark = profile_info.remark if profile_info else None
                if profile_info:
                    filename = profile_info.remark or profile_info.nickname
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
                    filename = group_info.remark or group_info.name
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
            html_path = self.output_path / f"{filename}.html"
            temp_path = html_path.with_suffix(".html.tmp")

            def iter_messages():
                for message in tqdm(
                    query.yield_per(EXPORT_BATCH_SIZE),
                    desc=f"[子任务 {interlocutor_uid}]",
                ):
                    yield Exporter(message).content_dict

            try:
                with temp_path.open(mode="w", encoding="utf-8") as output_file:
                    for chunk in template.generate(
                        title=html_path.stem,
                        messages=iter_messages(),
                    ):
                        output_file.write(chunk)
                temp_path.replace(html_path)
            except Exception:
                temp_path.unlink(missing_ok=True)
                raise

class BaseExporter:
    def __init__(self, message):
        self.message = message
        self.readable_time = format_message_time(message.time)
        self.contents = []
        self.elements_map = {
            1: Text,
            2: Image,
            3: File,
            4: Voice,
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
                return None
            return self.elements_map[element.type](element).content
        elif element.type == 7:
            result = self._extract_single(element.quotedElement)
            if result:
                result = ("[被引用的消息]" + result)
            else:
                result = ("[被引用的消息]", result)
            return result

        return None

    def _content_dict(self):
        pass

class C2cHtmlExporter(BaseExporter):
    def __init__(self, message):
        super().__init__(message)


    def _content_dict(self):
        self._extract()

        if self.message.sender_flag == 0:
            display_identity = "收"
        elif self.message.sender_flag in (1, 2):
           display_identity = "发"
        elif self.message.sender_flag == 8:
            display_identity = "转发"
        else:
            display_identity = "未知"

        content_str = "\n"

        for content in self.contents:
            content_str += f"{content}\n"

        content_str += "\n"

        content_dict = {"readable_time": self.readable_time,
                        "display_identity": display_identity,
                        "content": content_str}

        return content_dict

class GroupHtmlExporter(BaseExporter):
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

        content_str = "\n"

        for content in self.contents:
            content_str += f"{content}\n"

        content_str += "\n"

        content_dict = {"readable_time": self.readable_time,
                        "display_identity": display_identity,
                        "content": content_str}

        return content_dict