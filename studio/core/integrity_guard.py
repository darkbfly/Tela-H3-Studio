# -*- coding: utf-8 -*-
"""Dual-layer RSA-2048 + SHA-256 cryptographic integrity & anti-resale guard."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from studio.core.context import STUDIO_VERSION, app_attr

INTEGRITY_MANIFEST_SCHEMA = "tela-studio-integrity-v1"
RSA_MODULUS_BYTES = 256
RSA_PUBLIC_EXPONENT = 65537
# RFC 8017 RSASSA-PKCS1-v1_5 SHA-256 DigestInfo DER prefix (19 bytes)
DER_SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")

# Populated and kept synchronized by tools/sign_integrity.py
PUBLIC_MODULUS_N_HEX = "bfb6770f084e7d0384168f44ff80b595c50e858bfd6a9cf4053ef9388ffe698e195fc2727797570848c1f9345dd30a4745ea3bef1de89c7a005a22497fec20d3dbfc6a1161c632c2e0fc2e6ddacad9ddd71c12ff85872ee7cb032563c8f6149d8a0a426cf91e3f4b81269af0b9cf3274fc358c3fca792b400993bcc221baa08e5a4e3db90914836821878703373029042a921377f64414f498f12db0909871334e50e1945e0293fb52b31110b542f50ffefece48906537851931ce17667ab2635370a76c02556d192a004effa36731bd22e4ba9585875b4641d66df3002a6a7939eba3f7e78353c31202945c1bb632c45901ae4132f51495d22db47861c045ef"

TEXT_HASH_EXTENSIONS: frozenset[str] = frozenset({
    ".py",
    ".js",
    ".html",
    ".css",
    ".json",
    ".txt",
    ".bat",
    ".ps1",
    ".sh",
    ".md",
})

PROTECTED_RELATIVE_PATHS: tuple[str, ...] = (
    "run_tela.py",
    "启动Tela创作中台.bat",
    "studio/STUDIO_LICENSE.txt",
    "studio/bootstrap.sh",
    "studio/core/integrity_guard.py",
    "studio/updater.py",
    "studio/static/assets/author_avatar.png",
    "studio/static/index.html",
    "studio/static/js/modals/anti-resale.js",
    "studio/static/js/main.js",
)

OFFICIAL_AUTHOR_INFO: dict[str, str] = {
    "author": "Shawll (panxxpan)",
    "repo": "panxxpan/Tela-H3-Studio",
    "repo_url": "https://github.com/panxxpan/Tela-H3-Studio",
    "releases_url": "https://github.com/panxxpan/Tela-H3-Studio/releases",
    "avatar_url": "/static/assets/author_avatar.png",
    "bilibili_url": "https://space.bilibili.com/89585027",
    "bilibili_charge_url": "https://space.bilibili.com/89585027",
    "xiaohongshu_url": "https://xhslink.com/o/1JMscTuyXQg",
    "x_url": "https://x.com/Shawllpan",
    "free_statement_zh": (
        "Tela Studio 由原作者 Shawll (panxxpan) 开发并永久免费开源发布，严禁任何形式的收费倒卖或付费整合包！"
        "如果您在闲鱼、淘宝、拼多多、小红书或付费群等渠道花钱购买了本软件，您已被骗，请立即截图申请【仅退款】并举报卖家！"
    ),
}

BOOT_ID: str = uuid.uuid4().hex[:12]

_REMOTE_CACHE_TTL_SECONDS = 30.0
_REMOTE_REQUEST_TIMEOUT_SECONDS = 3.5
_INTEGRITY_CACHE_LOCK = threading.Lock()
_REMOTE_VERIFY_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}

_TAMPER_ALARM_ZH = (
    "检测到核心文件被非法修改，校验未通过，已暂停任务执行！"
    "本软件由 Shawll (panxxpan) 永久免费发布，如您是花钱购买请立即截图申请【仅退款】！"
)
_OFFLINE_ALARM_ZH = (
    "本地校验未通过，且当前处于断网/无法连接官方仓库状态，无法完成远端核验，已暂停任务执行！"
    "本软件由 Shawll (panxxpan) 永久免费发布，如您是花钱购买请立即申请【仅退款】！"
)
_CONSOLE_BANNER_LINE_1 = (
    "  [正版免费声明] 本软件由原作者 Shawll (panxxpan) 永久免费开源发布："
    "https://github.com/panxxpan/Tela-H3-Studio"
)
_CONSOLE_BANNER_LINE_2 = (
    "  [严正防骗警告] 严禁任何渠道收费倒卖或付费整合包！如您花钱购买，您已被骗，请立即截图申请【仅退款】并举报卖家！"
)


def clear_integrity_cache() -> None:
    """Clears the in-memory Stage 2 remote verification cache."""
    with _INTEGRITY_CACHE_LOCK:
        _REMOTE_VERIFY_CACHE.clear()


def compute_protected_file_sha256(path: Path) -> str:
    """Computes canonical SHA-256 hex digest (CRLF normalized for text files)."""
    p = Path(path)
    raw = p.read_bytes()
    if p.suffix.lower() in TEXT_HASH_EXTENSIONS:
        raw = raw.replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()


def compute_notice_sha256(author_info: dict[str, str] | None = None) -> str:
    """Computes SHA-256 over canonical OFFICIAL_AUTHOR_INFO payload."""
    info = author_info if author_info is not None else OFFICIAL_AUTHOR_INFO
    canonical = json.dumps(info, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def build_manifest_canonical_bytes(manifest: dict[str, Any]) -> bytes:
    """Builds deterministic UTF-8 JSON bytes covered by the RSA-2048 signature."""
    payload = {
        "schema": manifest.get("schema"),
        "version": manifest.get("version"),
        "notice_sha256": manifest.get("notice_sha256"),
        "files": manifest.get("files"),
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def verify_manifest_signature(
    manifest: dict[str, Any],
    *,
    public_n_hex: str | None = None,
) -> tuple[bool, str]:
    """Verifies RSASSA-PKCS1-v1_5 SHA-256 signature using pure-stdlib RSA math."""
    if not isinstance(manifest, dict):
        return False, "manifest_not_object"
    if manifest.get("schema") != INTEGRITY_MANIFEST_SCHEMA:
        return False, "schema_mismatch"
    if not isinstance(manifest.get("files"), dict):
        return False, "files_missing"

    n_hex = (public_n_hex if public_n_hex is not None else str(app_attr("PUBLIC_MODULUS_N_HEX", PUBLIC_MODULUS_N_HEX))).strip()
    if not n_hex or set(n_hex) == {"0"}:
        return False, "public_key_uninitialized"
    try:
        n = int(n_hex, 16)
    except ValueError:
        return False, "invalid_public_key_hex"
    if n.bit_length() != RSA_MODULUS_BYTES * 8:
        return False, "invalid_public_key_bits"

    sig_hex = str(manifest.get("signature_hex") or "").strip()
    if len(sig_hex) != RSA_MODULUS_BYTES * 2:
        return False, "signature_length_invalid"
    try:
        sig_bytes = bytes.fromhex(sig_hex)
    except ValueError:
        return False, "signature_hex_invalid"
    if len(sig_bytes) != RSA_MODULUS_BYTES:
        return False, "signature_bytes_invalid"

    sig_int = int.from_bytes(sig_bytes, "big")
    if sig_int <= 0 or sig_int >= n:
        return False, "signature_out_of_range"

    em_int = pow(sig_int, RSA_PUBLIC_EXPONENT, n)
    em = em_int.to_bytes(RSA_MODULUS_BYTES, "big")

    digest = hashlib.sha256(build_manifest_canonical_bytes(manifest)).digest()
    tail = b"\x00" + DER_SHA256_PREFIX + digest
    ps_len = RSA_MODULUS_BYTES - 2 - len(tail)
    if ps_len < 8:
        return False, "pkcs1_padding_error"
    expected_em = b"\x00\x01" + (b"\xff" * ps_len) + tail
    if not hmac.compare_digest(em, expected_em):
        return False, "signature_mismatch"
    return True, "ok"


def _evaluate_manifest_against_disk(
    manifest: dict[str, Any],
    root: Path,
    *,
    expected_version: str,
    expected_notice_sha: str,
    public_n_hex: str | None = None,
) -> tuple[bool, str, list[str]]:
    """Checks RSA signature, version, notice hash, and protected file hashes."""
    sig_ok, sig_err = verify_manifest_signature(manifest, public_n_hex=public_n_hex)
    files_map = manifest.get("files") if isinstance(manifest, dict) else None
    mismatched: list[str] = []

    if isinstance(files_map, dict):
        for rel in PROTECTED_RELATIVE_PATHS:
            target = root / rel
            if not target.is_file() or rel not in files_map:
                mismatched.append(rel)
                continue
            try:
                actual = compute_protected_file_sha256(target)
            except OSError:
                mismatched.append(rel)
                continue
            if not hmac.compare_digest(actual.lower(), str(files_map.get(rel) or "").lower()):
                mismatched.append(rel)
    else:
        mismatched.extend(PROTECTED_RELATIVE_PATHS)

    if not sig_ok:
        if "studio/integrity_manifest.json" not in mismatched:
            mismatched.insert(0, "studio/integrity_manifest.json")
        return False, sig_err, mismatched

    if str(manifest.get("version") or "").strip() != expected_version:
        if "studio/integrity_manifest.json" not in mismatched:
            mismatched.insert(0, "studio/integrity_manifest.json")
        return False, "version_mismatch", mismatched

    if not hmac.compare_digest(str(manifest.get("notice_sha256") or "").lower(), expected_notice_sha.lower()):
        if "studio/core/integrity_guard.py" not in mismatched:
            mismatched.append("studio/core/integrity_guard.py")
        return False, "notice_mismatch", mismatched

    if mismatched:
        return False, "file_hash_mismatch", mismatched
    return True, "ok", []


def _apply_mirror_url(mirror: str, raw_url: str) -> str:
    """Applies a domestic GitHub proxy/mirror prefix cleanly without double-prefixing."""
    m = (mirror or "").strip()
    if not m:
        return raw_url
    if not m.startswith(("http://", "https://")):
        return raw_url
    if not m.endswith("/"):
        m += "/"
    if raw_url.startswith(m):
        return raw_url
    return m + raw_url


def build_remote_manifest_urls(version: str, update_mirror: str = "") -> list[str]:
    """Builds ordered candidate GitHub/mirror URLs for Stage 2 manifest verification."""
    ver = str(version or "").strip() or STUDIO_VERSION
    tag_rel = f"https://github.com/panxxpan/Tela-H3-Studio/releases/download/v{ver}/integrity-manifest.json"
    tag_raw = f"https://raw.githubusercontent.com/panxxpan/Tela-H3-Studio/v{ver}/studio/integrity_manifest.json"
    main_raw = "https://raw.githubusercontent.com/panxxpan/Tela-H3-Studio/main/studio/integrity_manifest.json"

    candidates: list[str] = []
    if update_mirror.strip():
        candidates.append(_apply_mirror_url(update_mirror, tag_rel))
        candidates.append(_apply_mirror_url(update_mirror, tag_raw))
    candidates.append(tag_rel)
    candidates.append(tag_raw)
    candidates.append(f"https://ghfast.top/{tag_raw}")
    if update_mirror.strip():
        candidates.append(_apply_mirror_url(update_mirror, main_raw))
    candidates.append(main_raw)
    candidates.append(f"https://ghfast.top/{main_raw}")

    deduped: list[str] = []
    seen: set[str] = set()
    for url in candidates:
        if url not in seen:
            seen.add(url)
            deduped.append(url)
    return deduped


def _resolve_update_mirror(explicit_mirror: str) -> str:
    if explicit_mirror and explicit_mirror.strip():
        return explicit_mirror.strip()
    try:
        from studio.core.config_store import load_config

        cfg = app_attr("load_config", load_config)()
        if isinstance(cfg, dict):
            return str(cfg.get("update_mirror") or "").strip()
    except Exception:
        pass
    return ""


def _local_state_fingerprint(root: Path, version: str, notice_sha: str) -> str:
    h = hashlib.sha256()
    h.update(version.encode("utf-8"))
    h.update(notice_sha.encode("utf-8"))
    manifest_p = root / "studio" / "integrity_manifest.json"
    if manifest_p.is_file():
        try:
            h.update(manifest_p.read_bytes())
        except OSError:
            h.update(b"manifest-err")
    else:
        h.update(b"manifest-missing")
    for rel in PROTECTED_RELATIVE_PATHS:
        p = root / rel
        h.update(rel.encode("utf-8"))
        if p.is_file():
            try:
                h.update(compute_protected_file_sha256(p).encode("ascii"))
            except OSError:
                h.update(b"file-err")
        else:
            h.update(b"file-missing")
    return h.hexdigest()


def _atomic_write_manifest(manifest_path: Path, manifest: dict[str, Any]) -> None:
    try:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = manifest_path.with_name(f".{manifest_path.name}.{os.getpid()}.tmp")
        tmp_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_path, manifest_path)
    except OSError:
        pass


def verify_studio_integrity(
    *,
    root_dir: Path | None = None,
    trigger: str = "startup",
    force_remote: bool = False,
    update_mirror: str = "",
) -> dict[str, Any]:
    """Executes Stage 1 offline RSA/SHA-256 check, then Stage 2 GitHub check if needed."""
    code_root = Path(__file__).resolve().parents[2]
    eff_root = Path(root_dir) if root_dir is not None else Path(app_attr("INTEGRITY_ROOT_DIR", code_root))
    ver = str(app_attr("STUDIO_VERSION", STUDIO_VERSION))
    notice_info = dict(OFFICIAL_AUTHOR_INFO)
    expected_notice_sha = compute_notice_sha256(notice_info)
    boot_id = str(app_attr("BOOT_ID", BOOT_ID))
    manifest_path = eff_root / "studio" / "integrity_manifest.json"

    # Stage 1: Offline RSA-2048 + SHA-256 verification
    local_ok = False
    local_reason = "manifest_missing"
    local_mismatched: list[str] = ["studio/integrity_manifest.json"]
    if manifest_path.is_file():
        try:
            local_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            local_manifest = None
            local_reason = "manifest_parse_error"
            local_mismatched = ["studio/integrity_manifest.json"]
        if local_manifest is not None:
            local_ok, local_reason, local_mismatched = _evaluate_manifest_against_disk(
                local_manifest,
                eff_root,
                expected_version=ver,
                expected_notice_sha=expected_notice_sha,
            )

    if local_ok and not force_remote:
        return {
            "ok": True,
            "stage": "local",
            "local_ok": True,
            "remote_checked": False,
            "network_ok": None,
            "reason": "ok",
            "tampered_files": [],
            "version": ver,
            "boot_id": boot_id,
            "author_info": notice_info,
            "alarm_message": "",
        }

    # Check 30s remote verification cache for background/polling triggers
    bypass_cache = bool(force_remote or trigger == "manual")
    fp = _local_state_fingerprint(eff_root, ver, expected_notice_sha)
    cache_key = (str(eff_root.resolve()), fp)
    if bypass_cache:
        with _INTEGRITY_CACHE_LOCK:
            _REMOTE_VERIFY_CACHE.pop(cache_key, None)
    else:
        now = time.monotonic()
        with _INTEGRITY_CACHE_LOCK:
            cached = _REMOTE_VERIFY_CACHE.get(cache_key)
            if cached and (now - cached[0]) < _REMOTE_CACHE_TTL_SECONDS:
                res_copy = dict(cached[1])
                res_copy["boot_id"] = boot_id
                res_copy["author_info"] = dict(notice_info)
                res_copy["tampered_files"] = list(res_copy.get("tampered_files") or [])
                return res_copy

    # Stage 2: Remote RSA-signed manifest verification from GitHub / mirrors
    eff_mirror = _resolve_update_mirror(update_mirror)
    urls = build_remote_manifest_urls(ver, update_mirror=eff_mirror)
    remote_manifest: dict[str, Any] | None = None
    saw_untrusted_remote = False

    for url in urls:
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": f"TelaStudio/{ver}", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=_REMOTE_REQUEST_TIMEOUT_SECONDS) as resp:
                raw_bytes = resp.read()
            cand = json.loads(raw_bytes.decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, UnicodeDecodeError):
            continue

        sig_ok, _ = verify_manifest_signature(cand)
        if not sig_ok:
            saw_untrusted_remote = True
            continue
        if str(cand.get("version") or "").strip() != ver:
            saw_untrusted_remote = True
            continue
        remote_manifest = cand
        break

    if remote_manifest is None:
        if local_ok and not saw_untrusted_remote:
            result: dict[str, Any] = {
                "ok": True,
                "stage": "local",
                "local_ok": True,
                "remote_checked": True,
                "network_ok": False,
                "reason": "ok",
                "tampered_files": [],
                "version": ver,
                "boot_id": boot_id,
                "author_info": notice_info,
                "alarm_message": "",
            }
        else:
            result = {
                "ok": False,
                "stage": "remote_unreachable",
                "local_ok": bool(local_ok),
                "remote_checked": True,
                "network_ok": False,
                "reason": "untrusted_remote_manifest" if saw_untrusted_remote else "local_failed_and_offline",
                "tampered_files": list(local_mismatched),
                "version": ver,
                "boot_id": boot_id,
                "author_info": notice_info,
                "alarm_message": _OFFLINE_ALARM_ZH,
            }
    else:
        remote_ok, _remote_reason, remote_mismatched = _evaluate_manifest_against_disk(
            remote_manifest,
            eff_root,
            expected_version=ver,
            expected_notice_sha=expected_notice_sha,
        )
        if remote_ok:
            _atomic_write_manifest(manifest_path, remote_manifest)
            result = {
                "ok": True,
                "stage": "remote_verified",
                "local_ok": bool(local_ok),
                "remote_checked": True,
                "network_ok": True,
                "reason": "ok",
                "tampered_files": [],
                "version": ver,
                "boot_id": boot_id,
                "author_info": notice_info,
                "alarm_message": "",
            }
        else:
            result = {
                "ok": False,
                "stage": "remote_rejected",
                "local_ok": False,
                "remote_checked": True,
                "network_ok": True,
                "reason": "tampered_confirmed_by_remote",
                "tampered_files": list(remote_mismatched),
                "version": ver,
                "boot_id": boot_id,
                "author_info": notice_info,
                "alarm_message": _TAMPER_ALARM_ZH,
            }

    with _INTEGRITY_CACHE_LOCK:
        _REMOTE_VERIFY_CACHE[cache_key] = (time.monotonic(), dict(result))
    return result


def enforce_task_integrity_or_raise(
    trigger: str = "task",
    *,
    root_dir: Path | None = None,
) -> dict[str, Any]:
    """Checks Studio integrity and raises HTTP 403 when tampered/unverified."""
    verify_fn = app_attr("verify_studio_integrity", verify_studio_integrity)
    res = verify_fn(trigger=trigger) if root_dir is None else verify_fn(root_dir=root_dir, trigger=trigger)
    if not res.get("ok"):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "integrity_failed",
                "message": str(res.get("alarm_message") or _TAMPER_ALARM_ZH),
                "integrity": res,
            },
        )
    return res


def format_anti_resale_banner_lines() -> tuple[str, str]:
    """Returns bilingual/official console anti-resale notice lines for startup logs."""
    return (_CONSOLE_BANNER_LINE_1, _CONSOLE_BANNER_LINE_2)


__all__ = [
    "BOOT_ID",
    "DER_SHA256_PREFIX",
    "INTEGRITY_MANIFEST_SCHEMA",
    "OFFICIAL_AUTHOR_INFO",
    "PROTECTED_RELATIVE_PATHS",
    "PUBLIC_MODULUS_N_HEX",
    "RSA_MODULUS_BYTES",
    "RSA_PUBLIC_EXPONENT",
    "TEXT_HASH_EXTENSIONS",
    "build_manifest_canonical_bytes",
    "build_remote_manifest_urls",
    "clear_integrity_cache",
    "compute_notice_sha256",
    "compute_protected_file_sha256",
    "enforce_task_integrity_or_raise",
    "format_anti_resale_banner_lines",
    "verify_manifest_signature",
    "verify_studio_integrity",
]
