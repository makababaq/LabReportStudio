# 第三方组件许可 / Third-Party Notices

LabReport Studio 的源码使用 `AGPL-3.0-only`。以下直接依赖按 `requirements.txt`、`requirements-desktop.txt` 和 `frontend/package.json` 核对。第三方组件保留各自的版权与许可声明。版本列记录本次核对的版本。实际构建所用的版本可由构建环境与包清单确认。

LabReport Studio's source code uses `AGPL-3.0-only`. The direct dependencies below retain their own copyright notices and licenses. Version numbers identify the releases used to check this list.

## Python 运行时 / Python runtime

| 组件 / Component | 核对版本 / Checked version | 许可 / License |
| --- | --- | --- |
| [FastAPI](https://pypi.org/project/fastapi/) | 0.165.0 | MIT |
| [Uvicorn](https://pypi.org/project/uvicorn/) | 0.54.0 | BSD-3-Clause |
| [Pydantic](https://pypi.org/project/pydantic/) | 2.14.4 | MIT |
| [OpenAI Python SDK](https://pypi.org/project/openai/) | 2.54.0 | Apache-2.0 |
| [HTTPX](https://pypi.org/project/httpx/) | 0.29.0 | BSD-3-Clause |
| [python-multipart](https://pypi.org/project/python-multipart/) | 0.0.34 | Apache-2.0 |
| [python-dotenv](https://pypi.org/project/python-dotenv/) | 1.2.4 | BSD-3-Clause |
| [PyYAML](https://pypi.org/project/PyYAML/) | 6.0.4 | MIT |
| [docxtpl](https://pypi.org/project/docxtpl/) | 0.20.2 | LGPL-2.1-only |
| [python-docx](https://pypi.org/project/python-docx/) | 1.2.0 | MIT |
| [python-pptx](https://pypi.org/project/python-pptx/) | 1.0.2 | MIT |
| [docxcompose](https://pypi.org/project/docxcompose/) | 2.2.0 | MIT |
| [Jinja2](https://pypi.org/project/Jinja2/) | 3.1.6 | BSD-3-Clause |
| [Pillow](https://pypi.org/project/Pillow/) | 13.0.0 | MIT-CMU |
| [latex2mathml](https://pypi.org/project/latex2mathml/) | 3.81.1 | MIT |
| [mathml2omml-as](https://pypi.org/project/mathml2omml-as/) | 0.1.0 | MIT |
| [docx2pdf](https://pypi.org/project/docx2pdf/) | 0.1.8 | MIT |
| [pywin32](https://pypi.org/project/pywin32/) | 312 | Python Software Foundation License variant and component notices |
| [PyMuPDF / MuPDF](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright) | 1.28.2 (PyMuPDF) | GNU AGPL v3 for this distribution. Artifex also offers a commercial license |
| [pdf2docx](https://pypi.org/project/pdf2docx/) | 0.5.13 | MIT |
| [pywebview](https://pypi.org/project/pywebview/) | 6.2.1 | BSD-3-Clause |
| [CPython](https://docs.python.org/3/license.html) | 3.13.1 | PSF-2.0 and bundled notices |

## 界面与构建 / Frontend and build tools

| 组件 / Component | 核对版本 / Checked version | 许可 / License |
| --- | --- | --- |
| [React](https://www.npmjs.com/package/react) / [React DOM](https://www.npmjs.com/package/react-dom) | 19.3.1 | MIT |
| [lucide-react](https://www.npmjs.com/package/lucide-react) | 0.577.0 | ISC, with MIT terms for Feather-derived icons |
| [Tailwind CSS](https://www.npmjs.com/package/tailwindcss) / [Tailwind Vite Plugin](https://www.npmjs.com/package/@tailwindcss/vite) | 4.3.5 | MIT |
| [Vite](https://www.npmjs.com/package/vite) | 8.4.0 | MIT |
| [Vite React Plugin](https://www.npmjs.com/package/@vitejs/plugin-react) | 6.3.0 | MIT |
| [PyInstaller](https://pyinstaller.org/en/stable/license.html) | 6.22.3 | GPL-2.0 with the PyInstaller distribution exception. Some files use Apache-2.0 |

用户可按需要安装 Microsoft Edge WebView2 Runtime、Word/WPS、LibreOffice、XeLaTeX 和 Pandoc。各外部程序适用其发行者提供的条款。
