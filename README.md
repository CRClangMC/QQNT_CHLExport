# QQNT 聊天记录导出工具

本项目用于将 QQNT 本地聊天数据库解密并导出为易读、便于处理的文件，并提供私聊聊天记录统计功能。支持私聊和群聊，可导出 TXT、JSON、HTML 格式，并保证了完全本地运行，在多次本地测试验证后确认了几乎为零的账号安全风险。

本项目 V2.2.0_Beta 发布时对应的QQ版本号：电脑 QQNT 9.9.39-56063 (64位)，Andriod QQ 9.3.85.43200， iOS QQ 9.3.55.609

> 请仅处理你本人有权访问的 QQ 账号及数据。导出的聊天记录、图片和语音可能包含个人隐私，请妥善保管，不要未经授权分享。

## 功能

- 导出私聊、群聊记录，可按 QQ 号或群号筛选。
- 导出为 TXT、JSON 或 HTML。
- 尝试关联 QQ 本地缓存中的图片和语音文件。
- 自动化流程可调用随项目提供的 `qq_dump_db.exe` 提取并解密数据库，然后修复聊天数据库并执行导出。
- 支持从 Android 设备通过 adb/root 提取原始数据，并仅使用本地目录完成数据库解密和导出。
- 支持 iOS QQ（同为 NTQQ）本地 `AppDomain-com.tencent.mqq` 数据解密导出，以及 iOS 语音/图片缓存匹配。
- 根据私聊 JSON 记录生成单文件或目录汇总统计。
- 统计关键词在私聊 JSON 里的收发命中条数与占比。
- 把会话 JSON 转成多种版式的 TXT 阅读版。

## 工作原理

项目的处理流程分为以下阶段：

1. **获取并解密本地数据库**：自动化脚本 `auto_run_output.py` 调用 `qq_dump_db/qq_dump_db.exe` 扫描指定 QQ 进程并提取数据库密钥；检测到所需密钥后，由 Python 按页解密数据库，并在 SQLite 校验通过后写入输出。进度条显示当前数据库名称。只导出私聊或群聊时，会跳过不需要的好友或群资料数据库；私聊和群聊消息都位于 `nt_msg.db`，因此该数据库仍会解密。
2. **修复聊天数据库**：运行 `copy_tables_from_corrupt.py`，从提取的聊天数据库中恢复需要的聊天表，并生成可供导出程序读取的数据库。关闭某种聊天导出时会跳过修复对应的消息表。原始提取文件会备份为 `nt_msg_original_corrupt.db`。
3. **读取和筛选消息**：`main.py` 通过 SQLAlchemy 读取数据库，根据配置中的私聊 QQ 号、群号筛选消息，并按时间排序。
4. **转换和写出文件**：导出器解析消息元素（如文字、图片、语音、文件、视频和表情），写出 TXT、JSON 或 HTML 文件；图片和语音缓存位置由配置指定。JSON 导出显示会话总进度及当前会话消息进度，避免为每个会话保留大量进度行。图片缓存全部未命中时才会显示警告；图片链接会回退到数据库中的原图、高清或低清 URL，并将 QQ `/download?appid=...` 相对路径补为完整 URL（若有）。数据库中有图片记录不代表本地一定保留了对应缓存文件；目前网络下载方式已验证无法可靠下载这些图片，不要依赖 URL 恢复图片。
5. **生成统计**：统计脚本读取本项目导出的 JSON 私聊记录，计算消息数量、收发情况、聊天时间跨度等，并生成文本报告；`keyword_stats.py` 可按关键词统计收发命中情况，`json_to_txt.py` 可把 JSON 转成 TXT 阅读版。

手动运行 `main.py` 时，需要提前准备好可读取的数据库目录；一键流程则会执行数据库提取、修复和导出步骤。

## 环境要求

- Windows
- Python 3.11 或更高版本（项目使用标准库 `tomllib`）
- 已登录并运行的 QQNT（使用自动提取流程时）
- 有权读取的 QQ 本地数据目录
- Android 设备（使用 Android 导出时）：已开启 USB 调试并具备 root 权限；未安装 adb 时会自动下载 platform-tools

## 安装

安装 Python 3.11 或更高版本后，在项目根目录打开 PowerShell，直接安装依赖：

```powershell
python -m pip install -r requirements.txt
```

## 使用方法

### 方法一：自动提取并导出（推荐）

确保 QQ 已启动并登录。在项目根目录运行以下命令，并将路径、QQ 号替换为自己的实际值：

在 QQ 中打开 **设置 > 存储管理 > 保存位置 > 聊天消息默认保存到**，将该项显示的路径作为下面命令中的 `<聊天消息默认保存到>`，再接上 `你的QQ号\nt_qq\nt_db`。

```powershell
python auto_run_output.py -qq 你的QQ号 -lock_db_dir "<聊天消息默认保存到>\你的QQ号\nt_qq\nt_db" -output_dir "D:\QQ聊天记录导出" -format json
```

详细方法请阅读auto_run_output.py源码中的首段注释。

`-lock_db_dir` 指向 QQ 的原始数据库目录；`-output_dir` 是导出结果目录。
QQ 保持登录即可；检测到本次导出需要的数据库密钥后，程序会自动停止密钥扫描并继续解密，无需手动关闭 QQ。单个候选进程扫描超过 30 秒仍未找到密钥时，会停止该次扫描并尝试下一个进程。

**注意：**解密密钥会随 QQ 实时状态变化。`-lock_db_dir` 必须指向当前运行中的 QQ 正在使用的数据库；如果指向旧副本或其他未被当前 QQ 使用的数据库，密钥可能不匹配并导致解密失败。

常用筛选参数：

```powershell
# 只导出指定 QQ 号的私聊；未传 -group 时群聊仍按默认配置导出全部
python .\auto_run_output.py -qq 你的QQ号 -lock_db_dir "<聊天消息默认保存到>\你的QQ号\nt_qq\nt_db" -output_dir "D:\QQExport" -c2c "123456,654321" -format json

# 只导出指定群号的群聊
python .\auto_run_output.py -qq 你的QQ号 -lock_db_dir "<聊天消息默认保存到>\你的QQ号\nt_qq\nt_db" -output_dir "D:\QQExport" -group "111111,222222" -format txt

# 只导出群聊，不导出私聊
python .\auto_run_output.py -qq 你的QQ号 -lock_db_dir "<聊天消息默认保存到>\你的QQ号\nt_qq\nt_db" -output_dir "D:\QQExport" -noc2c -format json

# 只导出私聊，不导出群聊
python .\auto_run_output.py -qq 你的QQ号 -lock_db_dir "<聊天消息默认保存到>\你的QQ号\nt_qq\nt_db" -output_dir "D:\QQExport" -nogroup -format txt
```

- 不传 `-c2c` 或 `-group` 时，对应类型默认导出全部；传入逗号分隔的号码可筛选。
- `-noc2c` 和 `-nogroup` 分别关闭私聊、群聊导出，不能同时使用。
- 使用 `-noc2c` 或 `-nogroup` 时，会跳过对应消息表的修复及不需要的好友/群资料数据库解密；两种消息都在 `nt_msg.db`，导出任意一种时仍需解密它。
- 传入 `-withid` 可将私聊文件命名为“昵称（备注）-QQ号”，群聊文件命名为“群名称（备注）-群号”，适用于 JSON、TXT 和 HTML。
- 传入 `-nomedia` 可跳过图片、文件、语音、视频和表情消息内容，不导出这些媒体，也不会创建 `chatpic`、`chatvoice` 媒体目录。
- 如果导出意外中断，可在相同命令参数中加入 `-continue`（也支持 `--continue`）后重新运行。程序会查找并复用已解密数据库；如果数据库解密中断，则尝试从临时分页文件继续。请保留项目下 `output\<QQ号>` 临时目录，不要在续跑前删除。成功完成后临时目录仍按默认行为清理；传入 `-keeptemp` 可保留它。
- `-format` 必填，可用逗号分隔格式，例如 `txt,json`。支持 `txt`、`json`、`html`。
- 默认会清理本次生成的临时解密目录和项目根目录下自动生成的 `config.toml`。添加 `-keeptemp` 可保留它们，便于排查或再次使用。

导出目录中会按 `c2c`（私聊）和 `group`（群聊）分类保存记录；图片、语音等媒体文件可能分别放在 `chatpic`、`chatvoice` 子目录。

JSON、TXT 和 HTML 导出会分批读取消息并逐条写入临时文件，完成后再替换目标文件，减少大聊天记录的内存占用。图片会优先按 QQ 缓存路径直接查找；未命中时才建立缓存索引。图片和语音文件以文件复制方式写出，不会将整个媒体文件读入内存；语音缓存索引会在当前进程中复用。

JSON 中由导出器生成的媒体路径使用相对导出目录的写法并统一为正斜杠，例如 `chatpic/xxx.jpg`、`chatvoice/xxx.silk`；数据库原有的手机侧路径、URL 和聊天正文不会被改写。`chatpic` 中无后缀的缓存文件会根据文件头魔数补上真实扩展名（如 `.jpg`、`.png`、`.gif`、`.webp` 等；无法识别时为 `.bin`）后再复制落盘，不再一律命名为 `.jpg`。

视频仅保留数据库中的路径，不会复制视频文件；日志会汇总语音本地文件和视频路径状态。

### 方法二：Android 直连导出

Android 导出分为两步：先从设备提取原始数据，再由 `auto_run_output.py` 在本地解密并导出。

1. 设备需开启 USB 调试并具备 root 权限。若电脑上没有 `adb`，`android_extract.py` 会自动下载 Google 官方 `platform-tools` 到项目目录下的 `platform-tools/`（支持 Windows、macOS 和 Linux）。检测到多个 Android 设备时会列出设备名称和序列号，输入对应编号即可开始提取。
2. 运行提取脚本（默认输出到 `android_dump`）：

```powershell
python .\android_extract.py -o "D:\AndroidQQDump"
```

脚本使用 `adb exec-out tar` 流式提取 `/data/data/com.tencent.mobileqq` 和 `/storage/emulated/0/Android/data/com.tencent.mobileqq`，并在存在时一并提取 `/storage/emulated/0/Tencent/MobileQQ/chatpic` 与 `/storage/emulated/0/Tencent/MobileQQ/<QQ号>/ptt`（可用 `--no-media` 关闭媒体目录提取）。提取过程不进行任何解密、数据库解析或密钥推导。

提取完成后，输出目录中会包含：

- `extracted/`：普通目录，包含可安全解出的文件，例如 `data/data/com.tencent.mobileqq/databases/nt_db`、`data/data/com.tencent.mobileqq/files/uid` 等。
- `qq_android_full.tar`：全量 tar 归档；无法安全解出的特殊文件、符号链接或路径异常条目仍保留在归档中。
- `manifest.json`：记录设备、归档、解出目录、`nt_db` 路径、媒体目录及跳过条目统计。
- `qq_android_tar.stderr.log`：设备侧 tar 的标准错误输出。

从设备提取前会显示安全提示：QQ 运行时可能持续写入数据库，直接提取可能导致数据库损坏；提取期间将临时禁用 QQ 应用，**QQ 桌面图标会消失，QQ 后台进程会被暂停/停止**。需要输入 `accept` 确认后才会开始提取，tar 传输完成后会自动重新启用 QQ（桌面图标和后台进程恢复）。即使进程被强制结束，也可以随时运行以下命令手动恢复 QQ：

```powershell
python .\android_extract.py -enable_qq -o "D:\AndroidQQDump"
```

`-enable_qq` 会立即重新启用设备上的 QQ；如果检测到同一输出目录下正在运行的提取任务，会通知其停止传输并保留断点（QQ 恢复后传输停止）。`-disable_qq` 可跳过 `accept` 确认，直接禁用 QQ 并开始提取（仍提示：无法绝对保证数据库完整性）。

提取过程会显示进度条。中途中断后重新运行同一命令会自动断点续传：未完成的 tar 保留为 `qq_android_full.tar.part`，已完成的全量归档会被复用并继续解出剩余文件。传入 `-return`（或 `--return`）会忽略已有断点与归档，删除旧的归档和解出目录后从头重新提取。

tar 通过 `adb exec-out` 直接以标准输出流式传输到电脑，不会在手机存储中生成 tar 文件或其他大文件；设备端只进行读取。

3. 使用提取出的数据执行本地解密和导出（不会调用 adb）：

```powershell
python .\auto_run_output.py -android -qq 你的QQ号 -lock_db_dir "D:\AndroidQQDump" -output_dir "D:\QQExport" -c2c -nogroup -format json
```

`-android` 作为开关启用 Android 本地导出；`-qq` 指定 QQ 号。`-lock_db_dir` 现在可传入任意上级目录（例如 `android_dump`、备份总目录、`com.tencent.mobileqq` 包目录、`databases\nt_db`、具体 `nt_qq_<hash>` 等），程序会递归查找以下结构并自动选择账号：

```text
Android 数据目录/
├── databases/nt_db/
│   └── nt_qq_<hash>/nt_msg.db
└── files/uid/
    └── <QQ号>###<QUID>
```

多个 `nt_qq_*` 账号目录会按 `-qq` 对应的 `files/uid/<QQ号>###<QUID>` 及 `gpro_v1-6_u_<QUID>.db` 自动匹配；程序还会用已知 QUID 逐页探测各账号的 `nt_msg.db` 以自动消歧，多个副本同时匹配时选择 `nt_msg.db` 最新修改的目录。缺失 QUID 材料时可用 `-android_uid` 手动指定。

并支持 `-output_dir`、`-c2c`、`-group`、`-noc2c`、`-nogroup`、`-format`、`-withid`、`-nomedia`、`-continue`、`-keeptemp` 等原有参数。旧用法 `--android "<nt_db目录>"` 仍保留兼容。如果 `-lock_db_dir` 指向的 `android_dump` 目录中只有 `qq_android_full.tar` 或未完成的 `.part`，程序会提示先重新运行 `android_extract.py` 完成解出。

Android 分支会自动从 `files/uid` 下的 `<QQ号>###<QUID>` 文件名或 `nt_db` 中的 `gpro_v1-6_u_<QUID>.db` 识别 QUID；按 `md5(md5(QUID)+token)` 生成口令，再以数据库正文前 16 字节为 salt 执行 PBKDF2-HMAC-SHA512（4000 次）得到 AES-256-CBC 逐页解密密钥。`gpro` 数据库（`Guild DB` 头）会被跳过；若存在 `-wal` 文件，会按 WAL 帧自行回放并修正数据库页数和 page1 的页数记录。`nt_msg.db` 解密后仍由 `copy_tables_from_corrupt.py` 修复，原库会保留为 `nt_msg_original_corrupt.db`。自动生成的 `config.toml` 为无 BOM 的 UTF-8。

若不是由 `android_extract.py` 标准提取出的数据库，可使用以下手动参数直接指定 QUID、token 或密钥/口令：

- `-android_uid QUID`：手动指定 QUID，跳过 `files/uid` 和 `gpro` 文件名识别。
- `-android_token TOKEN`：手动指定 8 字节 token（8 个 ASCII 字符或 16 位十六进制），覆盖数据库头中的 token。
- `-android_key KEY`：手动指定密钥。64 位十六进制按原始 AES 密钥使用；其他字符串按 SQLCipher 口令（PBKDF2-HMAC-SHA512，4000 次）使用；也支持 `数据库名=密钥` 形式，可重复指定。`raw:`/`pass:` 前缀可强制指定类型。
- `-android_passphrase PASSWORD`：所有数据库使用指定 SQLCipher 口令。
- `-android_key_map keys.json`：从 JSON 文件读取密钥映射；键可为数据库文件名、库名或数据库正文 16 字节 salt 的十六进制，值可为原始密钥（64 位十六进制）或 SQLCipher 口令。兼容桌面 `key_map.json` 的 `{"key_map": {"salt": "key"}}` 结构。

示例：

```powershell
python .\auto_run_output.py -android -qq 你的QQ号 -lock_db_dir "D:\AndroidQQDump\extracted\data\data\com.tencent.mobileqq\databases\nt_db" -output_dir "D:\QQExport" -format json -android_uid "u_你的QUID" -android_key "64位十六进制原始密钥"

python .\auto_run_output.py -android -qq 你的QQ号 -lock_db_dir "D:\AndroidQQDump\extracted\data\data\com.tencent.mobileqq\databases\nt_db" -output_dir "D:\QQExport" -format json -android_key "nt_msg.db=64位十六进制密钥" -android_key "profile_info.db=SQLCipher口令"
```

### 方法三：iOS 本地导出

iOS QQ 也是 NTQQ，数据库包装头、密钥推导（`pass = md5(md5(QUID)+token)`，`PBKDF2-HMAC-SHA512(pass, salt=body[:16], 4000, 32)`）、逐页 AES-256-CBC 解密、WAL 回放、`gpro` 跳过和 `nt_msg.db` 修复流程与 Android 完全一致，只是目录结构和媒体路径不同。

iOS 数据布局示例：

```text
AppDomain-com.tencent.mqq\
  Documents\QQNT\DB\nt_db\nt_qq_<hash>\*.db       ← 数据库目录
  Documents\QQNT\Data\nt_data\nt_qq_<hash>\...    ← Emoji 等数据
  Documents\<QQ号>\accountInfo.data                ← 含 QUID
  Documents\contents\<QQ号>\OLSSimpleInfo\currentInfo ← 也含 QUID
  Library\Preferences\com.tencent.mqq.plist        ← 也可能含 QUID
  Documents\<QQ号>\Audio\                           ← 语音缓存
  Documents\<QQ号>\Image\ / image_thumbnail_flash\ / Documents\cache_url_image\ ← 图片缓存候选
```

导出命令：

```powershell
python .\auto_run_output.py -ios -qq 你的QQ号 -lock_db_dir "D:\iOSQQDump\" -output_dir "D:\QQExport" -c2c -nogroup -format json
```

- `-ios` 启用 iOS 本地导出；即使不传 `-ios`，当 `-lock_db_dir` 具备 `AppDomain-com.tencent.mqq` 或 `Documents\QQNT\DB\nt_db` 结构时也会自动识别。
- `-lock_db_dir` 可传任意上级目录（`AppDomain-com.tencent.mqq`、其下 `Documents\QQNT\DB\nt_db`、某个 `nt_qq_<hash>`、或包含 `AppDomain-com.tencent.mqq` 的备份总目录等），程序会递归查找：

```text
AppDomain-com.tencent.mqq/
├── Documents/QQNT/DB/nt_db/
│   └── nt_qq_<hash>/nt_msg.db
└── Documents/<QQ号>/accountInfo.data
```

若 `nt_db` 下有多个 `nt_qq_*` 账号目录，会优先用其中的 `gpro_v1-6_<QQ号>.db` 文件名匹配 `-qq`，并结合 `Documents\<QQ号>\accountInfo.data`、`contents\<QQ号>\OLSSimpleInfo\currentInfo` 等文件中的 QUID 探测各账号 `nt_msg.db` 自动消歧；多个副本同时匹配时选择 `nt_msg.db` 最新修改的目录，也支持通过 `-android_uid` 指定 QUID 辅助识别。
- QUID 自动解析顺序：`Documents\<QQ号>\accountInfo.data` → `Documents\contents\<QQ号>\OLSSimpleInfo\currentInfo` → `Library\Preferences\com.tencent.mqq.plist` → `-android_uid`。QUID 按定长正则 `u_[A-Za-z0-9_-]{22}` 提取；`gpro_v1-6_<QQ号>.db` 只会把 QQ 号映射到目录，不会被误当成 QUID。
- `-qq`、`-android_uid`、`-android_token`、`-android_key`、`-android_passphrase`、`-android_key_map`、`-output_dir`、`-c2c`、`-group`、`-noc2c`、`-nogroup`、`-format`、`-withid`、`-nomedia`、`-continue`、`-keeptemp` 等参数与 Android 模式共用。
- 语音源目录为 `Documents\<QQ号>\Audio\`，按文件名（去扩展名后忽略大小写等于语音元素 `fileName` 的 32 位 MD5）匹配；SILK 文件（含 `\x02#!SILK_V3` 头）会输出为 `chatvoice\<md5>.silk`。
- iOS 图片元素通常没有本地 `imageFilePath`，而是 `md5HexStr` / `originImageMd5` / `fileName` 加网络 URL。程序会递归扫描图片源目录，按「文件名中包含 32 位十六进制 MD5（忽略大小写）」建立索引，兼容 `<md5>.jpg`、`<md5>`、`<md5>_198.png` 等命名；命中后按文件头魔数确定扩展名并复制为 `chatpic\<md5>.<ext>`，JSON 中写相对路径。找不到本地缓存时只保留数据库提供的 URL，不会联网下载，也不会因此报错或返回非零退出码。
- 因 iOS 聊天图片缓存可能不在 AppDomain 内（例如位于 AppGroup / Library\Caches），可用 `--ios-pic-source` 额外指定图片缓存目录，可多次使用：

```powershell
python .\auto_run_output.py -ios -qq 你的QQ号 -lock_db_dir "D:\iOSQQDump\AppDomain-com.tencent.mqq" -output_dir "D:\QQExport" -format json --ios-pic-source "D:\iOSQQDump\AppGroup\Library\Caches" --ios-pic-source "D:\iOSQQDump\AppDomain-com.tencent.mqq\Library\Caches"
```

- 视频仍只保留数据库路径/URL；`CustomFace` 系列表情暂不复制。

### 方法四：使用配置文件手动导出

1. 将 `example.toml` 复制为自己的配置文件（例如 `config.toml`）。
2. 编辑配置，设置数据库目录、媒体目录、输出目录、筛选条件和输出格式。
3. 确认 `db_path` 指向包含所需解密数据库文件（例如 `nt_msg.db`）的目录。
4. 在项目根目录运行：

```powershell
python .\main.py .\config.toml
```

配置示例：

```toml
db_path = ".\\databases\\"
pic_path = ".\\chatpic\\"
pic_source_path = ".\\nt_data\\Pic\\"
voice_path = ".\\chatvoice\\"
voice_source_paths = [".\\nt_data\\Ptt\\", ".\\Audio\\"]
output_path = ".\\output\\"

c2c_filters = [123456, 654321]
export_c2c = true
group_filters = [111111, 222222]
export_group = true
output_format = ["txt", "json"]
```

- `c2c_filters`、`group_filters` 为空数组时，导出所有对应类型的会话。
- `export_c2c`、`export_group` 控制是否导出私聊和群聊。
- `output_format` 支持 `txt`、`json`、`html`，可以选择一种或多种。
- 可选配置 `with_id = true` 为导出文件名添加会话QQ号码；`export_media = false` 跳过图片、文件、语音、视频和表情消息内容及媒体文件生成。
- `pic_source_path`、`voice_source_paths` 用于查找 QQ 原始媒体缓存；找不到对应缓存时，文本记录仍可导出，但媒体内容可能无法还原。iOS 模式自动生成的配置还会写入 `pic_source_paths = [...]`（可包含多个图片源目录），手动配置时也可使用。图片缓存索引同时支持 Android 的 `Cache_<crc64>` / `<md5><ext>` 命名和 iOS 的「文件名含 32 位 MD5」命名。

## 聊天记录统计

统计脚本以本项目导出的 **JSON 私聊文件** 为输入。

统计单个私聊 JSON 文件：

```powershell
python .\chat_history_stats.py "D:\QQExport\c2c\联系人.json"
```

统计文本会保存到同一目录下的 `联系人_时光统计.txt`。

汇总指定目录下的 JSON 文件：

```powershell
python .\chat_history_stats_all.py "D:\QQExport\c2c"
```

汇总结果写入输入目录中的 `QQ时光统计局_全部统计.txt`。也可以使用交互式批处理文件：

```powershell
& ".\统计聊天记录(私聊).bat"
& ".\导出全部聊天统计.bat"
```

两个批处理都支持把 JSON 文件或目录直接拖到图标上，也支持一次拖入多个；`导出全部聊天统计.bat` 拖入目录内的某个 JSON 时统计该 JSON 所在目录。

统计时会跳过时间无法解析或明显无效（如 `未知时间`、0 时间戳）的消息，并在报告里标注被跳过的条数；`direction` 为 `未知` 的消息（旧版导出、系统提示等）不计入收发统计，若整个会话都没有收发方向，则按全部消息统计。路径包含中文、空格或括号时可直接使用。

## 关键词统计

`keyword_stats.py` 统计某个字符/关键词在私聊 JSON 里出现了多少条「收」、多少条「发」，并给出占比：

```powershell
python .\keyword_stats.py "哈哈" --dir "D:\QQExport\c2c"
python .\keyword_stats.py "表情" --dir "D:\QQExport\c2c" --top 20
python .\keyword_stats.py --file "D:\QQExport\c2c\联系人.json" "哈哈"
python .\keyword_stats.py "abc" --dir "D:\QQExport\c2c" -i
```

- `--dir` 指定统计目录；不传时默认统计脚本所在目录下所有 `export_*\c2c\*.json`（导出目录不在项目目录内，所以通常要显式传 `--dir`）。
- `--file` 只统计单个 JSON 文件；`-i` 忽略大小写；`--top N` 列出命中条数最多的前 N 个会话（目录模式默认 15，单文件模式默认不列）。
- 也可以把单个私聊 JSON 拖到 `统计关键词.bat` 上，按提示输入要统计的字符/关键词。

统计口径：

- 「命中消息」按消息条数计，括号里的「出现 N 次」是该方向内关键词的实际出现次数（一条消息里出现多次只算 1 条命中）。
- 占比 = 该方向命中条数 / 全部命中条数；「占各方向全部消息的比例」= 该方向命中条数 / 该方向的消息总数。
- 匹配范围是一条消息 `contents` 里的所有字符串，包含类型标签本身（`[图片]`、`[表情]` 等），所以搜「表情」也会命中 `[表情]` 标签。
- `direction` 为 `未知` 的消息（旧库导出、系统提示等）单列一行，不并入收/发；群聊 JSON 没有方向字段，会全部落在「未知」。

## 阅读版（JSON 转 TXT）

`json_to_txt.py` 把导出的会话 JSON 转成便于阅读的 TXT，支持 3 种版式：

```powershell
python .\json_to_txt.py "D:\QQExport\c2c\联系人.json" --style fancy
python .\json_to_txt.py --dir "D:\QQExport\c2c" -o 阅读版 --style all
```

- `--style simple`：一行一条，时间 + `[收]`/`[发]` + 内容；`standard`：按日期分节 + 类型标签；`fancy`：方框标题、日期星期、图标与类型/方向统计；也可以写 `all` 或 `simple,fancy`。
- 输出与 JSON 同目录、文件名为 `<同名>.<版式>.txt`；`--dir` 批量转换整个目录，`-o` 指定输出目录，群聊用 `--me <QQ号>` 按 `sender_qq` 区分收发。
- 图片、视频等条目在缓存未命中时只剩一条 http 链接（`multimedia.nt.qq.com.cn/download?...` 这类无法下载的占位地址），阅读版会丢弃链接只保留 `[图片]` 之类的类型标记；文本消息里的链接会原样保留。
- 也可以把 JSON 拖到 `转TXT阅读版.bat` 上，再按提示选择版式。

## 常见问题

- **提示找不到 QQ 主进程或数据库解密失败**：确认 QQNT 已启动并登录；检查 `-qq` 与 `-lock_db_dir` 是否对应同一账号。失败日志会列出尝试的 PID、失败阶段、页数和具体原因；若提示密钥不匹配、文件页长度异常或 SQLite 校验失败，请检查数据库目录、续跑临时文件及 QQ 进程状态。
- **数据库路径包含中文时解密失败**：自动导出会为 `qq_dump_db.exe` 创建临时 ASCII 路径联接来访问原数据库目录；请确认 PowerShell 可用，并允许在项目临时目录或系统临时目录中创建目录联接。
- **图片或语音没有导出/显示**：检查配置中的 QQ 媒体缓存源目录是否正确，以及缓存文件是否仍存在。图片缓存未命中时，日志会显示未命中数量和源目录；JSON/HTML 仅在数据库提供 URL 时显示远程图片链接。目前网络下载方式已验证无法可靠下载图片。
- **使用手动导出时报数据库文件不存在**：检查 `db_path` 是否指向包含数据库文件的目录，而不是某个单独的 `.db` 文件。
- **统计脚本跳过文件**：统计功能面向私聊 JSON；群聊 JSON 没有收发方向字段，`direction` 会按“未知”统计，收发分类和抽样里的发送者会显示为“未知”。时间无法解析或明显无效（`未知时间`、0 时间戳）的消息会被跳过并在报告中标注条数；只有整个文件都没有可用消息时才会跳过该文件。
- **更新后本项目失效**：若QQ更新后本项目不可用，请等待本项目与qq_dump_db更新后重试。

## 鸣谢

- [Tealina28/QQNT_Export](https://github.com/Tealina28/QQNT_Export)
- [xiwangly2/qq_dump_db](https://github.com/xiwangly2/qq_dump_db)

感谢以上开源项目及其作者的工作与分享。本项目在相关工作基础上进行了修改和适配，并且优化了一些可视化逻辑和运行速度；请同时遵循各项目自身的许可协议及使用说明。

## 许可证

本项目采用 [MIT License](./LICENSE)。鸣谢中提及的第三方项目及随项目提供的工具仍分别遵循其各自的许可协议。
