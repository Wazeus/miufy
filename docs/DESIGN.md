# Miufy 技术设计文档

> **项目名称**：`miufy`（UI 显示名：`Miufy`）
> **版本状态**：v1.0（M1–M3 已全部实现、测试通过并部署至飞牛 NAS）
> **更新日期**：2026-12-13
> **参考灵感**：`xhongc/music-tag-web` V1

---

## 1. 项目定位与设计原则

### 1.1 产品定位

`miufy` 是一款面向 NAS / Homelab 用户的**自托管 Docker 在线音乐标签刮削与曲库整理工具**（参考 `music-tag-web` V1 定位）。它专注于把本地散乱的音频文件整理为元数据完整、封面歌词齐全、目录结构规范的高质量曲库。

### 1.2 核心设计原则

1. **纯粹专注**：聚焦“标签读写 + 多源刮削 + 自动化整理 + 音频工具箱”，不膨胀为重型流媒体平台。
2. **完全独立解耦**：仅负责管理本地文件系统，**不内置 Subsonic 等流媒体服务端，也不耦合 Navidrome / Jellyfin 的扫库 API 或 Webhook**；下游播放器自行通过文件系统定时扫库即可获得整理结果。
3. **单容器轻量部署**：内置 FastAPI 后端、Vue 3 静态前端、SQLite（WAL）、进程内异步任务队列以及 `ffmpeg` / `fpcalc`，无需额外维护 Redis / MySQL / Celery 容器。
4. **安全与可逆优先**：默认采用“高置信度自动整理 + 低置信度人工审核”双轨分流；标签改写采用轻量元数据快照支持一键回滚；涉及删除、去重淘汰、分轨源文件的操作一律先移入 `/data/trash` 隔离回收区。
5. **对齐真实曲库**：目录结构、附属文件命名、排除规则、文件权限与大小写目录治理均基于飞牛 NAS `/vol1/1000/Music` 实测情况设计。

### 1.3 非目标（Non-Goals）

- 不实现 Subsonic / OpenSubsonic API 或面向移动端的音乐流媒体客户端对接。
- 不实现音乐下载器或 P2P/网盘抓取功能。
- 不实现多租户权限体系（仅面向个人/家庭单管理员使用）。
- 不直接调用或修改 Navidrome / Jellyfin 数据库与配置。

### 1.4 质量与性能目标

| 维度 | 目标指标 |
| :--- | :--- |
| 单容器常驻内存 | 空闲 ≤ 150 MB，批量刮削（并发 4）≤ 400 MB |
| 曲库扫描速度 | 1,200 首曲目全量索引 ≤ 15 秒（增量扫描 ≤ 2 秒） |
| 自动整理安全性 | 误匹配率尽可能低（默认阈值 `≥ 85` 分才自动落盘，其余进入审核队列） |
| 数据安全 | 任意路径遍历均被拒绝；写标签前自动保存快照；破坏性文件操作默认进隔离回收区 |
| 跨平台镜像 | 同时支持 `linux/amd64` 与 `linux/arm64` |

---

## 2. 目标环境与曲库规范（对齐飞牛 `/vol1/1000/Music`）

### 2.1 实测基准环境

通过只读检查飞牛 NAS（`fnos`）的 `/vol1/1000/Music`，得到以下基准特征：

- **宿主机架构**：`x86_64`（镜像同时构建 `amd64` 与 `arm64`）
- **目录属主与权限**：`1000:1001`（NAS 普通用户与用户组），容器通过 `PUID` / `PGID` / `UMASK` 动态对齐
- **曲库规模与格式分布**：约 1,200 首（`1041 flac`、`153 mp3`、`3 ape`），覆盖**华语、日语/ACG、欧美**三类语种
- **现实痛点**：Linux 文件系统区分大小写，存在同名歌手分裂目录（如 `Beyond` 与 `BEYOND`）；目录内混有非音乐目录与临时/脚本文件（如 `attachments/`、`_cleanup_report/`、`*.db`、`*.csv`、`*.py`、`*.pyc`）

### 2.2 目录结构与附属文件规范

默认整理模板（支持在后台设置中自定义变量组合）：

```text
{artist}/{album}/{artist} - {title}.{ext}
```

实际落盘示例（与 `/vol1/1000/Music` 现有风格完全一致）：

```text
/music/
├── 周传雄/
│   ├── artist.jpg                         # 歌手图（缺失且源有图时自动补全，可开关）
│   ├── cover.jpg                          # 歌手目录封面（可开关）
│   ├── folder.jpg                         # 歌手目录兼容图（可开关）
│   └── 蓝色土耳其/
│       ├── cover.jpg                      # 专辑封面（必填附属文件）
│       ├── album.jpg                      # 专辑封面兼容副本（同步写入）
│       ├── 周传雄 - 青花.flac             # 内嵌标签 + 内嵌封面 + 内嵌 LYRICS
│       ├── 周传雄 - 青花.lrc              # 外置同级歌词（与内嵌双写）
│       ├── 周传雄 - 蓝色土耳其.flac
│       └── 周传雄 - 蓝色土耳其.lrc
└── 阿兰/
    └── 花千骨 电视原声带/
        ├── cover.jpg
        ├── album.jpg
        ├── 阿兰 - 千古.flac
        └── 阿兰 - 千古.lrc
```

可用模板变量：`{album_artist}`、`{artist}`、`{album}`、`{year}`、`{disc}`、`{track}`、`{title}`、`{ext}`。其中 `{album_artist}` 为空时自动回退至 `{artist}`；多碟专辑可在自定义模板中选用 `CD{disc}/`。

### 2.3 默认排除规则

扫描器、监听器与整理器默认跳过以下目录与文件（后台可编辑扩展）：

- **目录**：`attachments`、`_cleanup_report`、`@eaDir`、`#recycle`、`.miufy_trash`、以及所有以 `.` 开头的隐藏目录
- **文件通配**：`.*`、`*.db`、`*.csv`、`*.py`、`*.pyc`、`*.tmp`、`*.part`、`*.crdownload`

### 2.4 歌词与封面写入策略

- **歌词双写**：同时写入音频文件内嵌标签（如 FLAC `LYRICS`、MP3 `USLT`）与同级外置 `{artist} - {title}.lrc`。
- **双语歌词**：外语歌曲默认合并“原文 + 中文译文”同步时间轴（后台可一键切换为仅原文）。
- **专辑与歌手图片**：专辑目录同步维护 `cover.jpg` 与 `album.jpg`（若原图非 JPEG，按需规范转换或保持扩展名兼容配置，默认统一输出高质量 JPEG）；歌手目录按开关自动补齐 `artist.jpg`、`cover.jpg`、`folder.jpg`。
- **自动整理默认写入模式**：**智能补全（Smart Fill-Missing）**——仅补齐缺失的标签、封面与歌词，不贸然覆盖文件原有的非空核心字段；在 Web 端手动或批量刮削时，支持选择“智能补全 / 按字段覆盖 / 全量覆盖”。

---

## 3. 系统总体架构与技术栈

### 3.1 总体架构图

```mermaid
flowchart TB
    Browser["Web UI (Vue 3 + Tailwind + Naive UI)"]
    API["FastAPI Service (REST + SSE + HTTP Range)"]
    Auth["Auth Guard (JWT Cookie / LAN Bypass)"]
    Queue["In-Process Async Task Queue"]
    Watcher["Hybrid Watcher (inotify + Polling + Debounce)"]
    TagEngine["TagEngine (mutagen Unified Metadata)"]
    Scraper["ScraperEngine (Multi-Source + Scoring + Fusion)"]
    Organizer["Organizer (Template + Sidecars + Case Merge)"]
    Tools["Toolbox (Fingerprint + Clean + FFmpeg + Dedup)"]
    DB["SQLite WAL (/data/miufy.db)"]
    MusicFS["Music Volume (/music & optional /inbox)"]
    DataFS["Data Volume (/data/cover_cache & /data/trash)"]
    Providers["External Sources (NetEase / QQ / Kugou / iTunes / MB / AcoustID / LRCLIB)"]

    Browser --> API
    API --> Auth
    Auth --> Queue
    Auth --> TagEngine
    Auth --> DB
    Watcher --> Queue
    Queue --> Scraper
    Queue --> Organizer
    Queue --> Tools
    Scraper --> Providers
    Scraper --> DB
    Organizer --> TagEngine
    Organizer --> MusicFS
    Organizer --> DataFS
    Tools --> TagEngine
    Tools --> MusicFS
    Tools --> DataFS
    Queue --> API
```

### 3.2 技术栈选型

| 层级 | 组件 | 说明 |
| :--- | :--- | :--- |
| **后端框架** | Python 3.12 + FastAPI + Uvicorn | 异步 I/O 友好、类型契约清晰、易于承载 HTTP Range 与 SSE |
| **ORM 与迁移** | SQLAlchemy 2.0 (`aiosqlite`) + Alembic | 异步 SQLite 访问与平滑数据库表结构升级 |
| **校验与网络** | Pydantic v2 + `httpx` | 统一数据结构校验、连接池、代理与超时/重试控制 |
| **音频标签** | `mutagen` | 全格式音频元数据与内嵌封面/歌词读写 |
| **图像处理** | `Pillow` | 封面尺寸检测、分辨率比较、JPEG 规范化与缩略图缓存 |
| **文件监听** | `watchdog` + `asyncio` 轮询兜底 | 兼容 NAS 挂载与网络文件系统的实时监听 |
| **中文与编码** | `opencc-python-reimplemented` + `charset-normalizer` | 繁简转换与 CUE/LRC 多编码自动识别 |
| **音频指纹** | `asyncio` 子进程 `fpcalc -json` + `httpx` | 基于 `libchromaprint-tools` 提取声纹并直连 AcoustID API（不依赖 `pyacoustid`） |
| **音视频处理** | `ffmpeg` / `ffprobe` | CUE 分轨、格式转码、技术参数读取与试听按需转码 |
| **前端框架** | Vue 3 (`<script setup>`) + TypeScript + Vite | 轻量响应式单页应用 |
| **状态与路由** | Pinia + Vue Router | 模块化状态管理与视图切换 |
| **UI 与性能** | Tailwind CSS v4 (`@tailwindcss/vite`) + Naive UI + `lucide-vue-next` + `@tanstack/vue-virtual` | 暗/亮主题、表格表单组件、集中图标导出（`src/components/icons.ts`）、大目录虚拟滚动 |
| **存储与队列** | SQLite (WAL) + 进程内 `asyncio.Queue` | 单容器零外部中间件依赖 |
| **容器运行** | 多阶段 Dockerfile + `gosu` | Node 构建前端 -> Python slim 运行时，支持 `PUID`/`PGID`/`UMASK`/`TZ` |

### 3.3 规划仓库目录结构

```text
miufy/
├── backend/
│   ├── alembic/                    # 数据库迁移脚本
│   ├── app/
│   │   ├── main.py                 # FastAPI 入口、生命周期、静态资源托管
│   │   ├── config.py               # 环境变量与运行配置
│   │   ├── db.py                   # SQLite WAL 初始化与 Session 工厂
│   │   ├── models/                 # SQLAlchemy 数据模型
│   │   ├── schemas/                # Pydantic 请求/响应模型
│   │   ├── api/                    # REST 路由、SSE 事件流、Range 试听端点
│   │   ├── core/
│   │   │   ├── auth.py             # scrypt 密码哈希、hmac 校验、JWT HS256 Cookie、限流、免密开关
│   │   │   ├── path_guard.py       # 路径安全校验（防目录穿越）
│   │   │   ├── queue.py            # 进程内异步任务队列与并发池
│   │   │   └── events.py           # SSE 事件总线
│   │   ├── engines/
│   │   │   ├── tag_engine.py       # mutagen 全格式标签读写与快照钩子
│   │   │   ├── scanner.py          # 异步卸载曲库扫描器（os.walk + tag_engine）
│   │   │   ├── scraper/            # 插件化多源刮削器
│   │   │   │   ├── base.py         # BaseScraperProvider 抽象接口
│   │   │   │   ├── registry.py     # 源注册、优先级与限流调度
│   │   │   │   ├── scoring.py      # 0-100 置信度评分与字段融合
│   │   │   │   ├── lyrics.py       # LRC 解析、清洗与双语时间轴合并
│   │   │   │   └── providers/      # netease / qq / kugou / itunes / musicbrainz / lrclib
│   │   │   ├── watcher.py          # watchdog + 定时轮询 + 基线快照 + 防抖 + 自事件抑制
│   │   │   ├── organizer.py        # 模板渲染、附属文件落盘、大小写目录复用、原子移动
│   │   │   ├── fingerprint.py      # fpcalc + AcoustID + 中文源二次补全
│   │   │   ├── llm_scraper.py      # OpenAI 兼容大模型 Tool-Calling 联网查证刮削（人工审核后写入）
│   │   │   ├── cleaner.py          # OpenCC 繁简、正则清洗、Dry-Run、歌手目录归并
│   │   │   ├── ffmpeg_tools.py     # CUE 编码识别与分轨、批量转码、试听流转码
│   │   │   ├── ncm_engine.py       # 网易云 .ncm 纯 Python 解密与挂载目录批量解密
│   │   │   └── dedup.py            # 三维去重匹配与音质评分
│   │   └── services/
│   │       ├── settings_service.py # 配置读写与敏感字段掩码脱敏
│   │       ├── history_service.py  # 轻量快照与单条/批量一键回滚
│   │       └── trash_service.py    # /data/trash 隔离回收区管理
│   ├── pyproject.toml
│   └── tests/                      # 后端单元与集成测试（9 个测试文件 / 27 用例）
├── frontend/
│   ├── src/
│   │   ├── api/                    # Fetch 封装与 SSE 客户端
│   │   ├── stores/                 # Pinia stores（auth/library/reviews/tasks/settings/theme/player）
│   │   ├── router/
│   │   ├── layouts/                # MainLayout 响应式三栏工作台骨架
│   │   ├── views/                  # Login / Setup / Workbench / Reviews / Toolbox / Tasks / History / Settings
│   │   └── components/             # icons.ts / MiniPlayer / FolderTree / TrackInspector / ScrapeModal / OrganizePreviewModal / BatchEditModal
│   ├── package.json
│   └── vite.config.ts
├── docker/
│   ├── Dockerfile                  # 多阶段构建（amd64/arm64）
│   ├── entrypoint.sh               # PUID/PGID/UMASK/TZ + gosu 启动脚本（纯 Unix LF）
│   ├── docker-compose.yml          # 通用部署模板（含 watchtower 排除标签）
│   └── .env.example                # 环境变量覆盖示例
├── docs/
│   └── DESIGN.md                   # 本文档
└── README.md
```

---

## 4. 核心子系统详细设计

### 4.1 全格式音频标签引擎（`TagEngine`）

统一抽象内部数据结构：`TrackMetadata`（业务标签：title、artist、artists、album、album_artist、date、year、track_number、track_total、disc_number、disc_total、genre、lyrics、comment、isrc、musicbrainz_recording_id、cover_bytes/mime）与 `AudioTechInfo`（技术属性：format、duration_ms、bitrate_kbps、sample_rate_hz、bit_depth、channels、lossless、file_size）。

| 格式 | 容器标签标准 | 标题 / 艺术家 / 专辑 | 专辑艺术家 | 歌词字段 | 内嵌封面 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `FLAC` / `OGG` / `OPUS` | Vorbis Comment | `TITLE` / `ARTIST` / `ALBUM` | `ALBUMARTIST` | `LYRICS` | FLAC `Picture` / Vorbis `METADATA_BLOCK_PICTURE` |
| `MP3` | ID3v2.3 / v2.4 | `TIT2` / `TPE1` / `TALB` | `TPE2` | `USLT` | `APIC`（type=3） |
| `M4A` / `MP4` | MP4 atoms | `©nam` / `©ART` / `©alb` | `aART` | `©lyr` | `covr` |
| `APE` / `WV` / `MPC` | APEv2 | `Title` / `Artist` / `Album` | `Album Artist` | `Lyrics` | `Cover Art (Front)` |
| `WAV` / `AIFF` | RIFF/AIFF ID3 | `TIT2` / `TPE1` / `TALB` | `TPE2` | `USLT` | `APIC` |
| `WMA` | ASF | `Title` / `Author` / `WM/AlbumTitle` | `WM/AlbumArtist` | `WM/Lyrics` | `WM/Picture` |
| `DSF` / `DFF` | ID3v2（DSF） | `TIT2` / `TPE1` / `TALB` | `TPE2` | `USLT` | `APIC` |

**安全写入流程**：
1. 写入前读取原文件 `TrackMetadata` 与原内嵌封面字节（计算 SHA-256 存入 `/data/cover_cache/<hash>`）。
2. 将修改前的快照写入 `operation_logs` 表（仅元数据 JSON + 封面哈希，不复制整首音频）。
3. 写入音频标签后，校验文件大小与可读性，并更新 `tracks` 表记录与 `last_op_id`。
4. 对于同级 `.lrc` 与 `cover.jpg` / `album.jpg`，采用“写临时文件 -> `os.replace` 原子替换”策略，避免半写入损坏。

### 4.2 多源插件化刮削与融合引擎（`ScraperEngine`）

#### 插件抽象契约（`BaseScraperProvider`）

每个刮削源实现统一接口：`search_tracks(query)`、`get_track_detail(source_id)`、`get_lyrics(source_id)`、`get_cover(source_id)`、`get_artist_image(artist_name)`（可选），并声明自身的 `capabilities`（元数据/封面/歌词/歌手图）、`rate_limit_qps` 与健康状态。

#### 内置 6 大数据源与职责

| 数据源 | 主要定位 | 优势能力 | 备注 |
| :--- | :--- | :--- | :--- |
| **NetEase（网易云）** | 华语 / 日语 ACG 主力 | 标签、高清封面、同步歌词+中文翻译、歌手图 | 可选配置 Cookie 提升稳定性 |
| **QQ Music（QQ音乐）** | 华语 / 港台主力 | 正版曲库全、专辑发行日期准确、双语歌词 | 免 Cookie 主链路：`smartbox_new.fcg` + 批量 `u.y.qq.com/cgi-bin/musicu.fcg`（`get_song_detail_yqq` / `GetPlayLyricInfo`）；配置 Cookie 时走 `DoSearchForQQMusicDesktop` |
| **Kugou（酷狗）** | 华语老歌 / 补充源 | 偏冷门中文歌曲覆盖率高、精确 LRC | 作为中文补充与交叉验证 |
| **iTunes / Apple Music** | 欧美 / 日语 / 高清封面 | 官方标准接口、高分辨率方图封面（可拉 1200px+） | 稳定免鉴权 |
| **MusicBrainz + AcoustID** | 权威元数据与声纹 | ISRC、标准发行年份/曲目号、声纹反查 | 严格遵守 1 req/s 限流 |
| **LRCLIB** | 外语歌词兜底 | 开源免费同步歌词库 | 当中系源无歌词时兜底 |

所有源均支持在后台独立开关、拖拽/设置优先级、配置并发速率、独立 HTTP 代理、超时重试以及 `scraper_cache` 缓存（默认 TTL 7 天，手动强制刷新可跳过）。

#### 置信度评分模型（0–100 分）

| 评分维度 | 权重 | 计分规则说明 |
| :--- | :--- | :--- |
| **标题相似度** | 35 | 清洗括号后缀（如 `Live`、`Remix`、`伴奏`）后计算标准化编辑距离与 Token 匹配度 |
| **艺术家相似度** | 25 | 支持多歌手拆分（`/`、`&`、`、`）与简繁归一化比较 |
| **时长匹配度** | 20 | 差值 `≤ 2s` 满分；`≤ 5s` 扣 4 分；`≤ 10s` 扣 10 分；`> 15s` 大幅扣分 |
| **专辑相似度** | 12 | 若原文件/路径含专辑线索则比对，无专辑线索时按中性基准分折算 |
| **声纹/ISRC 加成** | 8 | 若由 AcoustID 命中或 ISRC 完全一致，直接给予高置信度加分 |

#### 字段融合与双语歌词合并

- **融合规则**：优先取最高置信度候选的核心字段；若某字段缺失（如封面分辨率 `< 600px`、无歌词、无年份、无歌手图），自动按源优先级向其他高分候选补齐（例如：网易云出标签与双语歌词，iTunes 补 1200px 高清封面）。
- **双语歌词合并**：按时间戳容差（默认 `±300ms`）将原文行与中文译文行对齐，统一输出标准 LRC 时间轴格式；若无译文则回退原文歌词；设置关闭双语时仅写入原文。
- **写入策略**：
  - `fill_missing`（自动整理默认）：仅填充目标为空的字段、缺少的封面与歌词。
  - `overwrite_selected`（手动刮削可选）：仅覆盖用户在界面勾选的字段。
  - `overwrite_all`（手动刮削可选）：全量覆盖为刮削融合结果。

### 4.3 混合监听与自动整理流水线（`Watcher & Organizer`）

```mermaid
flowchart TD
    Event["File Event (inotify) or Periodic Scan"]
    Exclude["Exclude Filter (attachments / _cleanup_report / tmp / hidden)"]
    Debounce["Write-Stabilization Debounce (Size & Mtime Unchanged 8s)"]
    Suppress["Self-Event Suppression & DB Idempotency Check"]
    Parse["TagEngine Read + Filename Cue Extraction"]
    Scrape["Multi-Source Scrape & Scoring (0-100)"]
    Route{"Score >= Threshold (default 85)?"}
    Review["Insert into Pending Review Queue (Leave File Untouched)"]
    Apply["Apply Tags (fill_missing) + Save Snapshot"]
    Sidecar["Write cover.jpg, album.jpg, track.lrc & optional artist imgs"]
    Move["Case-Insensitive Dir Reuse + Template Render + Atomic Move"]
    Index["Update tracks Table & Emit SSE Event"]

    Event --> Exclude
    Exclude --> Debounce
    Debounce --> Suppress
    Suppress --> Parse
    Parse --> Scrape
    Scrape --> Route
    Route -- "No or Ambiguous" --> Review
    Route -- "Yes" --> Apply
    Apply --> Sidecar
    Sidecar --> Move
    Move --> Index
```

关键工程设计：
1. **双模式监听**：可同时配置“媒体库根目录（`/music` 原地整理）”与多个“独立待整理/下载目录（如 `/inbox`）”。
2. **混合触发与基线保护**：`watchdog` 实时监听 + 后台可配置周期的增量轮询兜底（默认 10 分钟），解决部分 NAS 挂载/SMB/OverlayFS 场景下 inotify 事件偶发丢失的问题；启动时建立 `_snapshot_music_baseline` 基线，绝不误触存量 `/music` 文件，并移除容易产生噪点的 `on_modified` 事件，后台处理通过 `asyncio.Semaphore(2)` 并发控制及 `asyncio.to_thread` 卸载阻塞 I/O。
3. **写入稳定防抖**：检测到新文件后等待其 `file_size` 与 `mtime` 连续 `8s`（可配置）无变化才入队，避免处理正在下载/拷入的半成品。
4. **自事件抑制与幂等**：`Organizer` 在写入或移动文件前，将目标路径短暂加入内存抑制集合（TTL 15s），并记录文件的 `size + mtime + organized_fingerprint` 到 `tracks` 表，防止“整理 -> 触发监听 -> 再次整理”的死循环。
5. **跨卷原子移动与冲突处理**：同卷优先使用 `os.replace`；跨卷（如 `/inbox` 到 `/music` 不同挂载点）先拷贝到目标同级隐藏临时文件 `.<name>.miufy.tmp`，校验大小一致后原子重命名并删除源文件。目标路径若已存在同名文件，则不覆盖，自动转入“待人工审核”队列并标记为路径冲突。
6. **Linux 大小写目录复用**：在 `/music` 下创建或解析 `{artist}` / `{album}` 目录时，先做大小写不敏感扫描（如发现已有 `Beyond` 而新标签是 `BEYOND`），自动复用现有规范目录，避免产生新的分裂目录。
7. **文件名清洗**：`sanitize_filename_segment` 替换非法字符（`/` → `_`，以及 `\`、`:`、`*`、`?`、`"`、`<`、`>`、`|`）与控制字符，折叠多余空格，去除尾部点/空格，限制单段最大字节长度（兼容 UTF-8 文件名 255B 限制）。

### 4.4 音频指纹识别（`Chromaprint / AcoustID`）

- 调用系统内置 `fpcalc -json <file>` 提取声纹与精确时长，通过 `AcoustID` API 反查 `MusicBrainz Recording ID`、标准标题、艺术家与专辑。
- **中文曲库增强链路**：拿到 AcoustID/MusicBrainz 识别结果后，自动以“规范标题 + 艺术家 + 时长”回查网易云 / QQ / 酷狗，补齐中文专辑名、高清封面与同步双语歌词。
- 识别置信度同样纳入统一 0–100 评分与审核分流机制；`AcoustID` API Key 在后台设置中填写（未配置时优雅降级并提示）。

### 4.5 曲库清洗、目录归并、审计回滚与隔离回收区

- **OpenCC 繁简转换**：支持全库/选中目录批量 `t2s`（繁转简）、`s2t`（简转繁）、`tw2sp`、`hk2s`，覆盖标题、艺术家、专辑、专辑艺术家与歌词，**强制先 Dry-Run 预览前后差异**再执行。预览与执行均通过 `asyncio.to_thread` 卸载磁盘 I/O；未勾选 `lyrics` 字段时不读取音频文件，勾选 `lyrics` 时优先读取同级外置 `.lrc` 以避免读取大体积 FLAC 容器阻塞事件循环。
- **正则脏标签清洗**：内置常用预设（如去除 `[MP3]`、`(www.xxx.com)`、`【无损】`、多余前导编号、` - 酷狗` 等推广尾巴），支持自定义规则与测试预览。
- **大小写同名目录归并**：一键扫描 Linux 下大小写碰撞的歌手/专辑目录（如 `Beyond` 与 `BEYOND`），让用户选择保留的目标规范名，预览所有受影响文件与附属图片合并策略，确认后统一迁移并清理空目录。
- **轻量快照与一键回滚**：每次标签修改均在 `operation_logs` 保存旧标签 JSON 与旧封面 SHA-256 指针（实际字节去重存于 `/data/cover_cache`）；若发生移动/重命名同时记录 `old_path` 与 `new_path`。支持单条或整批任务一键回滚。
- **隔离回收区（`/data/trash`）**：所有删除操作（去重淘汰、CUE 分轨后源文件、转码后源文件、手动删除）默认移入 `/data/trash/<YYYYMMDD_HHMMSS>_<id>/<relative_path>` 并在 `trash_items` 记账，支持 Web 一键还原到原路径或定期/手动清空。

### 4.6 FFmpeg 音频处理

- **整轨 FLAC/APE + CUE 自动分轨**：
  - 自动探测 `.cue` 文件编码：优先信任 `charset_normalizer` 返回的 CJK/UTF 编码；必要时回退探测 `shift_jis`（需命中 `≥ 2` 个假名校验）、`gb18030` 与 `big5`，正确解析中文、繁体与日文曲目表。
  - 按 `INDEX 01` 时间点调用 `ffmpeg` output-seeking（`-i <src> -ss <start> -to <end>`）无损切割为独立 `FLAC` 文件，自动写入分轨标题、艺术家、专辑、音轨号与年份，并同步尝试挂接原目录封面。
  - 分轨校验通过后，将原整轨音频与 `.cue` 移入 `/data/trash` 隔离区。
- **批量格式转码**：
  - 支持将 `APE`、`WAV`、`FLAC`、`WMA`、`M4A` 等批量转换为目标格式（`FLAC` / `MP3 320k` / `OPUS` / `AAC`），完整保留原有元数据标签、内嵌封面与歌词，支持“保留源文件”或“将源文件移入 `/data/trash`”。

### 4.7 曲库去重与音质分析

提供三维检测模式（支持组合）：
1. **文件哈希精确去重**：计算文件 SHA-256，识别完全相同的重复拷贝。
2. **元数据归一化去重**：基于标准化 `title + artist + duration(±3s)` 识别同曲不同格式/码率版本。
3. **音频指纹去重（可选）**：基于 `fpcalc` 声纹相似度识别标签已损坏或改名后的同一首歌。

**音质保留推荐评分**：无损优先于有损（`DSD/FLAC/WAV/APE` > `ALAC` > `MP3 320k/AAC 256k/OPUS` > 低码率有损），同级再比较采样率、位深、比特率与标签/封面完整度。默认只生成分组报告并预选“推荐保留项”，**绝不自动删除**，由用户确认后将淘汰文件移入 `/data/trash`。

### 4.8 内置轻量试听播放器

- 仅服务于标签编辑与刮削审核时“听一下确认是不是这首歌”。
- 原生浏览器支持格式（`FLAC`、`MP3`、`M4A`、`OGG`、`OPUS`、`WAV`）：通过 HTTP `Range` 分片流式直出，支持拖动进度条。
- 浏览器不原生支持格式（`APE`、`WMA`、`DSF`、`DFF`）：后端按需调用 `ffmpeg` 实时流式转码为 MP3/AAC 输出。
- 底部迷你播放栏同步展示封面、当前播放位置与 `.lrc` 歌词高亮滚动。

---

## 5. SQLite 数据库 Schema 设计

启动时自动执行 SQLite 性能与可靠性参数：

```sql
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
```

核心数据表：

| 表名 | 核心字段 | 关键索引与说明 |
| :--- | :--- | :--- |
| `tracks` | `id`, `path` (UNIQUE), `rel_path`, `library_root`, `file_size`, `mtime_ns`, `format`, `duration_ms`, `bitrate_kbps`, `sample_rate_hz`, `bit_depth`, `lossless`, `title`, `artist`, `album`, `album_artist`, `year`, `track_number`, `disc_number`, `has_cover`, `has_embedded_lyrics`, `has_sidecar_lrc`, `fingerprint`, `scrape_status` (`pending`/`auto_done`/`review`/`manual`/`error`), `last_op_id`, `updated_at` | 索引：`rel_path`, `(artist, album)`, `scrape_status`, `mtime_ns` |
| `review_items` | `id`, `track_id`, `source_path`, `reason` (`low_score`/`ambiguous`/`no_match`/`path_conflict`/`error`), `best_score`, `candidates_json`, `status` (`open`/`approved`/`skipped`/`dismissed`), `created_at`, `resolved_at` | 索引：`status`, `track_id`；支撑「待人工审核」队列 |
| `tasks` | `id`, `type` (`scan`/`scrape_batch`/`organize`/`fingerprint`/`clean`/`cue_split`/`transcode`/`dedup`), `status` (`queued`/`running`/`succeeded`/`failed`/`cancelled`), `progress_current`, `progress_total`, `payload_json`, `result_summary_json`, `error_message`, `created_at`, `started_at`, `finished_at` | 索引：`status`, `type`, `created_at`；配合 SSE 实时推送进度 |
| `operation_logs` | `id`, `batch_task_id`, `track_id`, `op_type` (`tag_write`/`move`/`rename`/`clean`/`sidecar_write`/`rollback`), `old_path`, `new_path`, `before_meta_json`, `after_meta_json`, `before_cover_hash`, `after_cover_hash`, `reverted`, `created_at` | 索引：`batch_task_id`, `track_id`, `reverted`；轻量快照回滚核心表 |
| `trash_items` | `id`, `orig_path`, `trash_path`, `reason` (`dedup`/`cue_source`/`transcode_source`/`manual`), `file_size`, `meta_snapshot_json`, `status` (`trashed`/`restored`/`purged`), `created_at`, `resolved_at` | 索引：`status`, `created_at`；隔离回收区账本 |
| `settings` | `key` (PK), `value_json`, `updated_at` | 存储目录模板、置信度阈值、排除规则、刮削源优先级/代理/Cookie、双语开关、监听开关等 |
| `scraper_cache` | `cache_key` (PK), `provider`, `response_json`, `expires_at`, `created_at` | 索引：`expires_at`；避免重复请求第三方 API |

---

## 6. 后端 API 与实时事件契约

所有受保护接口统一挂载在 `/api` 前缀下（可通过 `MIUFY_BASE_PATH` 适配子路径反代），返回结构化 JSON；长耗时操作统一返回 `{ "task_id": "..." }` 并通过 `/api/events` SSE 推送进度。

| 路由分组 | 代表端点 | 职责说明 |
| :--- | :--- | :--- |
| `/api/health` | `GET /api/health` | 容器健康检查（公开，返回 DB/队列/FFmpeg/fpcalc 状态） |
| `/api/auth` | `POST /login`, `POST /logout`, `POST /setup`, `GET /me` | 首次初始化管理员、登录/登出、当前会话与认证模式查询 |
| `/api/files` | `GET /tree`, `GET /list`, `POST /scan` | 浏览挂载目录树、分页/搜索曲目、触发增量或全量扫描 |
| `/api/tracks` | `GET /{id}`, `PATCH /{id}`, `POST /batch-edit`, `GET /{id}/cover`, `POST /{id}/cover`, `GET /{id}/stream`, `GET /{id}/lyrics` | 单曲/批量标签读写、封面上传/预览、HTTP Range 试听与按需转码流 |
| `/api/scrape` | `POST /search`, `POST /llm`, `POST /apply`, `POST /batch` | 单曲多源实时候选检索、手动调用大模型刮削、按策略应用选中候选、批量自动刮削任务 |
| `/api/reviews` | `GET /`, `POST /{id}/llm-scrape`, `POST /{id}/approve`, `POST /{id}/skip`, `POST /batch-approve` | 查询待人工审核队列、手动调用大模型生成 AI 候选、审核微调后落盘整理、批量通过或忽略 |
| `/api/organize` | `POST /preview`, `POST /execute` | 模板渲染 Dry-Run 预览、批量整理重命名与附属文件补全 |
| `/api/clean` | `POST /opencc/preview`, `POST /opencc/execute`, `POST /regex/preview`, `POST /regex/execute`, `GET /case-conflicts`, `POST /case-merge` | 繁简转换、正则清洗、大小写同名目录（如 `Beyond`/`BEYOND`）归并 |
| `/api/fingerprint` | `POST /identify`, `POST /batch` | fpcalc + AcoustID 声纹识别及中文源二次补全 |
| `/api/ffmpeg` | `GET /cues`, `POST /cue-split`, `POST /transcode` | 扫描整轨+CUE、编码自动识别分轨、批量格式转码 |
| `/api/ncm` | `GET /scan`, `POST /decrypt` | 扫描挂载目录（`/music`、`/inbox`）中的 `.ncm` 文件并提交后台批量解密（可选转 MP3 320k、按模板归档、原文件入回收区） |
| `/api/dedup` | `POST /scan`, `GET /groups`, `POST /quarantine` | 三维去重扫描、分组与音质推荐查询、用户确认移入回收区 |
| `/api/history` | `GET /`, `POST /{id}/rollback`, `POST /batch/{task_id}/rollback` | 操作审计日志查询、单条/整批一键回滚 |
| `/api/trash` | `GET /`, `POST /{id}/restore`, `DELETE /{id}`, `POST /empty` | 隔离回收区列表、原路径还原、彻底删除与清空 |
| `/api/tasks` | `GET /`, `GET /{id}`, `POST /{id}/cancel` | 后台异步任务列表、详情与取消 |
| `/api/settings` | `GET /`, `PUT /`, `POST /sources/{name}/test`, `POST /llm/test` | 读写系统配置、测试刮削源连通性与大模型 API Key 连通性 |
| `/api/events` | `GET /api/events` | SSE 实时推送：任务进度、监听发现新文件、审核队列新增、错误通知 |

---

## 7. 前端 UI / UX 工作台设计

采用现代化、信息密度适中且适配移动端的响应式布局（默认支持暗/亮主题自动切换）：

1. **主导航栏（左侧折叠侧栏）**：
   - `曲库工作台`（核心三栏视图）
   - `待审核队列`（带未处理数量红点徽章）
   - `工具箱`（声纹识别 / 清洗与繁简 / 大小写目录归并 / CUE 分轨与转码 / NCM 解密 / 曲库去重）
   - `任务中心`（实时任务进度条、并发状态、日志摘要）
   - `历史与回收`（操作快照一键回滚、`/data/trash` 隔离区还原/清空）
   - `系统设置`（监听目录、整理模板、排除规则、刮削源优先级/代理/Cookie、安全与账号）
2. **曲库工作台（经典三栏联动）**：
   - **左栏**：媒体库目录树（展示歌手/专辑层级、筛选徽章：缺失标签 / 缺失封面 / 缺失歌词 / 待审核 / 异常）与快捷搜索。
   - **中栏**：基于 `@tanstack/vue-virtual` 的虚拟滚动曲目表格（支持多选、按格式/码率/状态排序、批量工具栏：批量刮削 / 批量编辑 / 批量整理 / 繁简转换 / 声纹识别）。
   - **右栏**：当前选中曲目的详情与标签编辑器（封面预览与替换、核心标签表单、双语歌词预览与编辑、技术参数徽章、`一键在线刮削` 入口）。
3. **关键弹窗与交互**：
   - **刮削候选对比弹窗**：并列展示“当前本地标签”与“在线多源候选评分列表”，支持按字段勾选覆盖范围与双语歌词预览。
   - **Dry-Run 差异预览弹窗**：整理重命名、OpenCC 繁简、正则清洗、大小写目录归并、去重隔离在执行前统一展示清晰的前后 Diff 与影响数量。
   - **底部固定迷你试听栏**：点击任意曲目播放图标即可试听，支持拖动进度条与实时 LRC 歌词悬浮/展开。

---

## 8. 安全、认证与 Docker 部署方案

### 8.1 安全与反代兼容性

- **认证机制**：
  - 首次启动若未设置密码，支持通过环境变量 `MIUFY_ADMIN_USER` / `MIUFY_ADMIN_PASSWORD` 初始化，或通过 Web 首次访问向导创建管理员账号。
  - 密码使用 Python 标准库 `hashlib.scrypt` 强哈希算法与 `hmac.compare_digest` 恒定时间校验；会话采用签名 JWT HS256 写入 `HttpOnly; SameSite=Lax` Cookie。
  - 登录与初始化表单完整配置 `autocomplete` / `name` / `id` 属性以兼容 Bitwarden 等密码管理器自动填充；系统设置页的刮削源 Cookie 输入框显式设置 `autocomplete="off"`。
  - 登录接口内置内存滑动窗口限流（防止暴力破解）。
  - 提供环境变量 `MIUFY_AUTH_DISABLED=true` 可选关闭认证（仅推荐在纯内网或 Tailscale 环境下使用；前端顶部给出轻提示徽章）。
- **反向代理友好**：
  - 支持 Caddy / Nginx 反代，识别 `X-Forwarded-For` 与 `X-Forwarded-Proto`（在 HTTPS 反代下自动启用 Cookie `Secure`）。
  - 支持 `MIUFY_BASE_PATH` 环境变量，允许挂载在子路径下运行。
- **文件系统安全**：
  - 所有传入后端的文件操作路径必须经过 `path_guard.resolve_safe_path()` 校验（`realpath` 解析后必须严格位于白名单挂载根目录或 `/data/trash` 内），严防 `../` 与符号链接越权逃逸。
  - 敏感配置（Cookie、API Key）在前端回显时做脱敏掩码处理，且不写入普通应用日志。

### 8.2 多阶段 Dockerfile 与入口脚本

- **Stage 1 (`frontend-builder`)**：`node:22-alpine`，执行 `npm ci`（缺失 lockfile 时回退 `npm install`）`&& npm run build` 产出静态资源 `dist/`。
- **Stage 2 (`runtime`)**：`python:3.12-slim`，安装 `ffmpeg`、`libchromaprint-tools`（提供 `fpcalc`）、`gosu`、`tzdata` 与 Python 依赖，复制后端代码与前端 `dist/`。
- **`entrypoint.sh`**：
  - 采用纯 Unix LF 换行，读取 `PUID`（默认 `1000`）、`PGID`（默认 `1000`）、`UMASK`（默认 `022`）、`TZ`（默认 `Asia/Shanghai`）。
  - 兼容 `PUID=0` 与镜像内已存在同 UID/GID 的场景，动态对齐运行用户并仅修正 `/data` 目录属主（不对庞大的 `/music` 做全盘递归 `chown`，避免启动慢与破坏权限）。
  - 通过 `gosu miufy uvicorn app.main:app --host 0.0.0.0 --port 8004` 以非 root 身份启动。
- **`HEALTHCHECK`**：每 30s 请求 `http://127.0.0.1:8004/api/health`。

### 8.3 通用部署模板（`docker-compose.yml`）

```yaml
services:
  miufy:
    image: ${MIUFY_IMAGE:-miufy:latest}
    container_name: miufy
    restart: unless-stopped
    labels:
      - "com.centurylinklabs.watchtower.enable=false"
    ports:
      - "${MIUFY_PORT:-8004}:8004"
    environment:
      - TZ=${TZ:-Asia/Shanghai}
      - PUID=${PUID:-1000}         # 建议与宿主机音乐目录 UID 保持一致
      - PGID=${PGID:-1000}         # 建议与宿主机音乐目录 GID 保持一致（如飞牛 1001）
      - UMASK=${UMASK:-022}
      # - MIUFY_AUTH_DISABLED=false
      # - MIUFY_ADMIN_USER=admin
      # - MIUFY_ADMIN_PASSWORD=change-me
      # - MIUFY_BASE_PATH=
    volumes:
      - ${MUSIC_DIR:-./music}:/music   # 替换为宿主机音乐目录，如 /path/to/music 或飞牛 /vol1/1000/Music
      # - ${INBOX_DIR:-./inbox}:/inbox # 可选：独立待整理/下载目录
      - ${DATA_DIR:-./data}:/data      # 持久化数据：SQLite、封面快照缓存、隔离回收区
    healthcheck:
      test: ["CMD", "python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8004/api/health')"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 15s
```

可通过同目录 `.env` 文件按环境覆盖参数，无需改动 `docker-compose.yml`（例如飞牛 / 群晖 / Unraid）：

```env
MUSIC_DIR=/vol1/1000/Music
DATA_DIR=./data
PUID=1000
PGID=1001
MIUFY_PORT=8004
```

**飞牛 NAS 示例部署路径**：`/vol2/1000/Docker/miufy/docker-compose.yml`（源码 `./src`、持久化数据 `./data`、只读/读写曲库 `/vol1/1000/Music:/music`、`PUID=1000`、`PGID=1001`、端口 `8004`、已启用 `com.centurylinklabs.watchtower.enable=false` 避免 Watchtower 误拉本地镜像）。

---

## 9. 分阶段实施路线与验收标准（M1 / M2 / M3）

### 里程碑 M1：核心闭环与可部署 MVP

**范围**：
- 前后端工程脚手架、SQLite WAL + Alembic 迁移、进程内异步任务队列 + SSE。
- 单管理员认证（登录/初始化/限流/`MIUFY_AUTH_DISABLED`）与 `path_guard`。
- 全格式 `TagEngine`（`mutagen` 读写、技术参数解析、封面/歌词提取与写入）。
- 多源插件化 `ScraperEngine`（NetEase / QQ / Kugou / iTunes / MusicBrainz / LRCLIB，0–100 评分、字段融合、智能补全、双语歌词合并）。
- 混合监听 `Watcher` 与整理器 `Organizer`（双模式监听、防抖、自事件抑制、默认 `{artist}/{album}/{artist} - {title}.{ext}`、附属文件双写、`≥ 85` 自动执行 vs `< 85` 进入待审核队列、排除列表、大小写目录复用）。
- Vue 3 三栏工作台、待审核队列、任务中心、基础设置页。
- 多阶段 `Dockerfile`、`entrypoint.sh` 与 `docker-compose.yml`。

**验收标准**：
- [x] Docker 容器可通过 `docker compose up -d` 启动且 `/api/health` 返回 `healthy`。
- [x] 放入测试 FLAC/MP3 到监听目录，高置信度曲目自动写入内嵌标签/封面/双语歌词并生成 `cover.jpg`、`album.jpg`、`{artist} - {title}.lrc`，归档到 `{artist}/{album}/`。
- [x] 故意损坏标签的歧义曲目不被擅自修改，准确进入「待人工审核」队列，手动选择候选后可正常落盘整理。
- [x] 排除目录（如 `attachments/`、`_cleanup_report/`）与临时文件完全被忽略，不触发死循环。
- [x] `pytest` 核心单元测试（评分、融合、LRC 合并、模板清洗、路径安全）全部通过；前端 `npm run build` 无 TypeScript/Vite 错误。

### 里程碑 M2：声纹识别、清洗回滚、隔离区与试听

**范围**：
- `Chromaprint / fpcalc` + `AcoustID` 声纹识别，联动中文源二次补全。
- 曲库清洗工具箱：OpenCC 繁简转换、正则脏标签清洗（均强制 Dry-Run Diff 预览）。
- Linux 大小写同名目录（如 `Beyond` / `BEYOND`）检测与安全归并。
- `operation_logs` 轻量快照与 `/data/cover_cache` 支撑的单条/整批一键回滚。
- `/data/trash` 隔离回收区管理页面（原路径还原、彻底删除、清空）。
- 底部迷你试听播放器（HTTP `Range` 直出 + `APE/WMA/DSF` 按需 FFmpeg 转码 + `.lrc` 歌词高亮）。

**验收标准**：
- [x] 无标签/乱名测试音频在配置 AcoustID Key 后可通过声纹识别出歌名并补全中文元数据。
- [x] 批量繁简转换与正则清洗可先预览精确 Diff，执行后一键回滚可完全恢复原标签、原封面与原路径。
- [x] 构造 `Beyond/` 与 `BEYOND/` 目录可检测并安全归并，无文件丢失。
- [x] `APE`/`FLAC`/`MP3` 均可在浏览器底部试听栏流畅播放并同步滚动歌词。

### 里程碑 M3：FFmpeg 音频处理、去重分析与打磨

**范围**：
- 整轨 `FLAC`/`APE` + `CUE` 扫描、多编码自动识别、无损分轨并自动把源整轨与 CUE 移入 `/data/trash`。
- 批量格式转码（完整保留元数据标签、封面、歌词，支持源文件隔离）。
- 三维曲库去重扫描（哈希 / 元数据 / 声纹）与音质保留推荐评分，用户确认后淘汰低质副本至 `/data/trash`。
- 端到端回归测试、1,200+ 曲库规模扫描与内存基准验证、文档与部署指南完善。

**验收标准**：
- [x] 中文 GB18030 与日文 Shift-JIS 编码的 CUE 分轨无乱码，输出单曲标签完整，源文件安全进入隔离区。
- [x] 转码后的音频与原文件标签/封面一致。
- [x] 重复曲目分组准确，推荐保留无损/高码率版本，不未经确认自动删除文件。
- [x] 在真实规模曲库副本上验证全量扫描 ≤ 15s、并发刮削运行稳定且容器内存达标。

### 9.4 当前交付与飞牛实测状态

| 检查项 | 实测结果 | 说明 |
| :--- | :--- | :--- |
| 后端单元测试 (`pytest`) | `27 passed in 8.69s` | 覆盖 `path_guard`、`tag_engine`、`scraper`、`organizer/watcher`、`fingerprint`、`cleaner`、`history/trash/stream`、`ffmpeg/dedup`、`api` |
| 前端类型检查与构建 | 通过（`vue-tsc --noEmit && vite build`） | 产物 `dist/assets/index-CnM6eDzm.js`（`1,698.03 kB`）；图标统一使用 `lucide-vue-next` |
| 飞牛 NAS 在线状态 | `Up (healthy)` | `http://<NAS-IP>:8004`（支持局域网与 Tailscale 访问）；`db_ok` / `queue_running` / `watcher_running` / `ffmpeg_available` / `fpcalc_available`（`1.5.1`）均为 `true` |
| 容器常驻内存 | `79.93 MiB / 7.534 GiB`（`1.04%`） | 远低于 `150 MB` 空闲目标 |
| 增量扫描（1,196 首） | `931.6 ms` | `1185 unchanged`，识别出 `11` 个 `.flac` 扩展名但文件头校验异常的坏文件 |
| OpenCC 繁简预览 | 无歌词 `79.6 ms`（85 首受影响）；含歌词 `20,365.0 ms`（242 首受影响） | 含歌词扫描下 `loop_ticks=401`、`max_loop_lag=10.1 ms`，事件循环未阻塞 |
| 去重扫描（`hash` + `metadata`） | `51.6 ms` | 扫描 `1185` 首，检出 `7` 组重复，预计可释放 `199.09 MB` |
| 大小写目录冲突扫描 | 检出 `1` 组 | `[('', ['BEYOND', 'Beyond'])]` |
| QQ 音乐免 Cookie 实测 | `ok=True`，`lrc_len=956` | 已切换 `smartbox_new.fcg` + `musicu.fcg`，修复旧版 `client_search_cp` HTTP 500 |

---

## 10. 关键工程风险与缓解措施

| 风险项 | 影响 | 缓解措施 |
| :--- | :--- | :--- |
| **非官方中文音乐平台接口变更或风控** | 网易云/QQ/酷狗单源搜索失败或无歌词 | 插件化隔离各源实现；支持独立代理、Cookie 配置、请求限流与失败熔断；自动回退到 iTunes / MusicBrainz / LRCLIB |
| **NAS 挂载环境下 `inotify` 事件丢失** | 新放入文件未被实时发现 | 采用“watchdog 实时监听 + 定时增量轮询”双机制兜底 |
| **并发整理导致死循环或写冲突** | CPU/IO 飙升或文件损坏 | 自事件路径抑制集合 + DB 幂等指纹 + 单路径写锁 + 临时文件原子替换 |
| **Linux 大小写目录分裂（如 `Beyond`/`BEYOND`）** | 曲库散乱、播放器识别出两个歌手 | Organizer 落盘前自动大小写不敏感匹配已有目录，并提供专门的存量目录归并工具 |
| **不同播放器对多格式标签字段解析差异** | 个别播放器读不到歌词或专辑艺术家 | 严格按第 4.1 节标准映射表写入，并坚持内嵌 + 外置 `.lrc`、`cover.jpg` + `album.jpg` 双写策略 |
| **错误批量操作造成不可逆损坏** | 标签乱改或误删高音质音频 | 所有批量工具默认强制 Dry-Run Diff；改标签自动留快照；删除/淘汰/源整轨统一先入 `/data/trash` |
