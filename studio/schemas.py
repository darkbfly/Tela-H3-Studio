# -*- coding: utf-8 -*-
"""API request schemas, composable generation mixins, and legacy field migrator."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, model_validator

DEPRECATED_FIELD_ALIASES: dict[str, str] = {}


class MigratedModel(BaseModel):
    """Base schema mapping deprecated request keys into current fields before validation."""

    @model_validator(mode="before")
    @classmethod
    def _migrate_deprecated_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict) or not DEPRECATED_FIELD_ALIASES:
            return data
        migrated: dict[str, Any] | None = None
        for old_key, new_key in DEPRECATED_FIELD_ALIASES.items():
            if old_key in data and new_key in cls.model_fields and new_key not in data:
                if migrated is None:
                    migrated = dict(data)
                migrated[new_key] = migrated.pop(old_key)
        return migrated if migrated is not None else data


class PostUpscalerMixin(MigratedModel):
    """Shared pixel-space post-upscaler options (RelayVSR / SeedVR2)."""

    upscaler: str = "off"
    upscaler_scale: float = 2.0
    upscaler_quant: str = "int8"
    upscaler_detail: float = 1.0
    upscaler_interval: int = 15
    upscaler_color_fix: str = "lab"
    upscaler_tile: int = 0


class LatentUpscalerMixin(MigratedModel):
    """Shared 3D-Conv latent two-stage upscaler options."""

    latent_upscaler: str = "off"
    latent_upscaler_mode: str = "split"  # split | refine | upscale_only
    latent_upscaler_s1: int = 0
    latent_upscaler_s2: int = 0
    latent_upscaler_split_sigma: float | None = None
    latent_upscaler_denoise: float = 0.45
    latent_upscaler_scale: float = 2.0
    latent_upscaler_size: str = ""
    latent_upscaler_steps: int = 0


class ControlNetMixin(MigratedModel):
    """Shared Fun ControlNet-Union structural guidance options."""

    controlnet: str = "off"
    control_media: str = ""
    controlnet_strength: float = 1.0
    controlnet_start: float = 0.0
    controlnet_end: float = 1.0


class CommonGenMixin(PostUpscalerMixin):
    """Shared model, quantization, LoRA, sampling, seed, batch, and output parameters."""

    checkpoint: str = "auto"
    lora: str = "auto"
    lora_strength: float = 1.0
    lora_mode: str = "auto"
    lora2: str = ""
    lora2_strength: float = 1.0
    extra_loras: list[dict[str, Any]] = []
    text_encoder: str = ""
    dit_quant: str = "auto"
    attn_quant: str = "auto"
    cuda_graph: str = "auto"
    prompt_neg: str = ""
    refmods: list[Any] = []
    gpu_limit: int | None = None
    aspect: str = "16:9"
    size: str = ""
    sampler: str = "auto"
    steps: int = 0
    cfg: float = 1.0
    shift: str = ""
    knots: str = ""
    seed: int = -1
    out_name: str = ""
    batch_count: int = 1
    batch_seed_mode: str = "random"  # random | increment | same
    dials: list[Any] = []
    guidance: str = ""
    slg: str = ""
    refiner_residency: str = "auto"  # auto | host
    metadata_mode: str = "embed"  # embed | sidecar | none
    spectral: str = "off"  # off | on | speed | on:... | speed:...
    extra_args: str = ""
    expert_override: bool = False


class VideoSwapSharedMixin(CommonGenMixin, LatentUpscalerMixin, ControlNetMixin):
    """Shared video/swap parameters: VAE quant, CRF, Spark, step cache, windowing, and audio."""

    vae_enc_quant: str = "auto"
    vae_dec_quant: str = "auto"
    ref_vlm_drop: str = "auto"
    ref_cache: str = "off"  # off | auto | dna
    crf: int = 16
    pix_fmt: str = "yuv420p"
    mp: str = "0.98"
    spark_mode: str = "auto"  # auto | on | off
    spark_tau: float | None = None
    spark_warmup: float | None = None
    spark_min_rows: int | None = None
    spark_reblock_reuse: str = "on"  # on | off
    step_cache: str = "off"  # off | tea | taylor | reuse | reuse+tea | reuse+taylor | liteca
    step_cache_thresh: float | None = None
    window_mode: str = "auto"  # auto | off | manual
    window_frames: int = 141
    window_overlap: int = 39
    window_blend: str = "auto"  # auto | pin[:carry] | average | warmup[:steps[:carry]]
    window_rope: str = "local"  # local | global
    audio_mode: str = "generate"  # generate | forced | custom_file | none
    # Optional same-resolution two-pass handoff (--stop-after-step -> --canvas + --resume-step)
    dual_pass_enabled: bool = False
    dual_pass_split_step: int = 0
    dual_pass_sampler: str = "euler"
    dual_pass_spark_mode: str = "off"  # off | on | auto
    dual_pass_lora: str = "none"
    dual_pass_lora_strength: float = 1.0
    dual_pass_extra_loras: list[dict[str, Any]] = Field(default_factory=list)


class PromptInpaintMixin(MigratedModel):
    """Shared prompt, canvas/mask inpainting, facefix, and color-match parameters."""

    prompt: str = ""
    keep_raw_prompt: bool = False
    ref_image: str = ""
    canvas_path: str = ""
    mask_path: str = ""
    mask_invert: bool = False
    mask_grow: int = 0
    mask_feather: int = 0
    denoise: float = 0.75
    diff_diffusion: str = "auto"
    facefix: bool = False
    color_match: str = "off"  # off | reinhard


class ComfySetupReq(MigratedModel):
    path: str


class NewbieSetupReq(MigratedModel):
    path: str


class DownloadBundleReq(MigratedModel):
    path: str = ""
    precision: str = "auto"  # auto | nvfp4 | int4 | int8
    playstyles: list[str] = ["swap"]  # swap | image | video
    download_source: str | None = None  # auto | hf_mirror | huggingface | modelscope
    download_proxy: str | None = None  # "" | http://... | https://... | socks5://... | socks5h://...


class DownloadReq(MigratedModel):
    model_ids: list[str]
    download_source: str | None = None  # auto | hf_mirror | huggingface | modelscope
    download_proxy: str | None = None  # "" | http://... | https://... | socks5://... | socks5h://...


class QuantizeReq(MigratedModel):
    src_checkpoint: str
    format: str = "int4"  # int4 | nvfp4
    dst_filename: str = ""
    category: str = "diffusion_models"  # diffusion_models | text_encoders
    av_lambda: float | None = None
    keep_int8_blocks: str = ""


class RefModBuildReq(MigratedModel):
    name: str
    ref_items: list[str] = []
    mask_path: str = ""
    concept: str = "character"  # character | object | scene | motion | audio
    description: str = ""
    retention: str = "fully_preserved"
    dtype: str = "bf16"  # bf16 | f16 | f32
    ref_size_mode: str = "1mp"  # 1mp | match | max


class DeleteRefModReq(MigratedModel):
    name: str


class SettingsReq(MigratedModel):
    models_dir: str | None = None
    tela_bin_dir: str | None = None
    tela_serve_enabled: bool | None = None
    tela_serve_port: int | None = None
    tela_serve_idle_unload: int | None = None
    gpu_device: int | None = None
    vram_policy: str | None = None
    vram_budget_mode: str | None = None  # recommended | low | high | custom | unlimited
    vram_budget_custom_gb: float | None = None
    ram_budget_mode: str | None = None  # auto | custom
    ram_budget_custom_gb: float | None = None
    spill_dir: str | None = None
    text_quant: str | None = None  # auto | int8 | int4 | w4a8 | w4a16 | nvfp4 | nvfp4a8 | bf16
    text_int4: bool | None = None
    preview_mode: str | None = None  # auto | taeh3_12 | taeh3_24 | linear | off
    gpu_limit: int | None = None  # 0=off | 10..100
    video_codec: str | None = None  # libx264 | auto | h264_nvenc
    video_preset: str | None = None  # "" | p1..p7 | ultrafast..placebo
    comfyui_fallback: bool | None = None
    extra_models_dirs: list[str] | None = None
    user_ui_mode: str | None = None
    llm_provider: str | None = None
    llm_local_agent: str | None = None
    llm_local_agent_model: str | None = None
    llm_api_base: str | None = None
    llm_api_key: str | None = None
    clear_llm_key: bool = False
    llm_model: str | None = None
    llm_auto_analyze: bool | None = None
    llm_auto_unload: bool | None = None
    llm_system_prompt_video: str | None = None
    llm_system_prompt_image: str | None = None
    auto_check_update: bool | None = None
    update_mirror: str | None = None
    model_download_source: str | None = None
    model_download_proxy: str | None = None
    skipped_update_version: str | None = None
    mcp_lan_enabled: bool | None = None
    mcp_lan_port: int | None = None
    expert_override_default: bool | None = None
    queue_notify_desktop: bool | None = None
    queue_notify_sound: bool | None = None
    preflight_warn_popup: bool | None = None


class UpdatePrepareReq(MigratedModel):
    mirror: str | None = None


class IntegrityVerifyReq(MigratedModel):
    force_remote: bool = False
    mirror: str = ""


class UpdateRollbackReq(MigratedModel):
    backup_name: str = ""


class UpdateSkipReq(MigratedModel):
    version: str = ""


class LlmTestReq(MigratedModel):
    llm_provider: str = ""
    llm_local_agent: str = ""
    llm_local_agent_model: str = ""
    llm_api_base: str = ""
    llm_api_key: str = ""
    llm_model: str = ""


class LlmModelsReq(MigratedModel):
    llm_provider: str = ""
    llm_local_agent: str = ""
    llm_api_base: str = ""
    llm_api_key: str = ""


class AnalyzeMediaReq(MigratedModel):
    role_image: str = ""
    guide_video: str = ""


class AiWritePromptReq(MigratedModel):
    mode: str = "image"  # image | video_standard | video_multiref | video_fl2va
    images: list[str] = []
    canvas_image: str = ""
    first_frame_image: str = ""
    last_frame_image: str = ""
    frame_role: str = ""
    other_refs: list[str] = []
    user_text: str = ""
    seconds: float = 5.0
    window_beats: int = 1
    image_submode: str = "standard"
    facefix: bool = False
    aspect: str = ""
    language: str = ""


class PolishPromptReq(MigratedModel):
    mode: str  # image | video_base | video_standard | video_multiref | video_fl2va | swap | viggle_edit
    raw_text: str
    has_ref_image: bool = False
    frame_role: str = ""
    image_count: int = 0
    image_submode: str = "standard"
    facefix: bool = False
    aspect: str = ""
    language: str = ""
    blur_mode: str = "none"
    keep_bg: bool = True
    char_type: str = "realistic"
    prompt_style: str = "concise"
    is_turnaround: bool = False
    extra_ref_count: int = 0
    target_desc: str = ""
    seconds: float = 5.0
    window_beats: int = 1
    extra_ref_roles: list[str] = Field(default_factory=list)
    swap_scene_note: str = ""


class SwapWatchReq(MigratedModel):
    role_image: str = ""
    guide_video: str = ""
    extra_images: list[str] = []
    extra_ref_roles: list[str] = Field(default_factory=list)
    prompt_style: str = "h3_6section"
    swap_engine: str = "ref2va"
    keep_bg: bool = True
    keep_audio: bool = True
    blur_mode: str = "none"
    seconds: float = 0.0
    notes: str = ""
    swap_scene_note: str = ""


class DetectCutsReq(MigratedModel):
    video_path: str = ""
    threshold: float = 0.30


class ComfyParseReq(MigratedModel):
    raw_json: str


class SaveRecipeReq(MigratedModel):
    id: str = ""
    name: str
    desc: str = ""
    badge: str = "已保存配方"
    source: str = "custom"
    params: dict[str, Any] = Field(default_factory=dict)
    schema_version: int = 2
    target_task: str = "video"
    recommended_vram_gb: int = 12
    scene_tags: list[str] = Field(default_factory=list)
    slots: dict[str, Any] = Field(default_factory=dict)
    author: str = ""
    origin: str = ""
    required_models: list[str] = Field(default_factory=list)


class PromptItemReq(MigratedModel):
    kind: str = "video"  # video | swap | image
    text: str = ""
    title: str = ""


class ImageGenReq(CommonGenMixin, PromptInpaintMixin):
    image_submode: str = "standard"  # standard | inpaint
    lora: str = "none"
    image_vae: str = "auto"  # auto | off | <filename>
    aspect: str = "9:16"
    megapixels: str = "4mp"
    size: str = ""
    ref_images: list[str] = []
    denoise: float = 0.75
    sampler: str = "auto"
    steps: int = 0
    cfg: float = 1.0


class VideoGenReq(VideoSwapSharedMixin, PromptInpaintMixin):
    lora: str = "auto"
    dwd_adapter: str = ""
    video_submode: str = "standard"  # standard | multiref | fl2va | inpaint | shots | dub | extend
    dub_video: str = ""
    extend_clip: str = ""
    extend_frames: int = 0
    extend_at: int | None = None
    extend_no_audio: bool = False
    extend_soft: bool = False
    ref_items: list[str] = []
    first_frame: str = ""
    last_frame: str = ""
    audio_file: str = ""
    denoise: float = 0.85
    shots: list[dict[str, Any]] = []
    shots_follow_first: bool = True
    shots_split_export: bool = False
    aspect: str = "16:9"
    mp: str = "0.98"
    size: str = ""  # Optional fallback; aspect + mp takes priority when valid
    seconds: float = 5.0
    sampler: str = "auto"
    steps: int = 0
    cfg: float = 1.0
    spark_topk: float | None = None
    audio_mode: str = "generate"  # generate | forced | custom_file | none
    reframe_mode: str = ""  # "" | "outpaint" | "erase"
    reframe_target_aspect: str = ""
    reframe_anchor_x: float = 0.5
    reframe_anchor_y: float = 0.5
    reframe_zoom: float = 1.0
    reframe_regions: list[dict[str, Any]] = Field(default_factory=list)
    reframe_mask_blend_band: int = 24
    reframe_auto_first_frame: bool = True
    reframe_first_frame_path: str = ""
    reframe_scene_desc: str = ""
    reframe_target_desc: str = ""
    reframe_replace_image: str = ""
    reframe_first_frame_prompt: str = ""


class SwapGenReq(VideoSwapSharedMixin):
    swap_engine: str = "ref2va"  # ref2va | viggle_swap | viggle_edit
    lora: str = "auto"
    pins: str = ""
    keyframe_until: float = 0.9
    use_codecopsd: bool = False
    ref_tokens: str = "full"  # full | codec | pcrg
    ref_mask: str = ""
    role_image: str = ""
    extra_ref_images: list[str] = []
    extra_ref_roles: list[str] = Field(default_factory=list)
    guide_video: str
    role_desc: str = ""
    target_desc: str = ""
    custom_prompt: str = ""
    swap_scene_note: str = ""
    char_type: str = "realistic"
    prompt_style: str = "concise"
    is_turnaround: bool = False
    keep_bg: bool = True
    blur_mode: str = "none"  # none | head_only | full_body
    guide_mp: str = "auto"
    duration_mode: str = "preview_5s"  # preview_5s | full
    start_sec: float = 0.0
    aspect: str = "auto"
    mp: str = "0.98"
    size: str = "auto"
    sampler: str = "auto"
    steps: int = 0
    cfg: float = 1.0
    audio_mode: str = "auto"


class UpscaleReq(MigratedModel):
    input_path: str = ""
    upscaler: str = "relayvsr"  # relayvsr | relayvsr-x2 | seedvr2-3b | seedvr2-7b | <filename>
    scale: float = 2.0
    quant: str = "int8"  # int8 | bf16
    detail: float = 1.0
    interval: int = 15
    color_fix: str = "lab"  # lab | wavelet | adain | off
    batch_size: int = 0
    overlap: int = 2  # SeedVR2 temporal_overlap default (seedvr2/options.h)
    tile: int = 0
    tile_overlap: int = 64  # SeedVR2 tile_overlap default
    noise: float = 1.0  # SeedVR2 noise_scale default
    crf: int = 16
    pix_fmt: str = "yuv420p"
    seed: int = -1
    out_name: str = ""
    batch_count: int = 1
    batch_seed_mode: str = "random"
    gpu_limit: int | None = None
    relayvsr_chunk_mode: str = "auto"  # auto | custom | off
    relayvsr_chunk_sec: float = 30.0
    relayvsr_chunk_overlap_frames: int = 0
    extra_args: str = ""


class ReframeFrame0Req(MigratedModel):
    canvas_path: str


class ReframePrepareReq(MigratedModel):
    canvas_path: str
    mode: str = "outpaint"
    target_aspect: str = "16:9"
    mp: str = "0.98"
    size: str = ""
    anchor_x: float = 0.5
    anchor_y: float = 0.5
    zoom: float = 1.0
    regions: list[dict[str, Any]] = Field(default_factory=list)
    mask_blend_band: int = 24
    scene_desc: str = ""
    target_desc: str = ""
    seconds: float = 0.0
    replace_ref_image: str = ""
    first_frame_prompt: str = ""


class ReframeFirstFrameReq(ReframePrepareReq):
    seed: int = 42
    steps: int = 6


class ReframeAnalyzeReq(MigratedModel):
    canvas_path: str = ""
    mode: str = "outpaint"
    target_aspect: str = "16:9"
    mp: str = "0.98"
    size: str = ""
    anchor_x: float = 0.5
    anchor_y: float = 0.5
    zoom: float = 1.0
    regions: list[dict[str, Any]] = Field(default_factory=list)
    replace_ref_image: str = ""
    user_note: str = ""
    seconds: float = 5.0
    has_picture_ref: bool = True


class ReframePolishReq(ReframeAnalyzeReq):
    scene_desc: str = ""
    target_desc: str = ""


class PreviewCmdReq(MigratedModel):
    task: str = "video"  # video | swap | image | upscale
    mode: str = "pro"  # beginner | pro
    fresh: bool = False  # True for final pre-flight check right before launch
    params: dict[str, Any] = {}


class DeleteGalleryReq(MigratedModel):
    kind: str
    name: str
    rel: str = ""


class GalleryStarReq(MigratedModel):
    kind: str
    rel: str = ""
    name: str = ""
    starred: bool | None = None


class SaveAsMediaReq(MigratedModel):
    kind: str = ""
    rel: str = ""
    url: str = ""
    default_name: str = ""


class RevealFileReq(MigratedModel):
    kind: str = ""
    rel: str = ""
    url: str = ""


class AutoShutdownArmReq(MigratedModel):
    enabled: bool
    delay_sec: int = 180


class AutoShutdownCancelReq(MigratedModel):
    disable: bool = True


class NotifyTestReq(MigratedModel):
    kind: str = "both"


class ExtractLastFrameReq(MigratedModel):
    kind: str = "video"  # video | swap | upscale
    rel: str = ""
    name: str = ""


class StoryboardConcatReq(MigratedModel):
    clips: list[str] = []
    out_name: str = ""
    reencode: bool = False


class QueuePauseReq(MigratedModel):
    paused: bool = False


class QueueReorderReq(MigratedModel):
    direction: str = "up"  # up | down | top


class TaskIdsReq(MigratedModel):
    ids: list[str] = []


class TaskClearReq(MigratedModel):
    confirm: bool = False


class McpConfigReq(MigratedModel):
    enabled: bool | None = None
    port: int | None = None


class McpFirewallReq(MigratedModel):
    enable: bool = True
    port: int | None = None


class StorageDedupReq(MigratedModel):
    scope: str = "uploads"  # uploads | outputs | all
    dry_run: bool = False


__all__ = [
    "AiWritePromptReq",
    "AnalyzeMediaReq",
    "AutoShutdownArmReq",
    "AutoShutdownCancelReq",
    "ComfyParseReq",
    "ComfySetupReq",
    "CommonGenMixin",
    "ControlNetMixin",
    "DEPRECATED_FIELD_ALIASES",
    "DeleteGalleryReq",
    "DeleteRefModReq",
    "DetectCutsReq",
    "DownloadBundleReq",
    "DownloadReq",
    "ExtractLastFrameReq",
    "GalleryStarReq",
    "ImageGenReq",
    "IntegrityVerifyReq",
    "LatentUpscalerMixin",
    "LlmModelsReq",
    "LlmTestReq",
    "McpConfigReq",
    "McpFirewallReq",
    "MigratedModel",
    "NewbieSetupReq",
    "NotifyTestReq",
    "PolishPromptReq",
    "PostUpscalerMixin",
    "PreviewCmdReq",
    "PromptInpaintMixin",
    "PromptItemReq",
    "QuantizeReq",
    "QueuePauseReq",
    "QueueReorderReq",
    "RefModBuildReq",
    "ReframeAnalyzeReq",
    "ReframeFirstFrameReq",
    "ReframeFrame0Req",
    "ReframePolishReq",
    "ReframePrepareReq",
    "SaveRecipeReq",
    "SettingsReq",
    "StorageDedupReq",
    "StoryboardConcatReq",
    "SwapGenReq",
    "SwapWatchReq",
    "TaskClearReq",
    "TaskIdsReq",
    "UpdatePrepareReq",
    "UpdateRollbackReq",
    "UpdateSkipReq",
    "UpscaleReq",
    "VideoGenReq",
    "VideoSwapSharedMixin",
]
