#!/usr/bin/env python3
"""On-demand image generation for Owl/OK AGY via Gemini generateContent API.

Zero resident processes: spawned only when invoked (`oktt agy-img`), reads hot
local cache (<1 ms), refreshes cloud image catalog asynchronously in parallel
with generation when stale, writes decoded image atomically to disk, and exits.
"""

import base64
import contextlib
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from agy_models import (
    DEFAULT_MODELS_URL,
    MODEL_ID_RE,
    fetch_cloud_agy_models,
    is_owl_url,
    validate_catalog_url,
)
from oktt import NoRedirect, _ssl_context


FALLBACK_DEFAULT_IMAGE_MODEL = "gemini-nano-banana-3"
FALLBACK_IMAGE_MODELS = (
    {
        "id": "gemini-nano-banana-3",
        "label": "Nano Banana 3",
        "aliases": ["banana", "banana3", "nano-banana-3"],
    },
    {
        "id": "gemini-3.1-flash-image",
        "label": "Gemini 3.1 Flash Image",
        "aliases": ["3.1-flash-image", "flash-image"],
    },
)

CACHE_FILENAME = "agy-image-cache.json"
CACHE_TTL_SECONDS = 600
MAX_IMAGE_RESPONSE_BYTES = 64 * 1024 * 1024
MAX_REFERENCE_IMAGE_BYTES = 20 * 1024 * 1024
DEFAULT_GENERATE_TIMEOUT = 180

VALID_ASPECT_RATIOS = {
    "1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9",
}
VALID_IMAGE_SIZES = {"1K", "2K", "4K"}

MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
EXT_TO_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def _default_catalog():
    return {
        "default_model": FALLBACK_DEFAULT_IMAGE_MODEL,
        "models": [dict(item, aliases=list(item["aliases"])) for item in FALLBACK_IMAGE_MODELS],
        "cached_at": 0.0,
    }


def _normalize_image_catalog(raw):
    if not isinstance(raw, dict):
        return _default_catalog()
    raw_models = raw.get("models")
    models = []
    seen = set()
    if isinstance(raw_models, list):
        for entry in raw_models:
            if not isinstance(entry, dict):
                continue
            mid = str(entry.get("id") or "").strip()
            if not mid or mid in seen or not MODEL_ID_RE.fullmatch(mid):
                continue
            seen.add(mid)
            label = str(entry.get("label") or mid).strip() or mid
            aliases = []
            for a in entry.get("aliases") or []:
                a_str = str(a or "").strip().lower()
                if a_str and MODEL_ID_RE.fullmatch(a_str) and a_str not in aliases:
                    aliases.append(a_str)
            models.append({"id": mid, "label": label, "aliases": aliases})
    default_model = str(raw.get("default_model") or "").strip()
    if not default_model or not MODEL_ID_RE.fullmatch(default_model):
        default_model = models[0]["id"] if models else FALLBACK_DEFAULT_IMAGE_MODEL
    if not models:
        return _default_catalog()
    cached_at = raw.get("cached_at")
    try:
        ts = float(cached_at) if cached_at is not None else 0.0
    except (TypeError, ValueError):
        ts = 0.0
    return {"default_model": default_model, "models": models, "cached_at": ts}


def save_image_catalog_cache(prefix, image_section):
    """Persist cloud image catalog into <prefix>/agy-image-cache.json atomically."""
    if not isinstance(image_section, dict) or not image_section.get("models"):
        return
    normalized = _normalize_image_catalog(image_section)
    normalized["cached_at"] = time.time()
    prefix_path = Path(prefix).resolve()
    prefix_path.mkdir(parents=True, exist_ok=True)
    cache_path = prefix_path / CACHE_FILENAME
    if cache_path.is_symlink():
        return
    fd, tmp = tempfile.mkstemp(prefix=".oktt-img-", dir=prefix_path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(normalized, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(tmp, cache_path)
    finally:
        if os.path.exists(tmp):
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def load_cached_image_catalog(prefix):
    cache_path = Path(prefix).resolve() / CACHE_FILENAME
    if not cache_path.is_file() or cache_path.is_symlink():
        return None, False
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None, False
    catalog = _normalize_image_catalog(data)
    fresh = (time.time() - catalog.get("cached_at", 0.0)) < CACHE_TTL_SECONDS
    return catalog, fresh


def refresh_image_catalog_cache(prefix, *, url=DEFAULT_MODELS_URL, timeout=4, _allow_insecure_test_url=False):
    payload = fetch_cloud_agy_models(
        url=url,
        timeout=timeout,
        _allow_insecure_test_url=_allow_insecure_test_url,
    )
    image_sec = payload.get("image")
    if isinstance(image_sec, dict) and image_sec.get("models"):
        save_image_catalog_cache(prefix, image_sec)
        return _normalize_image_catalog({**image_sec, "cached_at": time.time()})
    return None


def resolve_image_model(requested, catalog):
    """Resolve explicit model ID, cloud alias (e.g. banana3), or cloud default."""
    cat = _normalize_image_catalog(catalog)
    if not requested or not str(requested).strip():
        return cat["default_model"]
    raw = str(requested).strip()
    low = raw.lower()
    for item in cat["models"]:
        if item["id"].lower() == low:
            return item["id"]
    for item in cat["models"]:
        if low in [a.lower() for a in item.get("aliases", [])]:
            return item["id"]
    # Allow explicit valid new model IDs to pass straight through without waiting for cache refresh.
    if MODEL_ID_RE.fullmatch(raw):
        return raw
    raise ValueError(f"非法的生图模型名称：{raw}")


def _detect_mime(path, data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    mime = EXT_TO_MIME.get(Path(path).suffix.lower())
    if mime:
        return mime
    raise ValueError(f"不支持的参考图格式：{path}（支持 PNG / JPEG / WebP / GIF）")


def _load_reference_part(ref_path):
    p = Path(ref_path).expanduser()
    if not p.is_file():
        raise ValueError(f"参考图不存在：{ref_path}")
    size = p.stat().st_size
    if size <= 0 or size > MAX_REFERENCE_IMAGE_BYTES:
        raise ValueError(f"参考图大小超出限制（最大 20 MB）：{ref_path}")
    data = p.read_bytes()
    mime = _detect_mime(p, data)
    return {
        "inlineData": {
            "mimeType": mime,
            "data": base64.b64encode(data).decode("ascii"),
        }
    }


def _build_endpoint_url(base_url, model_id, *, _allow_insecure_test_url=False):
    text = (base_url or "").strip().rstrip("/")
    if not text:
        raise ValueError("未检测到 GOOGLE_GEMINI_BASE_URL，请在猫头鹰 AGY 环境中使用")
    if not _allow_insecure_test_url and not is_owl_url(text):
        raise ValueError("oktt agy-img 仅支持猫头鹰 HTTPS 地址（owl.bbdao.vip / ok.bbdao.vip）")
    if not MODEL_ID_RE.fullmatch(model_id):
        raise ValueError(f"非法的生图模型 ID：{model_id}")
    if text.endswith("/v1beta"):
        return f"{text}/models/{model_id}:generateContent"
    return f"{text}/v1beta/models/{model_id}:generateContent"


def _extract_images_and_text(response_json):
    images = []
    texts = []
    candidates = response_json.get("candidates")
    if not isinstance(candidates, list):
        return images, texts
    for cand in candidates:
        content = cand.get("content") if isinstance(cand, dict) else None
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list):
            continue
        for part in parts:
            if not isinstance(part, dict):
                continue
            if isinstance(part.get("text"), str) and part["text"].strip():
                texts.append(part["text"].strip())
            inline = part.get("inlineData") or part.get("inline_data")
            if isinstance(inline, dict) and isinstance(inline.get("data"), str) and inline["data"].strip():
                mime = str(inline.get("mimeType") or inline.get("mime_type") or "image/png").strip().lower()
                raw_bytes = base64.b64decode(inline["data"])
                if raw_bytes:
                    images.append((mime, raw_bytes))
    return images, texts


def _allocate_output_paths(output_arg, images):
    now_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    total = len(images)
    results = []
    for idx, (mime, _raw) in enumerate(images, start=1):
        ext = MIME_TO_EXT.get(mime, ".png")
        if not output_arg:
            base = Path.cwd() / f"agy_img_{now_stamp}{'' if idx == 1 else f'_{idx}'}{ext}"
        else:
            target = Path(output_arg).expanduser()
            if target.exists() and target.is_dir():
                base = target / f"agy_img_{now_stamp}{'' if idx == 1 else f'_{idx}'}{ext}"
            elif str(output_arg).endswith(("/", "\\")):
                target.mkdir(parents=True, exist_ok=True)
                base = target / f"agy_img_{now_stamp}{'' if idx == 1 else f'_{idx}'}{ext}"
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                if total == 1:
                    base = target if target.suffix else target.with_suffix(ext)
                else:
                    stem = target.stem
                    sfx = target.suffix or ext
                    base = target.with_name(f"{stem}_{idx}{sfx}")
        candidate = base
        counter = 2
        while candidate.exists() or candidate in results:
            candidate = base.with_name(f"{base.stem}_{counter}{base.suffix}")
            counter += 1
        results.append(candidate)
    return results


def _write_bytes_atomic(path, raw_bytes):
    if path.is_symlink():
        raise ValueError(f"拒绝写入符号链接：{path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".oktt-img-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw_bytes)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def generate_images(
    prompt,
    *,
    model_id,
    base_url,
    api_key,
    aspect_ratio="",
    image_size="",
    reference_images=(),
    output_path="",
    timeout=DEFAULT_GENERATE_TIMEOUT,
    _allow_insecure_test_url=False,
):
    prompt_text = (prompt or "").strip()
    if not prompt_text:
        raise ValueError("生图提示词不能为空")
    key = (api_key or "").strip()
    if not key:
        raise ValueError("未检测到 GEMINI_API_KEY，请在猫头鹰 AGY 环境中使用")

    endpoint = _build_endpoint_url(base_url, model_id, _allow_insecure_test_url=_allow_insecure_test_url)

    parts = []
    for ref in reference_images or ():
        parts.append(_load_reference_part(ref))
    parts.append({"text": prompt_text})

    gen_cfg = {"responseModalities": ["TEXT", "IMAGE"]}
    img_cfg = {}
    if aspect_ratio:
        ar = aspect_ratio.strip()
        if ar not in VALID_ASPECT_RATIOS:
            raise ValueError(f"不支持的宽高比：{ar}（可选：{', '.join(sorted(VALID_ASPECT_RATIOS))}）")
        img_cfg["aspectRatio"] = ar
    if image_size:
        sz = image_size.strip().upper()
        if sz not in VALID_IMAGE_SIZES:
            raise ValueError(f"不支持的分辨率：{sz}（可选：1K / 2K / 4K）")
        img_cfg["imageSize"] = sz
    if img_cfg:
        gen_cfg["imageConfig"] = img_cfg

    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": gen_cfg,
    }
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    request = urllib.request.Request(
        endpoint,
        data=body_bytes,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "x-goog-api-key": key,
            "User-Agent": "oktt-agy-img",
        },
    )
    handlers = [NoRedirect]
    if endpoint.startswith("https://"):
        handlers.append(urllib.request.HTTPSHandler(context=_ssl_context()))
    opener = urllib.request.build_opener(*handlers)

    started = time.monotonic()
    try:
        with opener.open(request, timeout=timeout) as resp:
            raw = resp.read(MAX_IMAGE_RESPONSE_BYTES + 1)
            if len(raw) > MAX_IMAGE_RESPONSE_BYTES:
                raise ValueError("生图响应过大")
            parsed = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        with contextlib.suppress(Exception):
            err_body = exc.read(4096).decode("utf-8", errors="replace")
            err_json = json.loads(err_body)
            msg = err_json.get("error", {}).get("message")
            if isinstance(msg, str) and msg.strip():
                detail = f"：{msg.strip()[:200]}"
        raise OSError(f"生图请求失败（HTTP {exc.code}）{detail}") from exc

    elapsed = time.monotonic() - started
    images, texts = _extract_images_and_text(parsed)
    if not images:
        hint = f"（模型返回文字：{texts[0][:160]}）" if texts else ""
        raise ValueError(f"模型未返回图片内容{hint}")

    paths = _allocate_output_paths(output_path, images)
    saved = []
    for out_path, (mime, raw_bytes) in zip(paths, images):
        _write_bytes_atomic(out_path, raw_bytes)
        saved.append({
            "path": str(out_path.resolve()),
            "mime_type": mime,
            "bytes": len(raw_bytes),
        })

    return {
        "model": model_id,
        "elapsed_seconds": round(elapsed, 2),
        "images": saved,
        "text": "\n".join(texts).strip(),
    }


def _parse_args(argv):
    opts = {
        "prompt": "",
        "model": "",
        "aspect_ratio": "",
        "image_size": "",
        "refs": [],
        "output": "",
        "timeout": DEFAULT_GENERATE_TIMEOUT,
        "list_models": False,
        "as_json": False,
        "help": False,
    }
    positional = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            opts["help"] = True
            return opts
        if arg == "--list":
            opts["list_models"] = True
            i += 1
            continue
        if arg == "--json":
            opts["as_json"] = True
            i += 1
            continue
        if arg in ("-p", "--prompt", "-m", "--model", "--ar", "--aspect-ratio", "--size", "--image-size", "--ref", "--reference", "-o", "--output", "--timeout"):
            if i + 1 >= len(argv):
                raise ValueError(f"{arg} 缺少参数值")
            val = argv[i + 1]
            if arg in ("-p", "--prompt"):
                opts["prompt"] = val
            elif arg in ("-m", "--model"):
                opts["model"] = val
            elif arg in ("--ar", "--aspect-ratio"):
                opts["aspect_ratio"] = val
            elif arg in ("--size", "--image-size"):
                opts["image_size"] = val
            elif arg in ("--ref", "--reference"):
                opts["refs"].append(val)
            elif arg in ("-o", "--output"):
                opts["output"] = val
            elif arg == "--timeout":
                try:
                    t = int(val)
                    if t < 5 or t > 600:
                        raise ValueError()
                except ValueError as exc:
                    raise ValueError("--timeout 需为 5 到 600 之间的整数秒") from exc
                opts["timeout"] = t
            i += 2
            continue
        if arg.startswith("-"):
            raise ValueError(f"agy-img 不支持参数：{arg}")
        positional.append(arg)
        i += 1
    if not opts["prompt"] and positional:
        opts["prompt"] = " ".join(positional).strip()
    return opts


HELP_TEXT = """用法：
  oktt agy-img "提示词" [选项]
  oktt agy-img --prompt "提示词" [--model banana3] [--ar 16:9] [--size 2K] [--ref ref.png] [--output out.png]
  oktt agy-img --list

选项：
  -p, --prompt TEXT        生图或改图提示词（也可直接作为位置参数传入）
  -m, --model NAME         生图模型 ID 或别名（默认跟随云端，如 banana3、flash-image）
      --ar RATIO           宽高比（1:1 / 16:9 / 9:16 / 4:3 / 3:4 / 3:2 / 2:3 / 4:5 / 5:4 / 21:9）
      --size SIZE          分辨率（1K / 2K / 4K）
      --ref PATH           参考图路径（可重复传入多张，用于垫图或改图）
  -o, --output PATH        输出文件路径或目录（默认保存至当前目录）
      --list               查看当前云端默认与可用生图模型及别名
      --json               以紧凑 JSON 输出结果
  -h, --help               显示本帮助"""


def _format_bytes(n):
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.2f} MB"
    return f"{max(1, round(n / 1024))} KB"


def run_agy_img_command(
    prefix,
    argv,
    *,
    environ=None,
    print_fn=print,
    catalog_url=DEFAULT_MODELS_URL,
    _allow_insecure_test_url=False,
):
    opts = _parse_args(argv)
    if opts["help"]:
        print_fn(HELP_TEXT)
        return 0

    prefix_path = Path(prefix).resolve()
    cached, fresh = load_cached_image_catalog(prefix_path)

    if opts["list_models"]:
        catalog = cached
        if not fresh:
            with contextlib.suppress(Exception):
                refreshed = refresh_image_catalog_cache(
                    prefix_path,
                    url=catalog_url,
                    timeout=5,
                    _allow_insecure_test_url=_allow_insecure_test_url,
                )
                if refreshed:
                    catalog = refreshed
        catalog = _normalize_image_catalog(catalog)
        if opts["as_json"]:
            print_fn(json.dumps({
                "default_model": catalog["default_model"],
                "models": catalog["models"],
            }, ensure_ascii=False))
            return 0
        print_fn(f"默认生图模型：{catalog['default_model']}")
        print_fn("可用生图模型：")
        for item in catalog["models"]:
            mark = " [默认]" if item["id"] == catalog["default_model"] else ""
            aliases = f"  别名: {', '.join(item['aliases'])}" if item.get("aliases") else ""
            print_fn(f"  - {item['label']} ({item['id']}){mark}{aliases}")
        return 0

    if not opts["prompt"]:
        print_fn(HELP_TEXT)
        return 2

    catalog = _normalize_image_catalog(cached)
    model_id = resolve_image_model(opts["model"], catalog)

    # Zero-latency background cache refresh in parallel with image generation when stale.
    refresh_thread = None
    if not fresh:
        def _bg_refresh():
            with contextlib.suppress(Exception):
                refresh_image_catalog_cache(
                    prefix_path,
                    url=catalog_url,
                    timeout=5,
                    _allow_insecure_test_url=_allow_insecure_test_url,
                )
        refresh_thread = threading.Thread(target=_bg_refresh, daemon=True)
        refresh_thread.start()

    env = os.environ if environ is None else environ
    result = generate_images(
        opts["prompt"],
        model_id=model_id,
        base_url=env.get("GOOGLE_GEMINI_BASE_URL", ""),
        api_key=env.get("GEMINI_API_KEY", ""),
        aspect_ratio=opts["aspect_ratio"],
        image_size=opts["image_size"],
        reference_images=opts["refs"],
        output_path=opts["output"],
        timeout=opts["timeout"],
        _allow_insecure_test_url=_allow_insecure_test_url,
    )

    if refresh_thread is not None:
        refresh_thread.join(timeout=0.05)

    if opts["as_json"]:
        print_fn(json.dumps(result, ensure_ascii=False))
        return 0

    for item in result["images"]:
        print_fn(f"✓ 已生成图片：{item['path']}  [{result['model']}] ({result['elapsed_seconds']}s, {_format_bytes(item['bytes'])})")
    if result["text"]:
        print_fn(f"说明：{result['text']}")
    return 0
