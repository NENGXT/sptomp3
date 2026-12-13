# SPtoMP3

[简体中文](README.md) | [English](README.en.md) | [日本語](README.ja.md)

SPtoMP3 是一个本地运行的音乐链接转 MP3 工具。粘贴单首歌曲链接，程序会核对歌名、歌手和时长，尽量找到同一录音版本，再生成带封面和歌曲信息的 MP3。

> 本项目仍处于早期阶段。匹配或下载可能因音乐平台调整而失效。

## 主要特点

- 支持 Spotify、网易云、YouTube Music，以及能被 song.link 识别的音乐链接
- 严格核对歌曲信息，宁可停止，也不随意下载疑似错误版本
- 提供本地网页和命令行两种使用方式
- 支持封面、歌曲信息和多种 MP3 音质设置
- 下载任务在本机处理，不提供托管音乐内容的公共服务

## 安装

需要 Python 3、`ffmpeg` 和网络连接。

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

确认 `ffmpeg` 已安装：

```bash
ffmpeg -version
```

## 使用

macOS 可以双击 `Start-DLDL.command`，然后在自动打开的网页中粘贴歌曲链接。使用结束后双击 `Stop-DLDL.command`。

也可以使用命令行：

```bash
python -m backend.cli "歌曲链接"
```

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
