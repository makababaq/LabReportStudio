"""LabReport Studio 的 Pydantic v2 数据契约。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, Optional

from pydantic import AliasChoices, BaseModel, Field, field_validator

DraftMode = Literal["standard", "template_slots", "guide_planned"]
ReportVerbosity = Literal["concise", "detailed"]
TemplateLayoutMode = Literal["fine_slots", "open_body", "mega_cell"]
TemplateSlotType = Literal["table_cell", "after_paragraph", "inline_blank", "latex_anchor"]
TemplateSlotRole = Literal["code", "result", "summary", "general", "cover_meta"]
TemplateSlotLocator = str | dict[str, int | str]
TemplateEngine = Literal["docx", "latex", "doc_native"]
TemplateExtension = Literal["", "doc", "docx", "pdf", "tex"]
ExportFormat = Literal["pdf", "docx", "tex", "doc"]

# ============================================================================
# 1. 通用响应与基础枚举模型
# ============================================================================

class ApiErrorResponse(BaseModel):
    code: str = Field(description="机器可读错误码，如 LATEX_COMPILE_ERROR / INVALID_TEMPLATE")
    message: str = Field(description="人类可读中文提示")
    detail: dict[str, Any] = Field(default_factory=dict)


class CoverMeta(BaseModel):
    student_name: str = ""
    student_id: str = ""
    course_name: str = ""
    class_name: str = ""
    major: str = ""
    instructor: str = ""
    experiment_date: str = ""


class GenerationOptions(BaseModel):
    """生成结构选项（Prompt Layer 2，优先级高于冲突 Skill）"""
    extract_image_data_to_table: bool = True
    auto_generate_tables: bool = False
    include_formulas: bool = True
    allow_subheadings: bool = False
    allow_ai_write_code: bool = False
    preferred_code_language: str = ""


# ============================================================================
# 2. 图片、表格与核心草稿模型（LabReportDraft）
# ============================================================================

class UploadedImageInfo(BaseModel):
    img_id: str = Field(examples=["img_1"])
    filename: str
    file_path: str
    preview_url: str
    width: int = 0
    height: int = 0
    note: str = ""


class ImageInputRef(BaseModel):
    img_id: str
    file_path: str
    note: str = ""
    assigned_slot_id: Optional[str] = None


class FigureRef(BaseModel):
    img_id: str = Field(description="对应已上传图片的唯一编号，如 img_1")
    caption: str = Field(description="8~25字学术图注，末尾不加句号")
    fig_num: int | None = Field(default=None, ge=1)


class StructuredTable(BaseModel):
    table_id: str = Field(examples=["tbl_1"])
    caption: str = Field(examples=["表 1 一阶 RC 低通滤波器实测数据"])
    source: Literal["image_extracted", "ai_generated"] = "image_extracted"
    headers: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)


class CodeAssetInput(BaseModel):
    code_id: str
    filename: str
    language: str
    raw_code: str
    insert_mode: Literal["verbatim", "excerpt"] = "verbatim"
    assigned_target_id: str | None = None
    note: str = ""


class UploadedCodeInfo(BaseModel):
    code_id: str
    filename: str
    language: str
    line_count: int
    raw_code: str


class CodeBlock(BaseModel):
    code_id: str
    title: str = ""
    language: str = "text"
    filename: str = ""
    code: str
    show_line_numbers: bool = False
    source_mode: Literal["verbatim", "excerpt", "ai_generated", "manual"] = "verbatim"


class SectionBlock(BaseModel):
    content: str = ""
    tables: list[StructuredTable] = Field(default_factory=list)
    code_blocks: list[CodeBlock] = Field(default_factory=list)


class ExperimentStep(BaseModel):
    step_id: str = Field(examples=["step_1"])
    step_title: str
    description: str
    figures: list[FigureRef] = Field(default_factory=list)
    tables: list[StructuredTable] = Field(default_factory=list)
    code_blocks: list[CodeBlock] = Field(default_factory=list)


class TemplateSlotIdentity(BaseModel):
    slot_id: str
    label: str
    slot_type: TemplateSlotType
    locator: TemplateSlotLocator
    accepts_images: bool
    allow_code: bool = True
    code_only_hint: bool = False
    parent_heading: str = ""
    slot_role: TemplateSlotRole = "general"
    cover_meta_key: str | None = None


class TemplateSlotSpec(TemplateSlotIdentity):
    width_mm: float = 0
    net_width_mm: float | None = None
    sample_style: dict[str, Any] = Field(default_factory=dict)
    required_fill: bool = False
    detected_label: str | None = None
    enabled: bool = True
    max_image_width_mm: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    slot_hint: str = Field(default="", max_length=500)


class GuideSelection(BaseModel):
    guide_id: str
    selected_pages: list[Annotated[int, Field(strict=True, ge=1)]] = Field(default_factory=list)


class GuidePage(BaseModel):
    page_num: int
    thumbnail_url: str
    text_excerpt: str = ""


class GuideUploadResponse(BaseModel):
    guide_id: str
    filename: str
    file_type: Literal["ppt", "pptx", "pdf", "jpg", "jpeg", "png"]
    page_count: int
    pages: list[GuidePage]
    warnings: list[str] = Field(default_factory=list)


class OutlineSection(BaseModel):
    section_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=240)
    level: Literal[1, 2] = 1
    requirement_summary: str = ""
    assigned_img_ids: list[str] = Field(default_factory=list)
    assigned_code_ids: list[str] = Field(default_factory=list)
    needs_table: bool = False
    target_slot_id: str | None = None


class PlannedSectionContent(BaseModel):
    section_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=240)
    level: Literal[1, 2] = 1
    content: str = ""
    figures: list[FigureRef] = Field(default_factory=list)
    tables: list[StructuredTable] = Field(default_factory=list)
    code_blocks: list[CodeBlock] = Field(default_factory=list)


class TemplateSlotContent(TemplateSlotIdentity):
    content: str = ""
    figures: list[FigureRef] = Field(default_factory=list)
    tables: list[StructuredTable] = Field(default_factory=list)
    code_blocks: list[CodeBlock] = Field(default_factory=list)
    sub_items: list[PlannedSectionContent] = Field(default_factory=list)


class LabReportDraft(BaseModel):
    """前后端与 DOCX / LaTeX 双引擎统一共用的核心草稿 JSON Schema"""
    draft_id: str
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    template_id: str = "builtin_docx_table"
    generation_options: GenerationOptions = Field(default_factory=GenerationOptions)
    cover_meta: CoverMeta = Field(default_factory=CoverMeta)
    title: str
    objective: SectionBlock = Field(default_factory=SectionBlock)
    principle: SectionBlock = Field(default_factory=SectionBlock)
    equipment: list[str] = Field(default_factory=list)
    steps: list[ExperimentStep] = Field(default_factory=list)
    data_analysis: SectionBlock = Field(default_factory=SectionBlock)
    conclusion_and_error: SectionBlock = Field(default_factory=SectionBlock)
    mode: DraftMode = "standard"
    slots: list[TemplateSlotContent] = Field(default_factory=list)
    planned_sections: list[PlannedSectionContent] = Field(default_factory=list)
    verbosity: ReportVerbosity = "concise"


class DraftSummaryItem(BaseModel):
    draft_id: str
    title: str
    template_name: str
    updated_at: str
    img_count: int = 0
    formats: list[str] = Field(default_factory=list)


# ============================================================================
# 3. 草稿生成、Prompt 预览与局部润色模型
# ============================================================================

class PromptLayerPreview(BaseModel):
    title: str
    badge: str
    content: str


class GenerateDraftRequest(BaseModel):
    title: str = Field(min_length=1)
    cover_meta: CoverMeta = Field(default_factory=CoverMeta)
    template_id: str = "builtin_docx_table"
    generation_options: GenerationOptions = Field(default_factory=GenerationOptions)
    skill_ids: list[str] = Field(default_factory=list)
    context_ids: list[str] = Field(default_factory=list)
    extra_notes: str = ""
    custom_instruction: str = ""
    images: list[ImageInputRef] = Field(default_factory=list)
    code_assets: list[CodeAssetInput] = Field(default_factory=list)
    mode: DraftMode | None = None
    guides: list[GuideSelection] = Field(default_factory=list)
    outline: list[OutlineSection] = Field(default_factory=list)
    verbosity: ReportVerbosity = "concise"
    dry_run: bool = Field(
        default=False,
        description="为 true 时仅执行 5 层 Prompt 组装与 Token 估算，不调用 VLM",
    )


class GenerateDraftResponse(BaseModel):
    dry_run: bool
    estimated_tokens: int = 0
    assembled_prompt_layers: list[PromptLayerPreview] = Field(default_factory=list)
    draft: Optional[LabReportDraft] = None


class PlanOutlineRequest(BaseModel):
    title: str = Field(min_length=1)
    template_id: str = "builtin_docx_table"
    generation_options: GenerationOptions = Field(default_factory=GenerationOptions)
    guides: list[GuideSelection] = Field(default_factory=list)
    images: list[ImageInputRef] = Field(default_factory=list)
    code_assets: list[CodeAssetInput] = Field(default_factory=list)
    extra_notes: str = ""
    custom_instruction: str = ""
    dry_run: bool = False


class PlanOutlineResponse(BaseModel):
    outline: list[OutlineSection] = Field(default_factory=list)
    dry_run: bool = False
    estimated_tokens: int = 0
    assembled_prompt_layers: list[PromptLayerPreview] = Field(default_factory=list)


class RefineSectionRequest(BaseModel):
    section_key: Literal["objective", "principle", "data_analysis", "conclusion_and_error", "planned_section"]
    original_text: str
    skill_ids: list[str] = Field(default_factory=list)
    generation_options: GenerationOptions = Field(default_factory=GenerationOptions)
    instruction: str = ""
    context_summary: str = ""


class RefineSectionResponse(BaseModel):
    section_key: str
    revised_text: str
    extracted_tables: list[StructuredTable] = Field(default_factory=list)


class RefineChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class RefineChatRequest(BaseModel):
    target_id: str
    target_label: str
    target_type: Literal["text", "code"] = "text"
    language: str | None = None
    scope: Literal["block", "selection"] = "block"
    original_text: str
    current_candidate_text: str
    surrounding_context: str | None = None
    draft_id: str | None = None
    guides: list[GuideSelection] = Field(default_factory=list)
    context_ids: list[str] = Field(default_factory=list)
    section_context: str | None = None
    messages: list[RefineChatMessage] = Field(min_length=1)
    skill_ids: list[str] = Field(default_factory=list)
    generation_options: GenerationOptions
    verbosity: ReportVerbosity = "concise"

    @field_validator("messages")
    @classmethod
    def validate_instruction(cls, messages: list[RefineChatMessage]) -> list[RefineChatMessage]:
        if messages[-1].role != "user" or not messages[-1].content.strip():
            raise ValueError("聊天记录必须以有效的用户指令结尾。")
        return messages


class RefineChatResponse(BaseModel):
    assistant_reply: str
    revised_text: str
    model_used: str
    estimated_tokens: int | None = None
    provider_used: str | None = None


# ============================================================================
# 4. 上下文、写作 Skills、模版与课程预设模型
# ============================================================================

class ContextDocInfo(BaseModel):
    context_id: str
    filename: str
    char_count: int
    estimated_tokens: int
    extract_mode: Literal["full", "summary"] = "full"
    preview_text: str = ""


class SkillItem(BaseModel):
    id: str
    name: str
    category: Literal["tone", "fidelity", "formatting", "domain"]
    stage: list[Literal["generate", "refine"]] = Field(default_factory=lambda: ["generate", "refine"])
    default_enabled: bool = False
    priority: int = 50
    description: str = ""
    readonly: bool = False
    principles: list[str] = Field(default_factory=list)
    prohibitions: list[str] = Field(default_factory=list)
    example_bad: str = ""
    example_good: str = ""
    raw_markdown: str = ""


class SkillUpsertRequest(BaseModel):
    id: Optional[str] = None
    name: str
    category: Literal["tone", "fidelity", "formatting", "domain"] = "formatting"
    stage: list[Literal["generate", "refine"]] = Field(default_factory=lambda: ["generate", "refine"])
    default_enabled: bool = False
    priority: int = 60
    description: str = ""
    principles: list[str] = Field(default_factory=list)
    prohibitions: list[str] = Field(default_factory=list)
    example_bad: str = ""
    example_good: str = ""
    raw_markdown: Optional[str] = None


class TemplateItem(BaseModel):
    id: str
    name: str
    engine: TemplateEngine
    layout_type: Literal["table", "paper"] = "table"
    readonly: bool = True
    desc: str = ""
    preview_url: str = ""
    thumbnail_url: str = ""
    synced_mtime: float = 0
    slots: list[str] = Field(default_factory=list)
    mode: DraftMode = "standard"
    original_ext: TemplateExtension = ""
    slots_schema: list[TemplateSlotSpec] = Field(default_factory=list)
    layout_mode: TemplateLayoutMode = "fine_slots"
    body_anchor: dict[str, Any] | None = None
    layout_mode_manual: bool = False


class DetectedTemplateSlot(BaseModel):
    slot_key: str = Field(examples=["T0_R1_C2"])
    location_desc: str = Field(examples=["封面表 第2行第2列（实验名称右侧）"])
    sample_text: str = ""
    mapped_field: str = Field(
        description="映射目标字段，如 title / objective / principle / steps / data_analysis / conclusion_and_error / ignore",
    )


class TemplateImportResponse(BaseModel):
    temp_id: str
    filename: str
    engine: TemplateEngine
    layout_type: Literal["table", "paper"]
    parse_strategy: Literal["docx_skeleton", "pdf_to_docx", "pdf_vlm_recreate", "latex_j2_convert", "doc_native_scan"]
    detected_slots: list[DetectedTemplateSlot] = Field(default_factory=list)
    preview_image_url: str = ""
    warnings: list[str] = Field(default_factory=list)
    mode: DraftMode = "standard"
    original_ext: TemplateExtension = ""
    slots_schema: list[TemplateSlotSpec] = Field(default_factory=list)
    layout_mode: TemplateLayoutMode = "fine_slots"
    body_anchor: dict[str, Any] | None = None


class SlotMappingUpdate(BaseModel):
    slot_key: str
    mapped_field: str


class TemplateConfirmRequest(BaseModel):
    temp_id: str
    name: str
    layout_type: Literal["table", "paper"] = "table"
    slot_mappings: list[SlotMappingUpdate] = Field(default_factory=list)


class TemplateExternalOpenRequest(BaseModel):
    action: Literal["open_file", "reveal_in_folder"] = "open_file"


class TemplateExternalOpenResponse(BaseModel):
    synced_mtime: float


class TemplateStatusResponse(BaseModel):
    has_external_changes: bool
    disk_mtime: float
    synced_mtime: float
    preview_url: str


class TemplateSlotRule(BaseModel):
    slot_id: str
    label: str = Field(default="", max_length=120)
    enabled: bool = True
    accepts_images: bool = False
    allow_code: bool = True
    code_only_hint: bool = False
    max_image_width_mm: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    slot_hint: str = Field(default="", max_length=500)


class TemplateSlotChanges(BaseModel):
    slots_schema: list[TemplateSlotRule]


class TemplateLayoutUpdate(BaseModel):
    layout_mode: TemplateLayoutMode


class TemplateDuplicateRequest(BaseModel):
    name: str | None = Field(default=None, max_length=120)


class TemplateDiffSummary(BaseModel):
    added: int
    kept: int
    removed: int


class TemplateReloadResponse(BaseModel):
    template: TemplateItem
    diff_summary: TemplateDiffSummary


class TemplatePlaceholder(BaseModel):
    label: str
    snippet: str
    description: str = ""


class TemplateSourceResponse(BaseModel):
    source: str
    readonly: bool
    placeholders: list[TemplatePlaceholder]


class TemplateSourceUpdate(BaseModel):
    source: str = Field(min_length=1, max_length=32 * 1024 * 1024)


class CoursePreset(BaseModel):
    preset_id: str
    name: str
    template_id: str
    generation_options: GenerationOptions = Field(default_factory=GenerationOptions)
    skill_ids: list[str] = Field(default_factory=list)
    context_ids: list[str] = Field(default_factory=list)
    cover_meta: CoverMeta = Field(default_factory=CoverMeta)


# ============================================================================
# 5. 文档导出、LaTeX 报错自愈与系统设置模型
# ============================================================================

class ExportRequest(BaseModel):
    draft_id: str
    draft: LabReportDraft
    template_id: str
    formats: list[ExportFormat] = Field(default_factory=lambda: ["pdf", "docx"])


class ExportFileItem(BaseModel):
    format: ExportFormat
    filename: str
    path: str
    size_bytes: int
    download_url: str


class CodeSnippetLine(BaseModel):
    line: int
    text: str
    highlight: bool = False


class LatexErrorDetail(BaseModel):
    error_line: int
    error_summary: str
    code_snippet: list[CodeSnippetLine] = Field(default_factory=list)
    log_tail: str
    broken_tex: str


class TemplateCompileResponse(BaseModel):
    status: Literal["success", "error"]
    preview_url: str = ""
    compile_time_ms: int
    latex_error: LatexErrorDetail | None = None


class ExportResponse(BaseModel):
    status: Literal["success", "error"]
    files: list[ExportFileItem] = Field(default_factory=list)
    latex_error: Optional[LatexErrorDetail] = None


class FixLatexRequest(BaseModel):
    draft_id: str
    broken_tex: str
    error_log: str
    attempt: int = Field(default=1, ge=1, le=3)


class FixLatexResponse(BaseModel):
    fixed_tex: str
    diff_summary: str
    export_result: ExportResponse


class AppSettings(BaseModel):
    base_url: str = Field("https://api.openai.com/v1", validation_alias=AliasChoices("base_url", "api_base"))
    api_key: str = ""
    vision_model: str = "gpt-4o"
    refine_model: str = "gpt-4o-mini"
    default_cover_meta: CoverMeta = Field(default_factory=CoverMeta)
    custom_output_dir: str = ""


class ProviderConfig(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
    name: str
    preset: bool = True
    base_url: str
    api_key: str = ""
    models: list[str] = Field(default_factory=list)
    supports_vision_models: list[str] = Field(default_factory=list)
    enabled: bool = True
    requires_api_key: bool = True


class ModelRouteTarget(BaseModel):
    provider_id: str = ""
    model: str = ""


class ModelRoutingConfig(BaseModel):
    vision: ModelRouteTarget = Field(default_factory=lambda: ModelRouteTarget(provider_id="openai", model="gpt-4o"))
    text: ModelRouteTarget = Field(default_factory=lambda: ModelRouteTarget(provider_id="openai", model="gpt-4o-mini"))
    code: ModelRouteTarget | None = None

    @field_validator("vision", "text", mode="before")
    @classmethod
    def normalize_unconfigured_route(cls, value: Any) -> Any:
        return {} if value is None else value


def default_provider_presets() -> list[ProviderConfig]:
    return [
        ProviderConfig(
            id="deepseek", name="DeepSeek", base_url="https://api.deepseek.com",
            models=["deepseek-flash", "deepseek-v4-pro"], supports_vision_models=["deepseek-flash"],
        ),
        ProviderConfig(
            id="dashscope", name="阿里云百炼 / 通义千问", base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            models=["qwen-vl-max", "qwen-vl-plus", "qwen-plus"],
            supports_vision_models=["qwen-vl-*"],
        ),
        ProviderConfig(
            id="zhipu", name="智谱 BigModel", base_url="https://open.bigmodel.cn/api/paas/v4",
            models=["glm-4v-plus", "glm-4-plus", "glm-4-flash"], supports_vision_models=["glm-4v-plus"],
        ),
        ProviderConfig(
            id="siliconflow", name="硅基流动", base_url="https://api.siliconflow.cn/v1",
            models=["Qwen/Qwen2.5-VL-72B-Instruct", "deepseek-ai/DeepSeek-V3", "deepseek-ai/DeepSeek-R1"],
            supports_vision_models=["Qwen/Qwen2.5-VL-72B-Instruct"],
        ),
        ProviderConfig(
            id="openai", name="OpenAI", base_url="https://api.openai.com/v1",
            models=["gpt-4o", "gpt-4o-mini"], supports_vision_models=["gpt-4o", "gpt-4o-mini"],
        ),
        ProviderConfig(
            id="gemini", name="Google Gemini", base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            models=["gemini-2.5-flash", "gemini-2.5-pro"], supports_vision_models=["gemini-2.5-flash", "gemini-2.5-pro"],
        ),
        ProviderConfig(
            id="openrouter", name="OpenRouter", base_url="https://openrouter.ai/api/v1",
            models=["openai/gpt-4o", "deepseek/deepseek-chat"], supports_vision_models=["openai/gpt-4o"],
        ),
        ProviderConfig(
            id="ollama", name="Ollama", base_url="http://127.0.0.1:11434/v1", requires_api_key=False,
            models=["qwen2.5vl:7b", "qwen2.5:14b"], supports_vision_models=["qwen2.5vl:7b"],
        ),
        ProviderConfig(id="custom", name="自定义 OpenAI 兼容服务", base_url=""),
    ]


class AppConfig(AppSettings):
    providers: list[ProviderConfig] = Field(default_factory=default_provider_presets)
    routing: ModelRoutingConfig = Field(default_factory=ModelRoutingConfig)

    @field_validator("providers")
    @classmethod
    def unique_provider_ids(cls, providers: list[ProviderConfig]) -> list[ProviderConfig]:
        if len({provider.id for provider in providers}) != len(providers):
            raise ValueError("提供商 ID 必须唯一。")
        return providers


class EnvToolStatus(BaseModel):
    ok: bool
    detail: str
    install_hint: str = ""


class EnvCheckResponse(BaseModel):
    word: EnvToolStatus
    xelatex: EnvToolStatus
    pandoc: EnvToolStatus
    doc_converter: EnvToolStatus = Field(default_factory=lambda: EnvToolStatus(ok=False, detail="未检测到 DOC 转换引擎。"))
    doc_native_com: EnvToolStatus = Field(default_factory=lambda: EnvToolStatus(ok=False, detail="未检测到本地 Word/WPS COM。"))
    libreoffice_fallback: EnvToolStatus = Field(default_factory=lambda: EnvToolStatus(ok=False, detail="未检测到 LibreOffice。"))


class SystemOpenRequest(BaseModel):
    path: str
    action: Literal["open_file", "reveal_in_folder"] = "open_file"
