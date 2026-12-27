"""Client for sending images and H3 prompts directly to Tela-H3-Studio."""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Any

import requests

from .config import AppConfig


VALID_TELA_MODES = ("video_fl2va", "video_multiref", "image")

# Recipe fields that must not overwrite the user's current image/prompt inputs.
_MEDIA_OVERRIDE_KEYS = frozenset({
    "prompt",
    "first_frame",
    "last_frame",
    "ref_items",
    "ref_images",
    "video_submode",
    "image_submode",
    "keep_raw",
    "batch_count",
})


class TelaClientError(RuntimeError):
    """Raised when Tela-H3-Studio is unreachable or rejects a request."""


def normalize_tela_mode(mode: str | None) -> str:
    m = (mode or "").strip().lower()
    return m if m in VALID_TELA_MODES else "video_fl2va"


def _extract_error_detail(resp: requests.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            detail = data.get("detail") or data.get("error") or data.get("message")
            if detail:
                return str(detail)
    except Exception:
        pass
    text = (resp.text or "").strip()
    if len(text) > 240:
        text = text[:240] + "..."
    return text or f"HTTP {resp.status_code}"


def build_generation_payload(
    *,
    mode: str,
    uploaded_path: str,
    prompt_en: str,
    aspect: str = "",
    seconds: float | None = None,
    recipe_params: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build (endpoint, payload) for Tela-H3-Studio generation API."""
    norm_mode = normalize_tela_mode(mode)
    payload: dict[str, Any] = {}
    if isinstance(recipe_params, dict):
        for k, v in recipe_params.items():
            if k in _MEDIA_OVERRIDE_KEYS:
                continue
            payload[k] = v

    payload["prompt"] = prompt_en
    payload["keep_raw"] = True

    if aspect and aspect.strip():
        payload["aspect"] = aspect.strip()

    if norm_mode == "image":
        payload["image_submode"] = "standard"
        payload["ref_images"] = [uploaded_path]
        return "/api/generate/image", payload

    if seconds is not None:
        payload["seconds"] = max(1.0, min(60.0, float(seconds)))

    if norm_mode == "video_multiref":
        payload["video_submode"] = "multiref"
        payload["ref_items"] = [uploaded_path]
    else:
        payload["video_submode"] = "fl2va"
        payload["first_frame"] = uploaded_path
    return "/api/generate/video", payload


def build_draft_payload(
    *,
    mode: str,
    media: dict[str, Any] | None,
    prompt_en: str,
    recipe_id: str = "",
    recipe_name: str = "",
    aspect: str = "",
    seconds: float | None = None,
    source: str = "auto-prompt",
) -> tuple[str, dict[str, Any]]:
    """Build (endpoint, payload) for Tela-H3-Studio workflow draft prefill (no enqueue)."""
    norm_mode = normalize_tela_mode(mode)
    payload: dict[str, Any] = {
        "source": source,
        "mode": norm_mode,
        "prompt": prompt_en,
        "recipe_id": (recipe_id or "").strip(),
        "recipe_name": (recipe_name or "").strip(),
        "keep_raw": True,
    }
    if aspect and aspect.strip():
        payload["aspect"] = aspect.strip()
    if norm_mode != "image" and seconds is not None:
        payload["seconds"] = max(0.5, min(600.0, float(seconds)))
    if isinstance(media, dict) and (media.get("path") or media.get("url")):
        payload["media"] = {
            "path": str(media.get("path") or "").strip(),
            "url": str(media.get("url") or "").strip(),
            "thumb_url": str(media.get("thumb_url") or "").strip(),
            "orig_name": str(media.get("orig_name") or "").strip(),
            "media_type": str(media.get("media_type") or "image").strip() or "image",
            "meta": media.get("meta") if isinstance(media.get("meta"), dict) else None,
        }
    return "/api/workflow/draft", payload


class TelaClient:
    """Thin HTTP client talking to a local or LAN Tela-H3-Studio instance."""

    def __init__(self) -> None:
        self._session = requests.Session()
        # Bypass system proxy for localhost / LAN Tela Studio instances.
        self._session.trust_env = False

    def _base(self, base_url: str) -> str:
        clean = (base_url or "").strip().rstrip("/")
        if not clean:
            clean = "http://127.0.0.1:17860"
        return clean

    def list_recipes(self, base_url: str, *, timeout: float = 5.0) -> list[dict[str, Any]]:
        url = f"{self._base(base_url)}/api/recipes"
        try:
            resp = self._session.get(url, timeout=timeout)
        except requests.RequestException as exc:
            raise TelaClientError(f"无法连接 Tela Studio ({url}): {exc}") from exc
        if resp.status_code >= 400:
            raise TelaClientError(f"读取 Tela 配方失败: {_extract_error_detail(resp)}")
        try:
            data = resp.json()
        except Exception as exc:
            raise TelaClientError(f"Tela 配方响应不是有效 JSON: {exc}") from exc
        raw_list = data.get("recipes") if isinstance(data, dict) else []
        if not isinstance(raw_list, list):
            return []
        result: list[dict[str, Any]] = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            rid = str(item.get("id") or "").strip()
            name = str(item.get("name") or rid).strip()
            if not rid:
                continue
            result.append({
                "id": rid,
                "name": name,
                "badge": str(item.get("badge") or ""),
                "source": str(item.get("source") or ""),
                "target_task": str(item.get("target_task") or ""),
                "params": item.get("params") if isinstance(item.get("params"), dict) else {},
            })
        return result

    def check_status(self, base_url: str, *, timeout: float = 3.0) -> dict[str, Any]:
        base = self._base(base_url)
        try:
            resp = self._session.get(f"{base}/api/status", timeout=timeout)
            if resp.status_code >= 400:
                return {
                    "online": False,
                    "base_url": base,
                    "recipes": [],
                    "error": _extract_error_detail(resp),
                }
        except requests.RequestException as exc:
            return {
                "online": False,
                "base_url": base,
                "recipes": [],
                "error": f"未检测到 Tela Studio ({base}): {exc}",
            }

        recipes: list[dict[str, Any]] = []
        try:
            recipes = self.list_recipes(base, timeout=timeout)
        except TelaClientError:
            pass

        return {
            "online": True,
            "base_url": base,
            "recipes": [
                {k: v for k, v in r.items() if k != "params"}
                for r in recipes
            ],
            "error": "",
        }

    def upload_image_info(self, base_url: str, image_path: Path, *, timeout: float = 30.0) -> dict[str, Any]:
        if not image_path.is_file():
            raise TelaClientError(f"找不到要发送的图片文件: {image_path}")
        url = f"{self._base(base_url)}/api/upload"
        mime, _ = mimetypes.guess_type(str(image_path))
        content_type = mime or "application/octet-stream"
        try:
            with image_path.open("rb") as fp:
                resp = self._session.post(
                    url,
                    files={"file": (image_path.name, fp, content_type)},
                    timeout=timeout,
                )
        except requests.RequestException as exc:
            raise TelaClientError(f"上传图片到 Tela Studio 失败 ({url}): {exc}") from exc
        if resp.status_code >= 400:
            raise TelaClientError(f"Tela 上传图片被拒绝: {_extract_error_detail(resp)}")
        try:
            data = resp.json()
        except Exception as exc:
            raise TelaClientError(f"Tela 上传响应不是有效 JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise TelaClientError("Tela 上传响应格式无效")
        uploaded_path = str(data.get("path") or "").strip()
        if not uploaded_path:
            raise TelaClientError("Tela 上传成功但未返回文件路径 (path)")
        return {
            "path": uploaded_path,
            "url": str(data.get("url") or "").strip(),
            "thumb_url": str(data.get("thumb_url") or "").strip(),
            "orig_name": str(data.get("orig_name") or image_path.name).strip(),
            "media_type": str(data.get("media_type") or "image").strip() or "image",
            "meta": data.get("meta") if isinstance(data.get("meta"), dict) else None,
        }

    def upload_image(self, base_url: str, image_path: Path, *, timeout: float = 30.0) -> str:
        return self.upload_image_info(base_url, image_path, timeout=timeout)["path"]

    def send_prompt_and_image(
        self,
        cfg: AppConfig,
        image_path: Path,
        prompt_en: str,
        *,
        mode: str = "",
        recipe_id: str | None = None,
        aspect: str = "",
        seconds: float | None = None,
    ) -> dict[str, Any]:
        clean_prompt = (prompt_en or "").strip()
        if not clean_prompt:
            raise TelaClientError("英文 H3 提示词为空，请先生成或填写提示词后再发送")

        base = self._base(cfg.tela_base_url)
        target_mode = normalize_tela_mode(mode or cfg.tela_target_mode)
        target_recipe_id = (cfg.tela_recipe_id if recipe_id is None else recipe_id).strip()
        target_aspect = (aspect or cfg.tela_aspect or "16:9").strip()
        target_seconds = cfg.tela_seconds if seconds is None else float(seconds)

        recipe_name = ""
        if target_recipe_id:
            recipes = self.list_recipes(base, timeout=5.0)
            matched = next((r for r in recipes if r["id"] == target_recipe_id), None)
            if matched is None:
                raise TelaClientError(f"在 Tela Studio 中未找到指定配方: {target_recipe_id}")
            recipe_name = matched.get("name") or target_recipe_id

        media_info = self.upload_image_info(base, image_path)
        endpoint, payload = build_draft_payload(
            mode=target_mode,
            media=media_info,
            prompt_en=clean_prompt,
            recipe_id=target_recipe_id,
            recipe_name=recipe_name,
            aspect=target_aspect,
            seconds=target_seconds,
        )

        url = f"{base}{endpoint}"
        try:
            resp = self._session.post(url, json=payload, timeout=30.0)
        except requests.RequestException as exc:
            raise TelaClientError(f"发送草稿到 Tela Studio 失败 ({url}): {exc}") from exc
        if resp.status_code >= 400:
            raise TelaClientError(f"Tela 接收工作流草稿失败: {_extract_error_detail(resp)}")
        try:
            data = resp.json()
        except Exception as exc:
            raise TelaClientError(f"Tela 草稿响应不是有效 JSON: {exc}") from exc

        draft_id = data.get("draft_id") if isinstance(data, dict) else None
        pending_count = int(data.get("pending_count") or 1) if isinstance(data, dict) else 1

        return {
            "ok": True,
            "staged": True,
            "base_url": base,
            "endpoint": endpoint,
            "mode": target_mode,
            "recipe_id": target_recipe_id,
            "recipe_name": recipe_name,
            "upload_path": media_info["path"],
            "draft_id": draft_id,
            "pending_count": pending_count,
            "queued": 0,
            "task_ids": [],
        }
