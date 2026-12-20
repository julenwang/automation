---
name: manga-zip-download
description: >-
  mangaZipDownload 的多数据源 Camoufox 漫画压缩包自动化下载工作流。
  当需要从 manga-zip.info（source1）通过 dailyuploads.net 下载 .zip/.rar 漫画资源，
  或需要扩展新的漫画源与网盘适配器时使用。
---

# 漫画压缩包下载工作流 (`mangaZipDownload`)

使用 **Camoufox**（默认有头模式 `--no-headless`）自动化下载漫画 `.zip` / `.rar` 压缩包，并在新下载页进入 60s 倒计时时通过 `src/tg-notify.sh` 发送 Telegram 通知以便远程通过 noVNC 介入。

## 环境与入口

- **Python 虚拟环境**：`/Users/julen/Desktop/applications/automation/mangaZipDownload/.venv/bin/python`
- **工作目录**：`/Users/julen/Desktop/applications/automation/mangaZipDownload`
- **CLI 模块**：`python -m src.download`

## 默认配置与保存规范（已持久化到代码默认值）

- **保存位置**：`/Volumes/DownloadsRAID0/epubs/<干净漫画名>/<原始文件名>.(rar|zip)`
  - 示例：`/Volumes/DownloadsRAID0/epubs/チラチラ/Chirachira_v08.rar`
  - 目录名自动剔除 `raw 第...`、`[...]`、`zip rar` 等冗余信息，优先使用传入的 `--name` 或 `/dl/<slug>/` 解码名。
  - **执行权限提示**：由于 `/Volumes/DownloadsRAID0/epubs` 位于工作区沙箱外，由 Agent 代为执行下载命令时需注意访问权限。
- **默认数据源与网盘**：`--source manga_zip`（`https://manga-zip.info/dl/<文件名>/`） + `--host dailyuploads`（`dailyuploads.net`）。
- **运行模式**：默认有头模式（`--no-headless`），打开新下载页及进入 60s 倒计时时自动将页面切到前台并置顶 Camoufox 窗口。
- **Telegram 倒计时通知**：默认开启（`--tg-notify`），进入 60s 倒计时等待时自动调用 `src/tg-notify.sh` 发送 noVNC 介入通知（可通过 `--no-tg-notify` 关闭）。
- **冷却与倒计时**：
  - 倒计时等待超时：`70s`（60s 倒计时 + 10s 冗余）
  - 连续下载间隔：`210s`（3 分半，按**任务开始时间**计算间隔，不等待上一卷传输结束即可开启下一卷）
  - 状态文件：`./state.json`（自动跳过已完成卷并保留冷却时间戳）

## 使用方式

### 1. 通过漫画名下载（自动拼接 `source1` 的 `dl/<文件名>/`）

```bash
cd /Users/julen/Desktop/applications/automation/mangaZipDownload
.venv/bin/python -m src.download --name "スノードームタウン"
# 或指定卷号（如第 08 卷）：
.venv/bin/python -m src.download --name "チラチラ" --vol 08
```

### 2. 通过详情页 URL 下载或切换有头模式

```bash
.venv/bin/python -m src.download --url "https://manga-zip.info/dl/.../" --no-headless
```

### 常用参数

- `--name`：漫画名/文件名（可传多个），自动 URL 编码并拼接为 `https://manga-zip.info/dl/<文件名>/`。
- `--url`：直接传入详情页 URL（可传多个）。
- `--vol`：按卷号过滤下载（可传多个，例如 `--vol 08`）。
- `--source`：数据源标识（默认 `manga_zip`）。
- `--host`：目标网盘标识（默认 `dailyuploads`）。
- `--delay`：倒计时等待超时秒数（默认 `70`，对应 60s 倒计时 + 10s 冗余）。
- `--cd`：每次下载之间的原地冷却间隔秒数（默认 `210`，即 3 分半）。
- `--output` / `-o` / `--dir`：下载保存目录（未指定时默认 `/Volumes/DownloadsRAID0/epubs`，按干净漫画名建立子目录如 `/Volumes/DownloadsRAID0/epubs/チラチラ/`）。
- `--state`：断点续传与冷却状态文件路径（默认 `./state.json`）。
- `--headless` / `--no-headless`：是否无头运行（默认 `--no-headless` 有头模式）。
- `--tg-notify` / `--no-tg-notify`：进入 60s 倒计时时是否调用 `src/tg-notify.sh` 发送 Telegram 通知（默认 `--tg-notify`）。

## 代码结构 (`src/`)

- `src/state.py`（`DownloadState`）：管理 `state.json`，记录已完成 URL 去重与按网盘保存的 `last_download_at` 时间戳。
- `src/sources.py`（`SOURCES`）：数据源注册表，内置 `MangaZipSource`（`https://manga-zip.info/`）。
- `src/hosts.py`（`HOSTS`）：网盘注册表，内置 `DailyUploadsHost`（`dailyuploads.net`：点击 `button[name="method_free"]` -> 等待 `#downloadbtn` 解除禁用 -> `expect_download()` 保存）。
- `src/download.py`：CLI 解析与 `AsyncCamoufox` 下载主循环。

## 扩展新数据源（`source2`, ...）

1. 在 `src/sources.py` 中继承 `BaseSource`，实现 `build_detail_url` 和 `extract_links`。
2. 将实例注册到 `SOURCES` 字典（例如 `"source2": NewSource()`）。
3. 运行时通过 `--source source2` 指定即可。
