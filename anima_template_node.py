import os
import re
import socket
import ipaddress
import uuid
import urllib.parse
import urllib.request
import zipfile
import json
import aiohttp
import aiohttp.abc
from aiohttp import web
from server import PromptServer
import folder_paths

# =====================================================================
# 📦 本地离线图库挂载与检测 API (支持 100% 本地运行)
# =====================================================================

NODE_ROOT_DIR = os.path.dirname(os.path.realpath(__file__))
STYLE_DB_DIR = os.path.join(NODE_ROOT_DIR, "style_db")
os.makedirs(STYLE_DB_DIR, exist_ok=True)

# 挂载静态路由：访问 http://127.0.0.1:8188/anima_assets/ 即可读取本地 style_db
PromptServer.instance.app.router.add_static('/anima_assets', STYLE_DB_DIR)

# 🌟 修复缺失项 1：图库状态检测 API (前端 anima_sidebar.js 依赖此路由)
@PromptServer.instance.routes.get("/anima/check_db")
async def check_db_route(request):
    index_html = os.path.join(STYLE_DB_DIR, "index.html")
    images_dir = os.path.join(STYLE_DB_DIR, "images")
    is_ready = os.path.exists(index_html) and os.path.exists(images_dir) and os.path.isdir(images_dir) and len(os.listdir(images_dir)) > 0
    return web.json_response({"ready": is_ready, "path": STYLE_DB_DIR})

@PromptServer.instance.routes.post("/anima/download_db")
async def download_db_route(request):
    try:
        # 1. 使用 huggingface_hub 下载 1.63 GB 的图片数据与索引 (images/ & similar/)
        try:
            from huggingface_hub import snapshot_download
            snapshot_download(
                repo_id="Kellenok/anima",
                repo_type="dataset",
                local_dir=STYLE_DB_DIR,
                local_dir_use_symlinks=False
            )
        except ImportError:
            # 备用方案：若环境未安装 huggingface_hub 则调用系统的 git clone
            import subprocess
            subprocess.run(
                ["git", "clone", "https://huggingface.co/datasets/Kellenok/anima", STYLE_DB_DIR],
                check=True
            )

        # 2. 下载 GitHub (Kellenok/animterest) 的前端 HTML/JS 界面文件
        github_zip_url = "https://github.com/Kellenok/animterest/archive/refs/heads/main.zip"
        github_zip_path = os.path.join(NODE_ROOT_DIR, "animterest_temp.zip")
        
        urllib.request.urlretrieve(github_zip_url, github_zip_path)
        
        # 3. 解压前端页面并覆盖合并到 style_db 目录
        with zipfile.ZipFile(github_zip_path, 'r') as zip_ref:
            for file in zip_ref.namelist():
                # 跳过根目录前缀 animterest-main/
                parts = file.split('/', 1)
                if len(parts) > 1 and parts[1]:
                    target_file = os.path.join(STYLE_DB_DIR, parts[1])
                    if file.endswith('/'):
                        os.makedirs(target_file, exist_ok=True)
                    else:
                        os.makedirs(os.path.dirname(target_file), exist_ok=True)
                        with zip_ref.open(file) as src, open(target_file, "wb") as dst:
                            dst.write(src.read())

        # 清理临时文件
        if os.path.exists(github_zip_path):
            os.remove(github_zip_path)
            
        return web.json_response({"success": True})

    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=500)

# =====================================================================
# 🛡️ 安全防御核心辅助函数 (🌟 修复缺失项 2：已补上前面的 # 号)
# =====================================================================

def verify_and_get_safe_ips(hostname):
    try:
        addr_info = socket.getaddrinfo(hostname, None)
        safe_ips = []
        for item in addr_info:
            family, _, _, _, sockaddr = item
            ip_str = sockaddr[0]
            if '%' in ip_str:
                ip_str = ip_str.split('%')[0]
            ip = ipaddress.ip_address(ip_str)
            if ip.is_private or ip.is_loopback or ip.is_link_local:
                return False, []
            safe_ips.append((family, ip_str))
        return (True, safe_ips) if safe_ips else (False, [])
    except Exception:
        return False, []

def verify_image_dna(file_path):
    try:
        if not os.path.exists(file_path):
            return False
        with open(file_path, "rb") as f:
            header = f.read(12)
        if header.startswith(b'\x89PNG\r\n\x1a\n'):
            return "png"
        if header.startswith(b'\xff\xd8\xff'):
            return "jpeg"
        if header.startswith(b'GIF87a') or header.startswith(b'GIF89a'):
            return "gif"
        if header.startswith(b'RIFF') and b'WEBP' in header:
            return "webp"
        return False
    except Exception:
        return False

# =====================================================================
# 🌐 跨域安全下载路由注册
# =====================================================================

MAX_SIZE = 30 * 1024 * 1024

@PromptServer.instance.routes.post("/anima/upload_url")
async def upload_url_route(request):
    temp_target_path = None
    try:
        data = await request.json()
        url = data.get("url")
        if not url:
            return web.json_response({"success": False, "error": "未接收到有效的图片URL"}, status=400)
            
        parsed_url = urllib.parse.urlparse(url)
        if parsed_url.scheme not in ("http", "https"):
            return web.json_response({"success": False, "error": "安全防御：非法协议"}, status=403)
            
        hostname = parsed_url.hostname
        if not hostname:
            return web.json_response({"success": False, "error": "安全防御：非法主机名"}, status=403)

        is_safe, safe_ips = verify_and_get_safe_ips(hostname)
        if not is_safe:
            return web.json_response({"success": False, "error": "安全防御：禁止访问内网或解析异常"}, status=403)
            
        input_dir = folder_paths.get_input_directory()
        original_filename = os.path.basename(parsed_url.path)
        if not original_filename or "." not in original_filename:
            original_filename = f"anima_drag_{uuid.uuid4().hex[:8]}.png"

        temp_target_path = os.path.join(input_dir, original_filename + ".downloading")
        if not os.path.abspath(temp_target_path).startswith(os.path.abspath(input_dir)):
            return web.json_response({"success": False, "error": "安全防御：检测到路径穿越攻击"}, status=403)

        class PinResolver(aiohttp.abc.AbstractResolver):
            async def resolve(self, host, port=0, family=socket.AF_INET):
                res = []
                for fam, ip_str in safe_ips:
                    res.append({'hostname': host, 'host': ip_str, 'port': port, 'family': fam, 'proto': 0, 'flags': 0})
                return res
            async def close(self): pass

        connector = aiohttp.TCPConnector(resolver=PinResolver(), use_dns_cache=False)

        async with aiohttp.ClientSession(connector=connector) as session:
            async with session.get(url, timeout=10) as response:
                if response.status != 200:
                    return web.json_response({"success": False, "error": f"HTTP {response.status}"}, status=400)

                content_length = response.headers.get("Content-Length")
                if content_length and int(content_length) > MAX_SIZE:
                    return web.json_response({"success": False, "error": "文件体积超出30MB限制"}, status=400)

                size_counter = 0
                with open(temp_target_path, "wb") as f:
                    async for chunk in response.content.iter_chunked(8192):
                        size_counter += len(chunk)
                        if size_counter > MAX_SIZE:
                            f.close()
                            if os.path.exists(temp_target_path): os.remove(temp_target_path)
                            return web.json_response({"success": False, "error": "实际数据流超出大小限制"}, status=400)
                        f.write(chunk)

        actual_type = verify_image_dna(temp_target_path)
        if not actual_type:
            if os.path.exists(temp_target_path): os.remove(temp_target_path)
            return web.json_response({"success": False, "error": "安全拦截：非法图片格式！"}, status=400)

        name_without_ext, _ = os.path.splitext(original_filename)
        expected_ext = ".jpg" if actual_type == "jpeg" else f".{actual_type}"
        final_filename = f"{name_without_ext}{expected_ext}"
        final_target_path = os.path.join(input_dir, final_filename)
        
        counter = 1
        while os.path.exists(final_target_path):
            final_filename = f"{name_without_ext}_{counter:05d}{expected_ext}"
            final_target_path = os.path.join(input_dir, final_filename)
            counter += 1

        os.rename(temp_target_path, final_target_path)
        return web.json_response({"success": True, "name": final_filename})

    except Exception as e:
        if temp_target_path and os.path.exists(temp_target_path):
            try: os.remove(temp_target_path)
            except Exception: pass
        return web.json_response({"success": False, "error": f"下载失败: {str(e)}"}, status=500)


# =====================================================================
# 🧩 节点 1：Anima 2B Prompt Template 1 (画师控制 - 已彻底清除 Outline)
# =====================================================================

class Anima2BPromptTemplate1Node:
    def __init__(self):
        pass
        
    @classmethod
    def INPUT_TYPES(s):
        return {
            "required": {
                "artist_1": ("STRING", {"default": ""}),
                "artist_2": ("STRING", {"default": "@nakamura takeshi"}),
                "weight_2": ("FLOAT", {"default": 0.6, "min": 0.0, "max": 2.0, "step": 0.05}),
                "artist_3": ("STRING", {"default": "@zhibuji loom"}),
                "weight_3": ("FLOAT", {"default": 0.6, "min": 0.0, "max": 2.0, "step": 0.05}),
                "artist_4": ("STRING", {"default": "@momoko \\(momopoco\\)"}),
                "weight_4": ("FLOAT", {"default": 0.6, "min": 0.0, "max": 2.0, "step": 0.05}),
                "artist_5": ("STRING", {"default": "@koi han"}),
                "weight_5": ("FLOAT", {"default": 0.65, "min": 0.0, "max": 2.0, "step": 0.05}),
                "artist_6": ("STRING", {"default": ""}),
                "weight_6": ("FLOAT", {"default": 1.0, "min": 0.0, "max": 2.0, "step": 0.05}),
                "artist_7": ("STRING", {"default": ""}),
                "weight_7": ("FLOAT", {"default": 1.0, "min": 0.0, "max": 2.0, "step": 0.05}),
                "artist_8": ("STRING", {"default": ""}),
                "weight_8": ("FLOAT", {"default": 1.0, "min": 0.0, "max": 2.0, "step": 0.05}),
                "artist_9": ("STRING", {"default": ""}),
                "weight_9": ("FLOAT", {"default": 1.0, "min": 0.0, "max": 2.0, "step": 0.05}),
                "artist_10": ("STRING", {"default": ""}),
                "weight_10": ("FLOAT", {"default": 1.0, "min": 0.0, "max": 2.0, "step": 0.05}),
            },
            "optional": {
                "upstream_text": ("STRING", {"forceInput": True}),
            }
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("text",)
    FUNCTION = "build_prompt"
    CATEGORY = "PromptHelper"

    def build_prompt(self, artist_1, artist_2, weight_2, artist_3, weight_3, 
                     artist_4, weight_4, artist_5, weight_5, artist_6, weight_6, 
                     artist_7, weight_7, artist_8, weight_8, artist_9, weight_9, 
                     artist_10, weight_10, upstream_text=""):
        artist_list = []
        if artist_1 and artist_1.strip() and artist_1.strip() != "0":
            artist_list.append(artist_1.strip())
            
        extra_artists = [
            (artist_2, weight_2), (artist_3, weight_3), (artist_4, weight_4), (artist_5, weight_5),
            (artist_6, weight_6), (artist_7, weight_7), (artist_8, weight_8), (artist_9, weight_9), (artist_10, weight_10)
        ]
        
        for art_name, weight in extra_artists:
            if art_name and art_name.strip() and art_name.strip() != "0":
                artist_list.append(f"({art_name.strip()}:{weight:.2f})")
                
        artists_str = ", ".join(artist_list)
        if artists_str:
            artists_str += "."

        if artists_str and not artists_str.endswith(" "):
            artists_str += " "
            
        fixed_template = artists_str
        if upstream_text and upstream_text.strip():
            final_prompt = f"{fixed_template}{upstream_text.strip()}"
        else:
            final_prompt = fixed_template.strip()
            
        return (final_prompt,)


# =====================================================================
# 🧩 节点 2：Anima 2B Prompt Template 2
# =====================================================================

class Anima2BPromptTemplate2Node:
    def __init__(self):
        pass
        
    @classmethod
    def INPUT_TYPES(s):
        return {
            "required": {
                "character_from": ("STRING", {"default": "hololive"}),
                "character_from_switch": ("BOOLEAN", {"default": True}),
                "style_tags": ("STRING", {
                    "multiline": True, 
                    "default": "crisp lines, smooth semi-realistic shading, ray tracing, translucent hair, detailed eyes, masterfully composed light, subtle gloss on lips, high contrast vignette."
                }),
                "style_tags_switch": ("BOOLEAN", {"default": True}),
                "year": ("STRING", {"default": "2021"}),
                "year_switch": ("BOOLEAN", {"default": True}),
                "quality_tags": ("STRING", {"multiline": True, "default": "newest, masterpiece, best quality"}),
                "quality_tags_switch": ("BOOLEAN", {"default": True}),
                "score_a": ("INT", {"default": 8, "min": 1, "max": 10, "step": 1}),
                "score_a_switch": ("BOOLEAN", {"default": True}),
                "score_b": ("INT", {"default": 7, "min": 1, "max": 10, "step": 1}),
                "score_b_switch": ("BOOLEAN", {"default": True}),
                "custom_text": ("STRING", {"multiline": True, "default": ""}),
                "custom_text_switch": ("BOOLEAN", {"default": True}),
            },
            "optional": {
                "template1_text": ("STRING", {"forceInput": True}), 
                "upstream_text": ("STRING", {"forceInput": True}),  
            }
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("text",)
    FUNCTION = "build_prompt"
    CATEGORY = "PromptHelper"

    def build_prompt(self, character_from, character_from_switch, style_tags, style_tags_switch, 
                     year, year_switch, quality_tags, quality_tags_switch, score_a, score_a_switch, 
                     score_b, score_b_switch, custom_text, custom_text_switch, template1_text="", upstream_text=""):
        
        char_from_str = f"The character is from: {character_from.strip()}. " if (character_from_switch and character_from and character_from.strip()) else ""
        
        if style_tags_switch and style_tags and style_tags.strip():
            s_tags = style_tags.strip()
            s_tags = re.sub(r',\s*', ', ', s_tags)
            if not s_tags.endswith(('.', ',', ';')):
                s_tags = s_tags + ". "
            else:
                s_tags = s_tags.rstrip() + " "
        else:
            s_tags = ""
            
        year_str = f"year {year.strip()}, " if (year_switch and year and year.strip()) else ""
        
        if quality_tags_switch and quality_tags and quality_tags.strip():
            q_tags = quality_tags.strip()
            q_tags = re.sub(r',\s*', ', ', q_tags)
            if not q_tags.endswith(('.', ',')):
                q_tags = q_tags + ", "
            else:
                q_tags = q_tags.rstrip() + " "
        else:
            q_tags = ""

        score_list = []
        if score_a_switch:
            score_list.append(f"score_{score_a}")
        if score_b_switch:
            score_list.append(f"score_{score_b}")
        scores_str = ", ".join(score_list) + ". " if score_list else ""
        
        c_text = custom_text.strip() if (custom_text_switch and custom_text and custom_text.strip()) else ""
        if c_text:
            c_text = re.sub(r',\s*', ', ', c_text)
            if not c_text.endswith(('.', ',')):
                c_text = c_text + ", "
            else:
                c_text = c_text.rstrip() + " "

        fixed_template = f"{char_from_str}{s_tags}{year_str}{q_tags}{scores_str}{c_text}"
        final_prompt = fixed_template
        
        if template1_text and template1_text.strip():
            final_prompt = f"{template1_text.strip()} {final_prompt}"
            
        if upstream_text and upstream_text.strip():
            final_prompt = f"{final_prompt.strip()} {upstream_text.strip()}"
            
        return (final_prompt,)


NODE_CLASS_MAPPINGS = {
    "Anima2BPromptTemplate1": Anima2BPromptTemplate1Node,
    "Anima2BPromptTemplate2": Anima2BPromptTemplate2Node
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "Anima2BPromptTemplate1": "Anima 2B Prompt Template 1",
    "Anima2BPromptTemplate2": "Anima 2B Prompt Template 2"
}