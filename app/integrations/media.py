"""Download only explicitly trusted HTTPS image hosts; no redirects, no auth forwarding."""
import base64
import io
import ipaddress
import socket
from urllib.parse import urlsplit

import requests
from PIL import Image, ImageOps, UnidentifiedImageError

from app.integrations.image_hosts import is_allowed_image_host


from app.common.exceptions import MediaError


def image_host(url):
    try:
        u = urlsplit(url)
        if (u.scheme != "https" or not u.hostname or u.username or u.password or
                u.port not in (None,443) or u.fragment or len(url)>4096 or
                any(ord(ch)<33 for ch in url)):
            raise ValueError()
        return u.hostname.lower()
    except (TypeError, ValueError, AttributeError):
        raise MediaError("image_url") from None


def download_image(url, cfg, session=None):
    host = image_host(url)
    if not is_allowed_image_host(host, cfg.image_hosts):
        raise MediaError("image_host")
    # Only explicitly approved, trusted CDN DNS names, never URLs chosen by LLM.
    # Public DNS preflight; trusted CDN is required because DNS can change.
    try:
        addresses = {r[4][0] for r in socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)}
        if not addresses or any(not ipaddress.ip_address(a).is_global for a in addresses):
            raise MediaError("image_host")
    except (OSError,ValueError):
        raise MediaError("image_host") from None
    own = session is None
    session = session or requests.Session()
    try:
        session.trust_env = False
        with session.get(url, stream=True, timeout=(5,20), allow_redirects=False,
                         headers={"Accept":"image/jpeg,image/png,image/webp"}) as res:
            if res.status_code != 200:
                raise MediaError("image_download")
            limit=cfg.image_max_mb*1024*1024
            length=res.headers.get("Content-Length")
            if length and int(length)>limit:
                raise MediaError("image_size")
            data=bytearray()
            for chunk in res.iter_content(65536):
                data.extend(chunk)
                if len(data)>limit:
                    raise MediaError("image_size")
        with Image.open(io.BytesIO(data)) as img:
            if img.format not in ("JPEG","PNG","WEBP") or img.width*img.height>24000000:
                raise MediaError("image_format")
            img.load()
            img = ImageOps.exif_transpose(img).convert("RGB")
            img.thumbnail((1600,1600))
            clean=io.BytesIO()
            img.save(clean,format="JPEG",quality=90)
        return "data:image/jpeg;base64,"+base64.b64encode(clean.getvalue()).decode("ascii")
    except (requests.RequestException, OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        raise MediaError("image_download") from None
    finally:
        if own:
            session.close()
