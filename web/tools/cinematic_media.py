"""Discover and prepare optional open-license cinematic media outside the trading runtime."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import re
import tempfile
from pathlib import Path
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

import cv2
import numpy as np

WEB = Path(__file__).resolve().parents[1]
OUT = WEB / "public" / "cinematic" / "approved"
MANIFEST = WEB / "src" / "cinematic-media.json"
COMMONS = "https://commons.wikimedia.org/w/api.php"
CONSENTED_LICENSES = {
    "cc0",
    "public domain",
    "cc by 4.0",
    "cc by-sa 4.0",
    "cc by 3.0",
    "cc by-sa 3.0",
}
THEMES = {
    "core": "server rack data center",
    "market": "financial exchange trading floor",
    "vault": "bank vault steel door",
}
MAX_DOWNLOAD = 24 * 1024 * 1024


def fetch(url: str, hosts: set[str], size: int) -> bytes:
    def allowed(target: str) -> bool:
        parsed = urlparse(target)
        return parsed.scheme == "https" and parsed.hostname in hosts and not parsed.username

    if not allowed(url):
        raise ValueError("Unexpected Commons host.")
    request = Request(
        url, headers={"User-Agent": "DESITRADERPRO-EA/1.0 (optional graphics asset preparation)"}
    )
    with urlopen(request, timeout=12) as response:
        if not allowed(response.geturl()):
            raise ValueError("Unexpected media redirect.")
        body = response.read(size + 1)
    if len(body) > size:
        raise ValueError("Media exceeds the download budget.")
    return body


def commons(**parameters):
    return json.loads(
        fetch(
            COMMONS
            + "?"
            + urlencode({"format": "json", "formatversion": 2, "action": "query", **parameters}),
            {"commons.wikimedia.org"},
            1500000,
        )
    )


def plain(value):
    return html.unescape(re.sub(r"<[^>]*>", "", value)).strip()[:240]


def approved_info(page, kind: str):
    info = (page.get("imageinfo") or [{}])[0]
    meta = info.get("extmetadata", {})
    license_name = plain(meta.get("LicenseShortName", {}).get("value", ""))
    if license_name.casefold() not in CONSENTED_LICENSES:
        return None
    source, license_url = (
        info.get("descriptionurl", ""),
        meta.get("LicenseUrl", {}).get("value", ""),
    )
    if urlparse(source).hostname != "commons.wikimedia.org":
        return None
    if license_name.casefold() == "public domain":
        license_url = source
    if urlparse(license_url).scheme not in {"https", "http"} or urlparse(
        license_url
    ).hostname not in {"creativecommons.org", "commons.wikimedia.org"}:
        return None
    mime = info.get("mime", "")
    if mime not in (
        {"image/jpeg", "image/png", "image/webp"}
        if kind == "image"
        else {"video/webm", "video/ogg"}
    ):
        return None
    if kind == "image" and (info.get("width", 0) < 800 or info.get("height", 0) < 400):
        return None
    if kind == "video" and (
        info.get("size", 0) > MAX_DOWNLOAD
        or info.get("width", 0) * info.get("height", 0) > 3840 * 2160
    ):
        return None
    creator = plain(meta.get("Artist", {}).get("value", ""))
    if not creator and license_name.casefold().startswith("cc by"):
        return None
    media_url = next(
        (
            url
            for url in (info.get("thumburl"), info.get("url"))
            if url and urlparse(url).hostname == "upload.wikimedia.org"
        ),
        None,
    )
    return {
        "title": page["title"],
        "creator": creator or "See source",
        "source": source,
        "license": license_name,
        "licenseUrl": license_url,
        "url": media_url,
        "kind": kind,
    }


def discover(theme: str, kind: str):
    term = THEMES[theme]
    extension = " filetype:video" if kind == "video" else " filetype:bitmap"
    result = commons(
        generator="search",
        gsrlimit=22,
        gsrnamespace=6,
        gsrsearch=term + extension,
        prop="imageinfo",
        iiprop="url|extmetadata|size|mime",
    )
    return [
        item
        for page in result.get("query", {}).get("pages", [])
        if (item := approved_info(page, kind))
    ]


def install(theme: str, kind: str, title: str):
    result = commons(
        titles=title,
        prop="imageinfo",
        iiprop="url|extmetadata|size|mime",
        **({"iiurlwidth": 1440} if kind == "image" else {}),
    )
    pages = result.get("query", {}).get("pages", [])
    meta = approved_info(pages[0], kind) if len(pages) == 1 else None
    if not meta or not meta["url"]:
        raise ValueError("File type, source, or license is outside the supported policy.")
    raw = fetch(meta.pop("url"), {"upload.wikimedia.org"}, MAX_DOWNLOAD)
    key = hashlib.sha256(raw).hexdigest()
    extension = "webp" if kind == "image" else "webm"
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / (key + "." + extension)
    if not path.exists():
        with tempfile.TemporaryDirectory(dir=OUT) as temporary:
            staged = Path(temporary) / path.name
            if kind == "image":
                picture = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
                if picture is None:
                    raise ValueError("Image cannot be decoded.")
                h, w = picture.shape[:2]
                scale = min(1, 1440 / w, 810 / h)
                resized = (
                    cv2.resize(
                        picture, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA
                    )
                    if scale < 1
                    else picture
                )
                if not cv2.imwrite(str(staged), resized, [cv2.IMWRITE_WEBP_QUALITY, 84]):
                    raise ValueError("WebP encoding failed.")
            else:
                local = Path(temporary) / "source"
                local.write_bytes(raw)
                convert_video(local, staged)
            staged.replace(path)
    catalog = json.loads(MANIFEST.read_text(encoding="utf-8-sig"))
    catalog[theme] = {**meta, "file": "/cinematic/approved/" + path.name}
    temporary_manifest = MANIFEST.with_suffix(".tmp")
    temporary_manifest.write_text(
        json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    temporary_manifest.replace(MANIFEST)
    print(f"{theme}: {path.name} ({path.stat().st_size} bytes)")


def convert_video(source: Path, target: Path):
    reader = cv2.VideoCapture(str(source))
    fps = reader.get(cv2.CAP_PROP_FPS)
    if not math.isfinite(fps) or fps < 1 or fps > 120:
        reader.release()
        raise ValueError("Video frame rate is unavailable.")
    writer = cv2.VideoWriter(str(target), cv2.VideoWriter_fourcc(*"VP80"), 15, (720, 405))
    written = 0
    try:
        if not writer.isOpened():
            raise ValueError("WebM encoder is unavailable.")
        for i in range(120):
            reader.set(cv2.CAP_PROP_POS_MSEC, i * 1000 / 15)
            ok, frame = reader.read()
            if not ok:
                break
            writer.write(cv2.resize(frame, (720, 405), interpolation=cv2.INTER_AREA))
            written += 1
    finally:
        writer.release()
        reader.release()
    if written < 2:
        raise ValueError("Video cannot be decoded.")


def verify():
    missing = []
    catalog = json.loads(MANIFEST.read_text(encoding="utf-8-sig"))
    for theme, item in catalog.items():
        path = OUT / Path(item["file"]).name
        if path.suffix == ".webp":
            healthy = path.is_file() and cv2.imread(str(path)) is not None
        else:
            decoder = cv2.VideoCapture(str(path))
            healthy = decoder.read()[0]
            decoder.release()
        if not healthy:
            missing.append(theme)
    print(json.dumps({"approved": len(catalog), "broken": missing}))
    return int(bool(missing))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    for operation in ("discover", "install"):
        command = commands.add_parser(operation)
        command.add_argument("theme", choices=THEMES)
        command.add_argument("--kind", choices=("image", "video"), default="image")
        if operation == "install":
            command.add_argument("title", help="Exact reviewed Wikimedia Commons File: title")
    commands.add_parser("verify")
    args = parser.parse_args()
    if args.operation == "discover":
        print(json.dumps(discover(args.theme, args.kind), indent=2, ensure_ascii=False))
    elif args.operation == "install":
        install(args.theme, args.kind, args.title)
    else:
        return verify()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
