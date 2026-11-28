# LabReport Studio

[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](LICENSE)

本地 BYOK 实验报告工作台。上传实验图片、指导书和源码，按模版规划大纲、校对草稿，再导出 DOC、DOCX、PDF 或 TeX。

LabReport Studio is a local-first lab report workbench. Bring your own model credentials, outline a report from a lab guide, review the draft, and export it using your template.

- Windows 上用 Word/WPS COM 原位填充旧版 DOC，沿用原封面、表格和段落样式。
- 指导书大纲可绑定到模版槽位。代码块支持原文、摘录和多轮编辑，导出采用无边框排版。
- Skills 可以扩展写作约束。模型提供商池按识图初稿、文本润色和写代码分派请求。

## Windows 绿色版 / Windows portable edition

1. 在 [GitHub Releases](../../releases/latest) 下载 `LabReportStudio-win64-portable.zip` 及 SHA-256 校验文件。
2. 校验 ZIP 后，将整个目录解压到可写位置。保留 `LabReportStudio.exe` 与同级的 `_internal/`，双击 EXE 启动。
3. 在「设置与环境」填写提供商密钥并分配三个任务角色。已解压的绿色版无需 Python 或 Node.js。Windows 桌面窗口使用 [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/en-us/microsoft-edge/webview2/)。

Download the ZIP from GitHub Releases, verify its SHA-256 hash, extract the entire folder, and launch `LabReportStudio.exe`. The desktop window uses WebView2. The first launch creates a writable `data/` directory next to the executable.

```powershell
Get-FileHash -Algorithm SHA256 .\LabReportStudio-win64-portable.zip
```

### 本机依赖 / Native tools

| 功能 / Feature | 本机依赖 / Requirement |
| --- | --- |
| Windows 独立窗口 / Desktop window | Windows x64，Microsoft Edge WebView2 Runtime |
| 旧版 DOC 原生读写与预览 / Native DOC | 支持 COM 的 Microsoft Word 或 WPS |
| Word 格式转换与 PDF / Word conversion | Word/WPS 或 LibreOffice，具体能力取决于已安装的引擎 |
| LaTeX PDF / TeX compilation | XeLaTeX、模版所需宏包和字体 |
| LaTeX 转 DOCX / TeX to DOCX | Pandoc |
| 写作、润色与识图 / Model-backed tasks | 已配置的 BYOK 提供商。图片任务需要多模态模型 |

文档、模版、配置、草稿和输出保存在本机。调用模型时，任务所需的文本、图片及认证信息会发往所选提供商。绿色版数据默认写到 EXE 同级 `data/`，可用 `LABREPORT_DATA_DIR` 指定目录。运行日志位于 `data/logs/app.log`。

## 从源码运行 / Run from source

需要 Python 3.11+ 和 Node.js 20.19+ 或 22.12+。以下命令从仓库根目录运行。已有前端产物可直接启动后端。Windows 也可通过 `start.bat` 启动浏览器模式，macOS 对应 `start.command`。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

浏览器访问 [本地工作台](http://127.0.0.1:8000/) 或 [接口文档](http://127.0.0.1:8000/docs)。开发前端时，在单独终端运行 `npm.cmd --prefix frontend run dev`，Vite 会转发本地 API 请求。macOS 和 Linux 可使用 `.venv/bin/python` 与 `npm`。

源码桌面模式在构建前端后运行以下命令。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-desktop.txt
.\.venv\Scripts\python.exe desktop.py
```

配置示例在 [backend/config.example.json](backend/config.example.json)，包含九个提供商预设和空白 Key。源码安装沿用已有的 `backend/config.json`。可以让百炼 `qwen-vl-max` 负责识图，用 DeepSeek `deepseek-flash` 负责润色和代码。两款模型均支持图片输入。

## Windows 构建与发版 / Build and release

在 Windows x64 的仓库根目录运行。构建脚本审计源文件、安装前端锁定依赖、打包并生成 ZIP 和 SHA-256 文件。建议使用干净的源码检出目录试打正式包。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r packaging/requirements-build.txt
powershell -ExecutionPolicy Bypass -File .\packaging\build_windows.ps1
```

推送 `v*` 标签会触发 [Windows 发版流程](.github/workflows/release.yml)。GitHub Releases 提供对应标签源码、绿色 ZIP 和校验文件。构建时可用 `VITE_REPOSITORY_URL` 设置「设置与环境」底部的源码地址，CI 会从当前 GitHub 仓库填入。

默认隐私审计扫描工作区文件和 Git 暂存区，并报告位置。已有实验资料的工作区会报告本地配置和用户文件。提交或发版前可在干净的检出目录再次审计整个源码。审计结果中的命中项需要逐条核对。

```powershell
.\.venv\Scripts\python.exe .\scripts\privacy_audit.py
.\.venv\Scripts\python.exe .\scripts\privacy_audit.py --source-only
```

在日常使用过的工作区试打包时，可加 `-AllowLocalData`，按 Git 追踪候选和暂存区审计源码。发行包仍经过成品审计，并在隔离数据目录内启动一次 EXE。

```powershell
powershell -ExecutionPolicy Bypass -File .\packaging\build_windows.ps1 -AllowLocalData
```

### 验收清单 / Verification checklist

- 清洁环境解压 ZIP，核对 SHA-256、`LICENSE`、`THIRD_PARTY_NOTICES.md` 和 `README.md`。
- 启动 EXE，检查独立窗口、内置模版和 Skills。关闭并重新打开，确认原后台已退出，数据目录和配置均可复用。
- 在「设置与环境」查看 `v1.0.0`、AGPL 链接、工具探测和数据路径。运行一次零模型调用的 Prompt 预览。
- 具备对应本机工具时，用中性示例模版试导出 DOCX、DOC、PDF 和 TeX，检查原封面、正文槽位和无框代码段。
- 源码测试可运行以下命令。模型请求使用测试替身。

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
node --test frontend/tests/*.test.js
```

## License / 开源协议

LabReport Studio 源码按 [GNU Affero General Public License v3.0 only](LICENSE)（`AGPL-3.0-only`）发布。分发程序及衍生版本时按协议提供对应源码。经网络提供修改版时，按 AGPL 第 13 节向交互用户提供该版本的对应源码。

用户自己的实验报告成稿、私有模版和本地配置由用户所有和控制，项目协议不覆盖这些用户文件。LabReport Studio 采用本地 BYOK，保存的 API Key 留在本机。第三方依赖各自适用 [第三方组件许可](THIRD_PARTY_NOTICES.md)。

The application is licensed under AGPL-3.0-only. Distributors and operators of modified network versions must follow the corresponding-source terms of the license. Users retain control of their reports, private templates, and local settings. Saved API credentials remain on the user's machine.
