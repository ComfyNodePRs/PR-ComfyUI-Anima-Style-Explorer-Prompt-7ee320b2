import asyncio
import base64
import ipaddress
import logging
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import urllib.parse
import urllib.request
import uuid
import zipfile

import aiohttp
import aiohttp.abc
from aiohttp import web

if "server" in sys.modules:
    try:
        from server import PromptServer
    except Exception:
        PromptServer = None
else:
    PromptServer = None

if "folder_paths" in sys.modules:
    folder_paths = sys.modules["folder_paths"]
else:
    try:
        import folder_paths
    except Exception:
        folder_paths = None

logger = logging.getLogger(__name__)

# =====================================================================
# 🔧 常量与预编译正则
# =====================================================================

NODE_ROOT_DIR = os.path.dirname(os.path.realpath(__file__))
STYLE_DB_DIR = os.path.join(NODE_ROOT_DIR, "style_db")
os.makedirs(STYLE_DB_DIR, exist_ok=True)

MAX_SIZE = 30 * 1024 * 1024
_COMMA_SPACE_RE = re.compile(r",\s*")
_SAFE_FILENAME_RE = re.compile(r"[^a-zA-Z0-9._-]")

_download_db_lock = asyncio.Lock()
_db_status_cache = {
    "key": None,
    "ready": False,
}


# =====================================================================
# 📦 图库状态检测（带轻量 mtime 缓存 + O(1) scandir）与安全解压辅助函数
# =====================================================================

def invalidate_style_db_cache() -> None:
    """清除离线图库状态缓存。"""
    _db_status_cache["key"] = None
    _db_status_cache["ready"] = False


def check_style_db_ready(style_db_dir: str = STYLE_DB_DIR) -> bool:
    """利用 mtime 缓存与 os.scandir O(1) 迭代检测离线图库是否就绪，避免全量遍历 40,000+ 图片。"""
    index_html = os.path.join(style_db_dir, "index.html")
    data_js = os.path.join(style_db_dir, "app", "data.js")
    app_js = os.path.join(style_db_dir, "app", "app.js")
    images_dir = os.path.join(style_db_dir, "images")
    similar_dir = os.path.join(style_db_dir, "similar")
    try:
        index_stat = os.stat(index_html)
        data_stat = os.stat(data_js)
        app_stat = os.stat(app_js)
        images_stat = os.stat(images_dir)
        similar_stat = os.stat(similar_dir)
    except OSError:
        invalidate_style_db_cache()
        return False

    if (
        not stat.S_ISREG(index_stat.st_mode)
        or not stat.S_ISREG(data_stat.st_mode)
        or not stat.S_ISREG(app_stat.st_mode)
        or not stat.S_ISDIR(images_stat.st_mode)
        or not stat.S_ISDIR(similar_stat.st_mode)
    ):
        invalidate_style_db_cache()
        return False

    cache_key = (
        os.path.abspath(style_db_dir),
        index_stat.st_mtime_ns,
        data_stat.st_mtime_ns,
        app_stat.st_mtime_ns,
        images_stat.st_mtime_ns,
        similar_stat.st_mtime_ns,
    )
    if _db_status_cache["key"] == cache_key:
        return _db_status_cache["ready"]

    try:
        with os.scandir(images_dir) as it_img, os.scandir(similar_dir) as it_sim:
            is_ready = (next(it_img, None) is not None) and (next(it_sim, None) is not None)
    except OSError:
        is_ready = False

    _db_status_cache["key"] = cache_key
    _db_status_cache["ready"] = is_ready
    return is_ready


def patch_style_db_for_offline(style_db_dir: str = STYLE_DB_DIR) -> None:
    """将下载解压后的 style_db 前端文件自动修补为 100% 离线优先模式，消除外网阻塞与已知脚本冲突。"""
    app_js_path = os.path.join(style_db_dir, "app", "app.js")
    if os.path.isfile(app_js_path):
        try:
            with open(app_js_path, "r", encoding="utf-8") as f:
                content = f.read()
            updated = re.sub(
                r"\bconst\s+FORCE_ONLINE\s*=\s*true\s*;",
                "const FORCE_ONLINE = false;",
                content,
            )
            updated = re.sub(
                r"if\s*\(\s*currentView\s*===\s*['\"]gallery['\"]\s*\)\s*\{\s*setTimeout\(\s*checkAndLoadMoreIfContentDoesNotFillScreen\s*,\s*100\s*\);\s*\}\s*else\s+if\s*\(\s*currentView\s*===\s*['\"]favorites['\"]\s*\)\s*\{\s*renderFavorites\(\);\s*\}",
                "if (typeof updateVirtualScroll === 'function') { virtualState = { startIndex: -1, endIndex: -1 }; updateVirtualScroll(); }",
                updated,
            )
            updated = updated.replace(
                "setTimeout(checkAndLoadMoreIfContentDoesNotFillScreen, 100);",
                "if (typeof updateVirtualScroll === 'function') { virtualState = { startIndex: -1, endIndex: -1 }; updateVirtualScroll(); }",
            )
            if "ANIMA_EDGE_WAKEUP_HOOK" not in updated:
                edge_hook = (
                    "\n// ANIMA_EDGE_WAKEUP_HOOK\n"
                    "window.addEventListener('mousemove', function(e) {\n"
                    "    if (e.clientX >= window.innerWidth - 30) {\n"
                    "        try {\n"
                    "            if (window.parent && window.parent !== window) {\n"
                    "                if (window.parent.Danbooru_E_Hentai_SplitWindow && !window.parent.Danbooru_E_Hentai_SplitWindow.closed) {\n"
                    "                    window.parent.Danbooru_E_Hentai_SplitWindow.focus();\n"
                    "                }\n"
                    "                window.parent.postMessage({ type: 'ANIMA_EDGE_WAKEUP' }, '*');\n"
                    "            }\n"
                    "        } catch (err) {}\n"
                    "    }\n"
                    "}, { passive: true });\n"
                )
                updated = updated.rstrip() + edge_hook
            if updated != content:
                with open(app_js_path, "w", encoding="utf-8") as f:
                    f.write(updated)
        except OSError as e:
            logger.warning("[Anima] 修补 app.js 失败: %s", e)

    style_css_path = os.path.join(style_db_dir, "app", "style.css")
    if os.path.isfile(style_css_path):
        try:
            with open(style_css_path, "r", encoding="utf-8") as f:
                content = f.read()
            updated = content.replace(
                "--grid-columns: calc(var(--base-cols) + var(--grid-offset));",
                "--grid-columns: max(1, calc(var(--base-cols) + var(--grid-offset)));",
            )
            if updated != content:
                with open(style_css_path, "w", encoding="utf-8") as f:
                    f.write(updated)
        except OSError as e:
            logger.warning("[Anima] 修补 style.css 失败: %s", e)

    about_html_path = os.path.join(style_db_dir, "about.html")
    if os.path.isfile(about_html_path):
        try:
            with open(about_html_path, "r", encoding="utf-8") as f:
                content = f.read()
            updated = re.sub(
                r'\s*<script\s+src=["\']app/(?:data|app)\.js(?:\?[^"\']*)?["\']>\s*</script>',
                "",
                content,
            )
            if updated != content:
                with open(about_html_path, "w", encoding="utf-8") as f:
                    f.write(updated)
        except OSError as e:
            logger.warning("[Anima] 修补 about.html 失败: %s", e)

    index_html_path = os.path.join(style_db_dir, "index.html")
    if os.path.isfile(index_html_path):
        try:
            with open(index_html_path, "r", encoding="utf-8") as f:
                content = f.read()
            updated = re.sub(
                r'\s*<script\s+async\s+src=["\']https://www\.googletagmanager\.com/gtag/js[^"\']*["\']>\s*</script>\s*<script>[\s\S]*?gtag\([\s\S]*?\);\s*</script>',
                "",
                content,
            )
            updated = re.sub(r'href="app/style\.css\?v=\d+"', 'href="app/style.css?v=24"', updated)
            updated = re.sub(r'src="app/data\.js\?v=\d+"', 'src="app/data.js?v=24"', updated)
            updated = re.sub(r'src="app/app\.js\?v=\d+"', 'src="app/app.js?v=24"', updated)
            if updated != content:
                with open(index_html_path, "w", encoding="utf-8") as f:
                    f.write(updated)
        except OSError as e:
            logger.warning("[Anima] 修补 index.html 失败: %s", e)


def safe_extract_zip_strip_top(zip_path: str, target_dir: str) -> None:
    """解压 ZIP 压缩包并剥离顶层目录，同时执行严格的 Zip Slip 路径穿越校验与流式写入。"""
    target_dir_abs = os.path.abspath(target_dir)
    os.makedirs(target_dir_abs, exist_ok=True)

    with zipfile.ZipFile(zip_path, "r") as zip_ref:
        for member in zip_ref.namelist():
            parts = member.split("/", 1)
            if len(parts) <= 1 or not parts[1]:
                continue

            rel_part = parts[1]
            # 拦截绝对路径或盘符注入
            if rel_part.startswith(("/", "\\")) or os.path.splitdrive(rel_part)[0]:
                raise ValueError(f"安全防御：检测到非法压缩包路径 {member}")

            target_file = os.path.abspath(os.path.join(target_dir_abs, rel_part))
            if os.path.commonpath([target_dir_abs, target_file]) != target_dir_abs:
                raise ValueError(f"安全防御：检测到 Zip Slip 路径穿越 {member}")

            if member.endswith("/"):
                os.makedirs(target_file, exist_ok=True)
            else:
                os.makedirs(os.path.dirname(target_file), exist_ok=True)
                with zip_ref.open(member) as src, open(target_file, "wb") as dst:
                    shutil.copyfileobj(src, dst)


def _download_and_extract_db_sync(
    style_db_dir: str = STYLE_DB_DIR,
    node_root_dir: str = NODE_ROOT_DIR,
) -> None:
    """在后台线程中执行的同步下载与解压逻辑，避免阻塞主事件循环。"""
    try:
        from huggingface_hub import snapshot_download

        snapshot_download(
            repo_id="Kellenok/anima",
            repo_type="dataset",
            local_dir=style_db_dir,
        )
    except ImportError:
        if os.path.isdir(os.path.join(style_db_dir, ".git")):
            subprocess.run(["git", "-C", style_db_dir, "pull", "--ff-only"], check=True)
        elif os.path.exists(style_db_dir) and os.listdir(style_db_dir):
            temp_clone_dir = os.path.join(node_root_dir, f"anima_hf_temp_{uuid.uuid4().hex[:8]}")
            try:
                subprocess.run(
                    ["git", "clone", "https://huggingface.co/datasets/Kellenok/anima", temp_clone_dir],
                    check=True,
                )
                shutil.copytree(temp_clone_dir, style_db_dir, dirs_exist_ok=True)
            finally:
                if os.path.exists(temp_clone_dir):
                    shutil.rmtree(temp_clone_dir, ignore_errors=True)
        else:
            os.makedirs(style_db_dir, exist_ok=True)
            subprocess.run(
                ["git", "clone", "https://huggingface.co/datasets/Kellenok/anima", style_db_dir],
                check=True,
            )

    github_zip_url = "https://github.com/Kellenok/animterest/archive/refs/heads/main.zip"
    github_zip_path = os.path.join(node_root_dir, f"animterest_temp_{uuid.uuid4().hex[:8]}.zip")

    try:
        req = urllib.request.Request(
            github_zip_url,
            headers={"User-Agent": "ComfyUI-Anima-Style-Explorer/1.0"},
        )
        with urllib.request.urlopen(req, timeout=60) as resp, open(github_zip_path, "wb") as out_file:
            shutil.copyfileobj(resp, out_file)
        safe_extract_zip_strip_top(github_zip_path, style_db_dir)
        patch_style_db_for_offline(style_db_dir)
    finally:
        if os.path.exists(github_zip_path):
            try:
                os.remove(github_zip_path)
            except OSError:
                pass

    invalidate_style_db_cache()


# =====================================================================
# 🛡️ 安全防御核心辅助函数
# =====================================================================

_FAKE_IP_V4_NET = ipaddress.ip_network("198.18.0.0/15")
_FAKE_IP_V6_NET = ipaddress.ip_network("fc00::/18")
_BLOCKED_HOSTNAMES = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}


def _is_forbidden_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, allow_fake_ip: bool = True) -> bool:
    """判断 IP 是否属于严禁访问的本机回环、局域网或链路本地地址（放行代理软件 TUN Fake-IP 198.18.0.0/15）。"""
    if allow_fake_ip:
        if (ip.version == 4 and ip in _FAKE_IP_V4_NET) or (ip.version == 6 and ip in _FAKE_IP_V6_NET):
            return False
    return (
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def verify_and_get_safe_ips(hostname: str, has_system_proxy: bool = False):
    """解析主机名并校验 IP 安全性（防范 SSRF，同时兼容 Clash/v2ray TUN Fake-IP 与系统代理模式）。"""
    if not hostname:
        return False, []
    host_clean = hostname.strip().lower().rstrip(".")
    if host_clean in _BLOCKED_HOSTNAMES or host_clean.endswith((".local", ".lan", ".internal", ".arpa")):
        return False, []

    # 若 hostname 本身就是字面量 IP，直接严格校验（不允许回环与局域网 IP）
    try:
        literal_ip = ipaddress.ip_address(host_clean.split("%")[0])
        if _is_forbidden_ip(literal_ip, allow_fake_ip=True):
            return False, []
        fam = socket.AF_INET6 if literal_ip.version == 6 else socket.AF_INET
        return True, [(fam, str(literal_ip))]
    except ValueError:
        pass

    try:
        addr_info = socket.getaddrinfo(hostname, None)
        safe_ips = []
        seen = set()
        for item in addr_info:
            family, _, _, _, sockaddr = item
            ip_str = sockaddr[0]
            if "%" in ip_str:
                ip_str = ip_str.split("%")[0]
            ip = ipaddress.ip_address(ip_str)
            if _is_forbidden_ip(ip, allow_fake_ip=True):
                # 若开启了系统代理，海外图床域名可能被本地 ISP DNS 污染为 127.0.0.1 / 0.0.0.0，此时交由系统代理远程解析
                if has_system_proxy and "." in host_clean:
                    continue
                return False, []
            key = (family, ip_str)
            if key not in seen:
                seen.add(key)
                safe_ips.append(key)
        if safe_ips:
            return True, safe_ips
        if has_system_proxy and "." in host_clean:
            return True, []
        return False, []
    except Exception:
        # 若开启了系统代理，本地 DNS 无法解析海外域名时允许通过代理发起请求
        if has_system_proxy and "." in host_clean:
            return True, []
        return False, []


def _get_system_proxy_for_scheme(scheme: str) -> str | None:
    """获取当前环境变量或 Windows 系统代理地址。"""
    try:
        proxies = urllib.request.getproxies()
        proxy = proxies.get(scheme) or proxies.get("http") or proxies.get(" https") or proxies.get("all")
        if proxy and isinstance(proxy, str):
            proxy = proxy.strip()
            if proxy and not proxy.startswith(("http://", "https://", "socks")):
                proxy = f"http://{proxy}"
            return proxy
    except Exception:
        pass
    return None


def _build_browser_headers(parsed_url: urllib.parse.ParseResult) -> dict[str, str]:
    """构建模拟浏览器的请求头与防盗链 Referer，解决 Danbooru / E-Hentai 等图床返回 HTTP 403 的问题。"""
    host_lower = (parsed_url.hostname or "").lower()
    if "donmai.us" in host_lower:
        referer = "https://danbooru.donmai.us/"
    elif any(d in host_lower for d in ("e-hentai.org", "ehgt.org", "hath.network", "exhentai.org")):
        referer = "https://e-hentai.org/"
    elif "pximg.net" in host_lower or "pixiv.net" in host_lower:
        referer = "https://www.pixiv.net/"
    else:
        referer = f"{parsed_url.scheme}://{parsed_url.netloc}/"

    return {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": referer,
    }


def _curl_fallback_download(url: str, target_path: str, headers: dict[str, str], proxy_url: str | None) -> bool:
    """当目标图床因 Cloudflare TLS 指纹拦截 aiohttp 返回 403 时，使用系统原生 curl 进行降级下载。"""
    curl_bin = shutil.which("curl.exe") or shutil.which("curl")
    if not curl_bin:
        return False
    cmd = [
        curl_bin,
        "-sSL",
        "--fail",
        "--proto",
        "=http,https",
        "--max-time",
        "20",
        "--max-filesize",
        str(MAX_SIZE),
        "-A",
        headers.get("User-Agent", "Mozilla/5.0"),
        "-e",
        headers.get("Referer", ""),
        "-H",
        f"Accept: {headers.get('Accept', '*/*')}",
        "-o",
        target_path,
    ]
    if proxy_url and proxy_url.startswith(("http://", "https://", "socks")):
        cmd.extend(["-x", proxy_url])
    cmd.append(url)
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=22, check=False)
        return res.returncode == 0 and os.path.isfile(target_path) and os.path.getsize(target_path) > 0
    except Exception:
        return False



def verify_image_dna(file_path: str):
    """通过文件头部魔数（Magic Bytes）及 Pillow 兜底校验真实图片格式，支持主流与次世代图片格式。"""
    try:
        if not os.path.exists(file_path):
            return False
        with open(file_path, "rb") as f:
            header = f.read(32)
        if len(header) < 4:
            return False
        if header.startswith(b"\x89PNG\r\n\x1a\n"):
            return "png"
        if header.startswith(b"\xff\xd8\xff"):
            return "jpeg"
        if header.startswith((b"GIF87a", b"GIF89a")):
            return "gif"
        if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
            return "webp"
        if header.startswith(b"BM") and len(header) >= 14:
            return "bmp"
        if header.startswith((b"II*\x00", b"MM\x00*")):
            return "tiff"
        if header.startswith((b"\x00\x00\x01\x00", b"\x00\x00\x02\x00")):
            return "ico"
        if len(header) >= 12 and header[4:8] == b"ftyp":
            brand = header[8:12]
            if brand in (b"avif", b"avis", b"mif1", b"msf1"):
                return "avif"
            if brand in (b"heic", b"heix", b"hevc", b"hevx"):
                return "heic"
        if header.startswith(b"\xff\x0a") or header.startswith(b"\x00\x00\x00\x0cJXL \r\n\x87\n"):
            return "jxl"

        # Pillow 兜底检测其他合法图片格式（如 TGA / PPM / MPO / APNG 等）
        try:
            from PIL import Image

            with Image.open(file_path) as img:
                img.verify()
                fmt = (img.format or "").lower()
                if fmt in ("jpeg", "jpg", "mpo"):
                    return "jpeg"
                if fmt in ("png", "apng", "webp", "gif", "bmp", "tiff", "ico", "avif", "heic", "tga", "ppm"):
                    return "png" if fmt == "apng" else fmt
        except Exception:
            pass
        return False
    except Exception:
        return False


_EXT_MAP = {
    "jpeg": ".jpg",
    "png": ".png",
    "webp": ".webp",
    "gif": ".gif",
    "bmp": ".bmp",
    "tiff": ".tiff",
    "ico": ".ico",
    "avif": ".avif",
    "heic": ".heic",
    "jxl": ".jxl",
    "tga": ".tga",
    "ppm": ".ppm",
}


def _resolve_expected_ext(actual_type: str) -> str:
    return _EXT_MAP.get(actual_type, f".{actual_type}")


def sanitize_filename(filename: str) -> str:
    """清洗外部 URL 提取的文件名，过滤危险字符并限制长度。"""
    base = os.path.basename(filename or "")
    base = _SAFE_FILENAME_RE.sub("_", base).lstrip(".")
    if not base or "." not in base:
        return f"anima_drag_{uuid.uuid4().hex[:8]}.png"
    name_part, ext_part = os.path.splitext(base)
    if not name_part:
        name_part = f"anima_drag_{uuid.uuid4().hex[:8]}"
    return f"{name_part[:120]}{ext_part[:16]}"


def _extract_local_anima_asset_path(raw_url: str, style_db_dir: str = STYLE_DB_DIR) -> str | None:
    """若 URL 指向本地 /anima_assets/ 或 style_db 相对路径，返回安全的本地绝对路径，否则返回 None。"""
    if not raw_url or not isinstance(raw_url, str):
        return None
    cleaned = raw_url.strip()
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme and parsed.scheme not in ("http", "https"):
        return None

    raw_path = urllib.parse.unquote(parsed.path or "")
    rel_path = None
    if raw_path.startswith("/anima_assets/"):
        rel_path = raw_path[len("/anima_assets/"):]
    elif not parsed.scheme:
        if raw_path.startswith("./images/"):
            rel_path = raw_path[2:]
        elif raw_path.startswith("images/"):
            rel_path = raw_path
        elif raw_path.startswith("./") or ".." in raw_path:
            rel_path = raw_path

    if not rel_path:
        return None

    if rel_path.startswith(("/", "\\")) or os.path.splitdrive(rel_path)[0]:
        raise PermissionError("安全防御：检测到本地资源路径穿越")

    style_db_abs = os.path.abspath(style_db_dir)
    candidate = os.path.abspath(os.path.join(style_db_abs, rel_path))
    if os.path.commonpath([style_db_abs, candidate]) != style_db_abs or candidate == style_db_abs:
        raise PermissionError("安全防御：检测到本地资源路径穿越")

    return candidate


# =====================================================================
# 🌐 路由处理函数与 ComfyUI 路由挂载
# =====================================================================

async def check_db_route(request):
    is_ready = check_style_db_ready(STYLE_DB_DIR)
    return web.json_response({"ready": is_ready, "path": STYLE_DB_DIR})


async def download_db_route(request):
    if _download_db_lock.locked():
        return web.json_response(
            {"success": False, "error": "离线图库下载任务正在后台进行中，请勿重复触发"},
            status=429,
        )

    async with _download_db_lock:
        try:
            await asyncio.to_thread(_download_and_extract_db_sync, STYLE_DB_DIR, NODE_ROOT_DIR)
            return web.json_response({"success": True})
        except Exception as e:
            logger.exception("[Anima] 下载或解压离线图库失败")
            return web.json_response({"success": False, "error": str(e)}, status=500)


def _get_comfy_input_dir() -> str:
    if folder_paths is not None and hasattr(folder_paths, "get_input_directory"):
        return os.path.abspath(folder_paths.get_input_directory())
    return os.path.abspath(os.path.join(NODE_ROOT_DIR, "..", "..", "input"))


def _finalize_saved_image(temp_path: str, input_dir: str, original_filename: str) -> str:
    """校验图片真实格式，必要时通过 Pillow 转换为 ComfyUI LoadImage 原生兼容格式并返回最终文件名。"""
    actual_type = verify_image_dna(temp_path)
    if not actual_type:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        raise ValueError("安全拦截：非法或不支持的图片格式！")

    # 若为特殊格式（如 ico / tga / ppm / avif / heic），尝试通过 Pillow 统一转为无损 PNG 确保 LoadImage 100% 兼容
    if actual_type in ("ico", "tga", "ppm", "avif", "heic"):
        try:
            from PIL import Image

            converted_path = f"{temp_path}.converted.png"
            with Image.open(temp_path) as img:
                if img.mode not in ("RGB", "RGBA"):
                    img = img.convert("RGBA")
                img.save(converted_path, format="PNG")
            os.replace(converted_path, temp_path)
            actual_type = "png"
        except Exception:
            pass

    name_without_ext, _ = os.path.splitext(original_filename)
    expected_ext = _resolve_expected_ext(actual_type)
    final_filename = f"{name_without_ext}{expected_ext}"
    final_target_path = os.path.abspath(os.path.join(input_dir, final_filename))

    counter = 1
    while os.path.exists(final_target_path):
        final_filename = f"{name_without_ext}_{counter:05d}{expected_ext}"
        final_target_path = os.path.abspath(os.path.join(input_dir, final_filename))
        counter += 1

    os.replace(temp_path, final_target_path)
    return final_filename


async def upload_url_route(request):
    temp_target_path = None
    try:
        data = await request.json()
        if not isinstance(data, dict):
            return web.json_response({"success": False, "error": "请求数据格式错误"}, status=400)

        url = data.get("url")
        base64_data = data.get("base64_data")
        raw_filename = data.get("filename") or ""

        # 分支 1：支持前端直接上传的 Base64 图片数据或 data:image/... URI（完全绕过 Cloudflare 403）
        if (isinstance(base64_data, str) and base64_data.strip()) or (
            isinstance(url, str) and url.strip().startswith("data:image/")
        ):
            b64_str = (base64_data or url).strip()
            if "," in b64_str and b64_str.startswith("data:"):
                b64_str = b64_str.split(",", 1)[1]
            raw_bytes = base64.b64decode(b64_str)
            if len(raw_bytes) > MAX_SIZE:
                return web.json_response({"success": False, "error": "文件体积超出30MB限制"}, status=400)

            input_dir = _get_comfy_input_dir()
            os.makedirs(input_dir, exist_ok=True)
            original_filename = sanitize_filename(raw_filename or f"anima_paste_{uuid.uuid4().hex[:8]}.png")
            temp_target_path = os.path.abspath(
                os.path.join(input_dir, f"{original_filename}.{uuid.uuid4().hex[:8]}.downloading")
            )
            if os.path.commonpath([input_dir, temp_target_path]) != input_dir:
                return web.json_response({"success": False, "error": "安全防御：检测到路径穿越攻击"}, status=403)

            with open(temp_target_path, "wb") as f:
                f.write(raw_bytes)

            try:
                final_filename = await asyncio.to_thread(
                    _finalize_saved_image, temp_target_path, input_dir, original_filename
                )
            except ValueError as ve:
                return web.json_response({"success": False, "error": str(ve)}, status=400)

            return web.json_response({"success": True, "name": final_filename})

        if not url or not isinstance(url, str):
            return web.json_response({"success": False, "error": "未接收到有效的图片URL"}, status=400)

        url = url.strip()
        if url.startswith("//"):
            url = f"https:{url}"

        # 分支 2：优先识别本地离线图库 (/anima_assets/ 或 ./images/) 拖拽请求，免除网络回环并避免 SSRF 误拦截
        try:
            local_asset_path = _extract_local_anima_asset_path(url, STYLE_DB_DIR)
        except PermissionError as pe:
            return web.json_response({"success": False, "error": str(pe)}, status=403)

        if local_asset_path is not None:
            if not os.path.isfile(local_asset_path):
                return web.json_response(
                    {"success": False, "error": "本地图库图片不存在"},
                    status=404,
                )
            if os.path.getsize(local_asset_path) > MAX_SIZE:
                return web.json_response(
                    {"success": False, "error": "文件体积超出30MB限制"},
                    status=400,
                )
            actual_type = verify_image_dna(local_asset_path)
            if not actual_type:
                return web.json_response(
                    {"success": False, "error": "安全拦截：非法图片格式！"},
                    status=400,
                )

            input_dir = _get_comfy_input_dir()
            os.makedirs(input_dir, exist_ok=True)
            original_filename = sanitize_filename(os.path.basename(local_asset_path))
            name_without_ext, _ = os.path.splitext(original_filename)
            expected_ext = _resolve_expected_ext(actual_type)
            final_filename = f"{name_without_ext}{expected_ext}"
            final_target_path = os.path.abspath(os.path.join(input_dir, final_filename))

            counter = 1
            while os.path.exists(final_target_path):
                final_filename = f"{name_without_ext}_{counter:05d}{expected_ext}"
                final_target_path = os.path.abspath(os.path.join(input_dir, final_filename))
                counter += 1

            await asyncio.to_thread(shutil.copy2, local_asset_path, final_target_path)
            return web.json_response({"success": True, "name": final_filename})

        parsed_url = urllib.parse.urlparse(url)
        if parsed_url.scheme not in ("http", "https"):
            return web.json_response({"success": False, "error": "安全防御：非法协议"}, status=403)

        hostname = parsed_url.hostname
        if not hostname:
            return web.json_response({"success": False, "error": "安全防御：非法主机名"}, status=403)

        proxy_url = _get_system_proxy_for_scheme(parsed_url.scheme)
        has_proxy = bool(proxy_url)

        is_safe, safe_ips = await asyncio.to_thread(verify_and_get_safe_ips, hostname, has_proxy)
        if not is_safe:
            return web.json_response(
                {"success": False, "error": "安全防御：禁止访问内网或解析异常"},
                status=403,
            )

        input_dir = _get_comfy_input_dir()
        os.makedirs(input_dir, exist_ok=True)
        original_filename = sanitize_filename(os.path.basename(parsed_url.path))

        temp_target_path = os.path.abspath(
            os.path.join(input_dir, f"{original_filename}.{uuid.uuid4().hex[:8]}.downloading")
        )
        if os.path.commonpath([input_dir, temp_target_path]) != input_dir:
            return web.json_response(
                {"success": False, "error": "安全防御：检测到路径穿越攻击"},
                status=403,
            )

        request_headers = _build_browser_headers(parsed_url)
        downloaded_ok = False
        last_http_status = None

        class PinResolver(aiohttp.abc.AbstractResolver):
            def __init__(self, initial_host: str, initial_ips: list):
                self._host_map = {initial_host.lower(): initial_ips}

            async def resolve(self, host, port=0, family=socket.AF_INET):
                norm_host = (host or "").lower()
                if norm_host not in self._host_map:
                    ok, resolved_ips = await asyncio.to_thread(verify_and_get_safe_ips, host, has_proxy)
                    if not ok or not resolved_ips:
                        raise OSError(f"安全防御：禁止重定向至非公网或解析异常主机 {host}")
                    self._host_map[norm_host] = resolved_ips

                target_ips = self._host_map[norm_host]
                return [
                    {
                        "hostname": host,
                        "host": ip_str,
                        "port": port,
                        "family": fam,
                        "proto": 0,
                        "flags": 0,
                    }
                    for fam, ip_str in target_ips
                ]

            async def close(self):
                pass

        # 若系统配置了 HTTP/HTTPS 代理，或处于代理远程解析模式，则不使用底层 IP 强绑 Resolver，以保证代理通道正常握手
        use_pin_resolver = (not has_proxy) and bool(safe_ips)
        connector = aiohttp.TCPConnector(
            resolver=PinResolver(hostname, safe_ips) if use_pin_resolver else None,
            use_dns_cache=False,
        )
        timeout = aiohttp.ClientTimeout(total=20, connect=8)

        try:
            async with aiohttp.ClientSession(
                connector=connector,
                timeout=timeout,
                trust_env=True,
                headers=request_headers,
            ) as session:
                req_kwargs = {"proxy": proxy_url} if ( proxy_url and proxy_url.startswith(("http://", "https://")) ) else {}
                async with session.get(url, **req_kwargs) as response:
                    last_http_status = response.status
                    if response.status == 200:
                        content_length = response.headers.get("Content-Length")
                        if content_length:
                            try:
                                if int(content_length) > MAX_SIZE:
                                    return web.json_response(
                                        {"success": False, "error": "文件体积超出30MB限制"},
                                        status=400,
                                    )
                            except ValueError:
                                pass

                        size_counter = 0
                        with open(temp_target_path, "wb") as f:
                            async for chunk in response.content.iter_chunked(8192):
                                size_counter += len(chunk)
                                if size_counter > MAX_SIZE:
                                    f.close()
                                    if os.path.exists(temp_target_path):
                                        os.remove(temp_target_path)
                                    return web.json_response(
                                        {"success": False, "error": "实际数据流超出大小限制"},
                                        status=400,
                                    )
                                f.write(chunk)
                        downloaded_ok = True
        except Exception as aio_err:
            logger.debug("[Anima] aiohttp 下载异常，尝试 curl 降级: %s", aio_err)

        # 若因图床 Cloudflare TLS 指纹或 SOCKS 代理导致 aiohttp 返回 403/失败，自动使用系统 curl 降级下载
        if not downloaded_ok:
            curl_ok = await asyncio.to_thread(
                _curl_fallback_download, url, temp_target_path, request_headers, proxy_url
            )
            if not curl_ok:
                if os.path.exists(temp_target_path):
                    try:
                        os.remove(temp_target_path)
                    except OSError:
                        pass
                if last_http_status == 403 and "donmai.us" in (hostname or "").lower():
                    err_msg = "Danbooru 开启了 Cloudflare 防抓取拦截 (403)，请在图片上右键「复制图片」后按 Ctrl+V 或点侧边栏「粘贴图片」导入"
                else:
                    err_msg = f"HTTP {last_http_status}" if last_http_status else "网络连接或代理解析失败"
                return web.json_response(
                    {"success": False, "error": err_msg},
                    status=400,
                )

        try:
            final_filename = await asyncio.to_thread(
                _finalize_saved_image, temp_target_path, input_dir, original_filename
            )
        except ValueError as ve:
            return web.json_response(
                {"success": False, "error": str(ve)},
                status=400,
            )

        return web.json_response({"success": True, "name": final_filename})

    except Exception as e:
        if temp_target_path and os.path.exists(temp_target_path):
            try:
                os.remove(temp_target_path)
            except Exception:
                pass
        return web.json_response({"success": False, "error": f"下载失败: {str(e)}"}, status=500)


# 启动时若本地已存在 style_db，则自动执行一次幂等离线修补（无需将 style_db 纳入 Git 仓库）
if os.path.isdir(STYLE_DB_DIR):
    try:
        patch_style_db_for_offline(STYLE_DB_DIR)
    except Exception:
        pass

if PromptServer is not None and getattr(PromptServer, "instance", None) is not None:
    PromptServer.instance.app.router.add_static("/anima_assets", STYLE_DB_DIR)
    PromptServer.instance.routes.get("/anima/check_db")(check_db_route)
    PromptServer.instance.routes.post("/anima/download_db")(download_db_route)
    PromptServer.instance.routes.post("/anima/upload_url")(upload_url_route)


# =====================================================================
# 🧪 纯提示词格式化逻辑（与 ComfyUI 节点壳子解耦，便于独立测试）
# =====================================================================

def format_template1_prompt(
    artist_1="",
    artist_2="",
    weight_2=0.6,
    artist_3="",
    weight_3=0.6,
    artist_4="",
    weight_4=0.6,
    artist_5="",
    weight_5=0.65,
    artist_6="",
    weight_6=1.0,
    artist_7="",
    weight_7=1.0,
    artist_8="",
    weight_8=1.0,
    artist_9="",
    weight_9=1.0,
    artist_10="",
    weight_10=1.0,
    upstream_text="",
) -> str:
    """将画师列表与对应权重格式化为 Anima 模板 1 提示词字符串。"""
    artist_list = []
    if artist_1 and artist_1.strip() and artist_1.strip() != "0":
        artist_list.append(artist_1.strip())

    extra_artists = [
        (artist_2, weight_2),
        (artist_3, weight_3),
        (artist_4, weight_4),
        (artist_5, weight_5),
        (artist_6, weight_6),
        (artist_7, weight_7),
        (artist_8, weight_8),
        (artist_9, weight_9),
        (artist_10, weight_10),
    ]

    for art_name, weight in extra_artists:
        if art_name and art_name.strip() and art_name.strip() != "0":
            artist_list.append(f"({art_name.strip()}:{float(weight):.2f})")

    artists_str = ", ".join(artist_list)
    if artists_str:
        artists_str += ". "

    fixed_template = artists_str
    if upstream_text and upstream_text.strip():
        final_prompt = f"{fixed_template}{upstream_text.strip()}"
    else:
        final_prompt = fixed_template.strip()

    return final_prompt


def format_template2_prompt(
    character_from="",
    character_from_switch=True,
    style_tags="",
    style_tags_switch=True,
    year="",
    year_switch=True,
    quality_tags="",
    quality_tags_switch=True,
    score_a=8,
    score_a_switch=True,
    score_b=7,
    score_b_switch=True,
    custom_text="",
    custom_text_switch=True,
    template1_text="",
    upstream_text="",
) -> str:
    """将角色出处、画风标签、年份、质量词、分数及上下游文本格式化为 Anima 模板 2 提示词字符串。"""
    char_from_str = (
        f"The character is from: {character_from.strip()}. "
        if (character_from_switch and character_from and character_from.strip())
        else ""
    )

    if style_tags_switch and style_tags and style_tags.strip():
        s_tags = _COMMA_SPACE_RE.sub(", ", style_tags.strip())
        if not s_tags.endswith((".", ",", ";")):
            s_tags = s_tags + ". "
        else:
            s_tags = s_tags.rstrip() + " "
    else:
        s_tags = ""

    # 统一组装 year / quality_tags / score 元数据句段，避免关闭 score 开关时遗留悬空逗号
    meta_parts = []
    if year_switch and year and year.strip():
        clean_year = year.strip().rstrip(".,;")
        if clean_year:
            meta_parts.append(f"year {clean_year}")

    if quality_tags_switch and quality_tags and quality_tags.strip():
        q_clean = _COMMA_SPACE_RE.sub(", ", quality_tags.strip()).rstrip(".,; ")
        if q_clean:
            meta_parts.append(q_clean)

    if score_a_switch:
        meta_parts.append(f"score_{score_a}")
    if score_b_switch:
        meta_parts.append(f"score_{score_b}")

    meta_str = (", ".join(meta_parts) + ". ") if meta_parts else ""

    c_text = (
        custom_text.strip()
        if (custom_text_switch and custom_text and custom_text.strip())
        else ""
    )
    if c_text:
        c_text = _COMMA_SPACE_RE.sub(", ", c_text)
        if not c_text.endswith((".", ",")):
            c_text = c_text + ", "
        else:
            c_text = c_text.rstrip() + " "

    fixed_template = f"{char_from_str}{s_tags}{meta_str}{c_text}"
    final_prompt = fixed_template

    if template1_text and template1_text.strip():
        final_prompt = (
            f"{template1_text.strip()} {final_prompt}"
            if final_prompt
            else template1_text.strip()
        )

    if upstream_text and upstream_text.strip():
        final_prompt = (
            f"{final_prompt.strip()} {upstream_text.strip()}"
            if final_prompt.strip()
            else upstream_text.strip()
        )
    elif c_text and final_prompt.endswith(", "):
        final_prompt = final_prompt[:-2]

    return final_prompt.strip()


# =====================================================================
# 🧩 节点 1：Anima 2B Prompt Template 1 (画师控制)
# =====================================================================

class Anima2BPromptTemplate1Node:
    def __init__(self):
        pass

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "artist_1": (
                    "STRING",
                    {
                        "default": "",
                        "tooltip": "主画师标签（不附带权重括号，留空或填 0 则跳过）。",
                    },
                ),
                "artist_2": (
                    "STRING",
                    {"default": "@nakamura takeshi", "tooltip": "画师槽位 2 名称。"},
                ),
                "weight_2": (
                    "FLOAT",
                    {
                        "default": 0.6,
                        "min": 0.0,
                        "max": 2.0,
                        "step": 0.05,
                        "tooltip": "画师槽位 2 的权重。",
                    },
                ),
                "artist_3": (
                    "STRING",
                    {"default": "@zhibuji loom", "tooltip": "画师槽位 3 名称。"},
                ),
                "weight_3": (
                    "FLOAT",
                    {
                        "default": 0.6,
                        "min": 0.0,
                        "max": 2.0,
                        "step": 0.05,
                        "tooltip": "画师槽位 3 的权重。",
                    },
                ),
                "artist_4": (
                    "STRING",
                    {
                        "default": "@momoko \\(momopoco\\)",
                        "tooltip": "画师槽位 4 名称。",
                    },
                ),
                "weight_4": (
                    "FLOAT",
                    {
                        "default": 0.6,
                        "min": 0.0,
                        "max": 2.0,
                        "step": 0.05,
                        "tooltip": "画师槽位 4 的权重。",
                    },
                ),
                "artist_5": (
                    "STRING",
                    {"default": "@koi han", "tooltip": "画师槽位 5 名称。"},
                ),
                "weight_5": (
                    "FLOAT",
                    {
                        "default": 0.65,
                        "min": 0.0,
                        "max": 2.0,
                        "step": 0.05,
                        "tooltip": "画师槽位 5 的权重。",
                    },
                ),
                "artist_6": (
                    "STRING",
                    {"default": "", "tooltip": "画师槽位 6 名称。"},
                ),
                "weight_6": (
                    "FLOAT",
                    {
                        "default": 1.0,
                        "min": 0.0,
                        "max": 2.0,
                        "step": 0.05,
                        "tooltip": "画师槽位 6 的权重。",
                    },
                ),
                "artist_7": (
                    "STRING",
                    {"default": "", "tooltip": "画师槽位 7 名称。"},
                ),
                "weight_7": (
                    "FLOAT",
                    {
                        "default": 1.0,
                        "min": 0.0,
                        "max": 2.0,
                        "step": 0.05,
                        "tooltip": "画师槽位 7 的权重。",
                    },
                ),
                "artist_8": (
                    "STRING",
                    {"default": "", "tooltip": "画师槽位 8 名称。"},
                ),
                "weight_8": (
                    "FLOAT",
                    {
                        "default": 1.0,
                        "min": 0.0,
                        "max": 2.0,
                        "step": 0.05,
                        "tooltip": "画师槽位 8 的权重。",
                    },
                ),
                "artist_9": (
                    "STRING",
                    {"default": "", "tooltip": "画师槽位 9 名称。"},
                ),
                "weight_9": (
                    "FLOAT",
                    {
                        "default": 1.0,
                        "min": 0.0,
                        "max": 2.0,
                        "step": 0.05,
                        "tooltip": "画师槽位 9 的权重。",
                    },
                ),
                "artist_10": (
                    "STRING",
                    {"default": "", "tooltip": "画师槽位 10 名称。"},
                ),
                "weight_10": (
                    "FLOAT",
                    {
                        "default": 1.0,
                        "min": 0.0,
                        "max": 2.0,
                        "step": 0.05,
                        "tooltip": "画师槽位 10 的权重。",
                    },
                ),
            },
            "optional": {
                "upstream_text": (
                    "STRING",
                    {
                        "forceInput": True,
                        "tooltip": "可选的上游提示词文本，将拼接在画师串之后。",
                    },
                ),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("text",)
    FUNCTION = "build_prompt"
    CATEGORY = "Anima2B"

    def build_prompt(
        self,
        artist_1,
        artist_2,
        weight_2,
        artist_3,
        weight_3,
        artist_4,
        weight_4,
        artist_5,
        weight_5,
        artist_6,
        weight_6,
        artist_7,
        weight_7,
        artist_8,
        weight_8,
        artist_9,
        weight_9,
        artist_10,
        weight_10,
        upstream_text="",
    ):
        final_prompt = format_template1_prompt(
            artist_1=artist_1,
            artist_2=artist_2,
            weight_2=weight_2,
            artist_3=artist_3,
            weight_3=weight_3,
            artist_4=artist_4,
            weight_4=weight_4,
            artist_5=artist_5,
            weight_5=weight_5,
            artist_6=artist_6,
            weight_6=weight_6,
            artist_7=artist_7,
            weight_7=weight_7,
            artist_8=artist_8,
            weight_8=weight_8,
            artist_9=artist_9,
            weight_9=weight_9,
            artist_10=artist_10,
            weight_10=weight_10,
            upstream_text=upstream_text,
        )
        return (final_prompt,)


# =====================================================================
# 🧩 节点 2：Anima 2B Prompt Template 2
# =====================================================================

class Anima2BPromptTemplate2Node:
    def __init__(self):
        pass

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "character_from": (
                    "STRING",
                    {
                        "default": "hololive",
                        "tooltip": "角色作品或企划来源（例如 hololive）。",
                    },
                ),
                "character_from_switch": (
                    "BOOLEAN",
                    {"default": True, "tooltip": "是否启用角色来源描述句段。"},
                ),
                "style_tags": (
                    "STRING",
                    {
                        "multiline": True,
                        "default": "crisp lines, smooth semi-realistic shading, ray tracing, translucent hair, detailed eyes, masterfully composed light, subtle gloss on lips, high contrast vignette.",
                        "tooltip": "画风与光影质感描述标签。",
                    },
                ),
                "style_tags_switch": (
                    "BOOLEAN",
                    {"default": True, "tooltip": "是否启用画风与光影质感标签。"},
                ),
                "year": (
                    "STRING",
                    {"default": "2021", "tooltip": "年代标签（例如 2021）。"},
                ),
                "year_switch": (
                    "BOOLEAN",
                    {"default": True, "tooltip": "是否启用年代标签。"},
                ),
                "quality_tags": (
                    "STRING",
                    {
                        "multiline": True,
                        "default": "newest, masterpiece, best quality",
                        "tooltip": "画质增强标签。",
                    },
                ),
                "quality_tags_switch": (
                    "BOOLEAN",
                    {"default": True, "tooltip": "是否启用画质增强标签。"},
                ),
                "score_a": (
                    "INT",
                    {
                        "default": 8,
                        "min": 1,
                        "max": 10,
                        "step": 1,
                        "tooltip": "第一档质量评分数值（生成 score_X）。",
                    },
                ),
                "score_a_switch": (
                    "BOOLEAN",
                    {"default": True, "tooltip": "是否启用第一档质量评分。"},
                ),
                "score_b": (
                    "INT",
                    {
                        "default": 7,
                        "min": 1,
                        "max": 10,
                        "step": 1,
                        "tooltip": "第二档质量评分数值（生成 score_Y）。",
                    },
                ),
                "score_b_switch": (
                    "BOOLEAN",
                    {"default": True, "tooltip": "是否启用第二档质量评分。"},
                ),
                "custom_text": (
                    "STRING",
                    {
                        "multiline": True,
                        "default": "",
                        "tooltip": "自定义补充提示词。",
                    },
                ),
                "custom_text_switch": (
                    "BOOLEAN",
                    {"default": True, "tooltip": "是否启用自定义补充提示词。"},
                ),
            },
            "optional": {
                "template1_text": (
                    "STRING",
                    {
                        "forceInput": True,
                        "tooltip": "连接 Anima 2B Prompt Template 1 输出的画师提示词，将置于最前方。",
                    },
                ),
                "upstream_text": (
                    "STRING",
                    {
                        "forceInput": True,
                        "tooltip": "连接上游或动态分组切换器输出的文本，将拼接在末尾。",
                    },
                ),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("text",)
    FUNCTION = "build_prompt"
    CATEGORY = "Anima2B"

    def build_prompt(
        self,
        character_from,
        character_from_switch,
        style_tags,
        style_tags_switch,
        year,
        year_switch,
        quality_tags,
        quality_tags_switch,
        score_a,
        score_a_switch,
        score_b,
        score_b_switch,
        custom_text,
        custom_text_switch,
        template1_text="",
        upstream_text="",
    ):
        final_prompt = format_template2_prompt(
            character_from=character_from,
            character_from_switch=character_from_switch,
            style_tags=style_tags,
            style_tags_switch=style_tags_switch,
            year=year,
            year_switch=year_switch,
            quality_tags=quality_tags,
            quality_tags_switch=quality_tags_switch,
            score_a=score_a,
            score_a_switch=score_a_switch,
            score_b=score_b,
            score_b_switch=score_b_switch,
            custom_text=custom_text,
            custom_text_switch=custom_text_switch,
            template1_text=template1_text,
            upstream_text=upstream_text,
        )
        return (final_prompt,)
