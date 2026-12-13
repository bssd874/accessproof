"""Invocation-local startup of the Chromium package verified on Vercel."""

import asyncio
import os
import platform
import tarfile
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import brotli
from playwright.async_api import async_playwright

ASSETS = Path(__file__).resolve().parents[2] / "vendor" / "chromium"
COMPAT = ASSETS / "compat"
CHROMIUM_VERSION = "158.0.8127.0"
ARCHIVES = ("al2023", "fonts", "swiftshader")


def packaged_browser_version() -> str | None:
    required = (ASSETS / "chromium.br", COMPAT / "libatomic.so.1",
                *(ASSETS / f"{name}.tar.br" for name in ARCHIVES))
    if platform.system() == "Linux" and platform.machine() == "x86_64" and all(path.is_file() for path in required):
        return CHROMIUM_VERSION
    return None


def _inflate(source: Path, destination: Path) -> None:
    decoder = brotli.Decompressor()
    try:
        with source.open("rb") as compressed, destination.open("wb") as output:
            for chunk in iter(lambda: compressed.read(128 * 1024), b""):
                output.write(decoder.process(chunk))
        if not decoder.is_finished():
            raise OSError("Incomplete Chromium package")
    except brotli.error:
        raise OSError("Invalid Chromium package") from None


def _unpack(scratch: Path) -> Path:
    executable = scratch / "chromium"
    _inflate(ASSETS / "chromium.br", executable)
    executable.chmod(0o700)
    for name in ARCHIVES:
        with TemporaryDirectory(dir=scratch) as staging:
            archive = Path(staging) / "archive.tar"
            _inflate(ASSETS / f"{name}.tar.br", archive)
            folder = scratch / name if name in {"al2023", "fonts"} else scratch
            folder.mkdir(exist_ok=True)
            try:
                with tarfile.open(archive, "r:") as bundle:
                    bundle.extractall(folder, filter="data")
            except tarfile.TarError:
                raise OSError("Invalid Chromium package archive") from None
    return executable


def configure_playwright_driver() -> None:
    libraries = os.getenv("LD_LIBRARY_PATH", "").split(os.pathsep)
    if str(COMPAT) not in libraries:
        os.environ["LD_LIBRARY_PATH"] = os.pathsep.join([str(COMPAT), *filter(None, libraries)])


@asynccontextmanager
async def packaged_browser():
    if not packaged_browser_version():
        raise OSError("The Linux Chromium package is unavailable")
    configure_playwright_driver()
    with TemporaryDirectory(prefix="accessproof-chromium-", dir="/tmp") as directory:
        scratch = Path(directory)
        executable = _unpack(scratch)
        fonts = scratch / "fonts.conf"
        fonts.write_text(f"<fontconfig><dir>{scratch / 'fonts'}</dir>"
                         f"<cachedir>{scratch / 'font-cache'}</cachedir></fontconfig>", encoding="utf-8")
        browser_env = {
            "HOME": str(scratch), "TMPDIR": str(scratch), "LANG": "C.UTF-8", "PATH": os.defpath,
            "LD_LIBRARY_PATH": os.pathsep.join((str(scratch / "al2023" / "lib"), str(COMPAT))),
            "FONTCONFIG_FILE": str(fonts),
        }
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=executable, env=browser_env, timeout=8000,
                args=["--disable-background-networking", "--no-proxy-server", "--disable-gpu",
                      "--no-zygote", "--disable-dev-shm-usage"],
            )
            try:
                yield browser
            finally:
                async with asyncio.timeout(4):
                    await browser.close()
