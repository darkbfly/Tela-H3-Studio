"""Headless CLI runner supporting two-stage AI user-prompt optimization and multi-variant H3 output."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from auto_prompt.config import ConfigStore
from auto_prompt.project_store import ProjectStore
from auto_prompt.strata_client import (
    StrataClient,
    compose_optimizer_instruction,
    compose_user_instruction,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto-Prompt H3 命令行批量写词工具")
    parser.add_argument("input_dir", help="包含图片的本地文件夹路径")
    parser.add_argument("-p", "--prompt", default=None, help="全局文字提示词（不传则使用 config.json 中的设置）")
    parser.add_argument("-o", "--output-dir", default="", help="自定义输出目录（默认 <input_dir>/_h3_prompts）")
    parser.add_argument("--mode", choices=["append", "override"], default=None, help="单图同名 .txt 合并方式")
    parser.add_argument("--optimize-user-prompt", action="store_true", help="先用 AI 看图优化用户提示词")
    parser.add_argument("--variants", type=int, default=None, help="每套系统提示词生成条数（1~5）")
    parser.add_argument("--system-prompts", nargs="+", default=None, help="指定 1 套或多套系统提示词文件名")
    parser.add_argument("--overwrite", action="store_true", help="强制重新生成已有结果的未锁定图片")
    parser.add_argument("--auto-stop", action="store_true", help="全部完成后自动关闭 Strata 释放显存")
    args = parser.parse_args()

    cfg_store = ConfigStore()
    cfg = cfg_store.load()
    if args.prompt is not None:
        cfg.global_user_prompt = args.prompt
    if args.mode is not None:
        cfg.custom_prompt_mode = args.mode
    if args.optimize_user_prompt:
        cfg.optimize_user_prompt = True
    if args.variants is not None:
        cfg.variants_per_prompt = max(1, min(5, args.variants))
    if args.system_prompts:
        cfg.selected_system_prompts = args.system_prompts
    if args.auto_stop:
        cfg.auto_stop_strata_after_batch = True

    proj = ProjectStore()
    summary = proj.load_folder(
        args.input_dir,
        output_subdir_name=cfg.output_subdir_name,
        custom_output_dir=args.output_dir or cfg.custom_output_dir,
    )

    items = proj.list_items(status="all")
    print(
        f"[Auto-Prompt CLI] 目录: {summary['input_dir']} | 图片数: {len(items)} | "
        f"系统模板: {cfg.selected_system_prompts} | 每套条数: {cfg.variants_per_prompt} | "
        f"AI优化用户词: {cfg.optimize_user_prompt}"
    )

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
    active_model = health.get("active_model", "")
    print(f"[Strata] 已连接 {health['base_url']} (模型: {active_model})")

    optimizer_sys = cfg_store.read_optimizer_prompt()
    ok_count = 0
    fail_count = 0

    for idx, it in enumerate(targets, start=1):
        fname = it["filename"]
        img_path = Path(it["image_path"])
        print(f"[{idx}/{len(targets)}] 正在处理: {fname} ...")
        proj.set_status(fname, "running")
        try:
            opt_ideas: list[str] = []
            if cfg.optimize_user_prompt:
                print(f"  -> 阶段 1: AI 优化用户词 ({cfg.variants_per_prompt} 条)...")
                opt_user = compose_optimizer_instruction(
                    global_prompt=cfg.global_user_prompt,
                    custom_prompt=it["custom_prompt"],
                    custom_mode=cfg.custom_prompt_mode,
                    count=cfg.variants_per_prompt,
                )
                opt_res = strata.optimize_user_prompts(
                    cfg=cfg,
                    optimizer_system_prompt=optimizer_sys,
                    image_path=img_path,
                    user_text=opt_user,
                    count=cfg.variants_per_prompt,
                    model_override=active_model,
                )
                opt_ideas = opt_res.ideas
                proj.save_optimized_prompts(fname, opt_ideas)

            variants_out = []
            v_counter = 0
            for sys_name in cfg.selected_system_prompts:
                sys_content = cfg_store.read_system_prompt_by_name(sys_name)
                sys_stem = Path(sys_name).stem
                if opt_ideas:
                    for v_idx, idea_text in enumerate(opt_ideas, start=1):
                        v_counter += 1
                        user_text = compose_user_instruction(
                            global_prompt=cfg.global_user_prompt,
                            custom_prompt=it["custom_prompt"],
                            custom_mode=cfg.custom_prompt_mode,
                            optimized_prompt=idea_text,
                        )
                        res = strata.generate_prompt(
                            cfg=cfg,
                            system_prompt=sys_content,
                            image_path=img_path,
                            user_text=user_text,
                            model_override=active_model,
                        )
                        variants_out.append(
                            {
                                "variant_id": f"v{v_counter}",
                                "label": f"{sys_stem} #{v_idx}" if len(opt_ideas) > 1 else sys_stem,
                                "system_prompt_name": sys_name,
                                "optimized_user_prompt": idea_text,
                                "prompt_en": res.prompt_en,
                                "prompt_zh": res.prompt_zh,
                                "model": res.model,
                                "elapsed_sec": res.elapsed_sec,
                            }
                        )
                else:
                    for v_idx in range(1, cfg.variants_per_prompt + 1):
                        v_counter += 1
                        user_text = compose_user_instruction(
                            global_prompt=cfg.global_user_prompt,
                            custom_prompt=it["custom_prompt"],
                            custom_mode=cfg.custom_prompt_mode,
                            variation_index=v_idx,
                            variation_total=cfg.variants_per_prompt,
                        )
                        res = strata.generate_prompt(
                            cfg=cfg,
                            system_prompt=sys_content,
                            image_path=img_path,
                            user_text=user_text,
                            model_override=active_model,
                        )
                        variants_out.append(
                            {
                                "variant_id": f"v{v_counter}",
                                "label": f"{sys_stem} #{v_idx}" if cfg.variants_per_prompt > 1 else sys_stem,
                                "system_prompt_name": sys_name,
                                "optimized_user_prompt": "",
                                "prompt_en": res.prompt_en,
                                "prompt_zh": res.prompt_zh,
                                "model": res.model,
                                "elapsed_sec": res.elapsed_sec,
                            }
                        )

            proj.save_variants_result(
                fname,
                variants=variants_out,
                optimized_prompts=opt_ideas if opt_ideas else None,
            )
            ok_count += 1
            print(f"  ✓ 完成（共 {len(variants_out)} 条）")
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
