# Miufy

自托管 Docker 在线音乐标签刮削与曲库整理工具（参考 `xhongc/music-tag-web` V1 定位）。

- **纯粹专注**：聚焦标签读写、多源刮削、自动化整理、声纹识别、清洗回滚、CUE 分轨转码与去重分析；不内置流媒体服务端，不耦合 Navidrome / Jellyfin API。
- **单容器轻量**：Python 3.12 + FastAPI + Vue 3 (TS + Tailwind + Naive UI) + SQLite (WAL) + 进程内异步队列，内置 `ffmpeg` / `fpcalc`。
- **默认端口**：`8004`

详细架构设计请见 [docs/DESIGN.md](docs/DESIGN.md)。

## 功能一览（M1–M3 完整版）

- **全格式标签编辑**：FLAC / MP3 / M4A / OGG / OPUS / APE / WV / WAV / AIFF / WMA / DSF 单条与批量编辑，内嵌封面与歌词读写。
- **多源插件化刮削**：内置网易云音乐、QQ 音乐（`smartbox_new.fcg` + `musicu.fcg`）、酷狗、iTunes、MusicBrainz、LRCLIB 六大源，支持 `0–100` 置信度评分、歧义检测、字段融合与双语 LRC 时间轴对齐合并。
- **混合监听与自动整理**：`watchdog` + 轮询兜底 + 写入防抖 + 启动基线快照 + 自事件抑制；默认 `{artist}/{album}/{artist} - {title}.{ext}` 模板、双写 `cover.jpg` / `album.jpg` / `{artist} - {title}.lrc` 与可选歌手图；高置信度自动落盘，低分/冲突进入「待人工审核」队列。
- **音频指纹识别**：`fpcalc` + AcoustID 识别，联动中文源二次补全封面与双语歌词。
- **曲库清洗与大小写归并**：OpenCC 繁简转换、正则脏标签清洗（均强制 Dry-Run 差异预览），Linux 大小写同名目录检测与安全归并。
- **轻量快照回滚与隔离回收区**：标签修改留元数据快照与 `/data/cover_cache` 封面哈希支持单条/整批一键回滚；所有敏感删除/淘汰默认进入 `/data/trash` 支持还原。
- **内置迷你试听播放器**：HTTP `Range` 直出 + 非原生格式（`APE`/`WMA`/`DSF` 等）按需 FFmpeg 实时转码 MP3 + 同步 LRC 歌词高亮。
- **FFmpeg 工具箱**：整轨 FLAC/APE + CUE 多编码识别（UTF-8 / GB18030 / Big5 / Shift-JIS）无损分轨与批量格式转码。
- **网易云 NCM 解密（工具箱）**：纯 Python 零新依赖扫描并批量解密挂载目录（`/music` 与 `/inbox`）中的 `.ncm` 文件（无损还原并自动嵌入封面与元数据、可选转 320kbps MP3、按模板归档、原文件入 `/data/trash`）。
- **大模型 AI 辅助刮削（联网查证 + 人工审核）**：支持配置 OpenAI 兼容接口（DeepSeek / OpenAI / 通义千问 / 智谱 / 硅基流动 / Gemini / Ollama）；内置 Tool Calling 联网查证（自主调用 `search_music_sources` 多源音乐检索与 `web_search` 维基百科/百度百科，亦可选 Tavily / Bocha / Serper / SearXNG）；仅在「待审核队列」与「手动刮削弹窗」中由人工点击触发，审核弹窗内展示查证记录与来源链接并支持逐字段勾选微调，确认后才写入文件。
- **三维曲库去重与音质分析**：文件哈希 / 标准化元数据+时长 / 声纹三维检测，无损优先推荐保留，用户确认后移入 `/data/trash`。

## 快速部署（Docker Compose）

### 方式一：使用预构建 GHCR 镜像（推荐）

`docker/docker-compose.yml` 默认使用预构建镜像 `MIUFY_IMAGE=ghcr.io/wazeus/miufy:latest`（支持 `linux/amd64` 与 `linux/arm64`），直接拉取启动即可：

```bash
cd docker
cp .env.example .env
# 按需编辑 .env（MIUFY_IMAGE、MUSIC_DIR、DATA_DIR、PUID、PGID、MIUFY_PORT）
docker compose pull
docker compose up -d
```

### 方式二：本地源码构建

```bash
cd docker
cp .env.example .env
# 按需编辑 .env（MUSIC_DIR、DATA_DIR、PUID、PGID、MIUFY_PORT）
docker compose up -d --build
```

启动后访问 `http://<NAS-IP>:8004`，首次访问按向导创建管理员账号即可（也可通过环境变量 `MIUFY_ADMIN_USER` / `MIUFY_ADMIN_PASSWORD` 或 `MIUFY_AUTH_DISABLED=true` 配置）。

## 本地开发与测试

后端：

```bash
cd backend
uv venv --python 3.13
uv pip install --python .venv/Scripts/python.exe -e ".[dev]"
.venv/Scripts/pytest.exe -v
```

前端：

```bash
cd frontend
npm install
npm run typecheck
npm run build
```

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
