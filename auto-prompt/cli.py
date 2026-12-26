"""Headless CLI runner for batch generating MiniMax-H3 I2VA bilingual prompts."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from auto_prompt.config import ConfigStore
from auto_prompt.project_store import ProjectStore
from auto_prompt.strata_client import StrataClient, compose_user_instruction


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto-Prompt H3 命令行批量写词工具")
    parser.add_argument("input_dir", help="包含图片的本地文件夹路径")
    parser.add_argument("-p", "--prompt", default=None, help="全局文字提示词（不传则使用 config.json 中的设置）")
    parser.add_argument("-o", "--output-dir", default="", help="自定义输出目录（默认 <input_dir>/_h3_prompts）")
    parser.add_argument("--mode", choices=["append", "override"], default=None, help="单图同名 .txt 合并方式")
    parser.add_argument("--overwrite", action="store_true", help="强制重新生成已有结果的未锁定图片")
    parser.add_argument("--auto-stop", action="store_true", help="全部完成后自动关闭 Strata 释放显存")
    args = parser.parse_args()

    cfg_store = ConfigStore()
    cfg = cfg_store.load()
    if args.prompt is not None:
        cfg.global_user_prompt = args.prompt
    if args.mode is not None:
        cfg.custom_prompt_mode = args.mode
    if args.auto_stop:
        cfg.auto_stop_strata_after_batch = True

    system_prompt = cfg_store.read_system_prompt(cfg)
    proj = ProjectStore()
    summary = proj.load_folder(
        args.input_dir,
        output_subdir_name=cfg.output_subdir_name,
        custom_output_dir=args.output_dir or cfg.custom_output_dir,
    )

    items = proj.list_items(status="all")
    print(f"[Auto-Prompt CLI] 目录: {summary['input_dir']} | 图片数: {len(items)} | 输出: {summary['output_dir']}")

    targets = []
    for it in items:
        if it["locked"]:
            print(f"  [跳过-已锁定] {it['filename']}")
            continue
        if not args.overwrite and it["status"] == "done" and it["prompt_en"]:
            print(f"  [跳过-已完成] {it['filename']}")
            continue
        targets.append(it)

    if not targets:
        print("[Auto-Prompt CLI] 没有待处理的图片。")
        return 0

    strata = StrataClient()
    health = strata.ensure_ready(cfg, on_status=lambda msg: print(f"[Strata] {msg}"))
    print(f"[Strata] 已连接 {health['base_url']} (模型: {health['active_model']})")

    ok_count = 0
    fail_count = 0
    for idx, it in enumerate(targets, start=1):
        fname = it["filename"]
        print(f"[{idx}/{len(targets)}] 正在处理: {fname} ...")
        proj.set_status(fname, "running")
        try:
            user_text = compose_user_instruction(
                global_prompt=cfg.global_user_prompt,
                custom_prompt=it["custom_prompt"],
                custom_mode=cfg.custom_prompt_mode,
            )
            res = strata.generate_prompt(
                cfg=cfg,
                system_prompt=system_prompt,
                image_path=Path(it["image_path"]),
                user_text=user_text,
                model_override=health.get("active_model", ""),
            )
            proj.save_generation_result(
                fname,
                prompt_en=res.prompt_en,
                prompt_zh=res.prompt_zh,
                model=res.model,
                elapsed_sec=res.elapsed_sec,
            )
            ok_count += 1
            print(f"  ✓ 完成 ({res.elapsed_sec}s)")
        except Exception as exc:
            fail_count += 1
            proj.set_status(fname, "error", str(exc))
            print(f"  ✗ 失败: {exc}", file=sys.stderr)

    print(f"[Auto-Prompt CLI] 全部结束：成功 {ok_count}，失败 {fail_count}。输出目录: {summary['output_dir']}")
    if cfg.auto_stop_strata_after_batch:
        print("[Strata] 正在按配置关闭 Strata 释放显存...")
        strata.stop_strata(cfg)

    return 0 if fail_count == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
