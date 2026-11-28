# SPDX-License-Identifier: AGPL-3.0-only

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, copy_metadata


root = Path(SPECPATH).resolve().parent
frontend = root / "frontend" / "dist"
builtin = root / "backend" / "builtin"
if not (frontend / "index.html").is_file() or not (frontend / "assets").is_dir():
    raise SystemExit("Build frontend/dist before running PyInstaller.")


def bundled_file(source, destination):
    if not source.is_file() or source.resolve() != source:
        raise SystemExit(f"Missing or redirected bundle input: {source.relative_to(root)}")
    return str(source), destination


datas = []
for source in frontend.rglob("*"):
    if source.resolve() != source:
        raise SystemExit(f"Redirected frontend bundle input: {source.relative_to(root)}")
    if source.is_file():
        relative_dir = source.parent.relative_to(frontend).as_posix()
        datas.append(bundled_file(source, f"frontend/dist/{relative_dir}"))
for module in ("latex2mathml", "mathml2omml"):
    datas.extend(collect_data_files(module))
for name in (
    "builtin_docx_table.docx", "builtin_docx_table.png", "builtin_latex_paper.png",
    "builtin_latex_paper.tex.j2", "report_blocks.tex.j2",
):
    datas.append(bundled_file(builtin / "templates" / name, "data/templates/builtin"))
for name in ("builtin_docx_table.pdf", "builtin_latex_paper.pdf"):
    datas.append(bundled_file(builtin / "previews" / name, "data/templates/builtin"))
for name in (
    "01_strict_data_fidelity.md", "02_academic_plain_deai.md", "03_stem_symbol_unit.md",
    "04_figure_table_ref.md", "05_deep_error_analysis.md",
):
    datas.append(bundled_file(builtin / "skills" / name, "data/skills/builtin"))

# Package the installed runtime distributions' original notices and versions.
# Some hooks also collect metadata; PyInstaller deduplicates matching paths.
for distribution in (
    "fastapi", "starlette", "uvicorn", "pydantic", "pydantic-core", "openai", "httpx", "httpcore",
    "python-multipart", "python-dotenv", "PyYAML", "docxtpl", "python-docx", "python-pptx",
    "docxcompose", "Jinja2", "MarkupSafe", "Pillow", "latex2mathml", "mathml2omml-as",
    "docx2pdf", "pywin32", "PyMuPDF", "pdf2docx", "lxml", "numpy", "opencv-python-headless",
    "pywebview", "bottle", "pythonnet", "clr-loader",
):
    datas.extend(copy_metadata(distribution))
for package in ("react", "react-dom", "scheduler", "lucide-react", "tailwindcss"):
    source = root / "frontend" / "node_modules" / package
    for notice in sorted(source.glob("LICENSE*")):
        datas.append(bundled_file(notice, f"third_party/frontend/{package}"))
python_license = Path(sys.base_prefix) / "LICENSE.txt"
if python_license.is_file():
    datas.append((str(python_license), "third_party/cpython"))

hiddenimports = [
    "uvicorn.logging", "uvicorn.loops.auto", "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.auto", "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto", "uvicorn.lifespan.on", "uvicorn.lifespan.off",
    "fastapi", "pydantic", "pydantic_core", "python_multipart",
    "pythoncom", "pywintypes", "win32com", "win32com.client", "win32timezone",
    "lxml.etree", "lxml._elementpath", "docxtpl", "docx", "pptx", "pymupdf", "pdf2docx", "cv2",
    "webview", "webview.platforms.winforms", "webview.platforms.edgechromium", "clr", "pythonnet",
]

analysis = Analysis(
    [str(root / "desktop.py")],
    pathex=[str(root)],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["PyQt5", "PyQt6", "PySide2", "PySide6", "gi", "tkinter"],
    noarchive=False,
)
archive = PYZ(analysis.pure)
executable = EXE(
    archive,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="LabReportStudio",
    console=False,
    upx=False,
)
package = COLLECT(
    executable,
    analysis.binaries,
    analysis.datas,
    upx=False,
    name="LabReportStudio",
)
