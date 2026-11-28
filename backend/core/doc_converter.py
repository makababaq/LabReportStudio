"""Boundary conversion for Word 97–2003 and PDF imports."""

import logging
import os
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Timer, get_native_id
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from .errors import ApiError
from .schemas import EnvToolStatus
from .system_tools import find_soffice


_LOGGER = logging.getLogger(__name__)
_OLE_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_WORD_XML_DOCUMENT = 12
_WORD_BINARY_DOCUMENT = 0
_FORCE_DISABLE_MACROS = 3
COM_ENGINES = (
    ("Word.Application", "Microsoft Word"),
    ("KWPS.Application", "WPS"),
    ("WPS.Application", "WPS"),
)
OFFICE_COM_LOCK = Lock()


def _registered_com_engines() -> tuple[tuple[str, str], ...]:
    if os.name != "nt":
        return ()
    import winreg

    def registered(prog_id: str, view: int) -> bool:
        access = winreg.KEY_READ | view
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{prog_id}\CLSID", access=access) as key:
                clsid, _ = winreg.QueryValueEx(key, "")
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"CLSID\{clsid}\LocalServer32", access=access) as key:
                command, _ = winreg.QueryValueEx(key, "")
        except OSError:
            return False
        return bool(command)

    engines = [(prog_id, name) for prog_id, name in COM_ENGINES
               if any(registered(prog_id, view) for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY))]
    return tuple(engines)


def _com_runtime():
    try:
        import pythoncom
        from pywintypes import com_error
        from win32com.client import DispatchEx
    except ImportError:
        return None
    return pythoncom, DispatchEx, com_error


def doc_converter_status() -> EnvToolStatus:
    engines = _registered_com_engines()
    if engines and _com_runtime() is not None:
        return EnvToolStatus(ok=True, detail=f"DOC 转换优先使用 {engines[0][1]}（COM）。")
    if find_soffice():
        return EnvToolStatus(ok=True, detail="DOC 转换使用 LibreOffice Headless。")
    return EnvToolStatus(
        ok=False, detail="未检测到 DOC 转换引擎。",
        install_hint="安装 LibreOffice，或在 Windows 启用 Word / WPS 的 COM 自动化。",
    )


def convert_with_libreoffice(
    soffice: str, source: Path, workdir: Path, output_filter: str, *, input_filter: str = "",
) -> subprocess.CompletedProcess[str]:
    input_args = [f"--infilter={input_filter}"] if input_filter else []
    return subprocess.run(
        [soffice, f"-env:UserInstallation={(workdir / 'profile').as_uri()}", "--headless", *input_args,
         "--convert-to", output_filter, "--outdir", str(workdir), str(source.resolve())],
        stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace", timeout=90,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _has_ole_signature(path: Path) -> bool:
    with path.open("rb") as source:
        return source.read(len(_OLE_SIGNATURE)) == _OLE_SIGNATURE


def _valid_output(path: Path) -> bool:
    try:
        if path.suffix == ".doc":
            return _has_ole_signature(path)
        with ZipFile(path) as archive:
            return all(name in archive.NameToInfo for name in ("[Content_Types].xml", "word/document.xml"))
    except (OSError, BadZipFile):
        return False


@contextmanager
def _cancel_com_after(seconds: int):
    if os.name != "nt":
        yield
        return
    from ctypes import WinDLL

    ole = WinDLL("ole32")
    if ole.CoEnableCallCancellation(None) < 0:
        yield
        return
    caller = get_native_id()
    timer = Timer(seconds, ole.CoCancelCall, args=(caller, 0))
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        timer.join()
        ole.CoDisableCallCancellation(None)


def _try_com_engine(app, source: Path, destination: Path, prog_id: str, errors) -> bool:
    document = None
    owned_instance = True
    try:
        # Some WPS editions expose a single application instance. Leave an existing editor alone.
        if app.Documents.Count:
            owned_instance = False
            return False
        app.Visible = False
        app.DisplayAlerts = 0
        app.AutomationSecurity = _FORCE_DISABLE_MACROS
        extension = source.suffix.lower()
        open_options = {"ConfirmConversions": False, "ReadOnly": True, "AddToRecentFiles": False}
        if extension != ".pdf":
            open_options["PasswordDocument"] = uuid4().hex
        if extension == ".doc" and prog_id == "Word.Application":
            open_options["Format"] = 1  # wdOpenFormatDocument
        with _cancel_com_after(45):
            document = app.Documents.Open(str(source.resolve()), **open_options)
        file_format = _WORD_BINARY_DOCUMENT if destination.suffix == ".doc" else _WORD_XML_DOCUMENT
        if file_format == _WORD_BINARY_DOCUMENT:
            from .export_cleaning import prevent_attribution_author_stamp

            prevent_attribution_author_stamp(document, errors)
        with _cancel_com_after(45):
            try:
                document.SaveAs2(str(destination), FileFormat=file_format, AddToRecentFiles=False)
            except AttributeError:
                document.SaveAs(str(destination), FileFormat=file_format, AddToRecentFiles=False)
    finally:
        try:
            if document is not None:
                try:
                    with _cancel_com_after(5):
                        document.Close(False)
                except errors:
                    _LOGGER.warning("关闭 %s 自动化文档失败", prog_id)
                finally:
                    document = None
        finally:
            if owned_instance:
                try:
                    with _cancel_com_after(5):
                        app.Quit()
                except errors:
                    _LOGGER.warning("退出 %s 自动化实例失败", prog_id)
    return _valid_output(destination)


def _try_com(source: Path, destination: Path, *, word_only: bool = False) -> tuple[bool, bool]:
    engines = tuple((prog_id, name) for prog_id, name in _registered_com_engines()
                    if not word_only or prog_id == "Word.Application")
    runtime = _com_runtime() if engines else None
    if runtime is None:
        return False, False
    pythoncom, dispatch, com_error = runtime
    errors = (com_error, AttributeError, TypeError, OSError)
    with OFFICE_COM_LOCK:
        try:
            pythoncom.CoInitialize()
        except errors as error:
            _LOGGER.info("Office COM 初始化失败 (%s)", type(error).__name__)
            return False, False
        started = False
        try:
            for prog_id, _ in engines:
                try:
                    app = dispatch(prog_id)
                    started = True
                    try:
                        if _try_com_engine(app, source, destination, prog_id, errors):
                            return True, True
                    finally:
                        app = None
                except errors as error:
                    _LOGGER.info("%s 转换失败 (%s)", prog_id, type(error).__name__)
                destination.unlink(missing_ok=True)
        finally:
            pythoncom.CoUninitialize()
    return False, started


def try_pdf_to_docx_with_word(source: Path, destination: Path) -> bool:
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination = destination.parent.resolve() / destination.name
    with TemporaryDirectory(prefix=".word-pdf-", dir=destination.parent) as temporary:
        candidate = Path(temporary).resolve() / "converted.docx"
        converted, _ = _try_com(source, candidate, word_only=True)
        if not converted:
            return False
        candidate.replace(destination)
    return True


def _convert_doc(source: Path, destination: Path, *, to_doc: bool, allow_com: bool = True) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination = destination.parent.resolve() / destination.name
    extension = ".doc" if to_doc else ".docx"
    with TemporaryDirectory(prefix=".doc-convert-", dir=destination.parent) as temporary:
        workspace = Path(temporary).resolve()
        converted = workspace / source.with_suffix(extension).name
        success, started = _try_com(source, converted) if allow_com else (False, False)
        if success:
            converted.replace(destination)
            return

        soffice = find_soffice()
        if soffice is None:
            if started and not to_doc:
                raise ApiError(422, "INVALID_DOC", "无法读取 DOC 文档，请确认文件完整且未加密。")
            raise ApiError(503, "DOC_CONVERTER_UNAVAILABLE", "未能使用 Word、WPS 或 LibreOffice 转换 DOC。")

        output_filter = "doc:MS Word 97" if to_doc else "docx:Office Open XML Text"
        input_filter = "" if to_doc else "MS Word 97"
        try:
            result = convert_with_libreoffice(soffice, source, workspace, output_filter, input_filter=input_filter)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ApiError(503, "DOC_CONVERSION_FAILED", "LibreOffice 无法完成 DOC 转换。") from error
        if result.returncode != 0 or not _valid_output(converted):
            if to_doc:
                raise ApiError(503, "DOC_CONVERSION_FAILED", "LibreOffice 未能导出 DOC 成稿。")
            raise ApiError(422, "INVALID_DOC", "无法读取 DOC 文档，请确认文件完整且未加密。")
        converted.replace(destination)


def validate_legacy_doc(source: Path) -> None:
    if not _has_ole_signature(source):
        raise ApiError(422, "INVALID_DOC", "文件不是有效的 Word 97–2003 DOC 文档。")


def convert_legacy_doc(source: Path, destination: Path, *, allow_com: bool = True) -> None:
    validate_legacy_doc(source)
    _convert_doc(source, destination, to_doc=False, allow_com=allow_com)


def convert_to_legacy_doc(source: Path, destination: Path) -> None:
    _convert_doc(source, destination, to_doc=True)
