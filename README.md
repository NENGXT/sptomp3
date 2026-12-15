# SPtoMP3

[简体中文](README.md) | [English](README.en.md) | [日本語](README.ja.md)

SPtoMP3 是一个本地运行的单曲下载工具。粘贴链接后，程序会核对歌名、艺人、版本、时长和可用的录音编号（ISRC）。Spotify 单曲默认保留原始音质，也可以手动生成 MP3。

> 本项目仍处于早期阶段。匹配或下载可能因音乐平台调整而失效。

## 主要特点

- 支持 Spotify、网易云、YouTube Music，以及能被 song.link 识别的音乐链接
- 严格核对歌曲信息，宁可停止，也不随意下载疑似错误版本
- 提供本地网页和命令行两种使用方式
- 支持封面、歌曲信息和多种 MP3 音质设置
- 下载任务在本机处理，不提供托管音乐内容的公共服务

## 安装

需要 Python 3、`ffmpeg`、`ffprobe` 和网络连接。

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

确认 `ffmpeg` 已安装：

```bash
ffmpeg -version
ffprobe -version
```

## 使用

macOS 可以双击 `Start-DLDL.command`，然后在自动打开的网页中粘贴歌曲链接。使用结束后双击 `Stop-DLDL.command`。

也可以使用命令行：

```bash
python -m backend.cli "歌曲链接"
```

## 音质与格式

- **粘贴 Spotify 单曲链接**后，默认优先查找原生 320 kbps MP3 或无损文件。如果没有，会比较通过录音核对的授权文件和各平台可用原轨，优先保存实测码率较高的音轨。页面显示来源、编码和实际码率。回退文件可能是 AAC、Opus 等，封装和标签可能变化，音频不重新编码。跨平台比较可能需要临时下载多个候选，会额外消耗时间和流量。不同编码的码率不能直接代表听感。
- **仅接受高音质**时，在“高级选项 → 输出格式”选“仅原生 320 MP3 或无损”，或使用 `--native`。找不到合格文件就停止。程序逐帧检查 44.1 或 48 kHz 的 320 kbps MP3，也接受至少 16 位、44.1 kHz 的 FLAC、ALAC 或线性 PCM。通过后整文件复制、校验 SHA-256、完整解码，保留原有封面和标签。文件规格不能证明上游制作过程中从未使用有损音源。
- **需要兼容 MP3**时，选择 MP3 或使用 `--mp3`。其他平台默认使用该模式。智能设置优先保留已有 MP3，必要时转换一次。提高输出码率无法恢复丢失的细节。其他平台也可用 `--original` 保留匹配到的音轨。

### 高音质来源

Spotify 只提供曲目身份。自动模式会先查授权文件，再用曲名和艺人等信息搜索 [Audius 开放下载](https://help.audius.co/product/editing-your-release)、[Wikimedia Commons](https://commons.wikimedia.org/)、[Incompetech](https://incompetech.com/music/royalty-free/licenses/) 和 [Scott Buckley](https://www.scottbuckley.com.au/library/)。个人模式还会检查 [Free To Use](https://freetouse.com/api) 的非付费曲目。对于 Spotify 单曲，也会核对网易云音乐的免费下载权限、专辑、全部艺人、曲名和时长。仅有试听权限或目录标注高音质都不算命中。使用作品前请核对来源页面的署名和许可要求，包括 [Free To Use 许可](https://freetouse.com/license)。商业发行的歌曲可能没有可下载的高音质原件。

- **个人曲库**可通过环境变量 `SPTOMP3_AUTHORIZED_AUDIO_DIR` 指向你有权使用的音乐目录。仅个人模式检查此目录及子目录，跳过符号链接。文件名需包含曲名或 ISRC，文件内需要曲名、艺人和匹配的录音编号。缺少编号时要求曲名、艺人和专辑一致。两种情况都核对时长。未指定目录时不会扫描本机曲库。
- **已有授权音源**可将环境变量 `SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST` 指向本地 JSON 清单。清单中的 `tracks` 数组每项填写 `title`、`artist`、`duration_seconds`、`file_path` 或 `audio_url`，并明确设置 `download_authorized` 为布尔值 `true`。可补充 `album` 和 `isrc`。同一录音有多份身份校验相同的本地文件时，优先选择无损音轨。单曲 HTTP 原文件直链上限为 1 GiB，传输中断时会在剩余时间内重新下载一次。

## 项目目录

```text
backend/       歌曲识别、匹配和下载程序
frontend/      网页界面
tools/         启动、预览和测试工具
tests/         自动测试
data/          本地缓存和日志，不提交到 GitHub
downloads/     下载结果，不提交到 GitHub
```

运行测试：

```bash
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests
```

## 开源许可

本项目采用 [MIT License](LICENSE)。你可以使用、修改和再发布代码，但需要保留原版权声明和许可证文本。第三方依赖仍受各自许可证约束。

## 版权与免责声明

本项目仅用于处理你拥有版权、已获得授权，或法律允许下载和转换的内容。你需要自行确认对相关内容的使用权，并遵守所在地法律和音乐平台的服务条款。

本项目不绕过 DRM（数字版权保护），不直接从 Spotify 下载音频，也不提供或托管受版权保护的音乐文件。本项目与 Spotify、YouTube、YouTube Music、网易云音乐、SoundCloud、Deezer、song.link 及其他相关平台没有隶属、授权或合作关系；相关名称和商标属于各自权利人。

软件按“现状”提供，不保证始终可用、结果完全正确或适合特定用途。作者及贡献者不对使用本项目造成的损失、账号问题、版权争议或其他后果承担责任。
