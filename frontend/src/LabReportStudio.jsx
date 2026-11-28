import React, { useState, useEffect, useRef, useMemo, useCallback } from 'react';
import { version as appVersion } from '../package.json';
import TemplateWorkbench from './TemplateWorkbench.jsx';
import LocalStorageSettings from './LocalStorageSettings.jsx';
import ProviderSettings from './ProviderSettings.jsx';
import { createMockProviderConfig, createProviderConfig, legacyRefineProvider, mockProviderRoute } from './provider-settings.js';
import { clearMockStorage, createMockStorage, formatStorageBytes, setMockOutputDir, writeClipboardText } from './storage-settings.js';
import { GuideMaterials, GuidePagePicker, OutlineEditor, SectionLevelSelect } from './GuideWorkspace.jsx';
import { guideSelectionPayload, moveItem, outlineSlotPolicy, plannableTemplateSlots, previewMockOutline, retainedOutline } from './guide-workspace.js';
import { FigureBoard, useFigureDrag } from './FigureBoard.jsx';
import { RefinableParagraph, RefineUndoButton } from './RefinableParagraph.jsx';
import RefineChatDrawer from './RefineChatDrawer.jsx';
import { CodeBlocks, CodeMaterials } from './CodeWorkspace.jsx';
import {
  attachMockCodeAssets, authoredCodeLanguage, codeAssetPayload, codeFieldId, decodeSource, editorRefineRange,
  getCodeBlockTitle, newAuthoredCodeBlock, newCodeAsset, normalizedEditorText, restoreDraftCodeAssets, sourceAccept, sourceLanguage,
} from './code-workspace.js';
import {
  beginRefineTurn, buildSectionContext, codeCollectionPath, createRefineSession, editRefineCandidate, finishRefineTurn, getRefineCandidate, makeRefineChatRequest,
  mockRefineChat, populateMockSummarySlots, prepareRefineReplacement, refineSelection, refineTargetPath, selectRefineVersion,
} from './refine-chat.js';
import {
  changeFigureCaption, getFigureContainers, getFigureNumbers, getPendingFigureReferences,
  moveDraftFigure, renumberDraftFigures, reorderFigureIds, slotItemContainerId, syncFigureReferences,
} from './figure-board.js';
import {
  FileText,
  Layers,
  Sparkles,
  History,
  Settings,
  ChevronLeft,
  ChevronRight,
  ChevronDown,
  ChevronUp,
  Plus,
  Trash2,
  Upload,
  Image as ImageIcon,
  Eye,
  AlertTriangle,
  CheckCircle2,
  Check,
  X,
  ZoomIn,
  ZoomOut,
  RotateCcw,
  ArrowUp,
  ArrowDown,
  ArrowRight,
  ArrowLeft,
  FolderOpen,
  ExternalLink,
  Download,
  Copy,
  Wrench,
  Terminal,
  Sliders,
  BookOpen,
  Table as TableIcon,
  Save,
  Zap,
  RefreshCw,
  BookmarkPlus,
  Info,
  Lock,
  FileCode,
  ClipboardPaste,
  Server,
} from 'lucide-react';

// ============================================================================
// 0. 统一后端 API 客户端
// ============================================================================

function createApiClient(baseUrl) {
  const resolveUrl = (path) => new URL(path, `${baseUrl || window.location.origin}/`).href;
  const templatePath = (id, action = '') => `/api/templates/${encodeURIComponent(id)}${action ? `/${action}` : ''}`;
  const request = async (path, options = {}) => {
    const headers = typeof options.body === 'string' ? { 'Content-Type': 'application/json' } : undefined;
    const res = await fetch(resolveUrl(path), { headers, ...options });
    if (!res.ok) {
      const body = await res.json().catch(() => null);
      const detail = typeof body?.detail === 'string' ? body.detail : null;
      throw Object.assign(new Error(body?.message || detail || `HTTP ${res.status}`), { detail: body?.detail ?? null });
    }
    return res;
  };

  const requestJson = async (path, options) => {
    const res = await request(path, options);
    return res.status === 204 ? null : res.json();
  };

  return {
    resolveAssetUrl: resolveUrl,
    uploadImages: async (fileList) => {
      const form = new FormData();
      Array.from(fileList).forEach((f) => form.append('files', f));
      const uploaded = await requestJson('/api/upload/image', { method: 'POST', body: form });
      return uploaded.map((image) => ({ ...image, preview_url: resolveUrl(image.preview_url) }));
    },
    uploadCode: (files) => {
      const form = new FormData();
      files.forEach((file) => form.append('files', file));
      return requestJson('/api/upload/code', { method: 'POST', body: form });
    },
    uploadGuide: (file) => {
      const form = new FormData();
      form.append('file', file);
      return requestJson('/api/guides/upload', { method: 'POST', body: form });
    },
    planOutline: (payload) => requestJson('/api/draft/plan-outline', { method: 'POST', body: JSON.stringify(payload) }),
    previewPrompt: (payload) =>
      requestJson('/api/draft/generate', {
        method: 'POST',
        body: JSON.stringify({ ...payload, dry_run: true }),
      }),
    generateDraft: (payload) =>
      requestJson('/api/draft/generate', {
        method: 'POST',
        body: JSON.stringify({ ...payload, dry_run: false }),
      }),
    refineSection: (payload) =>
      requestJson('/api/draft/refine', { method: 'POST', body: JSON.stringify(payload) }),
    refineChat: (payload) =>
      requestJson('/api/draft/refine/chat', { method: 'POST', body: JSON.stringify(payload) }),
    listDrafts: () => requestJson('/api/drafts'),
    getDraft: (draftId) => requestJson(`/api/drafts/${encodeURIComponent(draftId)}`),
    saveDraft: (draft) =>
      requestJson(`/api/drafts/${encodeURIComponent(draft.draft_id)}`, {
        method: 'PUT',
        body: JSON.stringify(draft),
      }),
    deleteDraft: (id) => requestJson(`/api/drafts/${encodeURIComponent(id)}`, { method: 'DELETE' }),
    loadDraftImages: async (draft) => {
      const groups = draftImageGroups(draft);
      const figures = (groups || []).flatMap((group) => (group.figures || []).map((figure) => ({
        ...figure, assigned_slot_id: draft.mode === 'template_slots' ? group.slot_id : null,
      })));
      const unique = new Map(figures.map((figure) => [figure.img_id, figure]));
      const images = await Promise.all(Array.from(unique.values(), async (fig) => {
        const id = encodeURIComponent(fig.img_id);
        const folder = '/static/drafts/uploads/';
        for (const ext of ['jpg', 'png', 'webp', 'gif', 'bmp', 'tiff']) {
          const name = `${id}.${ext}`;
          const preview = resolveUrl(`${folder}${ext === 'tiff' ? `${id}_preview.png` : name}`);
          const exists = await fetch(preview, { method: 'HEAD' }).then((res) => res.ok).catch(() => false);
          if (exists) return {
            img_id: fig.img_id, filename: name, file_path: `data/drafts/uploads/${name}`,
            note: fig.caption, preview_url: preview, assigned_slot_id: fig.assigned_slot_id,
          };
        }
        return null;
      }));
      return images.filter(Boolean);
    },
    parseContext: (file, extractMode = 'full') => {
      const form = new FormData();
      form.append('file', file);
      form.append('extract_mode', extractMode);
      return requestJson('/api/context/parse', { method: 'POST', body: form });
    },
    listSkills: () => requestJson('/api/skills'),
    createSkill: (payload) =>
      requestJson('/api/skills', { method: 'POST', body: JSON.stringify(payload) }),
    updateSkill: (id, payload) =>
      requestJson(`/api/skills/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify(payload) }),
    deleteSkill: (id) => requestJson(`/api/skills/${encodeURIComponent(id)}`, { method: 'DELETE' }),
    listTemplates: () => requestJson('/api/templates'),
    importTemplate: (file, name) => {
      const form = new FormData();
      form.append('file', file);
      form.append('name', name);
      return requestJson('/api/templates/import', { method: 'POST', body: form });
    },
    confirmTemplate: (payload) =>
      requestJson('/api/templates/confirm', { method: 'POST', body: JSON.stringify(payload) }),
    openExternalTemplate: (id, action) =>
      requestJson(templatePath(id, 'open-external'), { method: 'POST', body: JSON.stringify({ action }) }),
    templateStatus: (id, signal) => requestJson(templatePath(id, 'status'), { cache: 'no-store', signal }),
    reloadTemplate: (id) => requestJson(templatePath(id, 'reload'), { method: 'POST' }),
    saveTemplateSlots: (id, slots) =>
      requestJson(templatePath(id, 'slots'), { method: 'PUT', body: JSON.stringify({ slots_schema: slots }) }),
    saveTemplateLayout: (id, layoutMode) =>
      requestJson(templatePath(id, 'layout'), { method: 'PUT', body: JSON.stringify({ layout_mode: layoutMode }) }),
    duplicateTemplate: (id, name) =>
      requestJson(templatePath(id, 'duplicate'), { method: 'POST', body: JSON.stringify({ name }) }),
    deleteTemplate: (id) => requestJson(templatePath(id), { method: 'DELETE' }),
    readTemplateSource: (id, signal) => requestJson(templatePath(id, 'source'), { cache: 'no-store', signal }),
    saveTemplateSource: (id, source) =>
      requestJson(templatePath(id, 'source'), { method: 'PUT', body: JSON.stringify({ source }) }),
    listPresets: () => requestJson('/api/presets'),
    savePreset: (payload) =>
      requestJson('/api/presets', { method: 'POST', body: JSON.stringify(payload) }),
    deletePreset: (id) => requestJson(`/api/presets/${encodeURIComponent(id)}`, { method: 'DELETE' }),
    exportReport: (payload) =>
      requestJson('/api/export', { method: 'POST', body: JSON.stringify(payload) }),
    fixLatex: (payload) =>
      requestJson('/api/export/fix-latex', { method: 'POST', body: JSON.stringify(payload) }),
    getSettings: () => requestJson('/api/config', { cache: 'no-store' }),
    saveSettings: (payload) =>
      requestJson('/api/config', { method: 'PUT', body: JSON.stringify(payload) }),
    testProvider: (payload) =>
      requestJson('/api/settings/providers/test', { method: 'POST', body: JSON.stringify(payload) }),
    pullProviderModels: (payload) =>
      requestJson('/api/settings/providers/models', { method: 'POST', body: JSON.stringify(payload) }),
    getStoragePaths: (signal) => requestJson('/api/settings/paths', { cache: 'no-store', signal }),
    openStoragePath: (key) => requestJson('/api/settings/paths/open', { method: 'POST', body: JSON.stringify({ key }) }),
    clearStorageCache: (targets) => requestJson('/api/settings/paths/clear-cache', { method: 'POST', body: JSON.stringify({ targets }) }),
    checkEnv: () => requestJson('/api/env/check'),
    openSystemPath: (path, action = 'open_file') =>
      requestJson('/api/system/open', { method: 'POST', body: JSON.stringify({ path, action }) }),
    getExportFile: (url, options) => request(url, { cache: 'no-store', ...options }),
  };
}

// ============================================================================
// 1. 内置高清 SVG 矢量实验图（离线预览零外链依赖）
// ============================================================================

const svgToDataUrl = (svg) => `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg.trim())}`;

const SVG_RC_BREADBOARD = svgToDataUrl(`
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 420" width="640" height="420">
  <rect width="640" height="420" fill="#f1f5f9"/>
  <rect x="30" y="30" width="580" height="360" rx="16" fill="#ffffff" stroke="#cbd5e1" stroke-width="2"/>
  <text x="54" y="64" font-family="sans-serif" font-size="16" font-weight="bold" fill="#0f172a">一阶 RC 低通滤波器面包板实物接线图</text>
  <text x="480" y="64" font-family="monospace" font-size="13" fill="#64748b">R=1.0kΩ  C=0.10μF</text>
  <rect x="70" y="95" width="500" height="230" rx="10" fill="#f8fafc" stroke="#94a3b8" stroke-width="2"/>
  <line x1="85" y1="120" x2="555" y2="120" stroke="#ef4444" stroke-width="2" stroke-dasharray="6,4"/>
  <line x1="85" y1="300" x2="555" y2="300" stroke="#2563eb" stroke-width="2" stroke-dasharray="6,4"/>
  <rect x="85" y="202" width="470" height="16" rx="4" fill="#e2e8f0"/>
  <path d="M 90 155 L 180 155" stroke="#eab308" stroke-width="5" stroke-linecap="round"/>
  <rect x="44" y="138" width="66" height="32" rx="6" fill="#fef9c3" stroke="#ca8a04" stroke-width="1.5"/>
  <text x="53" y="159" font-family="monospace" font-size="13" font-weight="bold" fill="#854d0e">CH1 IN</text>
  <line x1="180" y1="155" x2="218" y2="155" stroke="#64748b" stroke-width="4"/>
  <rect x="218" y="141" width="94" height="28" rx="8" fill="#fde68a" stroke="#b45309" stroke-width="2"/>
  <rect x="234" y="141" width="8" height="28" fill="#78350f"/>
  <rect x="252" y="141" width="8" height="28" fill="#0f172a"/>
  <rect x="270" y="141" width="8" height="28" fill="#dc2626"/>
  <rect x="294" y="141" width="6" height="28" fill="#d97706"/>
  <line x1="312" y1="155" x2="360" y2="155" stroke="#64748b" stroke-width="4"/>
  <text x="235" y="134" font-family="monospace" font-size="12" font-weight="bold" fill="#0f172a">R1 = 1.0kΩ</text>
  <line x1="360" y1="155" x2="360" y2="195" stroke="#64748b" stroke-width="4"/>
  <rect x="336" y="195" width="48" height="52" rx="10" fill="#2563eb" stroke="#1e40af" stroke-width="2"/>
  <text x="342" y="226" font-family="monospace" font-size="11" font-weight="bold" fill="#ffffff">0.1μF</text>
  <line x1="360" y1="247" x2="360" y2="300" stroke="#1e293b" stroke-width="4"/>
  <circle cx="360" cy="155" r="5.5" fill="#0f172a"/>
  <path d="M 360 155 L 510 155" stroke="#06b6d4" stroke-width="5" stroke-linecap="round"/>
  <rect x="505" y="138" width="76" height="32" rx="6" fill="#cffafe" stroke="#0891b2" stroke-width="1.5"/>
  <text x="513" y="159" font-family="monospace" font-size="13" font-weight="bold" fill="#155e75">CH2 OUT</text>
  <path d="M 120 300 L 510 300" stroke="#0f172a" stroke-width="4"/>
  <rect x="485" y="284" width="66" height="30" rx="6" fill="#e2e8f0" stroke="#475569" stroke-width="1.5"/>
  <text x="503" y="304" font-family="monospace" font-size="13" font-weight="bold" fill="#0f172a">GND</text>
  <text x="70" y="362" font-family="sans-serif" font-size="12" fill="#475569">注：信号源 5.00 Vpp 正弦波接入 CH1 节点，示波器 CH2 并联于电容 C1 两端</text>
</svg>
`);

const SVG_OSCILLOSCOPE = svgToDataUrl(`
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 420" width="640" height="420">
  <rect width="640" height="420" fill="#0f172a"/>
  <rect x="18" y="18" width="604" height="384" rx="12" fill="#111827" stroke="#334155" stroke-width="2"/>
  <rect x="28" y="28" width="584" height="32" rx="4" fill="#1e293b"/>
  <rect x="38" y="35" width="56" height="18" rx="3" fill="#16a34a"/>
  <text x="48" y="48" font-family="monospace" font-size="11" font-weight="bold" fill="#ffffff">TRIG'D</text>
  <text x="112" y="48" font-family="monospace" font-size="12" fill="#e2e8f0">M 25.0μs/div</text>
  <text x="242" y="48" font-family="monospace" font-size="12" fill="#facc15">CH1: 2.00V/div</text>
  <text x="385" y="48" font-family="monospace" font-size="12" fill="#22d3ee">CH2: 500mV/div</text>
  <text x="525" y="48" font-family="monospace" font-size="12" fill="#94a3b8">f=10.0kHz</text>
  <rect x="34" y="70" width="572" height="256" fill="#020617" stroke="#334155" stroke-width="1.5"/>
  <g stroke="#1e293b" stroke-width="1">
    <line x1="148" y1="70" x2="148" y2="326"/><line x1="262" y1="70" x2="262" y2="326"/>
    <line x1="320" y1="70" x2="320" y2="326" stroke="#475569" stroke-dasharray="4,3"/>
    <line x1="434" y1="70" x2="434" y2="326"/><line x1="548" y1="70" x2="548" y2="326"/>
    <line x1="34" y1="155" x2="606" y2="155"/><line x1="34" y1="198" x2="606" y2="198" stroke="#475569" stroke-dasharray="4,3"/>
    <line x1="34" y1="241" x2="606" y2="241"/>
  </g>
  <path d="M 34 198 C 68 90, 102 90, 136 198 C 170 306, 204 306, 238 198 C 272 90, 306 90, 340 198 C 374 306, 408 306, 442 198 C 476 90, 510 90, 544 198 C 568 274, 588 292, 606 270"
        fill="none" stroke="#facc15" stroke-width="3.2"/>
  <path d="M 34 228 C 64 234, 94 176, 136 168 C 178 160, 208 228, 240 228 C 274 228, 304 168, 340 168 C 376 168, 406 228, 442 228 C 476 228, 508 168, 544 168 C 574 168, 592 195, 606 210"
        fill="none" stroke="#22d3ee" stroke-width="3.2"/>
  <rect x="34" y="336" width="134" height="54" rx="6" fill="#1e293b" stroke="#facc15" stroke-width="1"/>
  <text x="44" y="356" font-family="monospace" font-size="11" fill="#facc15">CH1 Vpp</text>
  <text x="44" y="378" font-family="monospace" font-size="17" font-weight="bold" fill="#ffffff">5.00 V</text>
  <rect x="180" y="336" width="134" height="54" rx="6" fill="#1e293b" stroke="#22d3ee" stroke-width="1"/>
  <text x="190" y="356" font-family="monospace" font-size="11" fill="#22d3ee">CH2 Vpp (10kHz)</text>
  <text x="190" y="378" font-family="monospace" font-size="17" font-weight="bold" fill="#ffffff">0.78 V</text>
  <rect x="326" y="336" width="134" height="54" rx="6" fill="#1e293b" stroke="#f59e0b" stroke-width="1"/>
  <text x="336" y="356" font-family="monospace" font-size="11" fill="#fbbf24">fc处反光读数</text>
  <text x="336" y="378" font-family="monospace" font-size="16" font-weight="bold" fill="#fde68a">3.52 V (?)</text>
  <rect x="472" y="336" width="134" height="54" rx="6" fill="#1e293b" stroke="#475569" stroke-width="1"/>
  <text x="482" y="356" font-family="monospace" font-size="11" fill="#94a3b8">Freq / Gain</text>
  <text x="482" y="378" font-family="monospace" font-size="15" font-weight="bold" fill="#e2e8f0">-16.1 dB</text>
</svg>
`);

const SVG_HANDWRITTEN_DATA = svgToDataUrl(`
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 420" width="640" height="420">
  <rect width="640" height="420" fill="#fefce8"/>
  <line x1="58" y1="20" x2="58" y2="400" stroke="#fca5a5" stroke-width="1.5"/>
  <text x="76" y="54" font-family="sans-serif" font-size="18" font-weight="bold" fill="#1e293b">实验三：RC 低通滤波器原始手写记录表</text>
  <rect x="76" y="84" width="510" height="248" fill="#ffffff" stroke="#334155" stroke-width="2"/>
  <line x1="76" y1="126" x2="586" y2="126" stroke="#334155" stroke-width="2"/>
  <line x1="76" y1="168" x2="586" y2="168" stroke="#64748b" stroke-width="1.2"/>
  <line x1="76" y1="210" x2="586" y2="210" stroke="#64748b" stroke-width="1.2"/>
  <line x1="76" y1="252" x2="586" y2="252" stroke="#64748b" stroke-width="1.2"/>
  <line x1="76" y1="294" x2="586" y2="294" stroke="#64748b" stroke-width="1.2"/>
  <line x1="204" y1="84" x2="204" y2="332" stroke="#475569" stroke-width="1.5"/>
  <line x1="332" y1="84" x2="332" y2="332" stroke="#475569" stroke-width="1.5"/>
  <line x1="460" y1="84" x2="460" y2="332" stroke="#475569" stroke-width="1.5"/>
  <g font-family="sans-serif" font-size="13" font-weight="bold" fill="#0f172a">
    <text x="95" y="110">频率 f (kHz)</text><text x="225" y="110">输入 U_in (V)</text>
    <text x="348" y="110">输出 U_out (V)</text><text x="486" y="110">相位 Δφ (°)</text>
  </g>
  <g font-family="monospace" font-size="15" fill="#1d4ed8">
    <text x="116" y="153">0.50</text><text x="245" y="153">5.00</text><text x="372" y="153">4.76</text><text x="498" y="153">-17.5</text>
    <text x="116" y="195">1.00</text><text x="245" y="195">5.00</text><text x="372" y="195">4.24</text><text x="498" y="195">-32.2</text>
    <text x="116" y="237" fill="#b45309" font-weight="bold">1.54 (fc)</text><text x="245" y="237">5.00</text>
    <rect x="355" y="216" width="84" height="28" rx="4" fill="#fef3c7" stroke="#d97706" stroke-dasharray="3,2"/>
    <text x="364" y="237" fill="#b45309" font-weight="bold">3.52(?)</text><text x="498" y="237">-44.8</text>
    <text x="116" y="279">5.00</text><text x="245" y="279">5.00</text><text x="372" y="279">1.51</text><text x="498" y="279">-72.4</text>
    <text x="116" y="320">10.0</text><text x="245" y="320">5.00</text><text x="372" y="320">0.78</text><text x="498" y="320">-81.0</text>
  </g>
</svg>
`);

const SVG_BODE_PLOT = svgToDataUrl(`
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 420" width="640" height="420">
  <rect width="640" height="420" fill="#ffffff"/>
  <rect x="16" y="16" width="608" height="388" rx="12" fill="#f8fafc" stroke="#e2e8f0" stroke-width="2"/>
  <text x="48" y="54" font-family="sans-serif" font-size="16" font-weight="bold" fill="#0f172a">一阶 RC 低通滤波器波特图（理论曲线 vs 实测点）</text>
  <rect x="76" y="76" width="510" height="270" fill="#ffffff" stroke="#94a3b8" stroke-width="1.5"/>
  <line x1="76" y1="108" x2="280" y2="108" stroke="#dc2626" stroke-width="1.5" stroke-dasharray="5,4"/>
  <line x1="280" y1="108" x2="280" y2="346" stroke="#dc2626" stroke-width="1.5" stroke-dasharray="5,4"/>
  <text x="288" y="104" font-family="monospace" font-size="12" font-weight="bold" fill="#dc2626">-3 dB (fc ≈ 1.59 kHz)</text>
  <path d="M 76 78 C 145 79, 210 86, 280 108 C 350 132, 420 198, 484 250 L 586 322" fill="none" stroke="#2563eb" stroke-width="3"/>
  <g fill="#f59e0b" stroke="#92400e" stroke-width="1.5">
    <circle cx="178" cy="83" r="5"/><circle cx="274" cy="110" r="5.5"/><circle cx="382" cy="188" r="5"/><circle cx="484" cy="252" r="5"/>
  </g>
</svg>
`);

const createMockScreenshotSvg = (index) =>
  svgToDataUrl(`
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 420" width="640" height="420">
  <rect width="640" height="420" fill="#0f172a"/>
  <rect x="24" y="24" width="592" height="372" rx="10" fill="#1e293b" stroke="#475569" stroke-width="2"/>
  <text x="52" y="56" font-family="monospace" font-size="13" fill="#94a3b8">MATLAB / Python 仿真终端截图 #${index}</text>
  <rect x="44" y="76" width="552" height="296" rx="6" fill="#020617"/>
  <text x="64" y="120" font-family="monospace" font-size="14" fill="#38bdf8">&gt;&gt; fc_theory = 1 / (2 * pi * 1000 * 0.1e-6)</text>
  <text x="64" y="152" font-family="monospace" font-size="14" fill="#4ade80">fc_theory = 1591.55 Hz (1.59 kHz)</text>
  <text x="64" y="192" font-family="monospace" font-size="14" fill="#facc15">rel_err = 3.24 %</text>
</svg>
`);

// ============================================================================
// 2. 初始数据：模版、5 套内置 Skill、课程预设、初始草稿
// ============================================================================

const MOCK_TEMPLATE_SLOTS = [
  { slot_id: 'cover_name', label: '姓名', slot_type: 'inline_blank', locator: 'cover/name', accepts_images: false, required_fill: true, slot_role: 'cover_meta', cover_meta_key: 'student_name' },
  { slot_id: 'program', label: '实验一 > 二、实验内容（程序）', slot_type: 'after_paragraph', locator: 'program/body', accepts_images: false, slot_role: 'code' },
  { slot_id: 'waveform', label: '实验一 > 三、实验结果', slot_type: 'table_cell', locator: 'measurements/waveform', accepts_images: true, slot_role: 'result' },
  { slot_id: 'summary', label: '实验一 > 四、实验小结', slot_type: 'after_paragraph', locator: 'summary/body', accepts_images: false, slot_role: 'summary' },
];

const DOC_FALLBACK_WARNING = '未检测到本地 Word/WPS，当前已降级为 LibreOffice 转换模式，复杂表格版式可能出现轻微偏移';

const INITIAL_TEMPLATES = [
  {
    id: 'builtin_docx_table',
    name: '通用工科表格 (.docx)',
    engine: 'docx',
    layout_type: 'table',
    readonly: true,
    desc: '标准高校封面 + 合并单元格表格填空版，适合常规电路/通信/物理实验。',
    slots: ['封面元数据表', '实验目的单元格', '实验步骤图文区', '数据分析与结论'],
  },
  {
    id: 'builtin_latex_paper',
    name: '极简学术论文 (.tex)',
    engine: 'latex',
    layout_type: 'paper',
    readonly: true,
    desc: 'ctexart + booktabs 三线表 + 矢量公式排版，适合含大量推导的高年级实验。',
    slots: ['标题与作者区', '标准分级章节', 'float 浮动插图', 'booktabs 三线表'],
  },
  {
    id: 'custom_comm_docx',
    name: '自定义·通信原理模版 (.doc)',
    engine: 'doc_native',
    layout_type: 'table',
    readonly: false,
    mode: 'template_slots',
    original_ext: 'doc',
    slots_schema: MOCK_TEMPLATE_SLOTS,
    desc: '在原始 Word 模版中填写内容和图片。',
    slots: ['学院固定封面', '器材清单框', '波形记录表', '误差讨论区'],
  },
  {
    id: 'custom_legacy_converted',
    name: '自定义·转换模式示例 (.doc)',
    engine: 'docx',
    layout_type: 'table',
    readonly: false,
    mode: 'template_slots',
    original_ext: 'doc',
    slots_schema: MOCK_TEMPLATE_SLOTS,
    desc: '缺少 Word/WPS 时经 LibreOffice 转换后保存的模版。',
    slots: ['学院固定封面', '波形记录表', '实验结论'],
  },
];

const INITIAL_SKILLS = [
  {
    id: 'strict-data-fidelity',
    name: '严禁编造数据 · 缺失占位',
    category: 'fidelity',
    priority: 10,
    readonly: true,
    default_enabled: true,
    description: '禁止虚构未在图片或上下文中出现的读数与参数，缺失项统一输出高亮占位符供人工核对。',
    principles: [
      '所有仪器示数、实验参数、波形坐标和器材型号必须直接源于输入图片或参考上下文。',
      '围绕图片可见现象和模版明确要求的槽位作答。仅在具体必填项缺失时使用 [待补充: 波特率]。',
      '模糊读数使用 [待确认: 峰峰值]。每个标记只写一项，描述至多 12 个字。',
    ],
    prohibitions: [
      '严禁编造“室温 25°C、相对湿度 50%”等未经提供的默认环境条件。',
      '严禁将指导书中的“预期理论现象”冒充本次实测现象写入结果。',
    ],
    example_bad: '在室温 25°C 下使用泰克 TBS1102 示波器测得输出峰峰值为 3.52 V。',
    example_good: '使用 [待补充: 示波器型号] 测得输出峰峰值为 [待确认: 疑似 3.52 V，请核对 img_2]。',
  },
  {
    id: 'academic-plain-deai',
    name: '学术平实 · 去 AI 味',
    category: 'tone',
    priority: 20,
    readonly: true,
    default_enabled: true,
    description: '消除大模型常见套话、空泛评价与排比句式，采用直接、克制的中文学术书面语。',
    principles: [
      '开门见山陈述客观事实、物理机制与定量结果，删去无信息增量的铺垫句。',
      '优先用具体数值、变化方向和因果关系代替主观程度副词。',
    ],
    prohibitions: [
      '禁用：综上所述、总而言之、值得注意的是、不难发现、显而易见、显著提升了。',
      '禁用第一人称抒情与无效三连排比句。',
    ],
    example_bad: '值得注意的是，通过本次实验我们完美验证了滤波规律，取得了令人满意的结果。',
    example_good: '实测截止频率为 1.54 kHz，与理论值 1.59 kHz 相对误差为 3.1%，衰减趋势与一阶模型一致。',
  },
  {
    id: 'tone-concise',
    name: '精简紧凑',
    category: 'tone',
    priority: 21,
    readonly: true,
    default_enabled: false,
    description: '压缩背景铺垫，优先采用短句与条列呈现操作步骤与核心结论。',
    principles: ['每段不超过 3 句，优先保留动作、参数与观测结果。'],
    prohibitions: ['避免超过 45 字的长复合定语句。'],
    example_bad: '为了能够更加全面地测量一阶电路在不同频率下的响应特征...',
    example_good: '依次设置输入频率 0.50～10.0 kHz（幅值恒定 5.00 V），记录 CH2 峰峰值。',
  },
  {
    id: 'tone-deep',
    name: '深度讨论',
    category: 'tone',
    priority: 22,
    readonly: true,
    default_enabled: false,
    description: '强化机理推导、边界条件分析与多维度误差归因。',
    principles: ['结合频域/时域双视角阐释实测曲线偏离理想模型的原因。'],
    prohibitions: ['不得仅给出数值罗列而不做物理机理阐释。'],
    example_bad: '高频时输出电压变小，符合低通滤波规律。',
    example_good: '当 f >> fc 时容抗急剧下降，对高频分量形成低阻旁路，幅值按 -20 dB/dec 衰减。',
  },
  {
    id: 'stem-symbol-unit',
    name: '理工科符号与公式规范',
    category: 'formatting',
    priority: 30,
    readonly: true,
    default_enabled: true,
    description: '统一 LaTeX 数学语法、物理量斜体/单位正体、有效数字位数及公式排版格式。',
    principles: [
      '变量斜体（$U$, $f_c$），单位正体并与数值间加窄空格（$5.0\\,\\mathrm{V}$）。',
      '最终结果修约至 3～4 位有效数字，公式后紧跟符号说明。',
    ],
    prohibitions: ['禁止照搬计算器冗长小数（如 1591.54943 Hz）。'],
    example_bad: '代入R=1kΩ, C=0.1uF算得fc=1591.54943Hz。',
    example_good: '代入 $R = 1.0\\,\\mathrm{k\\Omega}$、$C = 0.10\\,\\mu\\mathrm{F}$，算得 $f_{\\mathrm{c}} = 1.59\\,\\mathrm{kHz}$。',
  },
  {
    id: 'figure-table-ref',
    name: '图表交叉引用规范',
    category: 'formatting',
    priority: 40,
    readonly: true,
    default_enabled: true,
    description: '规范正文与图片/表格的对应关系，杜绝“如下图所示”等模糊指代和孤立插图。',
    principles: ['先文后图、图文互证；图注 8～25 字且末尾不加句号。'],
    prohibitions: ['严禁出现“如下图所示”“见上表”“实验照片 1”。'],
    example_bad: '观察波形如下图所示，变化很明显。',
    example_good: '输入频率调至 $10.0\\,\\mathrm{kHz}$ 时，示波器波形如图 2 所示，输出峰峰值衰减至 $0.78\\,\\mathrm{V}$。',
  },
  {
    id: 'deep-error-analysis',
    name: '深度误差与归因分析',
    category: 'domain',
    priority: 50,
    readonly: true,
    default_enabled: false,
    description: '区分系统误差、随机误差与模型近似偏差，说明偏差方向并给出可执行改进措施。',
    principles: ['先定量对比误差，再结合器件容差、探头负载电容与底噪分析偏差方向。'],
    prohibitions: ['严禁使用“人为操作失误”“仪器老化”“环境干扰”等万能套话。'],
    example_bad: '实验误差可能源于仪器老化和读数不够仔细。',
    example_good: '电容 ±5% 容差及 1× 探头寄生电容使等效容值偏大，导致 fc 偏低 3.1%；建议换用 10× 探头。',
  },
];

const INITIAL_PRESETS = [
  {
    preset_id: 'preset_comm',
    name: '某通用工科实验',
    template_id: 'builtin_docx_table',
    generation_options: {
      extract_image_data_to_table: true,
      auto_generate_tables: false,
      include_formulas: true,
      allow_subheadings: false,
    },
    skill_ids: ['academic-plain-deai', 'strict-data-fidelity', 'stem-symbol-unit', 'figure-table-ref'],
    context_ids: ['ctx_1'],
    cover_meta: { course_name: '某通用工科实验', instructor: '示例教师' },
  },
  {
    preset_id: 'preset_physics',
    name: '大学物理实验',
    template_id: 'builtin_latex_paper',
    generation_options: {
      extract_image_data_to_table: true,
      auto_generate_tables: true,
      include_formulas: true,
      allow_subheadings: true,
    },
    skill_ids: ['tone-deep', 'strict-data-fidelity', 'stem-symbol-unit', 'figure-table-ref', 'deep-error-analysis'],
    context_ids: [],
    cover_meta: { course_name: '大学物理实验（下）', instructor: '示例教师' },
  },
  {
    preset_id: 'preset_dsp_fast',
    name: '数字信号处理（极速）',
    template_id: 'custom_comm_docx',
    generation_options: {
      extract_image_data_to_table: false,
      auto_generate_tables: false,
      include_formulas: false,
      allow_subheadings: false,
      allow_ai_write_code: false,
    },
    skill_ids: ['tone-concise', 'strict-data-fidelity', 'figure-table-ref'],
    context_ids: [],
    cover_meta: { course_name: '数字信号处理上机', instructor: '示例教师' },
  },
];

const INITIAL_IMAGES = [
  { img_id: 'img_1', filename: 'rc_breadboard.svg', file_path: 'data/drafts/uploads/img_1.svg', note: '面包板电路接线实物', preview_url: SVG_RC_BREADBOARD },
  { img_id: 'img_2', filename: 'oscilloscope_10khz.svg', file_path: 'data/drafts/uploads/img_2.svg', note: '10kHz 示波器双通道波形与参数读数', preview_url: SVG_OSCILLOSCOPE },
  { img_id: 'img_3', filename: 'handwritten_table.svg', file_path: 'data/drafts/uploads/img_3.svg', note: '频率响应手写数据记录表', preview_url: SVG_HANDWRITTEN_DATA },
  { img_id: 'img_4', filename: 'bode_curve.svg', file_path: 'data/drafts/uploads/img_4.svg', note: '波特图幅频衰减仿真曲线', preview_url: SVG_BODE_PLOT },
];

const createInitialDraft = () => ({
  draft_id: 'draft_20261126_001',
  template_id: 'builtin_docx_table',
  title: '一阶 RC 低通滤波器幅频特性测量',
  equipment: [
    '函数信号发生器（正弦输出 5.00 Vpp）',
    '[待补充: 示波器型号]',
    '1.0 kΩ 碳膜电阻（标称容差 ±1%）',
    '0.10 μF 电解电容（标称容差 ±5%）',
  ],
  objective: {
    content:
      '测量一阶 RC 低通滤波电路在 $0.50\\,\\mathrm{kHz}$ 至 $10.0\\,\\mathrm{kHz}$ 频段内的幅频与相频响应，确定 $-3\\,\\mathrm{dB}$ 实测截止频率，并与一阶传递函数理论值进行定量比对。',
    tables: [],
  },
  principle: {
    content:
      '### 2.1 传递函数与截止频率\n一阶 RC 低通滤波器由串联电阻 $R$ 与并联电容 $C$ 构成，其频域传递函数为\n$$H(j\\omega) = \\frac{U_{\\mathrm{out}}(j\\omega)}{U_{\\mathrm{in}}(j\\omega)} = \\frac{1}{1 + j\\omega RC}$$\n式中，$R$ 为电阻阻值，$C$ 为电容容值。理论截止频率为：\n$$f_{\\mathrm{c}} = \\frac{1}{2\\pi RC}$$\n代入 $R = 1.0\\,\\mathrm{k\\Omega}$、$C = 0.10\\,\\mu\\mathrm{F}$，算得理论截止频率 $f_{\\mathrm{c}} = 1.59\\,\\mathrm{kHz}$。',
    tables: [],
  },
  steps: [
    {
      step_id: 'step_1',
      step_title: '搭建一阶 RC 滤波电路并校准输入信号',
      description:
        '按原理图在面包板上串联 $1.0\\,\\mathrm{k\\Omega}$ 电阻与 $0.10\\,\\mu\\mathrm{F}$ 电容，将示波器通道 CH1 接输入端、CH2 并联于电容两端，实物接线如图 1 所示。调节信号源输出频率 $500\\,\\mathrm{Hz}$、峰峰值恒定为 $5.00\\,\\mathrm{V}$ 的正弦波。',
      figures: [{ img_id: 'img_1', caption: '图 1 一阶 RC 低通滤波电路面包板实物接线' }],
      tables: [],
    },
    {
      step_id: 'step_2',
      step_title: '扫频观测幅值衰减与相位滞后波形',
      description:
        '保持输入峰峰值 $U_{\\mathrm{in}} = 5.00\\,\\mathrm{V}$ 不变，依次在各测试频点记录输出电压与相位差。当频率升至 $10.0\\,\\mathrm{kHz}$ 时，示波器波形如图 2 所示，输出峰峰值衰减至 $0.78\\,\\mathrm{V}$，相位滞后约 $81.0^{\\circ}$；全部原始测量记录见图 3。',
      figures: [
        { img_id: 'img_2', caption: '图 2 10.0 kHz 正弦输入下 RC 低通滤波器双通道输出波形' },
        { img_id: 'img_3', caption: '图 3 扫频测试原始实验数据手写记录表' },
      ],
      tables: [],
    },
  ],
  data_analysis: {
    content:
      '### 4.1 扫频实测数据汇总\n根据图 2 与图 3 中的测量记录，整理不同频率下的输入输出电压及对数增益 $G = 20\\lg(U_{\\mathrm{out}}/U_{\\mathrm{in}})$ 如表 1 所示。在 $f = 1.54\\,\\mathrm{kHz}$ 处增益接近 $-3.0\\,\\mathrm{dB}$，高频段符合 $-20\\,\\mathrm{dB/dec}$ 滚降特征。',
    tables: [
      {
        table_id: 'tbl_1',
        caption: '表 1 一阶 RC 低通滤波器不同频率下输入输出电压实测数据',
        source: 'image_extracted',
        headers: ['频率 f (kHz)', '输入峰峰值 U_in (V)', '输出峰峰值 U_out (V)', '增益 G (dB)', '相位滞后 Δφ (°)'],
        rows: [
          ['0.50', '5.00', '4.76', '-0.43', '-17.5'],
          ['1.54', '5.00', '[待确认: 疑似 3.52 V，请核对 img_2]', '-3.05', '-44.8'],
          ['5.00', '5.00', '1.51', '-10.40', '-72.4'],
          ['10.0', '5.00', '0.78', '-16.14', '-81.0'],
        ],
      },
    ],
  },
  conclusion_and_error: {
    content:
      '### 5.1 结论与误差归因\n本次实验在 [待补充: 室温环境条件] 下完成，测得实际截止频率为 $1.54\\,\\mathrm{kHz}$，较理论值 $1.59\\,\\mathrm{kHz}$ 偏低 $3.1\\%$。系统误差主要源于电解电容 $\\pm 5\\%$ 标称容差与示波器 $1\\times$ 探头并联寄生电容；高频段底噪引入读数波动，建议换用 $10\\times$ 衰减探头并开启 16 次平均采样。',
    tables: [],
  },
});

function defaultOutputFormats(template) {
  const engine = template?.engine;
  return {
    pdf: true,
    docx: engine !== 'latex' && engine !== 'doc_native',
    doc: engine === 'doc_native' || template?.original_ext === 'doc',
    tex: engine === 'latex',
  };
}

function templateEngineLabel(engine, originalExt) {
  if (engine === 'doc_native') return 'DOC 原生';
  if (originalExt === 'doc') return 'DOC 转换版';
  return engine === 'latex' ? 'LaTeX' : 'DOCX';
}

function draftImageGroups(draft) {
  if (draft?.mode === 'guide_planned') return draft.planned_sections || [];
  if (draft?.mode === 'template_slots') return (draft.slots || []).flatMap((slot) => [slot,
    ...(slot.sub_items || []).map((item) => ({ ...item, slot_id: slot.slot_id })),
  ]);
  return draft?.steps || [];
}

function draftOutlineItems(draft) {
  return draft.mode === 'template_slots' ? (draft.slots || []).flatMap((slot) =>
    (slot.sub_items || []).map((item) => ({ ...item, target_slot_id: slot.slot_id }))) : draft.planned_sections || [];
}

function coverSlotKey(slot) {
  const explicit = slot.cover_meta_key || slot.sample_style?.cover_field?.replace(/^cover_meta\./, '');
  if (COVER_FIELDS.some(([key]) => key === explicit)) return explicit;
  if (slot.slot_type !== 'inline_blank' && slot.slot_role !== 'cover_meta') return null;
  const alias = COVER_FIELDS.find(([, label]) => label === slot.label || `学生${label}` === slot.label);
  return alias?.[0] || null;
}

function createDraftWorkspace(draft) {
  return {
    draft, poolOrder: [], poolCaptions: new Map(), referenceNumbers: null,
    refineSessions: new Map(), activeRefineId: null, refineUndo: new Map(), refineFocus: null, refineSave: null,
  };
}

function updateRefineSession(workspace, id, updater) {
  const previous = workspace.refineSessions.get(id);
  if (!previous) return workspace;
  const next = updater(previous);
  if (next === previous) return workspace;
  return { ...workspace, refineSessions: new Map(workspace.refineSessions).set(id, next) };
}

function poolFiguresFor(workspace, imagesById, numbers) {
  const order = new Set([...workspace.poolOrder, ...imagesById.keys()]);
  return Array.from(order).filter((id) => !numbers.has(id)).map((id) => {
    const image = imagesById.get(id);
    return { img_id: id, caption: workspace.poolCaptions.get(id) ?? (image?.note || image?.filename || '') };
  });
}

function withFigureOrder(workspace, nextDraft) {
  const referenceNumbers = workspace.referenceNumbers ?? getFigureNumbers(workspace.draft);
  const changes = getPendingFigureReferences(nextDraft, referenceNumbers, getFigureNumbers(nextDraft));
  return { ...workspace, draft: nextDraft, referenceNumbers: changes.length ? referenceNumbers : null };
}

function draftSnapshotPayload(draft, coverMeta, generationOptions, templateId) {
  if (!draft) return null;
  return {
    ...draft, cover_meta: coverMeta, generation_options: generationOptions,
    template_id: draft.mode === 'template_slots' || draft.mode === 'guide_planned' ? draft.template_id : templateId,
  };
}

const figureCaptionField = (fieldId, imgId) => `${fieldId}_figure_${imgId}`;

function buildMockDraft(request, template) {
  const common = {
    title: request.title, template_id: template.id, cover_meta: request.cover_meta, generation_options: request.generation_options,
  };
  const makeSlot = (slot) => ({ ...slot, content: request.cover_meta[coverSlotKey(slot)] || '', figures: [], tables: [], code_blocks: [], sub_items: [] });
  if (request.mode === 'guide_planned') {
    const makeSection = (section, slotRole) => {
      const assigned = section.assigned_img_ids.map((id) => request.images.find((image) => image.img_id === id));
      const notes = assigned.map((image) => image?.note?.trim()).filter(Boolean);
      const procedure = request.verbosity === 'detailed'
        ? '按本项要求完成操作，并检查结果图中的现象。对照指导书复核测量条件，结合原始记录说明差异。关键读数请以实测记录为准。'
        : '按本项要求完成操作，并观察实验现象。结果以绑定的实验图片为准。';
      return {
        section_id: section.section_id, title: section.title, level: section.level,
        content: slotRole === 'result' ? notes.join('；') : procedure,
        figures: assigned.map((image, index) => ({ img_id: section.assigned_img_ids[index], caption: image?.note || image?.filename || '实验结果' })),
        tables: [],
      };
    };
    if (plannableTemplateSlots(template)) return populateMockSummarySlots({ ...createInitialDraft(), ...common, mode: 'template_slots', verbosity: request.verbosity,
      slots: (template.slots_schema || []).filter((slot) => slot.enabled !== false).map((slot) => ({ ...makeSlot(slot),
        sub_items: request.outline.filter((item) => item.target_slot_id === slot.slot_id).map((item) => makeSection(item, slot.slot_role)),
      })),
    }, request.outline);
    return { ...createInitialDraft(), ...common, mode: 'guide_planned', verbosity: request.verbosity,
      planned_sections: request.outline.map((item) => makeSection(item)),
    };
  }
  if (template.mode !== 'template_slots') return { ...createInitialDraft(), ...common };
  const slots = (template.slots_schema || []).filter((slot) => slot.enabled !== false).map(makeSlot);
  const imageSlots = slots.filter((slot) => slot.accepts_images);
  const firstIllustrated = imageSlots[0];
  if (firstIllustrated) {
    request.images.forEach((image, index) => {
      const target = imageSlots.find((slot) => slot.slot_id === image.assigned_slot_id) || imageSlots[index % imageSlots.length];
      target.figures.push({ img_id: image.img_id, caption: image.note || image.img_id });
    });
    firstIllustrated.content = '波形读数：[待补充: 测量值]';
    if (request.generation_options.extract_image_data_to_table && firstIllustrated.figures.length) {
      firstIllustrated.tables.push({
        table_id: 'mock_slot_readings', caption: '波形读数', source: 'image_extracted',
        headers: ['测量项目', '实测值'], rows: [['峰峰值', '0.78 V']],
      });
    }
  }
  return populateMockSummarySlots({ draft_id: 'draft_20261126_001', ...common, mode: 'template_slots', slots, steps: [] });
}

// ============================================================================
// 3. 工具函数：占位符正则扫描、LCS 逐词 Diff、公式与小标题预览
// ============================================================================

const PLACEHOLDER_REGEX = /\[(待补充|待确认)[:：]\s*([^\]\n]+)\]/;

const slotFieldId = (slotId) => `field_slot_${slotId}`;
const slotItemFieldId = (slotId, id) => `${slotFieldId(slotId)}:sub:${id}`;
const plannedFieldId = (id) => `field_planned_${id}`;
const sectionDefinitions = [
  ['objective', '一、实验目的', 'field_objective', 'sec_objective'],
  ['principle', '二、实验原理', 'field_principle', 'sec_principle'],
  ['data_analysis', '四、数据分析', 'field_data_analysis', 'sec_data'],
  ['conclusion_and_error', '五、结论与误差', 'field_conclusion', 'sec_conclusion'],
];

function valueAtPath(value, path) {
  return path.reduce((entry, key) => entry?.[key], value);
}

function updateAtPath(value, [key, ...tail], replacement) {
  const copy = Array.isArray(value) ? value.slice() : { ...value };
  copy[key] = tail.length ? updateAtPath(value[key], tail, replacement) : replacement;
  return copy;
}

function scanPlaceholders(draft) {
  const results = [];
  const pushMatches = (path, fieldId, label, sectionKey) => {
    const text = valueAtPath(draft, path);
    if (typeof text !== 'string') return;
    for (const match of text.matchAll(new RegExp(PLACEHOLDER_REGEX.source, 'g'))) {
      results.push({
        uid: `${fieldId}:${match.index}`,
        fieldId, label, path, sectionKey,
        text: match[0],
        type: match[1],
        phrase: match[2].trim(),
        original: text,
        start: match.index,
        end: match.index + match[0].length,
      });
    }
  };

  const scanTable = (table, path, fieldId, label) => {
    pushMatches([...path, 'caption'], `${fieldId}_caption`, label);
    table.headers.forEach((_, column) => pushMatches([...path, 'headers', column], `${fieldId}_header_${column}`, label));
    table.rows.forEach((row, rowIndex) => row.forEach((_, column) =>
      pushMatches([...path, 'rows', rowIndex, column], `${fieldId}_${rowIndex}_${column}`, label)
    ));
  };

  const scanCode = (container, path, fieldId, label) => {
    (container?.code_blocks || []).forEach((block, index) => pushMatches(
      [...path, 'code_blocks', index, 'code'], codeFieldId(fieldId, block.code_id),
      `${label} · ${getCodeBlockTitle(block) || block.filename || `代码块 ${index + 1}`}`,
    ));
  };

  if (draft.mode === 'guide_planned') {
    draftImageGroups(draft).forEach((section, index) => {
      const path = ['planned_sections', index];
      const id = plannedFieldId(section.section_id);
      pushMatches([...path, 'title'], `${id}_title`, section.title);
      pushMatches([...path, 'content'], id, section.title);
      scanCode(section, path, id, section.title);
      (section.figures || []).forEach((figure, figureIndex) =>
        pushMatches([...path, 'figures', figureIndex, 'caption'], figureCaptionField(id, figure.img_id), section.title));
      (section.tables || []).forEach((table, tableIndex) =>
        scanTable(table, [...path, 'tables', tableIndex], `${id}_table_${tableIndex}`, section.title));
    });
    return results;
  }

  if (draft.mode === 'template_slots') {
    (draft.slots || []).forEach((slot, index) => {
      const path = ['slots', index];
      const id = slotFieldId(slot.slot_id);
      pushMatches([...path, 'content'], id, slot.label);
      scanCode(slot, path, id, slot.label);
      (slot.figures || []).forEach((figure, figureIndex) =>
        pushMatches([...path, 'figures', figureIndex, 'caption'], figureCaptionField(id, figure.img_id), slot.label)
      );
      (slot.tables || []).forEach((table, tableIndex) =>
        scanTable(table, [...path, 'tables', tableIndex], `${id}_table_${tableIndex}`, slot.label)
      );
      (slot.sub_items || []).forEach((item, itemIndex) => {
        const itemPath = [...path, 'sub_items', itemIndex];
        const itemId = slotItemFieldId(slot.slot_id, item.section_id);
        const label = `${slot.label} > ${item.title}`;
        pushMatches([...itemPath, 'title'], `${itemId}_title`, label);
        pushMatches([...itemPath, 'content'], itemId, label);
        scanCode(item, itemPath, itemId, label);
        (item.figures || []).forEach((figure, figureIndex) => pushMatches(
          [...itemPath, 'figures', figureIndex, 'caption'], figureCaptionField(itemId, figure.img_id), label,
        ));
        (item.tables || []).forEach((table, tableIndex) =>
          scanTable(table, [...itemPath, 'tables', tableIndex], `${itemId}_table_${tableIndex}`, label));
      });
    });
    return results;
  }

  pushMatches(['title'], 'field_title', '实验题目');
  draft.equipment.forEach((_, index) => pushMatches(['equipment', index], `field_equip_${index}`, `器材 ${index + 1}`));
  sectionDefinitions.forEach(([key, label, id]) => {
    pushMatches([key, 'content'], id, label, key);
    scanCode(draft[key], [key], id, label);
  });
  draft.steps.forEach((step, index) => {
    pushMatches(['steps', index, 'step_title'], `field_step_title_${step.step_id}`, `步骤 ${index + 1} 标题`);
    pushMatches(['steps', index, 'description'], `field_step_desc_${step.step_id}`, `步骤 ${index + 1}`);
    scanCode(step, ['steps', index], `field_step_desc_${step.step_id}`, step.step_title || `步骤 ${index + 1}`);
    (step.figures || []).forEach((figure, figureIndex) => pushMatches(
      ['steps', index, 'figures', figureIndex, 'caption'],
      figureCaptionField(`field_step_desc_${step.step_id}`, figure.img_id), `步骤 ${index + 1} 图注`,
    ));
  });
  draft.data_analysis.tables.forEach((table, index) =>
    scanTable(table, ['data_analysis', 'tables', index], `field_tbl_${table.table_id}`, table.caption || '数据表')
  );
  return results;
}

function tokenizeForDiff(text) {
  return text.match(/([A-Za-z0-9_.\-$\\{}^%]+|[\u4e00-\u9fa5]|[^\sA-Za-z0-9\u4e00-\u9fa5]|\s+)/g) || [];
}

function computeWordDiff(oldText, newText) {
  const a = tokenizeForDiff(oldText);
  const b = tokenizeForDiff(newText);
  const m = a.length;
  const n = b.length;

  if (m * n > 90000) {
    const splitSentences = (t) => t.split(/(?<=[。；！？\n])/).filter(Boolean);
    const sa = splitSentences(oldText);
    const sb = splitSentences(newText);
    return {
      left: sa.map((s) => ({ text: s, status: sb.includes(s) ? 'same' : 'removed' })),
      right: sb.map((s) => ({ text: s, status: sa.includes(s) ? 'same' : 'added' })),
    };
  }

  const dp = Array.from({ length: m + 1 }, () => new Uint16Array(n + 1));
  for (let i = m - 1; i >= 0; i--) {
    for (let j = n - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }

  const left = [];
  const right = [];
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (a[i] === b[j]) {
      left.push({ text: a[i], status: 'same' });
      right.push({ text: b[j], status: 'same' });
      i++;
      j++;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      left.push({ text: a[i++], status: 'removed' });
    } else {
      right.push({ text: b[j++], status: 'added' });
    }
  }
  while (i < m) left.push({ text: a[i++], status: 'removed' });
  while (j < n) right.push({ text: b[j++], status: 'added' });

  const merge = (arr) =>
    arr.reduce((acc, item) => {
      if (acc.length && acc[acc.length - 1].status === item.status) acc[acc.length - 1].text += item.text;
      else acc.push({ ...item });
      return acc;
    }, []);

  return { left: merge(left), right: merge(right) };
}

function simulateSkillRefine(originalText, skillId, customInstruction, options) {
  let result = originalText;
  if (skillId === 'academic-plain-deai') {
    result = result
      .replace(/本次实验/g, '本实验')
      .replace(/进行定量比对/g, '定量比对并评估相对偏差')
      .replace(/建议换用/g, '后续测量可改用');
    if (result === originalText) {
      result = originalText.trim() + ' 经核验，各频点衰减趋势与一阶低通理论模型一致，关键指标偏差处于器件容差范围内。';
    }
  } else if (skillId === 'deep-error-analysis') {
    result =
      originalText.replace(/系统误差主要源于.*?；/, '') +
      '\n系统误差方面，电解电容 ±5% 容差与 1× 探头约 40 pF 并联寄生电容增大等效容值，导致实测截止频率偏低 3.1%；随机误差方面，高频小信号受工频底噪干扰引入 ±5 mV 离散波动。改进措施：改用 10× 衰减探头并开启 16 次平均采样。';
  } else if (skillId === 'stem-symbol-unit') {
    result = result.replace(/5\.00 V/g, '$5.00\\,\\mathrm{V}$').replace(/3\.1%/g, '$3.1\\%$');
    if (result === originalText) result += '（已统一物理量斜体、正体单位及 3 位有效数字修约）';
  } else if (skillId === 'tone-concise') {
    const parts = originalText.split('。').filter((s) => s.trim());
    result = parts.length > 2 ? parts.slice(0, 2).join('。') + '。核心指标实测偏差 3.1%。' : originalText;
  }

  if (!options.include_formulas) {
    result = result.replace(/\$\$[\s\S]*?\$\$/g, '（依据一阶 RC 滤波截止频率定量关系）');
  }
  if (!options.allow_subheadings) {
    result = result.replace(/^###\s+.*\n?/gm, '');
  }
  if (customInstruction.trim()) {
    result = result.trim() + `\n（已按指令“${customInstruction.trim()}”完成定向修订。）`;
  }
  return result.trim();
}

function formatPrettyLatex(expr) {
  return expr
    .replace(/\\frac\{([^}]+)\}\{([^}]+)\}/g, '($1) / ($2)')
    .replace(/\\mathrm\{([^}]+)\}/g, '$1')
    .replace(/\\omega/g, 'ω')
    .replace(/\\pi/g, 'π')
    .replace(/\\mu/g, 'μ')
    .replace(/\\Omega/g, 'Ω')
    .replace(/\\pm/g, '±')
    .replace(/\\times/g, '×')
    .replace(/\\circ/g, '°')
    .replace(/\\,/g, ' ')
    .replace(/\\%/g, '%')
    .replace(/_\{([^}]+)\}/g, '_$1')
    .replace(/\^\{([^}]+)\}/g, '^$1');
}

function RichAcademicPreview({ text, includeFormulas, allowSubheadings }) {
  if (!text) return <div className="text-slate-400 italic text-sm">暂无正文内容</div>;
  return (
    <div className="space-y-2.5 text-sm leading-7 text-slate-800">
      {text.split('\n').map((line, lineIdx) => {
        const trimmed = line.trim();
        if (!trimmed) return null;
        if (trimmed.startsWith('### ')) {
          const headingText = trimmed.replace(/^###\s+/, '');
          return allowSubheadings ? (
            <div key={lineIdx} className="font-semibold text-slate-900 bg-blue-50/60 border-l-[3px] border-blue-600 px-3 py-1 rounded-r-md mt-2">
              {headingText}
            </div>
          ) : (
            <div key={lineIdx} className="text-xs text-amber-700 bg-amber-50 border border-amber-200 px-2.5 py-1 rounded-md">
              [小标题开关已关闭，导出时将降级为正文] {headingText}
            </div>
          );
        }
        if (trimmed.startsWith('$$') && trimmed.endsWith('$$')) {
          return (
            <div key={lineIdx} className="my-2 px-4 py-3 rounded-lg bg-slate-50 border border-slate-200 text-center font-mono text-slate-900 overflow-x-auto">
              <span className="text-[15px]">{formatPrettyLatex(trimmed.slice(2, -2).trim())}</span>
              {!includeFormulas && (
                <div className="text-[11px] text-amber-600 font-sans mt-1">当前已关闭“包含数学公式”，建议润色转为文字</div>
              )}
            </div>
          );
        }
        const tokens = line.split(/(\[(?:待补充|待确认):[^\]]+\]|\$[^$]+\$)/g);
        return (
          <p key={lineIdx} className="whitespace-pre-wrap">
            {tokens.map((tok, i) => {
              if (/^\[(待补充|待确认):[^\]]+\]$/.test(tok)) {
                return (
                  <span key={i} className="inline-flex items-center px-1.5 py-0.5 mx-0.5 rounded bg-amber-100 text-amber-800 border border-amber-300 text-xs font-medium">
                    {tok}
                  </span>
                );
              }
              if (tok.startsWith('$') && tok.endsWith('$') && tok.length > 2) {
                return (
                  <span key={i} className="inline-block px-1.5 mx-0.5 rounded bg-slate-100 text-slate-900 font-mono text-[13px] border border-slate-200/80">
                    {formatPrettyLatex(tok.slice(1, -1))}
                  </span>
                );
              }
              return <React.Fragment key={i}>{tok}</React.Fragment>;
            })}
          </p>
        );
      })}
    </div>
  );
}

// ============================================================================
// 4. 主应用组件 App
// ============================================================================

const COVER_FIELDS = [
  ['major', '专业'],
  ['student_name', '姓名'],
  ['student_id', '学号'],
  ['course_name', '课程名称'],
  ['class_name', '班级'],
  ['instructor', '指导教师'],
  ['experiment_date', '实验日期'],
];
const EMPTY_COVER = Object.fromEntries(COVER_FIELDS.map(([key]) => [key, '']));
const MOCK_COVER = {
  major: '通信工程',
  student_name: '示例学生',
  student_id: '20260000',
  course_name: '某通用工科实验',
  class_name: '示例班级',
  instructor: '示例教师',
  experiment_date: '2026-11-26',
};
const DEFAULT_SETTINGS = {
  base_url: 'https://api.openai.com/v1',
  api_key: '',
  vision_model: 'gpt-4o',
  refine_model: 'gpt-4o-mini',
  default_cover_meta: EMPTY_COVER,
  custom_output_dir: '',
  ...createProviderConfig(),
};

export default function App() {
  const [useMockBackend, setUseMockBackend] = useState(false);
  const [backendBaseUrl, setBackendBaseUrl] = useState('');
  const [activeNav, setActiveNav] = useState('workspace');
  return (
    <StudioWorkspace
      key={`${useMockBackend}|${backendBaseUrl}`}
      useMockBackend={useMockBackend}
      setUseMockBackend={setUseMockBackend}
      backendBaseUrl={backendBaseUrl}
      setBackendBaseUrl={setBackendBaseUrl}
      activeNav={activeNav}
      setActiveNav={setActiveNav}
    />
  );
}

function StudioWorkspace({ useMockBackend, setUseMockBackend, backendBaseUrl, setBackendBaseUrl, activeNav, setActiveNav }) {
  const apiClient = useMemo(() => createApiClient(backendBaseUrl), [backendBaseUrl]);
  const [backendInput, setBackendInput] = useState(backendBaseUrl);
  const [backendStatus, setBackendStatus] = useState('connecting');
  const [backendError, setBackendError] = useState('');
  const [probingBackend, setProbingBackend] = useState(false);
  const [reloadBackend, setReloadBackend] = useState(0);

  // ---------------- 导航与全局框架状态 ----------------
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [currentStep, setCurrentStep] = useState(1);
  const [toast, setToast] = useState(null);

  // ---------------- 模版、Skills、课程预设状态 ----------------
  const [templates, setTemplates] = useState(useMockBackend ? INITIAL_TEMPLATES : []);
  const [managedTemplateId, setManagedTemplateId] = useState('');
  const updateManagedTemplate = useCallback((item) => setTemplates((current) => (
    current.some((template) => template.id === item.id)
      ? current.map((template) => template.id === item.id ? item : template)
      : [...current, item]
  )), []);
  const [skills, setSkills] = useState(useMockBackend ? INITIAL_SKILLS : []);
  const [presets, setPresets] = useState(useMockBackend ? INITIAL_PRESETS : []);
  const [selectedPresetId, setSelectedPresetId] = useState(useMockBackend ? 'preset_comm' : '');
  const [showSavePresetModal, setShowSavePresetModal] = useState(false);
  const [newPresetName, setNewPresetName] = useState('');
  const [editingPresetId, setEditingPresetId] = useState('');

  // 自定义模版 3 步导入校准弹窗状态
  const [tplWizard, setTplWizard] = useState({
    open: false,
    step: 1, // 1:上传命名 | 2:解析进度 | 3:槽位校准
    file: null,
    name: '',
    tempId: '',
    engine: 'docx',
    layoutType: 'table',
    layoutMode: 'fine_slots',
    parseStrategy: 'docx_skeleton',
    slots: [],
    warnings: [],
    previewImageUrl: '',
  });
  const broadImport = tplWizard.layoutMode === 'open_body' || tplWizard.layoutMode === 'mega_cell';

  // ---------------- Step 1 状态 ----------------
  const [title, setTitle] = useState(useMockBackend ? '一阶 RC 低通滤波器幅频特性测量' : '');
  const [coverOpen, setCoverOpen] = useState(false);
  const [coverMeta, setCoverMeta] = useState(useMockBackend ? MOCK_COVER : EMPTY_COVER);
  const defaultCover = useRef(coverMeta);

  const [selectedTemplateId, setSelectedTemplateId] = useState('builtin_docx_table');
  const [outputFormats, setOutputFormats] = useState(() => defaultOutputFormats());
  const [genOptions, setGenOptions] = useState({
    extract_image_data_to_table: true,
    auto_generate_tables: false,
    include_formulas: true,
    allow_subheadings: false,
    allow_ai_write_code: false,
    preferred_code_language: '',
  });

  const [contextOpen, setContextOpen] = useState(true);
  const [contextUploadMode, setContextUploadMode] = useState('full');
  const [contextDocs, setContextDocs] = useState(useMockBackend ? [
    { context_id: 'ctx_1', filename: '实验三_RC滤波指导书.pdf', char_count: 3200, estimated_tokens: 2100, extract_mode: 'full' },
  ] : []);
  const [guides, setGuides] = useState([]);
  const [guideUploadPending, setGuideUploadPending] = useState(false);
  const [pickingGuideId, setPickingGuideId] = useState('');
  const [guideModeOverride, setGuideModeOverride] = useState(null);
  const [verbosity, setVerbosity] = useState('concise');
  const [outline, setOutline] = useState([]);
  const [planning, setPlanning] = useState(false);
  const [extraInstruction, setExtraInstruction] = useState(
    useMockBackend ? '电容标称容差 ±5%，请重点结合实测 1.54 kHz 与理论 1.59 kHz 的偏差进行定量讨论。' : ''
  );

  const [selectedToneId, setSelectedToneId] = useState(useMockBackend ? 'academic-plain-deai' : '');
  const [selectedRuleIds, setSelectedRuleIds] = useState(useMockBackend ? [
    'strict-data-fidelity',
    'stem-symbol-unit',
    'figure-table-ref',
  ] : []);
  const [activeSkillInspectId, setActiveSkillInspectId] = useState(useMockBackend ? 'strict-data-fidelity' : '');
  const [skillViewMode, setSkillViewMode] = useState('form');
  const [skillEdit, setSkillEdit] = useState(null);

  const [images, setImages] = useState(useMockBackend ? INITIAL_IMAGES : []);
  const [codeAssets, setCodeAssets] = useState([]);
  const [codeUploading, setCodeUploading] = useState(false);
  const codeUploadRequest = useRef(null);
  const [dragOverImages, setDragOverImages] = useState(false);

  const [showPromptDrawer, setShowPromptDrawer] = useState(false);
  const [remotePrompt, setRemotePrompt] = useState(null);
  const [promptError, setPromptError] = useState('');
  const promptRequest = useRef(null);
  const [generatingState, setGeneratingState] = useState({ open: false, stage: 0 });

  // ---------------- Step 2 状态 ----------------
  const [draftWorkspace, setDraftWorkspace] = useState(() => createDraftWorkspace(useMockBackend ? createInitialDraft() : null));
  const draft = draftWorkspace.draft;
  const setDraft = useCallback((update) => {
    setDraftWorkspace((current) => {
      if (typeof update !== 'function') return createDraftWorkspace(update);
      const updatedDraft = update(current.draft);
      return updatedDraft === current.draft ? current : { ...current, draft: updatedDraft };
    });
  }, []);
  const [rightPanelTab, setRightPanelTab] = useState('images');
  const [previewSections, setPreviewSections] = useState({
    objective: false,
    principle: true,
    data_analysis: false,
    conclusion_and_error: false,
  });
  const [highlightedFieldId, setHighlightedFieldId] = useState(null);
  const [currentPlaceholderIdx, setCurrentPlaceholderIdx] = useState(0);
  const [placeholderAction, setPlaceholderAction] = useState(null);
  const [lastSavedTime, setLastSavedTime] = useState(useMockBackend ? '20:18:30' : '');
  const [savedDraftSnapshot, setSavedDraftSnapshot] = useState(() =>
    JSON.stringify(draftSnapshotPayload(draft, coverMeta, genOptions, selectedTemplateId)));
  const [showExportWarnModal, setShowExportWarnModal] = useState(false);
  const [lightboxImg, setLightboxImg] = useState(null);
  const [lightboxZoom, setLightboxZoom] = useState(1);

  const [refineModal, setRefineModal] = useState({
    open: false,
    sectionKey: null,
    sectionTitle: '',
    originalText: '',
    skillId: 'academic-plain-deai',
    instruction: '',
    loading: false,
    revisedText: '',
    extractedTables: [],
  });
  const candidateRefineSession = draftWorkspace.refineSessions.get(draftWorkspace.activeRefineId);
  const activeRefineSession = candidateRefineSession && (candidateRefineSession.target.authoring
    ? codeCollectionPath(draft, candidateRefineSession.target.parent) : refineTargetPath(draft, candidateRefineSession.target))
    ? candidateRefineSession : null;
  const paragraphRefineSessions = activeRefineSession ? Array.from(draftWorkspace.refineSessions.values())
    .filter((session) => session.target.fieldId === activeRefineSession.target.fieldId) : [];
  const refineSequence = useRef(0);
  const refineComposer = useRef(null);
  const refineRequests = useRef(new Set());
  const savedRefineMarker = useRef(null);

  // ---------------- Step 3 导出与自愈状态 ----------------
  const [exportedFilesState, setExportedFilesState] = useState([]);
  const [latexErrorDetail, setLatexErrorDetail] = useState(null);
  const [demoLatexError, setDemoLatexError] = useState(false);
  const [latexRepairAttempt, setLatexRepairAttempt] = useState(0);
  const [repairingLatex, setRepairingLatex] = useState(false);
  const [latexRepairSuccessMsg, setLatexRepairSuccessMsg] = useState('');
  const [showFullLatexLog, setShowFullLatexLog] = useState(false);
  const [previewExportFile, setPreviewExportFile] = useState(null);
  const [exportPreview, setExportPreview] = useState(null);

  const [historyList, setHistoryList] = useState(useMockBackend ? [
    {
      draft_id: 'draft_20261126_001',
      title: '一阶 RC 低通滤波器幅频特性测量',
      template_name: '通用工科表格 (.docx)',
      updated_at: '2026-11-26 20:18',
      img_count: 4,
      formats: ['PDF', 'DOCX'],
    },
    {
      draft_id: 'draft_20261119_002',
      title: '迈克尔逊干涉仪测量氦氖激光波长',
      template_name: '极简学术论文 (.tex)',
      updated_at: '2026-11-19 16:42',
      img_count: 5,
      formats: ['PDF', 'TEX'],
    },
  ] : []);

  const [apiSettings, setApiSettings] = useState(() => useMockBackend
    ? { ...DEFAULT_SETTINGS, ...createMockProviderConfig(), default_cover_meta: MOCK_COVER }
    : DEFAULT_SETTINGS);
  const savedApiSettings = useRef(apiSettings);
  const [settingsReady, setSettingsReady] = useState(useMockBackend);
  const [settingsBusy, setSettingsBusy] = useState(false);
  const [settingsFeedback, setSettingsFeedback] = useState(null);
  const [storagePaths, setStoragePaths] = useState(() => useMockBackend ? createMockStorage() : null);
  const [storageLoading, setStorageLoading] = useState(false);
  const [storageError, setStorageError] = useState('');
  const [storageRefresh, setStorageRefresh] = useState(0);
  const [storageAction, setStorageAction] = useState('');

  const [envStatus, setEnvStatus] = useState(useMockBackend ? {
    word: { ok: true, detail: 'Microsoft Word 2021 (COM 接口可用)' },
    doc_native_com: { ok: true, detail: 'Microsoft Word（演示）' },
    libreoffice_fallback: { ok: true, detail: 'LibreOffice（演示）' },
    xelatex: { ok: true, detail: 'TeX Live 2025 · XeTeX 3.141592653' },
    pandoc: { ok: true, detail: 'Pandoc 3.5 · 支持 OMML 公式转换' },
  } : null);
  const [envError, setEnvError] = useState('');
  const [envRefreshing, setEnvRefreshing] = useState(false);

  const fieldRefs = useRef({});
  const fileInputRef = useRef(null);
  const contextInputRef = useRef(null);
  const contextSources = useRef(new Map());
  const knownContexts = useRef(new Map());
  const guideUploadRequest = useRef(null);
  const currentPlanningInputs = useRef('');
  const remoteDraft = useRef(null);
  const pendingDraftSave = useRef(null);
  const autosave = useRef(null);
  const draftLoad = useRef(null);

  const showToast = useCallback((message, type = 'info') => {
    setToast({ message, type, id: Date.now() });
  }, []);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 3000);
    return () => clearTimeout(t);
  }, [toast]);

  useEffect(() => () => {
    draftLoad.current = null;
    remoteDraft.current = null;
  }, []);

  useEffect(() => {
    if (useMockBackend) return;
    let cancelled = false;
    setBackendStatus('connecting');
    setBackendError('');
    Promise.all([apiClient.listTemplates(), apiClient.listSkills(), apiClient.listPresets()])
      .then(([tpls, sks, prs]) => {
        if (cancelled) return;
        setTemplates(tpls);
        setSkills(sks);
        setPresets(prs);
        setSelectedTemplateId((id) => tpls.some((tpl) => tpl.id === id) ? id : tpls[0]?.id || '');
        const defaults = sks.filter((skill) => skill.default_enabled);
        setSelectedToneId(defaults.find((skill) => skill.category === 'tone')?.id || '');
        setSelectedRuleIds(defaults.filter((skill) => skill.category !== 'tone').map((skill) => skill.id));
        setBackendStatus('online');
      }).catch((error) => {
        if (cancelled) return;
        setBackendStatus('offline');
        setBackendError(`读取后端数据失败：${error.message}`);
      });
    setSettingsFeedback(null);
    apiClient.getSettings().then((settings) => {
      if (cancelled) return;
      const previousCover = defaultCover.current;
      defaultCover.current = settings.default_cover_meta;
      setCoverMeta((cover) => cover === previousCover ? settings.default_cover_meta : cover);
      const loaded = { ...DEFAULT_SETTINGS, ...settings };
      savedApiSettings.current = loaded;
      setApiSettings(loaded);
      setSettingsReady(true);
    }).catch((error) => {
      if (!cancelled) setSettingsFeedback({ error: true, detail: `读取配置失败：${error.message}` });
    });
    setEnvError('');
    apiClient.checkEnv().then((env) => {
      if (!cancelled) setEnvStatus(env);
    }).catch((error) => {
      if (!cancelled) setEnvError(`环境检测失败：${error.message}`);
    });
    return () => {
      cancelled = true;
    };
  }, [useMockBackend, apiClient, reloadBackend]);

  useEffect(() => {
    if (useMockBackend || activeNav !== 'settings') return;
    const controller = new AbortController();
    setStorageLoading(true);
    setStorageError('');
    apiClient.getStoragePaths(controller.signal).then((snapshot) => {
      if (!controller.signal.aborted) setStoragePaths(snapshot);
    }).catch((error) => {
      if (!controller.signal.aborted) setStorageError(`读取本地路径失败：${error.message}`);
    }).finally(() => {
      if (!controller.signal.aborted) setStorageLoading(false);
    });
    return () => controller.abort();
  }, [useMockBackend, activeNav, apiClient, storageRefresh, reloadBackend]);

  useEffect(() => {
    if (useMockBackend || activeNav !== 'history') return;
    let cancelled = false;
    apiClient.listDrafts().then((items) => {
      if (!cancelled) setHistoryList(items);
    }).catch((error) => {
      if (!cancelled) showToast(`读取草稿历史失败：${error.message}`, 'info');
    });
    return () => { cancelled = true; };
  }, [activeNav, apiClient, showToast, useMockBackend]);

  useEffect(() => {
    if (useMockBackend || !previewExportFile || ['doc', 'docx'].includes(previewExportFile.format)) return;
    const controller = new AbortController();
    let objectUrl;
    const file = previewExportFile;
    (async () => {
      try {
        const response = await apiClient.getExportFile(file.download_url, { signal: controller.signal });
        if (file.format === 'pdf') {
          const blob = await response.blob();
          if (blob.type !== 'application/pdf') throw new Error('后端返回的文件不是 PDF。');
          if (controller.signal.aborted) return;
          objectUrl = URL.createObjectURL(blob);
          setExportPreview({ file, url: objectUrl });
        } else {
          const text = await response.text();
          if (!controller.signal.aborted) setExportPreview({ file, text });
        }
      } catch (error) {
        if (!controller.signal.aborted) setExportPreview({ file, error: `打开预览失败：${error.message}` });
      }
    })();
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [apiClient, previewExportFile, useMockBackend]);

  // ---------------- 派生数据 ----------------
  const currentTemplate = useMemo(
    () => templates.find((t) => t.id === selectedTemplateId),
    [templates, selectedTemplateId]
  );
  const scopedSlots = useMemo(() => plannableTemplateSlots(currentTemplate), [currentTemplate]);
  const selectedGuides = useMemo(() => guideSelectionPayload(guides), [guides]);
  const selectedGuidePages = selectedGuides.reduce((count, guide) => count + guide.selected_pages.length, 0);
  const guideMode = guideModeOverride ?? (scopedSlots ? Boolean(scopedSlots.length && selectedGuidePages)
    : ['open_body', 'mega_cell'].includes(currentTemplate?.layout_mode));
  const pickingGuide = guides.find((guide) => guide.guide_id === pickingGuideId);
  const validOutline = outline.length > 0 && outline.every((section) => {
    if (!section.title.trim()) return false;
    if (!scopedSlots) return true;
    const slot = scopedSlots.find(({ slot_id }) => slot_id === section.target_slot_id);
    const policy = outlineSlotPolicy(slot);
    return slot && (policy.images || !section.assigned_img_ids?.length)
      && (policy.code || !section.assigned_code_ids?.length) && (policy.tables || !section.needs_table);
  });
  const imageSlots = useMemo(() => (!guideMode || scopedSlots) && currentTemplate?.mode === 'template_slots'
    ? (scopedSlots || currentTemplate.slots_schema || []).filter((slot) => slot.enabled !== false && outlineSlotPolicy(slot).images)
    : [], [currentTemplate, guideMode, scopedSlots]);
  const codeSlots = useMemo(() => (!guideMode || scopedSlots) && currentTemplate?.mode === 'template_slots'
    ? (scopedSlots || currentTemplate.slots_schema || []).filter((slot) => slot.enabled !== false && outlineSlotPolicy(slot).code)
    : null, [currentTemplate, guideMode, scopedSlots]);
  const isSlotDraft = draft?.mode === 'template_slots';
  const isPlannedDraft = draft?.mode === 'guide_planned';
  const lockedTemplate = isSlotDraft || isPlannedDraft;
  const slotDraftTemplate = lockedTemplate ? templates.find((template) => template.id === draft.template_id) : null;
  const currentSlotRules = useMemo(() => isSlotDraft && slotDraftTemplate?.slots_schema
    ? new Map(slotDraftTemplate.slots_schema.map((spec) => [`slot:${spec.slot_id}`, spec])) : null,
  [isSlotDraft, slotDraftTemplate]);
  const acceptsImageDrop = (container) => {
    const rule = container?.slotId ? currentSlotRules?.get(`slot:${container.slotId}`) : null;
    return container?.acceptsImages && (!currentSlotRules || (rule?.enabled !== false && outlineSlotPolicy(rule).images));
  };
  const allowsCodeIn = (currentDraft, target) => {
    const path = codeCollectionPath(currentDraft, target);
    if (!path) return false;
    if (!['slot', 'slot_item'].includes(target.kind)) return true;
    const slotId = target.slotId || target.id;
    const slot = currentDraft.slots?.find((item) => item.slot_id === slotId);
    const spec = currentSlotRules?.get(`slot:${slotId}`);
    return Boolean(outlineSlotPolicy(slot).code && (
      !currentSlotRules || (spec?.enabled !== false && outlineSlotPolicy(spec).code)
    ));
  };
  const originalExt = currentTemplate?.original_ext;
  const templateEngine = currentTemplate?.engine;
  useEffect(() => {
    setOutputFormats((previous) => templateEngine === 'doc_native'
      ? { ...previous, doc: true, docx: false, tex: false }
      : { ...previous, doc: originalExt === 'doc' });
  }, [selectedTemplateId, originalExt, templateEngine]);

  const isSpeedMode = useMemo(
    () =>
      !genOptions.extract_image_data_to_table &&
      !genOptions.auto_generate_tables &&
      !genOptions.include_formulas &&
      !genOptions.allow_subheadings &&
      !genOptions.allow_ai_write_code,
    [genOptions]
  );

  const figureContainers = useMemo(() => getFigureContainers(draft), [draft]);
  const figureNumbers = useMemo(() => getFigureNumbers(draft), [draft]);
  const imagesById = useMemo(() => new Map(images.map((image) => [image.img_id, image])), [images]);
  const poolFigures = useMemo(() => poolFiguresFor(draftWorkspace, imagesById, figureNumbers),
    [draftWorkspace, imagesById, figureNumbers]);
  const pendingFigureReferences = useMemo(() => draftWorkspace.referenceNumbers
    ? getPendingFigureReferences(draft, draftWorkspace.referenceNumbers, figureNumbers) : [],
  [draft, draftWorkspace.referenceNumbers, figureNumbers]);
  const syncableFigureReferences = pendingFigureReferences.filter(({ newNumber }) => newNumber != null);
  const detachedFigureReferences = pendingFigureReferences.filter(({ newNumber }) => newNumber == null);
  const draftToSave = useMemo(() => draftSnapshotPayload(draft, coverMeta, genOptions, selectedTemplateId),
    [draft, coverMeta, genOptions, selectedTemplateId]);
  const draftSnapshot = useMemo(() => JSON.stringify(draftToSave), [draftToSave]);
  const draftDirty = draftSnapshot !== savedDraftSnapshot;
  const placeholders = useMemo(() => draft ? scanPlaceholders(draft) : [], [draft]);

  const estimatedTokens = useMemo(() => {
    const ctxTokens = guideMode && !validOutline ? 0 : contextDocs.reduce(
      (sum, doc) => sum + (useMockBackend && doc.extract_mode === 'summary' ? Math.round(doc.estimated_tokens * 0.35) : doc.estimated_tokens),
      0
    );
    const guideTokens = guideMode ? guides.reduce((sum, guide) => sum + guide.pages.reduce((tokens, page) =>
      tokens + (guide.selected_pages.includes(page.page_num) ? 420 + Math.ceil((page.text_excerpt || '').length * 1.2) : 0), 0), 0) : 0;
    return 680 + Math.round((title.length + extraInstruction.length) * 1.2) + ctxTokens + guideTokens + (1 + selectedRuleIds.length) * 320 + images.length * 420;
  }, [contextDocs, selectedRuleIds, images.length, title, extraInstruction, useMockBackend, guideMode, guides, validOutline]);

  const localPromptLayers = useMemo(() => {
    const toneSkill = skills.find((s) => s.id === selectedToneId);
    const activeRules = skills.filter((s) => selectedRuleIds.includes(s.id));
    return [
      {
        title: 'Layer 1 · 底层 JSON 协议',
        badge: '不可覆盖',
        content: guideMode ? '遵循确认后的大纲顺序、标题和结果图归属。指导书页面只用于规划任务。'
          : currentTemplate?.mode === 'template_slots'
          ? `[System · Layer 1]\n只填写原模版槽位，保留题干与结构。\n${(currentTemplate.slots_schema || []).filter((slot) => slot.enabled !== false).map((slot) => `- ${slot.slot_id}: ${slot.label}${slot.slot_hint ? `（${slot.slot_hint}）` : ''}`).join('\n')}`
          : '[System · Layer 1]\n严格输出符合 LabReportDraft Schema 的 JSON；图片仅通过 img_id 绑定至 steps[].figures[]；所有表格独立输出至 tables[]。',
      },
      {
        title: 'Layer 2 · 4 项结构硬开关',
        badge: '高优先级',
        content: [
          ...(guideMode ? [verbosity === 'concise' ? '每项用 2～4 句交代操作、现象和实测读数。' : '允许结合原理展开分析与误差讨论。'] : []),
          `- 图片数据提炼成表: ${genOptions.extract_image_data_to_table ? 'ON' : 'OFF'}`,
          `- 生成汇总表: ${genOptions.auto_generate_tables ? 'ON' : 'OFF'}`,
          `- 包含数学公式: ${genOptions.include_formulas ? 'ON' : 'OFF (覆盖公式类 Skill)'}`,
          `- 允许细分小标题: ${genOptions.allow_subheadings ? 'ON (仅限 ### 单层)' : 'OFF (禁止自创子标题)'}`,
          `- 允许按要求编写代码: ${genOptions.allow_ai_write_code ? `ON（目标语言/平台：${genOptions.preferred_code_language?.trim() || '按任务推断'}）` : 'OFF'}`,
        ].join('\n'),
      },
      {
        title: 'Layer 3 · 已装配写作 Skills',
        badge: `${1 + activeRules.length} 项生效`,
        content: [toneSkill, ...activeRules]
          .filter(Boolean)
          .map((sk) => `• [${sk.name}] ${sk.principles?.[0] || sk.description}`)
          .join('\n'),
      },
      {
        title: 'Layer 4 · 参考上下文注入',
        badge: guideMode ? `${selectedGuidePages} 页指导书` : `${contextDocs.length} 份文档`,
        content:
          guideMode ? (guides.filter((guide) => guide.selected_pages.length).map((guide) => `${guide.filename} · 第 ${guide.selected_pages.join('、')} 页`).join('\n') || '未选择指导书页面')
            : contextDocs.length > 0
            ? contextDocs
                .map((d) => `- 《${d.filename}》（${d.extract_mode === 'summary' ? '摘要模式' : '全文模式'}）`)
                .join('\n')
            : '（未上传参考上下文）',
      },
      {
        title: 'Layer 5 · 题目、指令与图片备注',
        badge: `${images.length} 张图`,
        content: `实验题目：${title}\n目标模版：${currentTemplate?.name || '未选择'}\n临时指令：${extraInstruction || '无'}\n图片清单：\n${images
          .map((im) => `  - ${im.img_id}: ${im.note || im.filename}${im.assigned_slot_id ? ` → ${im.assigned_slot_id}` : ''}`)
          .join('\n')}`,
      },
    ];
  }, [skills, selectedToneId, selectedRuleIds, genOptions, contextDocs, title, currentTemplate, extraInstruction, images, guideMode, guides, selectedGuidePages, verbosity]);

  const buildPlanPayload = () => ({
    title: title.trim(), template_id: selectedTemplateId, guides: selectedGuides,
    extra_notes: '', custom_instruction: extraInstruction,
    images: images.map(({ img_id, file_path, note, assigned_slot_id }) => ({ img_id, file_path, note,
      ...(scopedSlots ? { assigned_slot_id: imageSlots.some((slot) => slot.slot_id === assigned_slot_id) ? assigned_slot_id : null } : {}),
    })),
    code_assets: codeAssetPayload(codeAssets, scopedSlots ? codeSlots : null),
    generation_options: genOptions,
  });
  const planningInputs = JSON.stringify({ guideMode, payload: buildPlanPayload() });
  useEffect(() => { currentPlanningInputs.current = planningInputs; }, [planningInputs]);

  const buildGeneratePayload = useCallback(
    () => ({
      title: title.trim(),
      cover_meta: coverMeta,
      template_id: selectedTemplateId,
      generation_options: genOptions,
      skill_ids: [selectedToneId, ...selectedRuleIds].filter((id) => skills.some((skill) => skill.id === id)),
      context_ids: contextDocs.map((d) => d.context_id),
      extra_notes: '',
      custom_instruction: extraInstruction,
      images: images.map((im) => ({
        img_id: im.img_id, file_path: im.file_path, note: im.note,
        ...(!guideMode || scopedSlots ? { assigned_slot_id: imageSlots.some((slot) => slot.slot_id === im.assigned_slot_id) ? im.assigned_slot_id : null } : {}),
      })),
      code_assets: codeAssetPayload(codeAssets, codeSlots),
      ...(guideMode ? { mode: 'guide_planned', guides: selectedGuides, outline: retainedOutline(outline, images, codeAssets), verbosity }
        : { mode: currentTemplate?.mode === 'template_slots' ? 'template_slots' : 'standard' }),
    }),
    [title, coverMeta, selectedTemplateId, genOptions, selectedToneId, selectedRuleIds, skills, contextDocs, extraInstruction, images, imageSlots, guideMode, scopedSlots, selectedGuides, outline, verbosity, currentTemplate?.mode, codeAssets, codeSlots]
  );

  const openRefineConversation = (target, editorText, range) => {
    if (target.kind === 'code' && !editorText) {
      showToast('空白代码块可先填写源码，或使用「编写代码」新建。', 'info');
      return;
    }
    const sessionId = `refine_${++refineSequence.current}`;
    setDraftWorkspace((current) => {
      const path = refineTargetPath(current.draft, target);
      const source = path && valueAtPath(current.draft, path);
      if (typeof source !== 'string') return current;
      const selected = editorRefineRange(source, editorText, range) || refineSelection(source);
      const previous = Array.from(current.refineSessions.values()).findLast((session) =>
        session.target.fieldId === target.fieldId && session.sourceBlock === source && session.scope === selected.scope
        && session.range.start === selected.start && session.range.end === selected.end);
      if (previous) {
        const workspace = updateRefineSession(current, previous.id, (session) =>
          session.targetLabel === target.label && session.target.language === target.language
            ? session : { ...session, target, targetLabel: target.label });
        return { ...workspace, activeRefineId: previous.id };
      }
      const session = createRefineSession(sessionId, target, source, selected);
      return { ...current, activeRefineId: sessionId, refineSessions: new Map(current.refineSessions).set(sessionId, session) };
    });
    requestAnimationFrame(() => refineComposer.current?.focus({ preventScroll: true }));
  };

  const openCodeAuthoring = (parent) => {
    const sessionId = `refine_${++refineSequence.current}`;
    const codeId = `code_ai_${crypto.randomUUID().replaceAll('-', '')}`;
    const language = genOptions.preferred_code_language?.trim() || '';
    setDraftWorkspace((current) => {
      if (!allowsCodeIn(current.draft, parent)) return current;
      const pending = Array.from(current.refineSessions.values()).findLast(({ target, applied }) =>
        target.authoring && !applied && target.parent.fieldId === parent.fieldId && target.language === language);
      if (pending) {
        const updated = updateRefineSession(current, pending.id, (existing) => ({ ...existing,
          target: { ...existing.target, parent, label: parent.label }, targetLabel: parent.label,
        }));
        return { ...updated, activeRefineId: pending.id };
      }
      const target = { id: codeId, kind: 'code', fieldId: codeFieldId(parent.fieldId, codeId), label: parent.label,
        parent, authoring: true, language };
      const session = createRefineSession(sessionId, target, '', refineSelection(''));
      return { ...current, activeRefineId: sessionId, refineSessions: new Map(current.refineSessions).set(sessionId, session) };
    });
    requestAnimationFrame(() => refineComposer.current?.focus({ preventScroll: true }));
  };

  const closeRefineConversation = useCallback(() => setDraftWorkspace((current) => {
    const session = current.refineSessions.get(current.activeRefineId);
    if (!session) return current;
    if (session.target.authoring) return { ...current, activeRefineId: null, refineFocus: { target: session.target.parent } };
    return { ...current, activeRefineId: null,
      refineFocus: { target: session.target, text: session.sourceBlock, range: session.scope === 'selection' ? session.range : null } };
  }), []);

  const editActiveRefineSession = (updater) => setDraftWorkspace((current) =>
    updateRefineSession(current, current.activeRefineId, updater));

  const selectParagraphRefineSession = (id) => setDraftWorkspace((current) => {
    const source = current.refineSessions.get(current.activeRefineId);
    const target = current.refineSessions.get(id);
    return source && target && source.target.fieldId === target.target.fieldId
      ? { ...current, activeRefineId: id } : current;
  });

  const sendRefineMessage = async (instruction) => {
    const session = activeRefineSession;
    const message = instruction.trim();
    if (!session || !message || refineRequests.current.has(session.id)) return;
    const turn = beginRefineTurn(session, message);
    const skillIds = [selectedToneId, ...selectedRuleIds].filter((id) =>
      skills.some((skill) => skill.id === id && skill.stage?.includes('refine')));
    const materials = {
      draftId: draft.draft_id, guides: selectedGuides, contextIds: contextDocs.map(({ context_id }) => context_id),
      sectionContext: buildSectionContext(draft, session.target, outline, currentSlotRules),
    };
    const payload = makeRefineChatRequest(turn, genOptions, skillIds, draft.verbosity || 'concise', materials);
    refineRequests.current.add(session.id);
    setDraftWorkspace((current) => updateRefineSession(current, session.id, () => turn));
    try {
      const config = savedApiSettings.current;
      const mockRoute = useMockBackend ? mockProviderRoute(config, payload.target_type === 'code' ? 'code' : 'text') : null;
      const result = useMockBackend
        ? await new Promise((resolve) => setTimeout(() => resolve(mockRefineChat(payload)), 220))
        : await apiClient.refineChat(payload);
      const routed = mockRoute ? { ...result, provider_used: mockRoute.provider, model_used: mockRoute.model } : {
        ...result,
        provider_used: result.provider_used || (useMockBackend ? '' : legacyRefineProvider(config, result.model_used)),
      };
      setDraftWorkspace((current) => updateRefineSession(current, session.id, (pending) => finishRefineTurn(pending, routed)));
    } catch (error) {
      setDraftWorkspace((current) => updateRefineSession(current, session.id, (pending) => ({
        ...pending, loading: false, error: error.message, errorDetail: error.detail ?? null,
      })));
    } finally {
      refineRequests.current.delete(session.id);
    }
  };

  const applyRefineConversation = (useManualEdit) => {
    const id = activeRefineSession?.id;
    const expiresAt = Date.now() + 30000;
    setDraftWorkspace((current) => {
      if (current.activeRefineId !== id) return current;
      const session = current.refineSessions.get(id);
      if (!session) return current;
      const candidate = getRefineCandidate(session, useManualEdit);
      if (candidate === null) return current;
      if (session.target.authoring) {
        const { target } = session;
        const collection = codeCollectionPath(current.draft, target.parent);
        if (!candidate.trim() || !collection || !allowsCodeIn(current.draft, target.parent)) return current;
        const blocks = valueAtPath(current.draft, collection) || [];
        if (blocks.some((block) => block.code_id === target.id)) return current;
        const messages = session.chatHistory.filter(({ role }) => role === 'user').map(({ content }) => content);
        const sectionContext = buildSectionContext(current.draft, target, outline, currentSlotRules);
        const language = authoredCodeLanguage(target.language, [...messages, sectionContext].join('\n'), candidate);
        const block = newAuthoredCodeBlock(candidate, language, target.id);
        const next = updateRefineSession(current, id, (previous) => ({ ...previous, applied: true }));
        return { ...next, activeRefineId: null, draft: updateAtPath(current.draft, collection, [...blocks, block]),
          refineFocus: { target, text: candidate, range: null },
          refineUndo: new Map(current.refineUndo).set(target.fieldId, { after: candidate, expiresAt, created: block }),
          refineSave: {},
        };
      }
      const path = refineTargetPath(current.draft, session.target);
      const before = path && valueAtPath(current.draft, path);
      const result = prepareRefineReplacement(session, before, candidate);
      if (result.error) return updateRefineSession(current, id, (previous) => ({ ...previous, applyError: result.error }));
      const next = { ...current, activeRefineId: null, refineFocus: { target: session.target, text: result.text, range: result.range } };
      if (result.text === before) return next;
      const sourcePath = session.target.kind === 'code' ? [...path.slice(0, -1), 'source_mode'] : null;
      const sourceMode = sourcePath && valueAtPath(current.draft, sourcePath);
      const changed = updateAtPath(current.draft, path, result.text);
      const snapshot = { before, after: result.text, expiresAt, sourceMode };
      return { ...next, draft: sourcePath && sourceMode !== 'ai_generated' ? updateAtPath(changed, sourcePath, 'manual') : changed,
        refineUndo: new Map(current.refineUndo).set(session.target.fieldId, snapshot), refineSave: {} };
    });
  };

  const undoRefineReplacement = (target) => {
    const snapshot = draftWorkspace.refineUndo.get(target.fieldId);
    const path = refineTargetPath(draft, target);
    if (!snapshot || !path || snapshot.expiresAt <= Date.now()) return;
    const matches = (draft, path) => snapshot.created ? valueAtPath(draft, path.slice(0, -1)) === snapshot.created
      : valueAtPath(draft, path) === snapshot.after;
    if (!matches(draft, path)) {
      showToast(target.kind === 'code' ? '代码已再次编辑，请在编辑器中核对所需内容。' : '正文已再次编辑，请在正文中核对所需内容。', 'info');
      return;
    }
    setDraftWorkspace((current) => {
      const currentPath = refineTargetPath(current.draft, target);
      if (!currentPath || !matches(current.draft, currentPath)
        || current.refineUndo.get(target.fieldId) !== snapshot) return current;
      const refineUndo = new Map(current.refineUndo);
      refineUndo.delete(target.fieldId);
      if (snapshot.created) {
        const collection = currentPath.slice(0, -2);
        const blocks = valueAtPath(current.draft, collection).filter((block) => block.code_id !== target.id);
        return { ...current, draft: updateAtPath(current.draft, collection, blocks), refineUndo, refineSave: {} };
      }
      const restored = updateAtPath(current.draft, currentPath, snapshot.before);
      const sourcePath = snapshot.sourceMode ? [...currentPath.slice(0, -1), 'source_mode'] : null;
      return { ...current, draft: sourcePath ? updateAtPath(restored, sourcePath, snapshot.sourceMode) : restored, refineUndo, refineSave: {} };
    });
  };

  useEffect(() => {
    const focus = draftWorkspace.refineFocus;
    if (!focus) return;
    if (focus.target.kind === 'section' && !fieldRefs.current[focus.target.fieldId]) {
      setPreviewSections((sections) => ({ ...sections, [focus.target.id]: false }));
    }
    const frame = requestAnimationFrame(() => {
      const element = fieldRefs.current[focus.target.fieldId];
      if (!element) return;
      element.focus({ preventScroll: true });
      if (focus.range && element.value === normalizedEditorText(focus.text)) {
        element.setSelectionRange(normalizedEditorText(focus.text.slice(0, focus.range.start)).length,
          normalizedEditorText(focus.text.slice(0, focus.range.end)).length);
      }
    });
    return () => cancelAnimationFrame(frame);
  }, [draftWorkspace.refineFocus]);

  // ---------------- 全局快捷键 ----------------
  const handleSaveDraftSnapshot = useCallback(async (quiet) => {
    const background = quiet === true;
    const refinement = quiet === 'refine';
    if (!draftToSave || (background && !draftDirty)) return;
    if (useMockBackend) {
      const time = new Date().toTimeString().slice(0, 8);
      setSavedDraftSnapshot(draftSnapshot);
      setLastSavedTime(time);
      if (!background && !refinement) showToast(`草稿快照已保存 (${time})`, 'success');
      return;
    }
    const owner = remoteDraft.current;
    if (owner?.client !== apiClient || owner.id !== draftToSave.draft_id) {
      if (!background) showToast('请先生成或载入草稿', 'info');
      return;
    }
    if (background && pendingDraftSave.current) return;
    while (pendingDraftSave.current) {
      await pendingDraftSave.current.catch(() => {});
      if (remoteDraft.current !== owner) return;
    }
    const write = apiClient.saveDraft(draftToSave);
    pendingDraftSave.current = write;
    try {
      const saved = await write;
      if (remoteDraft.current !== owner) return;
      setSavedDraftSnapshot(draftSnapshot);
      const time = new Date(saved.updated_at).toTimeString().slice(0, 8);
      setLastSavedTime(time);
      if (!background && !refinement) showToast(`草稿快照已保存 (${time})`, 'success');
    } catch (err) {
      if (!background) showToast(`保存草稿失败：${err.message}`, 'info');
    } finally {
      if (pendingDraftSave.current === write) pendingDraftSave.current = null;
    }
  }, [useMockBackend, apiClient, draftToSave, draftDirty, draftSnapshot, showToast]);

  useEffect(() => { autosave.current = handleSaveDraftSnapshot; }, [handleSaveDraftSnapshot]);

  useEffect(() => {
    const marker = draftWorkspace.refineSave;
    if (!marker || savedRefineMarker.current === marker) return;
    savedRefineMarker.current = marker;
    void handleSaveDraftSnapshot('refine');
  }, [draftWorkspace.refineSave, handleSaveDraftSnapshot]);

  useEffect(() => {
    if (activeNav !== 'workspace' || currentStep !== 2) return;
    const timer = setInterval(() => autosave.current?.(true), 15000);
    return () => clearInterval(timer);
  }, [activeNav, currentStep]);

  const handleLoadDraft = async (id) => {
    if (!useMockBackend) {
      const pending = apiClient.getDraft(id);
      draftLoad.current = pending;
      try {
        const restored = await pending;
        const figures = await apiClient.loadDraftImages(restored);
        if (draftLoad.current !== pending) return;
        remoteDraft.current = { client: apiClient, id };
        setDraft(restored);
        setSavedDraftSnapshot(JSON.stringify(draftSnapshotPayload(restored, restored.cover_meta, restored.generation_options, restored.template_id)));
        setExportedFilesState([]);
        setLatexErrorDetail(null);
        setDemoLatexError(false);
        setImages(figures);
        const restoredCode = restoreDraftCodeAssets(restored);
        codeUploadRequest.current = null;
        setCodeUploading(false);
        setCodeAssets(restoredCode.assets);
        setTitle(restored.title);
        setSelectedPresetId('');
        setSelectedTemplateId(restored.template_id);
        setCoverMeta(restored.cover_meta);
        setGenOptions(restored.generation_options);
        guideUploadRequest.current = null;
        setGuideUploadPending(false);
        setGuides([]);
        setPickingGuideId('');
        const restoredOutline = draftOutlineItems(restored);
        setGuideModeOverride(restored.mode === 'guide_planned' || restoredOutline.length > 0);
        setVerbosity(restored.verbosity || 'concise');
        setOutline(restoredOutline.map((section) => ({
          section_id: section.section_id, title: section.title, level: section.level,
          target_slot_id: section.target_slot_id ?? null,
          requirement_summary: '', assigned_img_ids: (section.figures || []).map((figure) => figure.img_id),
          assigned_code_ids: restoredCode.bySection.get(section.section_id) || [],
          needs_table: Boolean(section.tables?.length),
        })));
        setOutputFormats(defaultOutputFormats(templates.find((template) => template.id === restored.template_id)));
        setLastSavedTime(new Date(restored.updated_at).toTimeString().slice(0, 8));
      } catch (err) {
        if (draftLoad.current === pending) showToast(`载入草稿失败：${err.message}`, 'info');
        return;
      }
    }
    setActiveNav('workspace');
    setCurrentStep(2);
  };

  const handleDeleteDraft = async (item) => {
    if (!window.confirm(`删除草稿「${item.title}」？`)) return;
    const owner = remoteDraft.current?.id === item.draft_id ? remoteDraft.current : null;
    if (owner) remoteDraft.current = null;
    try {
      if (!useMockBackend) {
        await pendingDraftSave.current?.catch(() => {});
        await apiClient.deleteDraft(item.draft_id);
      }
      setHistoryList((items) => items.filter((draftItem) => draftItem.draft_id !== item.draft_id));
      if (owner) setCurrentStep(1);
    } catch (err) {
      if (owner && !remoteDraft.current) remoteDraft.current = owner;
      showToast(`删除草稿失败：${err.message}`, 'info');
    }
  };

  useEffect(() => {
    const handleKeyDown = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
        e.preventDefault();
        handleSaveDraftSnapshot();
      }
      if (e.key === 'Escape') {
        closeRefineConversation();
        setLightboxImg(null);
        setShowPromptDrawer(false);
        setShowSavePresetModal(false);
        setShowExportWarnModal(false);
        setPlaceholderAction(null);
        setPreviewExportFile(null);
        setTplWizard((p) => ({ ...p, open: false }));
        setRefineModal((p) => ({ ...p, open: false }));
      }
    };

    const handlePaste = (e) => {
      if (activeNav !== 'workspace' || currentStep !== 1) return;
      const items = e.clipboardData?.items;
      if (!items) return;
      const pastedFiles = [];
      for (const item of items) {
        if (item.type.startsWith('image/')) {
          const f = item.getAsFile();
          if (f) pastedFiles.push(f);
        }
      }
      if (pastedFiles.length) handleUploadImageFiles(pastedFiles);
    };

    window.addEventListener('keydown', handleKeyDown);
    window.addEventListener('paste', handlePaste);
    return () => {
      window.removeEventListener('keydown', handleKeyDown);
      window.removeEventListener('paste', handlePaste);
    };
  }, [activeNav, currentStep, closeRefineConversation, handleSaveDraftSnapshot]);

  // ---------------- Step 1 交互 ----------------
  const handleSelectPreset = (presetId) => {
    setSelectedPresetId(presetId);
    const p = presets.find((item) => item.preset_id === presetId);
    if (!p) return;
    handleTemplateChange(p.template_id);
    setOutputFormats(defaultOutputFormats(templates.find((t) => t.id === p.template_id)));
    setGenOptions({ ...p.generation_options });
    const toneIds = skills.filter((s) => s.category === 'tone').map((s) => s.id);
    const matchedTone = p.skill_ids.find((id) => toneIds.includes(id)) || 'academic-plain-deai';
    setSelectedToneId(matchedTone);
    setSelectedRuleIds(p.skill_ids.filter((id) => skills.some((skill) => skill.id === id && skill.category !== 'tone')));
    setCoverMeta((prev) => ({ ...prev, ...p.cover_meta }));
    setContextDocs((current) => p.context_ids.map((id) =>
      current.find((doc) => doc.context_id === id) || knownContexts.current.get(id) ||
      { context_id: id, filename: id, estimated_tokens: 0 }
    ));
    showToast(`已切换课程预设「${p.name}」`, 'success');
  };

  const handleSaveNewPreset = async () => {
    const trimmed = newPresetName.trim();
    if (!trimmed) return;
    const nextPreset = {
      preset_id: editingPresetId || `preset_custom_${Date.now()}`,
      name: trimmed,
      template_id: selectedTemplateId,
      generation_options: { ...genOptions },
      skill_ids: [selectedToneId, ...selectedRuleIds].filter((id) => skills.some((skill) => skill.id === id)),
      context_ids: contextDocs.map((d) => d.context_id),
      cover_meta: { ...coverMeta },
    };
    try {
      const saved = useMockBackend ? nextPreset : await apiClient.savePreset(nextPreset);
      setPresets((prev) => prev.some((item) => item.preset_id === saved.preset_id)
        ? prev.map((item) => item.preset_id === saved.preset_id ? saved : item)
        : [...prev, saved]);
    } catch (err) {
      showToast(`保存预设失败：${err.message}`, 'info');
      return;
    }
    setSelectedPresetId(nextPreset.preset_id);
    setEditingPresetId('');
    setNewPresetName('');
    setShowSavePresetModal(false);
    showToast(`已保存课程预设「${trimmed}」`, 'success');
  };

  const handleDeleteSelectedPreset = async () => {
    const preset = presets.find((item) => item.preset_id === selectedPresetId);
    if (!preset || !window.confirm(`删除课程预设「${preset.name}」？`)) return;
    try {
      if (!useMockBackend) await apiClient.deletePreset(preset.preset_id);
      setPresets((items) => items.filter((item) => item.preset_id !== preset.preset_id));
      setSelectedPresetId('');
    } catch (err) {
      showToast(`删除预设失败：${err.message}`, 'info');
    }
  };

  const handleTemplateChange = (tplId) => {
    setSelectedTemplateId(tplId);
    const tpl = templates.find((t) => t.id === tplId);
    if (!tpl) return;
    if (tplId !== selectedTemplateId) {
      setImages((current) => current.map((image) => ({ ...image, assigned_slot_id: null })));
      setGuideModeOverride(null);
      setOutline([]);
    }
    if (tpl.engine !== 'latex') {
      setOutputFormats((prev) => ({
        ...prev,
        tex: false,
        docx: tpl.engine === 'doc_native' ? prev.docx : templateEngine === 'doc_native' || prev.docx,
      }));
      if (tpl.layout_type === 'table') setGenOptions((prev) => ({ ...prev, allow_subheadings: false }));
    } else {
      setOutputFormats((prev) => ({ ...prev, pdf: true, tex: true }));
      setGenOptions((prev) => ({ ...prev, include_formulas: true, allow_subheadings: true }));
    }
  };

  const handleUploadImageFiles = async (fileList) => {
    const arr = Array.from(fileList || []).filter((file) =>
      file.type.startsWith('image/') || /\.(?:jpe?g|png|gif|webp|bmp|tiff?)$/i.test(file.name)
    );
    if (!arr.length) return;
    if (!useMockBackend) {
      try {
        const uploaded = await apiClient.uploadImages(arr);
        setImages((prev) => [...prev, ...uploaded]);
        showToast(`已上传 ${uploaded.length} 张实验图片至后端`, 'success');
        return;
      } catch (err) {
        showToast(`上传失败：${err.message}`, 'info');
        return;
      }
    }
    arr.forEach((file) => {
      const reader = new FileReader();
      reader.onload = (ev) => {
        const imgId = `img_${crypto.randomUUID().replaceAll('-', '')}`;
        setImages((prev) => {
          return [
            ...prev,
            {
              img_id: imgId,
              filename: file.name,
              file_path: `data/drafts/uploads/${imgId}.png`,
              note: file.name.replace(/\.[^.]+$/, ''),
              preview_url: ev.target.result,
            },
          ];
        });
      };
      reader.readAsDataURL(file);
    });
    showToast(`已添加 ${arr.length} 张实验过程图片`, 'success');
  };

  const handleUploadContextFile = async (fileList) => {
    const file = fileList?.[0];
    if (!file) return;
    if (!useMockBackend) {
      try {
        const info = await apiClient.parseContext(file, contextUploadMode);
        contextSources.current.set(info.context_id, file);
        knownContexts.current.set(info.context_id, info);
        setContextDocs((prev) => prev.some((doc) => doc.context_id === info.context_id) ? prev : [...prev, info]);
        showToast(`已解析上下文「${info.filename}」`, 'success');
        return;
      } catch (err) {
        showToast(`解析失败：${err.message}`, 'info');
        return;
      }
    }
    const chars = Math.max(900, Math.round(file.size / 3));
    const tokens = Math.round(chars * 0.65);
    setContextDocs((prev) => [
      ...prev,
      {
        context_id: `ctx_${Date.now()}`,
        filename: file.name,
        char_count: chars,
        estimated_tokens: tokens,
        extract_mode: contextUploadMode,
      },
    ]);
    showToast(`已解析参考文档「${file.name}」`, 'success');
  };

  const handleContextModeChange = async (doc) => {
    const mode = doc.extract_mode === 'summary' ? 'full' : 'summary';
    if (useMockBackend) {
      setContextDocs((items) => items.map((item) => item.context_id === doc.context_id ? { ...item, extract_mode: mode } : item));
      return;
    }
    const file = contextSources.current.get(doc.context_id);
    if (!file) return;
    try {
      const cached = [...contextSources.current.keys()].find((id) =>
        contextSources.current.get(id) === file && knownContexts.current.get(id)?.extract_mode === mode
      );
      const next = cached ? knownContexts.current.get(cached) : await apiClient.parseContext(file, mode);
      contextSources.current.set(next.context_id, file);
      knownContexts.current.set(next.context_id, next);
      setContextDocs((items) => [...new Map(
        items.map((item) => item.context_id === doc.context_id ? next : item).map((item) => [item.context_id, item])
      ).values()]);
    } catch (error) {
      showToast(`切换提取模式失败：${error.message}`, 'info');
    }
  };

  const handleGuideUpload = async (file) => {
    const request = Symbol('guide-upload');
    guideUploadRequest.current = request;
    setGuideUploadPending(true);
    try {
      let item;
      if (useMockBackend) {
        const fileType = file.name.split('.').at(-1)?.toLowerCase();
        const isImage = ['jpg', 'jpeg', 'png'].includes(fileType);
        const thumbnail = isImage ? await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result);
          reader.onerror = () => reject(new Error('无法读取图片。'));
          reader.readAsDataURL(file);
        }) : '';
        item = { guide_id: `guide_${crypto.randomUUID()}`, filename: file.name, file_type: fileType, page_count: isImage ? 1 : 3,
          pages: Array.from({ length: isImage ? 1 : 3 }, (_, index) => ({ page_num: index + 1, thumbnail_url: thumbnail, text_excerpt: isImage ? '' : '演示页' })),
          warnings: isImage ? [] : ['演示模式展示三个示例页。'],
        };
      } else {
        item = await apiClient.uploadGuide(file);
      }
      if (guideUploadRequest.current !== request) return;
      const selectedPages = item.page_count === 1 ? item.pages.map(({ page_num }) => page_num) : [];
      setGuides((previous) => [...previous.filter((guide) => guide.guide_id !== item.guide_id), { ...item, selected_pages: selectedPages }]);
      if (item.page_count > 1) setPickingGuideId(item.guide_id);
      showToast(`已上传指导书「${item.filename}」`, 'success');
    } catch (error) {
      if (guideUploadRequest.current === request) showToast(`上传指导书失败：${error.message}`, 'info');
    } finally {
      if (guideUploadRequest.current === request) {
        guideUploadRequest.current = null;
        setGuideUploadPending(false);
      }
    }
  };

  const handlePlanOutline = async () => {
    if (!title.trim() || !currentTemplate || !selectedGuidePages || planning) return;
    setPlanning(true);
    try {
      const result = useMockBackend ? { outline: previewMockOutline(images, codeAssets, scopedSlots) } : await apiClient.planOutline(buildPlanPayload());
      if (currentPlanningInputs.current !== planningInputs) {
        showToast('规划期间素材已变更，请按当前素材重新规划。', 'info');
        return;
      }
      setOutline(retainedOutline(result.outline ?? [], images, codeAssets));
      showToast(result.outline?.length ? '大纲已生成，请核对任务及素材归属。' : '所选页面未识别到任务，可手动新增。', 'info');
    } catch (error) {
      showToast(`大纲规划失败：${error.message}`, 'info');
    } finally {
      setPlanning(false);
    }
  };

  const handleOpenPromptPreview = async () => {
    setShowPromptDrawer(true);
    if (useMockBackend) return;
    setRemotePrompt(null);
    setPromptError('');
    const pending = guideMode && !validOutline
      ? apiClient.planOutline({ ...buildPlanPayload(), dry_run: true })
      : apiClient.previewPrompt(buildGeneratePayload());
    promptRequest.current = pending;
    try {
      const preview = await pending;
      if (promptRequest.current === pending) setRemotePrompt(preview);
    } catch (error) {
      if (promptRequest.current === pending) setPromptError(`Prompt 预览失败：${error.message}`);
    }
  };

  const handleStartGenerate = async () => {
    if (!title.trim() || !currentTemplate || (guideMode && !validOutline)) return;
    setPlaceholderAction(null);
    setCurrentPlaceholderIdx(0);
    setGeneratingState({ open: true, stage: 1 });
    if (!useMockBackend) {
      try {
        setGeneratingState({ open: true, stage: 2 });
        const res = await apiClient.generateDraft(buildGeneratePayload());
        setGeneratingState({ open: false, stage: 0 });
        if (!res.draft) throw new Error('后端未返回草稿。');
        remoteDraft.current = { client: apiClient, id: res.draft.draft_id };
        setDraft(res.draft);
        setSavedDraftSnapshot(JSON.stringify(draftSnapshotPayload(res.draft, coverMeta, genOptions, selectedTemplateId)));
        setExportedFilesState([]);
        setLatexErrorDetail(null);
        setDemoLatexError(false);
        setLastSavedTime(new Date(res.draft.updated_at).toTimeString().slice(0, 8));
        setCurrentStep(2);
        showToast('已从后端生成结构化草稿', 'success');
      } catch (err) {
        setGeneratingState({ open: false, stage: 0 });
        showToast(`生成草稿失败：${err.message}`, 'info');
      }
      return;
    }

    const request = buildGeneratePayload();
    const generated = attachMockCodeAssets(buildMockDraft(request, currentTemplate), request);
    setTimeout(() => setGeneratingState({ open: true, stage: 2 }), 450);
    setTimeout(() => setGeneratingState({ open: true, stage: 3 }), 950);
    setTimeout(() => {
      setGeneratingState({ open: false, stage: 0 });
      setDraft(generated);
      setSavedDraftSnapshot(JSON.stringify(draftSnapshotPayload(generated, coverMeta, genOptions, selectedTemplateId)));
      setExportedFilesState([]);
      setDemoLatexError(false);
      setCurrentStep(2);
      showToast('结构化草稿已生成，请核对高亮占位符与实测读数', 'success');
    }, 1450);
  };

  const handleCodeUpload = async (files) => {
    if (!files.length || codeUploadRequest.current) return;
    const request = {};
    codeUploadRequest.current = request;
    setCodeUploading(true);
    try {
      let received;
      if (useMockBackend) {
        const extensions = new Set(sourceAccept.split(','));
        received = await Promise.all(files.map(async (file) => {
          const suffix = /\.[^.]+$/.exec(file.name)?.[0]?.toLowerCase();
          if (!extensions.has(suffix)) throw new Error(`不支持读取 ${file.name}`);
          return newCodeAsset({ filename: file.name, language: sourceLanguage(file.name), raw_code: decodeSource(await file.arrayBuffer()) });
        }));
      } else {
        const uploaded = await apiClient.uploadCode(files);
        received = uploaded.map((asset) => ({ ...asset, insert_mode: 'verbatim', assigned_target_id: null, note: '', uploaded: true }));
      }
      if (codeUploadRequest.current !== request) return;
      setCodeAssets((current) => [...current, ...received]);
      showToast(`已添加 ${received.length} 份源码`, 'success');
    } catch (error) {
      if (codeUploadRequest.current === request) showToast(`源码读取失败：${error.message}`, 'info');
    } finally {
      if (codeUploadRequest.current === request) {
        codeUploadRequest.current = null;
        setCodeUploading(false);
      }
    }
  };

  // ---------------- Step 2 交互 ----------------
  const jumpToPlaceholder = (ph) => {
    if (ph.sectionKey) setPreviewSections((p) => ({ ...p, [ph.sectionKey]: false }));
    setPlaceholderAction({ ph, sourceDraft: draft, replacement: '' });
    requestAnimationFrame(() => {
      const targetEl = fieldRefs.current[ph.fieldId];
      if (!targetEl) return;
      targetEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
      setHighlightedFieldId(ph.fieldId);
      targetEl.focus({ preventScroll: true });
      if (typeof targetEl.setSelectionRange === 'function') targetEl.setSelectionRange(
        normalizedEditorText(ph.original.slice(0, ph.start)).length,
        normalizedEditorText(ph.original.slice(0, ph.end)).length,
      );
    });
    setTimeout(() => setHighlightedFieldId((cur) => (cur === ph.fieldId ? null : cur)), 1600);
  };

  const applyPlaceholderEdit = (replacement) => {
    if (!placeholderAction) return;
    const { ph, sourceDraft } = placeholderAction;
    setDraft((current) => {
      const original = valueAtPath(current, ph.path);
      if (current !== sourceDraft || original !== ph.original) return current;
      const changed = updateAtPath(current, ph.path, original.slice(0, ph.start) + replacement + original.slice(ph.end));
      if (ph.path.at(-1) !== 'code') return changed;
      const sourcePath = [...ph.path.slice(0, -1), 'source_mode'];
      return valueAtPath(current, sourcePath) === 'ai_generated' ? changed : updateAtPath(changed, sourcePath, 'manual');
    });
    setPlaceholderAction(null);
  };

  const updateSlot = (slotId, transform) => {
    setDraft((current) => ({
      ...current, slots: current.slots.map((slot) => slot.slot_id === slotId ? transform(slot) : slot),
    }));
  };

  const updatePlannedSection = (sectionId, transform) => setDraft((current) => {
    if (current?.mode !== 'guide_planned') return current;
    return { ...current, planned_sections: current.planned_sections.map((section) =>
      section.section_id === sectionId ? transform(section) : section) };
  });

  const moveFigure = (sourceId, imgId, targetId, placement) => setDraftWorkspace((current) => {
    if (!current.draft) return current;
    if (targetId !== 'pool' && !acceptsImageDrop(getFigureContainers(current.draft).find(({ id }) => id === targetId))) return current;
    const usesPool = sourceId === 'pool' || targetId === 'pool';
    const pool = usesPool ? poolFiguresFor(current, imagesById, getFigureNumbers(current.draft)) : [];
    const poolIds = pool.map(({ img_id }) => img_id);
    if (targetId === 'pool' && placement && !poolIds.includes(placement.imgId)) return current;

    if (sourceId === 'pool' && targetId === 'pool') {
      const poolOrder = reorderFigureIds(poolIds, imgId, placement);
      if (poolOrder === poolIds) return current;
      return withFigureOrder({ ...current, poolOrder }, renumberDraftFigures(current.draft));
    }

    const figure = sourceId === 'pool' ? pool.find(({ img_id }) => img_id === imgId) : undefined;
    const result = moveDraftFigure(current.draft, { sourceId, imgId, targetId, placement, figure });
    if (!result) return current;
    if (!usesPool) return withFigureOrder(current, result.draft);

    const poolCaptions = new Map(current.poolCaptions);
    let poolOrder;
    if (targetId === 'pool') {
      poolCaptions.set(imgId, result.movedFigure.caption);
      poolOrder = reorderFigureIds([...poolIds, imgId], imgId, placement);
    } else {
      poolCaptions.delete(imgId);
      poolOrder = poolIds.filter((id) => id !== imgId);
    }
    return withFigureOrder({ ...current, poolOrder, poolCaptions }, result.draft);
  });

  const figureDrag = useFigureDrag(moveFigure);

  const editPoolCaption = (imgId, caption) => setDraftWorkspace((current) => {
    const poolCaptions = new Map(current.poolCaptions).set(imgId, caption);
    return { ...current, poolCaptions };
  });

  const resolveFigureReferences = (synchronize) => setDraftWorkspace((current) => {
    if (!current.referenceNumbers) return current;
    const changes = getPendingFigureReferences(current.draft, current.referenceNumbers, getFigureNumbers(current.draft));
    const updatedDraft = synchronize ? syncFigureReferences(current.draft, changes) : current.draft;
    return { ...current, draft: updatedDraft, referenceNumbers: null };
  });

  const showFigurePreview = (image) => {
    setLightboxImg(image);
    setLightboxZoom(1);
  };

  const handleNextPlaceholder = () => {
    if (!placeholders.length) return;
    const idx = currentPlaceholderIdx % placeholders.length;
    jumpToPlaceholder(placeholders[idx]);
    setCurrentPlaceholderIdx((idx + 1) % placeholders.length);
  };

  const runSkillRefine = async () => {
    if (refineModal.loading) return;
    const { sectionKey, sectionId, originalText } = refineModal;
    const finish = (updates) => setRefineModal((prev) =>
      prev.open && prev.loading && prev.sectionKey === sectionKey && prev.sectionId === sectionId && prev.originalText === originalText
        ? { ...prev, loading: false, ...updates }
        : prev
    );
    setRefineModal((prev) => ({ ...prev, loading: true, revisedText: '', extractedTables: [] }));
    if (!useMockBackend) {
      try {
        const res = await apiClient.refineSection({
          section_key: refineModal.sectionKey,
          original_text: refineModal.originalText,
          skill_ids: refineModal.skillId ? [refineModal.skillId] : [],
          generation_options: genOptions,
          instruction: sectionKey === 'planned_section'
            ? `本节标题为「${refineModal.sectionTitle}」。${draft.verbosity === 'concise' ? '正文保持 2～4 句。' : '保留本节必要的分析。'}\n${refineModal.instruction}`
            : refineModal.instruction,
          context_summary: contextDocs.filter((doc) => doc.preview_text)
            .map((doc) => `${doc.filename}\n${doc.preview_text}`).join('\n\n'),
        });
        finish({ revisedText: res.revised_text, extractedTables: res.extracted_tables });
        return;
      } catch (err) {
        finish({});
        showToast(`局部润色失败：${err.message}`, 'info');
        return;
      }
    }
    setTimeout(() => {
      finish({ revisedText: simulateSkillRefine(originalText, refineModal.skillId, refineModal.instruction, genOptions) });
    }, 550);
  };

  const refineDiff = useMemo(
    () => (refineModal.revisedText ? computeWordDiff(refineModal.originalText, refineModal.revisedText) : null),
    [refineModal.originalText, refineModal.revisedText]
  );

  // ---------------- Step 3 导出与自愈 ----------------
  const proceedToExport = async (overrideTemplateId) => {
    if (!draft) return;
    setShowExportWarnModal(false);
    const untitled = isPlannedDraft ? draft.planned_sections.find((section) => !section.title.trim()) : null;
    if (untitled) {
      fieldRefs.current[`${plannedFieldId(untitled.section_id)}_title`]?.focus();
      showToast('请填写所有任务标题后再导出。', 'info');
      return;
    }
    setLatexRepairSuccessMsg('');
    const tplId = lockedTemplate ? draft.template_id : overrideTemplateId || selectedTemplateId;
    const engine = templates.find((tpl) => tpl.id === tplId)?.engine;
    const formats = Object.entries(outputFormats)
      .filter(([key, enabled]) => enabled && (key !== 'tex' || engine === 'latex'))
      .map(([k]) => k);
    const finalFormats = formats.length ? formats : ['pdf'];

    if (!useMockBackend) {
      try {
        const res = await apiClient.exportReport({
          draft_id: draft.draft_id,
          draft: { ...draft, cover_meta: coverMeta, generation_options: genOptions, template_id: tplId },
          template_id: tplId,
          formats: finalFormats,
        });
        setCurrentStep(3);
        setLatexRepairAttempt(0);
        if (res.status === 'error' && res.latex_error) {
          setLatexErrorDetail(res.latex_error);
          setExportedFilesState([]);
          setDemoLatexError(true);
        } else {
          setLatexErrorDetail(null);
          setDemoLatexError(false);
          setExportedFilesState(res.files || []);
          showToast('成稿已渲染并输出至本地目录', 'success');
        }
      } catch (err) {
        showToast(`导出失败：${err.message}`, 'info');
      }
      return;
    }

    setExportedFilesState(
      finalFormats.map((ext) => ({
        format: ext,
        filename: `${draft.title}.${ext}`,
        path: `D:\\LabReportStudio\\data\\outputs\\${draft.title}.${ext}`,
        size_bytes: ext === 'pdf' ? 1290000 : ext === 'docx' ? 862000 : 18400,
        download_url: '#',
      }))
    );
    setCurrentStep(3);
    showToast('成稿已渲染并输出至本地目录', 'success');
  };

  const handleAiRepairLatex = async () => {
    if (repairingLatex || latexRepairAttempt >= 3) return;
    setRepairingLatex(true);
    if (!useMockBackend && latexErrorDetail) {
      try {
        const res = await apiClient.fixLatex({
          draft_id: draft.draft_id,
          broken_tex: latexErrorDetail.broken_tex,
          error_log: latexErrorDetail.log_tail,
          attempt: latexRepairAttempt + 1,
        });
        setRepairingLatex(false);
        setLatexRepairAttempt((n) => Math.min(3, n + 1));
        if (res.export_result.status === 'success') {
          setDemoLatexError(false);
          setLatexErrorDetail(null);
          setExportedFilesState(res.export_result.files || []);
          setLatexRepairSuccessMsg(`AI 自愈成功：${res.diff_summary}`);
        } else if (res.export_result.latex_error) {
          setLatexErrorDetail(res.export_result.latex_error);
          if (res.diff_summary) showToast(res.diff_summary, 'info');
        }
        return;
      } catch (err) {
        setRepairingLatex(false);
        showToast(`AI 自愈请求失败：${err.message}`, 'info');
        return;
      }
    }

    setTimeout(() => {
      setRepairingLatex(false);
      setLatexRepairAttempt((n) => Math.min(3, n + 1));
      setDemoLatexError(false);
      setLatexRepairSuccessMsg(
        'AI 自愈成功（第 1 轮）：已自动将第 48 行裸露数学变量 f_c = 1.54 kHz 包裹为 $f_{\\mathrm{c}} = 1.54\\,\\mathrm{kHz}$ 并转义 3.1\\%，二次 XeLaTeX 编译通过。'
      );
      showToast('XeLaTeX 报错已自动修复并重编译成功', 'success');
    }, 1000);
  };

  const handleDownloadExport = async (file) => {
    try {
      const response = await apiClient.getExportFile(file.download_url);
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement('a');
      link.href = url;
      link.download = file.filename;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      showToast(`下载失败：${error.message}`, 'error');
    }
  };

  const handleOpenExport = async (file, action) => {
    const message = action === 'open_file' ? `已打开文件 ${file.filename}` : '已打开所在本地文件夹';
    try {
      if (!useMockBackend) {
        await apiClient.openSystemPath(file.path, action);
      }
      showToast(useMockBackend ? `演示：${message}` : message, 'success');
    } catch (error) {
      showToast(`打开失败：${error.message}`, 'error');
    }
  };

  // ---------------- 自定义模版 3 步导入校准交互 ----------------
  const startTemplateImportParse = async () => {
    if (!tplWizard.name.trim() || (!useMockBackend && !tplWizard.file)) return;
    setTplWizard((p) => ({ ...p, step: 2 }));
    if (!useMockBackend && tplWizard.file) {
      try {
        const res = await apiClient.importTemplate(tplWizard.file, tplWizard.name.trim());
        setTplWizard((p) => ({
          ...p,
          step: 3,
          tempId: res.temp_id,
          engine: res.engine,
          mode: res.mode,
          originalExt: res.original_ext,
          schema: res.slots_schema || [],
          ignoredSlots: [],
          layoutType: res.layout_type,
          layoutMode: res.layout_mode ?? 'fine_slots',
          parseStrategy: res.parse_strategy,
          slots: res.detected_slots,
          warnings: res.warnings || [],
          previewImageUrl: res.preview_image_url || '',
        }));
        return;
      } catch (err) {
        setTplWizard((p) => ({ ...p, step: 1 }));
        showToast(`模版解析失败：${err.message}`, 'info');
        return;
      }
    }

    const fname = (tplWizard.file?.name || `${tplWizard.name}.docx`).toLowerCase();
    const originalExt = fname.split('.').at(-1);
    const isTex = fname.endsWith('.tex');
    const isPdf = fname.endsWith('.pdf');
    const isDoc = originalExt === 'doc';
    const useNativeDoc = isDoc && envStatus?.doc_native_com?.ok;
    setTimeout(() => {
      setTplWizard((p) => ({
        ...p,
        step: 3,
        tempId: `tmp_${Date.now()}`,
        engine: isTex ? 'latex' : useNativeDoc ? 'doc_native' : 'docx',
        mode: 'template_slots',
        originalExt,
        schema: isTex
          ? MOCK_TEMPLATE_SLOTS.filter((slot) => slot.accepts_images).map((slot) => ({ ...slot, slot_type: 'latex_anchor' }))
          : MOCK_TEMPLATE_SLOTS,
        ignoredSlots: [],
        layoutType: isTex ? 'paper' : 'table',
        layoutMode: 'fine_slots',
        parseStrategy: isTex ? 'latex_j2_convert' : isPdf ? 'pdf_vlm_recreate' : useNativeDoc ? 'doc_native_scan' : 'docx_skeleton',
        warnings: isPdf ? ['检测到多页 PDF 模版，已采用 VLM 版式复刻策略生成可自适应分页母版']
          : isDoc && !useNativeDoc ? [DOC_FALLBACK_WARNING] : [],
        slots: [
          { slot_key: 'T0_R1_C2', location_desc: '封面表 第1行第2列（实验题目右侧）', sample_text: '空白', mapped_field: 'title' },
          { slot_key: 'P08_AFTER', location_desc: '标题“一、实验目的”下方空段落', sample_text: '空白', mapped_field: 'objective' },
          { slot_key: 'P14_AFTER', location_desc: '标题“三、实验步骤与波形”下方区域', sample_text: '示例文字', mapped_field: 'steps' },
          { slot_key: 'T1_DATA', location_desc: '“四、数据分析与讨论”表格与正文区', sample_text: '空白表', mapped_field: 'data_analysis' },
        ],
      }));
    }, 850);
  };

  const confirmCustomTemplate = async () => {
    const payload = {
      temp_id: tplWizard.tempId,
      name: tplWizard.name.trim(),
      layout_type: tplWizard.layoutType,
      slot_mappings: tplWizard.mode === 'template_slots'
        ? tplWizard.ignoredSlots.map((slotKey) => ({ slot_key: slotKey, mapped_field: 'ignore' }))
        : tplWizard.slots.map((s) => ({ slot_key: s.slot_key, mapped_field: s.mapped_field })),
    };
    if (!useMockBackend) {
      try {
        const created = await apiClient.confirmTemplate(payload);
        updateManagedTemplate(created);
        setManagedTemplateId(created.id);
        setTplWizard((p) => ({ ...p, open: false }));
        showToast(`自定义模版「${created.name}」已保存`, 'success');
        return;
      } catch (err) {
        showToast(`保存模版失败：${err.message}`, 'info');
        return;
      }
    }
    const newTpl = {
      id: `custom_${Date.now()}`,
      name: `${tplWizard.name.trim()} (.${tplWizard.originalExt})`,
      engine: tplWizard.engine,
      mode: tplWizard.mode,
      original_ext: tplWizard.originalExt,
      slots_schema: tplWizard.schema.map((slot) => ({ ...slot, enabled: !tplWizard.ignoredSlots.includes(slot.slot_id) })),
      layout_type: tplWizard.layoutType,
      layout_mode: tplWizard.layoutMode,
      readonly: false,
      desc: `通过 ${tplWizard.parseStrategy} 解析并完成 ${tplWizard.slots.length} 处槽位校准的自定义模版。`,
      slots: tplWizard.slots.filter((s) => s.mapped_field !== 'ignore').map((s) => s.location_desc.slice(0, 10)),
    };
    updateManagedTemplate(newTpl);
    setManagedTemplateId(newTpl.id);
    setTplWizard((p) => ({ ...p, open: false }));
    showToast(`自定义模版「${newTpl.name}」已永久缓存至模版库`, 'success');
  };

  // ============================================================================
  // 5. 页面渲染器：Step 1 / Step 2 / Step 3 / 管理页
  // ============================================================================

  const renderFormatChoices = (template) => (
    <div className="grid gap-2 text-xs">
      {[
        ['pdf', 'PDF 成稿', 'PDF', 'bg-rose-100 text-rose-700'],
        ['docx', 'Word 文档', 'DOCX', 'bg-blue-100 text-blue-700'],
        ['doc', 'Word 97–2003', 'DOC', 'bg-blue-100 text-blue-700'],
        ['tex', '保留 .tex 源码', 'LaTeX', 'bg-teal-100 text-teal-700'],
      ].map(([format, label, badge, color]) => {
        const disabled = format === 'tex' && template?.engine !== 'latex';
        return (
          <label key={format} className={`flex items-center justify-between gap-3 ${disabled ? 'opacity-45' : 'cursor-pointer'}`}>
            <span className="flex items-center gap-2">
              <input
                type="checkbox"
                disabled={disabled}
                checked={!disabled && Boolean(outputFormats[format])}
                onChange={(e) => setOutputFormats((previous) => ({ ...previous, [format]: e.target.checked }))}
                className="rounded border-slate-300 text-blue-600"
              />
              {label}
            </span>
            <span className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${color}`}>{badge}</span>
          </label>
        );
      })}
    </div>
  );

  const renderStep1 = () => {
    const toneSkills = skills.filter((s) => s.category === 'tone');
    const ruleSkills = skills.filter((s) => s.category !== 'tone');
    return (
      <div className="flex flex-col h-[calc(100vh-56px)]">
        <div className="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-12 overflow-y-auto lg:overflow-hidden">
          <div className="lg:col-span-7 lg:overflow-y-auto p-5 space-y-4 border-r border-slate-200">
            {/* 1. 基本信息与模版 */}
            <section className="bg-white rounded-xl border border-slate-200 p-4 space-y-4">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-bold text-slate-900 flex items-center gap-2">
                  <span className="w-5 h-5 rounded-md bg-blue-100 text-blue-700 text-xs flex items-center justify-center font-bold">1</span>
                  基本信息与渲染模版
                </h2>
                <span className="text-xs text-slate-400">* 为必填项</span>
              </div>
              <div>
                <label htmlFor="experiment-title" className="block text-xs font-semibold text-slate-700 mb-1.5">
                  实验题目 <span className="text-red-500">*</span>
                </label>
                <input
                  id="experiment-title"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  className="w-full px-3 py-2 rounded-lg border border-slate-300 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                />
              </div>

              <div className="rounded-lg border border-slate-200 bg-slate-50/70">
                <button
                  type="button"
                  onClick={() => setCoverOpen((o) => !o)}
                  className="w-full px-3 py-2 flex items-center justify-between text-xs text-slate-700 hover:bg-slate-100/70 rounded-lg"
                >
                  <span className="font-medium flex items-center gap-1.5">
                    {coverOpen ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
                    封面元数据{(coverMeta.student_name || coverMeta.student_id || coverMeta.course_name) &&
                      `（${[coverMeta.student_name, coverMeta.student_id, coverMeta.course_name].filter(Boolean).join(' · ')}）`}
                  </span>
                  <span className="text-blue-600">{coverOpen ? '收起' : '展开'}</span>
                </button>
                {coverOpen && (
                  <div className="p-3 pt-1 grid grid-cols-2 sm:grid-cols-3 gap-2.5 border-t border-slate-200/80">
                    {COVER_FIELDS.map(([k, lbl]) => (
                      <div key={k}>
                        <label htmlFor={`workspace-cover-${k}`} className="block text-[11px] text-slate-500 mb-1">{lbl}</label>
                        <input
                          id={`workspace-cover-${k}`}
                          value={coverMeta[k] || ''}
                          onChange={(e) => setCoverMeta((p) => ({ ...p, [k]: e.target.value }))}
                          className="w-full px-2.5 py-1.5 rounded-md border border-slate-200 bg-white text-xs"
                        />
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-12 gap-3">
                <div className="sm:col-span-7 space-y-1.5">
                  <label className="block text-xs font-semibold text-slate-700">渲染模版</label>
                  {!templates.length && (
                    <p className="text-xs text-slate-500">{backendStatus === 'connecting' ? '正在加载模版…' : '暂无可用模版'}</p>
                  )}
                  {templates.map((tpl) => {
                    const active = tpl.id === selectedTemplateId;
                    return (
                      <button
                        key={tpl.id}
                        type="button"
                        onClick={() => handleTemplateChange(tpl.id)}
                        className={`w-full px-3 py-2 rounded-lg border text-left flex items-center justify-between ${
                          active ? 'border-blue-500 bg-blue-50/60 ring-1 ring-blue-500' : 'border-slate-200 bg-white hover:bg-slate-50'
                        }`}
                      >
                        <span className="text-xs font-medium text-slate-800 truncate">{tpl.name}</span>
                        <span className={`shrink-0 whitespace-nowrap text-[10px] px-1.5 py-0.5 rounded font-semibold ${tpl.engine === 'latex' ? 'bg-teal-100 text-teal-700' : 'bg-blue-100 text-blue-700'}`}>
                          {templateEngineLabel(tpl.engine, tpl.original_ext)}
                        </span>
                      </button>
                    );
                  })}
                </div>
                <div className="sm:col-span-5 space-y-2">
                  <label className="block text-xs font-semibold text-slate-700">目标输出格式</label>
                  <div className="p-3 rounded-lg border border-slate-200 bg-slate-50/70">
                    {renderFormatChoices(currentTemplate)}
                  </div>
                  {currentTemplate?.engine === 'latex' && (outputFormats.docx || outputFormats.doc) && (
                    <div className="p-2 rounded-lg bg-amber-50 border border-amber-200 text-[11px] text-amber-800">
                      LaTeX 转 Word 保留原生公式，但复杂封面表格样式可能简化
                    </div>
                  )}
                </div>
              </div>
            </section>

            {/* 2. 生成结构开关 */}
            <section className="bg-white rounded-xl border border-slate-200 p-4 space-y-3">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-bold text-slate-900 flex items-center gap-2">
                  <span className="w-5 h-5 rounded-md bg-blue-100 text-blue-700 text-xs flex items-center justify-center font-bold">2</span>
                  生成结构开关（Generation Options）
                </h2>
                <button
                  type="button"
                  onClick={() =>
                    setGenOptions((previous) => ({ ...previous, ...(
                      isSpeedMode
                        ? { extract_image_data_to_table: true, auto_generate_tables: false, include_formulas: true, allow_subheadings: currentTemplate?.layout_type === 'paper' }
                        : { extract_image_data_to_table: false, auto_generate_tables: false, include_formulas: false, allow_subheadings: false }
                    ), allow_ai_write_code: false }))
                  }
                  className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-xs font-medium border ${
                    isSpeedMode ? 'bg-amber-50 text-amber-700 border-amber-300' : 'bg-slate-50 text-slate-700 border-slate-200'
                  }`}
                >
                  <Zap className="w-3.5 h-3.5" />
                  {isSpeedMode ? '恢复推荐配置' : '极速精简'}
                </button>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                {[
                  ['extract_image_data_to_table', '图片数据提炼成表', '识别图中多组读数生成结构化表'],
                  ['auto_generate_tables', '生成汇总表', '允许主动整理参数/对比汇总表'],
                  ['include_formulas', '包含数学公式', '输出标准 LaTeX 公式与符号说明'],
                  ['allow_subheadings', '允许细分小标题', '章节内用 ### 划分次级小节'],
                ].map(([key, label, desc]) => {
                  const on = genOptions[key];
                  return (
                    <div
                      key={key}
                      onClick={() => setGenOptions((p) => ({ ...p, [key]: !p[key] }))}
                      className={`p-3 rounded-lg border cursor-pointer flex items-start justify-between gap-2 ${
                        on ? 'border-blue-200 bg-blue-50/40' : 'border-slate-200 bg-slate-50/50'
                      }`}
                    >
                      <div>
                        <div className="text-xs font-semibold text-slate-800">{label}</div>
                        <div className="text-[11px] text-slate-500 mt-0.5">{desc}</div>
                      </div>
                      <div className={`w-9 h-5 rounded-full p-0.5 shrink-0 ${on ? 'bg-blue-600' : 'bg-slate-300'}`}>
                        <div className={`w-4 h-4 rounded-full bg-white transition-transform ${on ? 'translate-x-4' : ''}`} />
                      </div>
                    </div>
                  );
                })}
              </div>
              <label className={`flex cursor-pointer items-center justify-between gap-3 rounded-lg border p-3 ${genOptions.allow_ai_write_code ? 'border-blue-200 bg-blue-50/40' : 'border-slate-200 bg-slate-50/50'}`}>
                <span>
                  <span className="block text-xs font-semibold text-slate-800">允许按要求编写代码</span>
                  <span className="block text-[11px] text-slate-500">优先使用已匹配的源码素材</span>
                </span>
                <span className="relative shrink-0">
                  <input type="checkbox" role="switch" aria-label="允许按要求编写代码" checked={Boolean(genOptions.allow_ai_write_code)}
                    onChange={(event) => { const checked = event.target.checked; setGenOptions((previous) => ({ ...previous, allow_ai_write_code: checked })); }}
                    className="peer absolute inset-0 z-10 m-0 h-full w-full cursor-pointer opacity-0" />
                  <span className="block h-5 w-9 rounded-full bg-slate-300 peer-checked:bg-blue-600 peer-focus-visible:ring-2 peer-focus-visible:ring-blue-500 peer-focus-visible:ring-offset-2" />
                  <span aria-hidden="true" className="pointer-events-none absolute left-0.5 top-0.5 h-4 w-4 rounded-full bg-white transition-transform peer-checked:translate-x-4" />
                </span>
              </label>
              {genOptions.allow_ai_write_code && <label className="grid gap-1 text-xs font-medium text-slate-700">
                目标语言/平台 <span className="sr-only">选填</span>
                <input aria-label="目标语言/平台" type="text" maxLength={120} placeholder="选填，如 Python / MATLAB / C51"
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs"
                  value={genOptions.preferred_code_language || ''} onChange={(event) => {
                    const preferred = event.target.value;
                    setGenOptions((previous) => ({ ...previous, preferred_code_language: preferred }));
                  }} />
              </label>}
              {currentTemplate?.layout_type === 'table' && genOptions.allow_subheadings && (
                <div className="p-2 rounded-lg bg-amber-50 border border-amber-200 text-xs text-amber-800 flex items-center gap-1.5">
                  <AlertTriangle className="w-3.5 h-3.5 text-amber-600" />
                  当前为表格型模版，开启细分小标题可能影响单元格紧凑度
                </div>
              )}
            </section>

            <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-4">
              <label className="flex items-center gap-2 text-sm font-bold text-slate-900">
                <input type="checkbox" checked={guideMode} onChange={(event) => setGuideModeOverride(event.target.checked)} />按指导书规划大纲
              </label>
              {guideMode && <fieldset className="flex flex-wrap gap-x-4 gap-y-2 text-xs text-slate-700">
                <legend className="sr-only">正文详略</legend>
                <label className="flex items-center gap-1.5"><input type="radio" name="guide-verbosity" value="concise" checked={verbosity === 'concise'} onChange={() => setVerbosity('concise')} />简要说明 + 放图</label>
                <label className="flex items-center gap-1.5"><input type="radio" name="guide-verbosity" value="detailed" checked={verbosity === 'detailed'} onChange={() => setVerbosity('detailed')} />详细完整版</label>
              </fieldset>}
            </section>
            <GuideMaterials guides={guides} loading={guideUploadPending} onUpload={handleGuideUpload}
              onPick={(guide) => setPickingGuideId(guide.guide_id)} onRemove={(guideId) => setGuides((previous) => previous.filter((guide) => guide.guide_id !== guideId))} />

            {/* 参考上下文与临时指令 */}
            <section className="bg-white rounded-xl border border-slate-200 p-4 space-y-3">
              <div className="flex items-center justify-between">
                <button type="button" onClick={() => setContextOpen((o) => !o)} className="text-sm font-bold text-slate-900 flex items-center gap-2">
                  <span className="w-5 h-5 rounded-md bg-blue-100 text-blue-700 text-xs flex items-center justify-center font-bold">3</span>
                  参考上下文与临时指令 ({contextDocs.length})
                </button>
                <div className="flex items-center gap-1.5">
                  <select aria-label="参考文档提取模式" value={contextUploadMode} onChange={(e) => setContextUploadMode(e.target.value)} className="px-2 py-1 rounded border border-slate-200 text-xs">
                    <option value="full">全文</option>
                    <option value="summary">摘要</option>
                  </select>
                  <input ref={contextInputRef} type="file" accept=".doc,.docx,.pdf,.txt,.md" className="hidden" onChange={(e) => handleUploadContextFile(e.target.files)} />
                  <button type="button" onClick={() => contextInputRef.current?.click()} className="px-2.5 py-1 rounded-lg border border-slate-200 hover:bg-slate-50 text-xs text-slate-700 flex items-center gap-1">
                    <Upload className="w-3 h-3" /> 上传参考文档
                  </button>
                </div>
              </div>
              {contextOpen && (
                <div className="space-y-2.5">
                  <p className="text-xs text-slate-500">参考文档支持 DOC、DOCX、PDF、TXT 和 Markdown。</p>
                  {contextDocs.map((doc) => (
                    <div key={doc.context_id} className="flex items-center justify-between px-3 py-2 rounded-lg bg-slate-50 border border-slate-200 text-xs">
                      <span className="truncate font-medium text-slate-800" title={doc.preview_text}>
                        {doc.filename} {typeof doc.char_count === 'number' && <span className="text-slate-400">({(doc.char_count / 1000).toFixed(1)}k字)</span>}
                      </span>
                      <div className="flex items-center gap-2 shrink-0">
                        <button
                          type="button"
                          onClick={() => handleContextModeChange(doc)}
                          disabled={!useMockBackend && !contextSources.current.has(doc.context_id)}
                          className={`px-2 py-0.5 rounded text-[11px] border disabled:opacity-60 ${
                            doc.extract_mode === 'summary' ? 'bg-blue-50 text-blue-700 border-blue-300' : 'bg-white text-slate-600 border-slate-200'
                          }`}
                        >
                          {doc.extract_mode === 'summary' ? '摘要' : doc.extract_mode === 'full' ? '全文' : '已缓存'}
                        </button>
                        <button type="button" onClick={() => setContextDocs((p) => p.filter((d) => d.context_id !== doc.context_id))} className="text-slate-400 hover:text-red-600">
                          <X className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    </div>
                  ))}
                  <textarea
                    rows={2}
                    value={extraInstruction}
                    onChange={(e) => setExtraInstruction(e.target.value)}
                    placeholder="粘贴原始数据、代码或本次生成特殊指令..."
                    className="w-full px-3 py-2 rounded-lg border border-slate-200 text-xs focus:outline-none focus:ring-2 focus:ring-blue-500"
                  />
                </div>
              )}
            </section>

            {/* 4. Skills 装配 */}
            <section className="bg-white rounded-xl border border-slate-200 p-4 space-y-3">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-bold text-slate-900 flex items-center gap-2">
                  <span className="w-5 h-5 rounded-md bg-blue-100 text-blue-700 text-xs flex items-center justify-center font-bold">4</span>
                  文字处理 Skills 装配（已生效 {1 + selectedRuleIds.length} 项）
                </h2>
                <button type="button" onClick={() => setActiveNav('skills')} className="text-xs text-blue-600 font-medium">
                  管理规范库 →
                </button>
              </div>
              <div className="space-y-2.5 text-xs">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-slate-500 font-medium w-20">文风(单选)</span>
                  {toneSkills.map((sk) => (
                    <button
                      key={sk.id}
                      type="button"
                      onClick={() => setSelectedToneId(sk.id)}
                      className={`px-2.5 py-1 rounded-lg border font-medium ${
                        selectedToneId === sk.id ? 'bg-blue-600 text-white border-blue-600' : 'bg-white text-slate-700 border-slate-200'
                      }`}
                    >
                      {sk.name}
                    </button>
                  ))}
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-slate-500 font-medium w-20">规范(多选)</span>
                  {ruleSkills.map((sk) => {
                    const active = selectedRuleIds.includes(sk.id);
                    const degraded = sk.id === 'stem-symbol-unit' && active && !genOptions.include_formulas;
                    return (
                      <div key={sk.id} className="inline-flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() =>
                            setSelectedRuleIds((p) => (p.includes(sk.id) ? p.filter((x) => x !== sk.id) : [...p, sk.id]))
                          }
                          className={`px-2.5 py-1 rounded-lg border font-medium flex items-center gap-1 ${
                            active ? 'bg-blue-50 text-blue-700 border-blue-300' : 'bg-white text-slate-600 border-slate-200'
                          }`}
                        >
                          {active ? <Check className="w-3 h-3" /> : <Plus className="w-3 h-3" />}
                          {sk.name}
                        </button>
                        {degraded && (
                          <span className="text-[11px] px-1.5 py-0.5 rounded bg-slate-100 text-slate-500 border border-slate-200">
                            公式已关闭 · 仅保留单位规范
                          </span>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            </section>
          </div>

          {/* 右侧图片素材池 */}
          <div className="lg:col-span-5 lg:overflow-y-auto p-5 bg-slate-50/70 space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-bold text-slate-900 flex items-center gap-2">
                <ImageIcon className="w-4 h-4 text-blue-600" />
                实验结果图片 ({images.length} 张)
              </h2>
              {useMockBackend && <button
                type="button"
                onClick={() =>
                  setImages((p) => {
                    const n = p.length + 1;
                    const imgId = `img_${crypto.randomUUID().replaceAll('-', '')}`;
                    return [
                      ...p,
                      {
                        img_id: imgId,
                        filename: `terminal_${n}.svg`,
                        file_path: `data/drafts/uploads/${imgId}.svg`,
                        note: `仿真计算终端截图 #${n}`,
                        preview_url: createMockScreenshotSvg(n),
                      },
                    ];
                  })
                }
                className="px-2.5 py-1 rounded-lg bg-white border border-slate-200 hover:bg-slate-100 text-xs font-medium text-slate-700 flex items-center gap-1"
              >
                <ClipboardPaste className="w-3.5 h-3.5 text-blue-600" /> 模拟新增截图
              </button>}
            </div>

            <div
              onDragOver={(e) => {
                e.preventDefault();
                setDragOverImages(true);
              }}
              onDragLeave={() => setDragOverImages(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragOverImages(false);
                handleUploadImageFiles(e.dataTransfer.files);
              }}
              onClick={() => fileInputRef.current?.click()}
              className={`rounded-xl border-2 border-dashed p-4 text-center cursor-pointer ${
                dragOverImages ? 'border-blue-500 bg-blue-50' : 'border-slate-300 bg-white hover:border-blue-400'
              }`}
            >
              <input ref={fileInputRef} type="file" accept="image/*" multiple className="hidden" onChange={(e) => handleUploadImageFiles(e.target.files)} />
              <Upload className="w-5 h-5 text-blue-600 mx-auto mb-1" />
              <div className="text-xs font-semibold text-slate-700">拖拽图片至此 / 点击选择 / 全局 Ctrl+V 贴图</div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              {images.map((img, idx) => (
                <div key={img.img_id} className="bg-white rounded-xl border border-slate-200 overflow-hidden">
                  <div className="relative h-32 bg-slate-100">
                    <img
                      src={img.preview_url}
                      alt={img.note}
                      onClick={() => {
                        setLightboxImg(img);
                        setLightboxZoom(1);
                      }}
                      className="w-full h-full object-cover cursor-zoom-in"
                    />
                    <span className="absolute top-2 left-2 px-2 py-0.5 rounded bg-slate-900/80 text-white font-mono text-[11px] font-semibold">
                      {img.img_id}
                    </span>
                    <div className="absolute top-2 right-2 flex gap-1">
                      <button
                        type="button"
                        disabled={idx === 0}
                        onClick={() =>
                          setImages((p) => {
                            const c = [...p];
                            [c[idx - 1], c[idx]] = [c[idx], c[idx - 1]];
                            return c;
                          })
                        }
                        className="p-1 rounded bg-white/90 text-slate-700 disabled:opacity-40"
                      >
                        <ArrowLeft className="w-3 h-3" />
                      </button>
                      <button
                        type="button"
                        disabled={idx === images.length - 1}
                        onClick={() =>
                          setImages((p) => {
                            const c = [...p];
                            [c[idx + 1], c[idx]] = [c[idx], c[idx + 1]];
                            return c;
                          })
                        }
                        className="p-1 rounded bg-white/90 text-slate-700 disabled:opacity-40"
                      >
                        <ArrowRight className="w-3 h-3" />
                      </button>
                      <button
                        type="button"
                        onClick={() => setImages((p) => p.filter((x) => x.img_id !== img.img_id))}
                        className="p-1 rounded bg-white/90 text-red-600"
                      >
                        <Trash2 className="w-3 h-3" />
                      </button>
                    </div>
                  </div>
                  <div className="p-2.5 border-t border-slate-100 space-y-2">
                    <input
                      value={img.note}
                      onChange={(e) =>
                        setImages((p) => p.map((x) => (x.img_id === img.img_id ? { ...x, note: e.target.value } : x)))
                      }
                      placeholder="单图提示备注..."
                      className="w-full px-2 py-1 rounded border border-slate-200 text-xs"
                    />
                    {!guideMode && currentTemplate?.mode === 'template_slots' && (
                      <label className="flex items-center gap-2 text-xs text-slate-600">
                        <span className="shrink-0">归属位置</span>
                        <select
                          aria-label={`归属位置：${img.img_id}`}
                          value={imageSlots.some((slot) => slot.slot_id === img.assigned_slot_id) ? img.assigned_slot_id : ''}
                          onChange={(e) => setImages((previous) => previous.map((image) =>
                            image.img_id === img.img_id ? { ...image, assigned_slot_id: e.target.value || null } : image
                          ))}
                          className="min-w-0 flex-1 rounded border border-slate-200 bg-white px-2 py-1"
                        >
                          <option value="">AI 自动分配</option>
                          {imageSlots.map((slot) => <option key={slot.slot_id} value={slot.slot_id}>{slot.label}</option>)}
                        </select>
                      </label>
                    )}
                  </div>
                </div>
              ))}
            </div>
            <CodeMaterials assets={codeAssets} slots={codeSlots} uploading={codeUploading} onUpload={handleCodeUpload}
              onPaste={(input) => setCodeAssets((current) => [...current, newCodeAsset(input)])}
              onUpdate={(id, patch) => setCodeAssets((current) => current.map((asset) => asset.code_id === id ? { ...asset, ...patch } : asset))}
              onRemove={(id) => setCodeAssets((current) => current.filter((asset) => asset.code_id !== id))}
              originalUrl={({ code_id, uploaded }) => uploaded ? apiClient.resolveAssetUrl(`/static/drafts/codes/${encodeURIComponent(code_id)}/source.bin`) : null} />
            {guideMode && <OutlineEditor outline={outline} onChange={setOutline} images={images} codeAssets={codeAssets} loading={planning} selectedCount={selectedGuidePages} slots={scopedSlots} />}
          </div>
        </div>

        <footer className="flex min-h-14 shrink-0 flex-wrap items-center justify-between gap-2 border-t border-slate-200 bg-white px-5 py-2">
          <button
            type="button"
            disabled={(!useMockBackend && (!title.trim() || !currentTemplate)) || (guideMode && !validOutline && !selectedGuidePages)}
            onClick={handleOpenPromptPreview}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-slate-200 hover:bg-slate-50 disabled:opacity-50 text-xs font-medium text-slate-700"
          >
            <Eye className="w-3.5 h-3.5 text-blue-600" />
            {guideMode && !validOutline ? '预览大纲 Prompt' : '预览最终 Prompt'}（~{(estimatedTokens / 1000).toFixed(1)}k tokens）
          </button>
          <div className="flex flex-wrap gap-2">
          {guideMode && <button type="button" disabled={!title.trim() || !currentTemplate || !selectedGuidePages || planning}
            onClick={handlePlanOutline} className="inline-flex items-center gap-1.5 rounded-lg border border-teal-700 px-3 py-2 text-xs font-semibold text-teal-800 hover:bg-teal-50 disabled:opacity-50">
            {planning ? <RefreshCw className="size-4 animate-spin" /> : <BookOpen className="size-4" />}
            {planning ? '正在规划大纲' : '1. 根据指导书规划大纲'}
          </button>}
          <button
            type="button"
            disabled={!title.trim() || !currentTemplate || (guideMode && (!validOutline || planning))}
            onClick={handleStartGenerate}
            className="inline-flex items-center gap-2 px-5 py-2 rounded-lg bg-blue-600 hover:bg-blue-700 disabled:bg-slate-300 text-white text-sm font-semibold"
          >
            <Sparkles className="w-4 h-4" />
            {guideMode ? '2. 按此大纲生成草稿 →' : '开始生成实验草稿 →'}
          </button>
          </div>
        </footer>
      </div>
    );
  };

  const renderParagraphEditor = (target, value, onChange, rows, className) => (
    <RefinableParagraph target={target} value={value} rows={rows} className={className}
      inputRef={(element) => { fieldRefs.current[target.fieldId] = element; }}
      onChange={onChange} onOpen={openRefineConversation} />
  );

  const renderRefineUndo = (target) => (
    <RefineUndoButton snapshot={draftWorkspace.refineUndo.get(target.fieldId)} onUndo={() => undoRefineReplacement(target)} />
  );

  const copyCode = async (code) => {
    try {
      await writeClipboardText(code);
      showToast('代码已复制', 'success');
    } catch {
      showToast('复制失败，请选中代码后手动复制。', 'info');
    }
  };

  const renderCodeBlocks = (target, container, update, allowCode = true) => (
    <CodeBlocks parent={target} blocks={container.code_blocks || []} allowCode={allowCode}
      onChange={(transform) => update((current) => ({ ...current, code_blocks: transform(current.code_blocks || []) }))}
      onAuthor={openCodeAuthoring} onCopy={copyCode} renderEditor={renderParagraphEditor} renderUndo={renderRefineUndo} />
  );

  const renderSectionCard = (sectionKey, sectionTitle, fieldId, anchorId) => {
    const section = draft[sectionKey];
    const isPreview = previewSections[sectionKey];
    const isHi = highlightedFieldId === fieldId;
    const target = { id: sectionKey, kind: 'section', fieldId, label: sectionTitle };
    return (
      <section id={anchorId} className="bg-white rounded-xl border border-slate-200 p-4 space-y-3">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-bold text-slate-900">{sectionTitle}</h3>
          <div className="flex flex-wrap items-center gap-1.5">
            {renderRefineUndo(target)}
            <button
              type="button"
              onClick={() =>
                setRefineModal({
                  open: true,
                  sectionKey,
                  sectionTitle,
                  originalText: section.content,
                  skillId: sectionKey === 'conclusion_and_error' ? 'deep-error-analysis' : 'academic-plain-deai',
                  instruction: '',
                  loading: false,
                  revisedText: '',
                  extractedTables: [],
                })
              }
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-blue-50 hover:bg-blue-100 text-blue-700 text-xs font-medium border border-blue-200"
            >
              <Sparkles className="w-3.5 h-3.5" /> 局部润色
            </button>
            <button
              type="button"
              onClick={() => setPreviewSections((p) => ({ ...p, [sectionKey]: !p[sectionKey] }))}
              className={`px-2.5 py-1 rounded-lg text-xs font-medium border ${
                isPreview ? 'bg-slate-900 text-white border-slate-900' : 'bg-white text-slate-700 border-slate-200'
              }`}
            >
              {isPreview ? '返回编辑' : genOptions.include_formulas ? '公式预览' : '排版预览'}
            </button>
          </div>
        </div>

        {isPreview ? (
          <div className="p-3.5 rounded-lg bg-slate-50 border border-slate-200">
            <RichAcademicPreview text={section.content} includeFormulas={genOptions.include_formulas} allowSubheadings={genOptions.allow_subheadings} />
          </div>
        ) : (
          renderParagraphEditor(target, section.content, (content) =>
            setDraft((p) => ({ ...p, [sectionKey]: { ...p[sectionKey], content } })),
            sectionKey === 'objective' ? 3 : 5,
            `block w-full px-3 py-2.5 rounded-lg border text-sm leading-relaxed focus:outline-none focus:ring-2 focus:ring-blue-500 ${
              isHi ? 'border-amber-500 ring-2 ring-amber-400 bg-amber-50/60' : 'border-slate-200 bg-white'
            }`)
        )}

        {sectionKey === 'data_analysis' && (
          <div className="space-y-3 pt-1">
            {section.tables.map((tbl) => (
              <div key={tbl.table_id} className="rounded-xl border border-slate-200 bg-slate-50/60 p-3.5 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2 flex-1 min-w-[200px]">
                    <TableIcon className="w-4 h-4 text-blue-600 shrink-0" />
                    <input
                      ref={(element) => { fieldRefs.current[`field_tbl_${tbl.table_id}_caption`] = element; }}
                      value={tbl.caption}
                      onChange={(e) =>
                        setDraft((p) => ({
                          ...p,
                          data_analysis: {
                            ...p.data_analysis,
                            tables: p.data_analysis.tables.map((t) =>
                              t.table_id === tbl.table_id ? { ...t, caption: e.target.value } : t
                            ),
                          },
                        }))
                      }
                      className="flex-1 bg-transparent font-semibold text-xs text-slate-800 focus:outline-none"
                    />
                  </div>
                  <div className="flex items-center gap-2">
                    <span className="px-2 py-0.5 rounded-full text-[11px] font-medium border bg-amber-50 text-amber-700 border-amber-200">待核对</span>
                    <button
                      type="button"
                      onClick={() =>
                        setDraft((p) => ({
                          ...p,
                          data_analysis: { ...p.data_analysis, tables: p.data_analysis.tables.filter((t) => t.table_id !== tbl.table_id) },
                        }))
                      }
                      className="p-1 text-slate-400 hover:text-red-600"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>

                <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
                  <table className="w-full text-xs border-collapse">
                    <thead>
                      <tr className="bg-slate-100/80 border-b border-slate-200">
                        {tbl.headers.map((h, cIdx) => (
                          <th key={cIdx} className="p-1.5 border-r border-slate-200 last:border-r-0 min-w-[95px]">
                            <div className="flex items-center gap-1">
                              <input
                                ref={(element) => { fieldRefs.current[`field_tbl_${tbl.table_id}_header_${cIdx}`] = element; }}
                                value={h}
                                onChange={(e) =>
                                  setDraft((p) => ({
                                    ...p,
                                    data_analysis: {
                                      ...p.data_analysis,
                                      tables: p.data_analysis.tables.map((t) =>
                                        t.table_id === tbl.table_id
                                          ? { ...t, headers: t.headers.map((x, i) => (i === cIdx ? e.target.value : x)) }
                                          : t
                                      ),
                                    },
                                  }))
                                }
                                className="w-full bg-transparent font-semibold text-slate-800 focus:outline-none px-1"
                              />
                              {tbl.headers.length > 1 && (
                                <button
                                  type="button"
                                  onClick={() =>
                                    setDraft((p) => ({
                                      ...p,
                                      data_analysis: {
                                        ...p.data_analysis,
                                        tables: p.data_analysis.tables.map((t) =>
                                          t.table_id === tbl.table_id
                                            ? { ...t, headers: t.headers.filter((_, i) => i !== cIdx), rows: t.rows.map((r) => r.filter((_, i) => i !== cIdx)) }
                                            : t
                                        ),
                                      },
                                    }))
                                  }
                                  className="text-slate-300 hover:text-red-500"
                                >
                                  <X className="w-3 h-3" />
                                </button>
                              )}
                            </div>
                          </th>
                        ))}
                        <th className="w-7" />
                      </tr>
                    </thead>
                    <tbody>
                      {tbl.rows.map((row, rIdx) => (
                        <tr key={rIdx} className="border-b border-slate-100 last:border-b-0">
                          {row.map((cell, cIdx) => {
                            const cellId = `field_tbl_${tbl.table_id}_${rIdx}_${cIdx}`;
                            const hasPh = PLACEHOLDER_REGEX.test(cell);
                            return (
                              <td key={cIdx} className="p-1 border-r border-slate-100 last:border-r-0">
                                <input
                                  ref={(el) => (fieldRefs.current[cellId] = el)}
                                  value={cell}
                                  onChange={(e) =>
                                    setDraft((p) => ({
                                      ...p,
                                      data_analysis: {
                                        ...p.data_analysis,
                                        tables: p.data_analysis.tables.map((t) =>
                                          t.table_id === tbl.table_id
                                            ? { ...t, rows: t.rows.map((rr, ri) => (ri === rIdx ? rr.map((cc, ci) => (ci === cIdx ? e.target.value : cc)) : rr)) }
                                            : t
                                        ),
                                      },
                                    }))
                                  }
                                  className={`w-full px-1.5 py-1 rounded text-xs font-mono focus:outline-none focus:ring-2 focus:ring-blue-500 ${
                                    highlightedFieldId === cellId
                                      ? 'bg-amber-100 ring-2 ring-amber-500 text-amber-900 font-semibold'
                                      : hasPh
                                      ? 'bg-amber-50 text-amber-800 border border-amber-300'
                                      : 'bg-transparent text-slate-700'
                                  }`}
                                />
                              </td>
                            );
                          })}
                          <td className="text-center">
                            <button
                              type="button"
                              onClick={() =>
                                setDraft((p) => ({
                                  ...p,
                                  data_analysis: {
                                    ...p.data_analysis,
                                    tables: p.data_analysis.tables.map((t) =>
                                      t.table_id === tbl.table_id ? { ...t, rows: t.rows.filter((_, i) => i !== rIdx) } : t
                                    ),
                                  },
                                }))
                              }
                              className="text-slate-300 hover:text-red-500 p-1"
                            >
                              <X className="w-3.5 h-3.5" />
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={() =>
                      setDraft((p) => ({
                        ...p,
                        data_analysis: {
                          ...p.data_analysis,
                          tables: p.data_analysis.tables.map((t) =>
                            t.table_id === tbl.table_id ? { ...t, rows: [...t.rows, t.headers.map(() => '')] } : t
                          ),
                        },
                      }))
                    }
                    className="px-2.5 py-1 rounded border border-slate-200 bg-white text-[11px] font-medium text-slate-700"
                  >
                    + 加行
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      setDraft((p) => ({
                        ...p,
                        data_analysis: {
                          ...p.data_analysis,
                          tables: p.data_analysis.tables.map((t) =>
                            t.table_id === tbl.table_id
                              ? { ...t, headers: [...t.headers, `新列 ${t.headers.length + 1}`], rows: t.rows.map((r) => [...r, '']) }
                              : t
                          ),
                        },
                      }))
                    }
                    className="px-2.5 py-1 rounded border border-slate-200 bg-white text-[11px] font-medium text-slate-700"
                  >
                    + 加列
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
        {renderCodeBlocks(target, section, (transform) => setDraft((current) => ({
          ...current, [sectionKey]: transform(current[sectionKey]),
        })))}
      </section>
    );
  };

  const renderSlotTable = (slot, table, index, id, update, editStructure) => {
    const tableFieldId = `${id}_table_${index}`;
    const modifyTable = (transform) => update((current) => ({ ...current,
      tables: current.tables.map((item, position) => position === index ? transform(item) : item),
    }));
    const renderInput = (relativePath, id, label, value) => (
      <input
        ref={(element) => { fieldRefs.current[id] = element; }}
        aria-label={label}
        value={value}
        onChange={(event) => {
          const text = event.target.value;
          update((current) => updateAtPath(current, ['tables', index, ...relativePath], text));
        }}
        className={`w-full rounded px-2 py-1 ${highlightedFieldId === id || PLACEHOLDER_REGEX.test(value) ? 'bg-amber-50' : 'bg-transparent'}`}
      />
    );
    return (
      <div key={table.table_id} className="space-y-1.5 rounded-lg border border-slate-200 p-2.5 text-xs">
        <div className="flex items-center gap-2 font-semibold">
          <TableIcon className="w-4 h-4 shrink-0 text-blue-700" />
          {renderInput(['caption'], `${tableFieldId}_caption`, `${slot.label}表题 ${index + 1}`, table.caption)}
          <button
            type="button"
            aria-label={`删除表格 ${table.caption || index + 1}`}
            onClick={() => update((current) => ({
              ...current, tables: current.tables.filter((_, position) => index !== position),
            }))}
            className="p-1 text-slate-400 hover:text-red-600"
          >
            <Trash2 className="w-4 h-4" />
          </button>
        </div>
        <div className="overflow-x-auto rounded border border-slate-200">
          <table className="w-full border-collapse">
            <thead className="bg-slate-50">
              <tr>
                {table.headers.map((header, column) => (
                  <th key={column} scope="col" className="min-w-24 border-r border-slate-200">
                    {renderInput(['headers', column], `${tableFieldId}_header_${column}`, `表头 ${column + 1}`, header)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {table.rows.map((row, rowIndex) => (
                <tr key={rowIndex} className="border-t border-slate-200">
                  {row.map((value, column) => (
                    <td key={column} className="border-r border-slate-200">
                      {renderInput(['rows', rowIndex, column], `${tableFieldId}_${rowIndex}_${column}`, `第 ${rowIndex + 1} 行第 ${column + 1} 列`, value)}
                    </td>
                  ))}
                  {editStructure && <td className="w-8 text-center"><button type="button" aria-label={`删除第 ${rowIndex + 1} 行`} className="p-1 text-slate-500 hover:text-red-600" onClick={() => modifyTable((item) => ({ ...item, rows: item.rows.filter((_, position) => position !== rowIndex) }))}><X className="size-3" /></button></td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {editStructure && <div className="flex flex-wrap gap-2">
          <button type="button" className="rounded border border-slate-200 px-2 py-1" onClick={() => modifyTable((item) => ({ ...item, rows: [...item.rows, item.headers.map(() => '')] }))}>加行</button>
          <button type="button" className="rounded border border-slate-200 px-2 py-1" onClick={() => modifyTable((item) => ({ ...item, headers: [...item.headers, `新列 ${item.headers.length + 1}`], rows: item.rows.map((row) => [...row, '']) }))}>加列</button>
        </div>}
      </div>
    );
  };

  const renderFigureBoard = (containerId, fieldId) => {
    const container = figureContainers.find(({ id }) => id === containerId);
    const highlightedCaptionId = container.figures.find(({ img_id }) =>
      figureCaptionField(fieldId, img_id) === highlightedFieldId)?.img_id;
    return <FigureBoard
      containerId={containerId}
      label={container.label}
      figures={container.figures}
      imagesById={imagesById}
      numbers={figureNumbers}
      acceptsImages={acceptsImageDrop(container)}
      drag={figureDrag}
      onCaptionChange={(imgId, caption) => setDraft((current) => changeFigureCaption(current, containerId, imgId, caption))}
      onOpenImage={showFigurePreview}
      captionRef={(imgId, element) => { fieldRefs.current[figureCaptionField(fieldId, imgId)] = element; }}
      highlightedCaptionId={highlightedCaptionId}
    />;
  };

  const renderSlotCard = (slot, options = {}) => {
    const id = options.id || slotFieldId(slot.slot_id);
    const update = options.update || ((transform) => updateSlot(slot.slot_id, transform));
    const spec = currentSlotRules?.get(`slot:${options.slotId || slot.slot_id}`);
    const inline = slot.slot_type === 'inline_blank' || spec?.sample_style?.inline === true;
    const target = { id: slot.slot_id, kind: options.refineKind || 'slot', fieldId: id, label: slot.label, inline, slotId: options.slotId };
    const coverKey = options.refineKind ? null : coverSlotKey(spec || slot);
    return (
      <section id={id} key={slot.slot_id} aria-label={options.accessibleLabel || slot.label}
        className={`space-y-3 rounded-xl border border-slate-200 ${options.refineKind === 'slot_item' ? 'bg-slate-50/60 p-3' : 'bg-white p-4'}`}>
        <div className="flex flex-wrap items-center gap-2">
          <div className="min-w-0 flex-1">{options.header || <h3 className="text-sm font-bold text-slate-900">{slot.label}</h3>}</div>
          {!coverKey && renderRefineUndo(target)}
        </div>
        {coverKey ? <input type="text" aria-label={`${slot.label}封面内容`} ref={(element) => { fieldRefs.current[id] = element; }}
          value={coverMeta[coverKey] || ''} onChange={(event) => setCoverMeta((current) => ({ ...current, [coverKey]: event.target.value }))}
          className="block w-full rounded-lg border border-slate-200 px-3 py-2 text-sm" /> :
          renderParagraphEditor(target, slot.content, (content) => update((current) => ({ ...current, content })), 3,
          `block w-full rounded-lg border px-3 py-2 text-sm ${highlightedFieldId === id ? 'border-amber-400 bg-amber-50' : 'border-slate-200'}`)}
        {!coverKey && renderFigureBoard(options.containerId || `slot:${slot.slot_id}`, id)}
        {(slot.tables || []).map((table, index) => renderSlotTable(slot, table, index, id, update, options.editTables))}
        {options.editTables && <button type="button" className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs text-slate-700" onClick={() => update((current) => ({
          ...current, tables: [...current.tables, { table_id: `tbl_${crypto.randomUUID().replaceAll('-', '')}`, caption: '', source: 'ai_generated', headers: ['项目', '数值'], rows: [['', '']] }],
        }))}><Plus className="size-3.5" />新增表格</button>}
        {!coverKey && renderCodeBlocks(target, slot, update, allowsCodeIn(draft, target))}
        {slot.sub_items?.length > 0 && <div className="space-y-2 border-l-2 border-teal-100 pl-3">
          {slot.sub_items.map((item, index) => renderScopedSlotItem(slot, item, index))}
        </div>}
      </section>
    );
  };

  const renderScopedSlotItem = (slot, item, index) => {
    const id = slotItemFieldId(slot.slot_id, item.section_id);
    const label = item.title || `子题 ${index + 1}`;
    const update = (transform) => updateSlot(slot.slot_id, (current) => ({ ...current,
      sub_items: (current.sub_items || []).map((entry) => entry.section_id === item.section_id ? transform(entry) : entry),
    }));
    const move = (offset) => setDraftWorkspace((current) => {
      const slots = current.draft.slots.map((entry) => {
        if (entry.slot_id !== slot.slot_id) return entry;
        const items = entry.sub_items || [];
        const sub_items = moveItem(items, items.findIndex((child) => child.section_id === item.section_id), offset);
        return sub_items === items ? entry : { ...entry, sub_items };
      });
      return withFigureOrder(current, renumberDraftFigures({ ...current.draft, slots }));
    });
    const header = <div className="flex flex-wrap items-center gap-2">
      <input type="text" aria-label={`校对子题 ${index + 1} 标题`} maxLength={240} ref={(element) => { fieldRefs.current[`${id}_title`] = element; }}
        value={item.title} onChange={(event) => { const title = event.target.value; update((current) => ({ ...current, title })); }}
        className={`min-w-24 flex-1 rounded-lg border px-2.5 py-1.5 text-sm font-semibold ${highlightedFieldId === `${id}_title` ? 'border-amber-400 bg-amber-50' : 'border-slate-200'}`} />
      <button type="button" aria-label={`上移子题 ${index + 1}`} disabled={index === 0} onClick={() => move(-1)} className="rounded border border-slate-200 p-1.5 disabled:opacity-40"><ArrowUp className="size-3.5" /></button>
      <button type="button" aria-label={`下移子题 ${index + 1}`} disabled={index === slot.sub_items.length - 1} onClick={() => move(1)} className="rounded border border-slate-200 p-1.5 disabled:opacity-40"><ArrowDown className="size-3.5" /></button>
    </div>;
    const spec = currentSlotRules?.get(`slot:${slot.slot_id}`) || slot;
    return renderSlotCard({ ...item, slot_id: item.section_id, label }, {
      id, update, header, editTables: outlineSlotPolicy(spec).tables, containerId: slotItemContainerId(slot.slot_id, item.section_id),
      refineKind: 'slot_item', slotId: slot.slot_id, accessibleLabel: `${slot.label} > ${label}`,
    });
  };

  const renderPlannedCard = (section, index) => {
    const id = plannedFieldId(section.section_id);
    const update = (transform) => updatePlannedSection(section.section_id, transform);
    const move = (offset) => setDraftWorkspace((current) => {
      const sections = moveItem(current.draft.planned_sections, index, offset);
      if (sections === current.draft.planned_sections) return current;
      return withFigureOrder(current, renumberDraftFigures({ ...current.draft, planned_sections: sections }));
    });
    const header = <div className="flex flex-wrap items-center gap-2">
      <input type="text" aria-label={`校对任务 ${index + 1} 标题`} maxLength={240} ref={(element) => { fieldRefs.current[`${id}_title`] = element; }}
        value={section.title} onChange={(event) => { const titleValue = event.target.value; update((current) => ({ ...current, title: titleValue })); }}
        className={`min-w-32 flex-1 rounded-lg border px-2.5 py-1.5 text-sm font-semibold ${highlightedFieldId === `${id}_title` ? 'border-amber-400 bg-amber-50' : 'border-slate-200'}`} />
      <SectionLevelSelect label={`校对任务 ${index + 1} 标题层级`} value={section.level} onChange={(level) => update((current) => ({ ...current, level }))} />
      <button type="button" aria-label={`上移校对任务 ${index + 1}`} disabled={index === 0} onClick={() => move(-1)} className="rounded border border-slate-200 p-1.5 disabled:opacity-40"><ArrowUp className="size-3.5" /></button>
      <button type="button" aria-label={`下移校对任务 ${index + 1}`} disabled={index === draft.planned_sections.length - 1} onClick={() => move(1)} className="rounded border border-slate-200 p-1.5 disabled:opacity-40"><ArrowDown className="size-3.5" /></button>
      <button type="button" aria-label={`润色任务 ${index + 1}`} onClick={() => setRefineModal({
        open: true, sectionKey: 'planned_section', sectionId: section.section_id, sectionTitle: section.title,
        skillId: selectedToneId, instruction: '', originalText: section.content, revisedText: '', extractedTables: [], loading: false,
      })} className="inline-flex items-center gap-1 rounded border border-blue-200 px-2 py-1.5 text-xs font-medium text-blue-800"><Sparkles className="size-3.5" />润色</button>
    </div>;
    return renderSlotCard({ ...section, slot_id: section.section_id, label: section.title || `任务 ${index + 1}` }, {
      id, update, header, editTables: true, containerId: `planned:${section.section_id}`, refineKind: 'planned',
    });
  };

  const renderStep2 = () => (
    <div className="flex flex-col h-[calc(100vh-56px)]">
      {placeholders.length > 0 ? (
        <div className="relative z-10 flex shrink-0 items-center gap-2 border-b border-amber-200 bg-amber-50 px-5 py-2.5">
          <span className="inline-flex shrink-0 items-center gap-1.5 text-xs font-bold text-amber-800">
            <AlertTriangle className="w-4 h-4 text-amber-600" />
            {placeholders.length} 处待处理
          </span>
          <div className="flex min-w-0 flex-1 items-center gap-2 overflow-x-auto pb-0.5">
            {placeholders.map((ph, idx) => (
              <button
                key={ph.uid}
                type="button"
                title={ph.text}
                aria-expanded={placeholderAction?.sourceDraft === draft && placeholderAction.ph.uid === ph.uid}
                onClick={() => {
                  setCurrentPlaceholderIdx(idx + 1);
                  jumpToPlaceholder(ph);
                }}
                className="flex max-w-48 shrink-0 items-center gap-1.5 rounded-md border border-amber-300 bg-white px-2 py-0.5 text-xs font-medium text-amber-900 hover:bg-amber-100"
              >
                <span className={`rounded px-1 font-semibold ${ph.type === '待补充' ? 'bg-blue-100 text-blue-800' : 'bg-amber-100 text-amber-900'}`}>
                  {ph.type === '待补充' ? '补' : '核'}
                </span>
                <span className="truncate">{ph.phrase}</span>
              </button>
            ))}
          </div>
          <button type="button" onClick={handleNextPlaceholder} className="shrink-0 rounded-lg bg-amber-600 px-3 py-1 text-xs font-semibold text-white hover:bg-amber-700">
            下一处 ↓
          </button>
          {placeholderAction?.sourceDraft === draft && (
            <form
              aria-label="处理占位符"
              onSubmit={(event) => { event.preventDefault(); applyPlaceholderEdit(placeholderAction.replacement.trim()); }}
              className="absolute left-5 top-full mt-2 w-80 max-w-[calc(100%-2.5rem)] space-y-2 rounded-xl border border-amber-200 bg-white p-3 text-xs shadow-lg"
            >
              <div className="flex items-start justify-between gap-2">
                <span className="font-medium text-slate-700" title={placeholderAction.ph.text}>
                  {placeholderAction.ph.label} · {placeholderAction.ph.phrase}
                </span>
                <button type="button" aria-label="关闭占位符操作" onClick={() => setPlaceholderAction(null)}>
                  <X className="h-4 w-4 text-slate-400" />
                </button>
              </div>
              <input
                aria-label="占位符替换内容"
                value={placeholderAction.replacement}
                onChange={(event) => {
                  const replacement = event.target.value;
                  setPlaceholderAction((current) => ({ ...current, replacement }));
                }}
                placeholder="填入核对后的内容"
                className="w-full rounded border border-slate-200 px-2 py-1.5"
              />
              <div className="flex flex-wrap gap-2">
                <button
                  type="submit"
                  disabled={!placeholderAction.replacement.trim()}
                  className="rounded bg-blue-600 px-2 py-1.5 font-semibold text-white disabled:opacity-50"
                >
                  原地填入并替换
                </button>
                <button type="button" onClick={() => applyPlaceholderEdit('')} className="rounded border border-slate-200 px-2 py-1.5 text-red-700">
                  一键删除此占位符
                </button>
              </div>
            </form>
          )}
        </div>
      ) : (
        <div className="bg-emerald-50 border-b border-emerald-200 px-5 py-2 text-xs font-semibold text-emerald-800 flex items-center gap-1.5 shrink-0">
          <CheckCircle2 className="w-4 h-4 text-emerald-600" /> 所有待核对占位符已清零，可直接导出成稿
        </div>
      )}

      <div className={`grid min-h-0 flex-1 grid-cols-1 ${activeRefineSession
        ? 'grid-rows-[minmax(0,1fr)_minmax(0,1fr)] overflow-hidden lg:grid-cols-[minmax(0,1fr)_minmax(360px,39%)] lg:grid-rows-1'
        : 'overflow-y-auto lg:grid-cols-12 lg:overflow-hidden'}`}>
        <div className={`min-w-0 p-5 ${activeRefineSession ? 'min-h-0 overflow-y-auto' : 'lg:col-span-8 lg:overflow-y-auto'}`}>
          <div className="max-w-[820px] mx-auto space-y-4">
            {isPlannedDraft ? draft.planned_sections.map(renderPlannedCard) : isSlotDraft ? draft.slots.map((slot) => renderSlotCard(slot)) : <>
            <section className="bg-white rounded-xl border border-slate-200 p-4 space-y-3">
              <input
                ref={(el) => (fieldRefs.current['field_title'] = el)}
                value={draft.title}
                onChange={(e) => setDraft((p) => ({ ...p, title: e.target.value }))}
                className="w-full px-3 py-2 rounded-lg border border-slate-200 text-base font-bold text-slate-900"
              />
              <div className="flex flex-wrap gap-2">
                {draft.equipment.map((eq, idx) => {
                  const id = `field_equip_${idx}`;
                  const hasPh = PLACEHOLDER_REGEX.test(eq);
                  return (
                    <div
                      key={idx}
                      className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border text-xs ${
                        highlightedFieldId === id ? 'border-amber-500 ring-2 ring-amber-400 bg-amber-100' : hasPh ? 'border-amber-300 bg-amber-50 text-amber-900' : 'border-slate-200 bg-slate-50 text-slate-700'
                      }`}
                    >
                      <input
                        ref={(el) => (fieldRefs.current[id] = el)}
                        value={eq}
                        onChange={(e) =>
                          setDraft((p) => ({ ...p, equipment: p.equipment.map((x, i) => (i === idx ? e.target.value : x)) }))
                        }
                        style={{ width: `${Math.max(10, Math.min(34, eq.length + 2))}ch` }}
                        className="bg-transparent focus:outline-none font-medium"
                      />
                      <button type="button" onClick={() => setDraft((p) => ({ ...p, equipment: p.equipment.filter((_, i) => i !== idx) }))} className="text-slate-400 hover:text-red-500">
                        <X className="w-3 h-3" />
                      </button>
                    </div>
                  );
                })}
              </div>
            </section>

            {renderSectionCard('objective', '一、实验目的', 'field_objective', 'sec_objective')}
            {renderSectionCard('principle', '二、实验原理', 'field_principle', 'sec_principle')}

            {/* 三、步骤与图文绑定 */}
            <section id="sec_steps" className="bg-white rounded-xl border border-slate-200 p-4 space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-bold text-slate-900">三、实验步骤与现象</h3>
                <button
                  type="button"
                  onClick={() =>
                    setDraft((p) => ({
                      ...p,
                      steps: [...p.steps, { step_id: `step_${Date.now()}`, step_title: `实验步骤 ${p.steps.length + 1}`, description: '', figures: [], tables: [] }],
                    }))
                  }
                  className="px-2.5 py-1 rounded-lg bg-slate-100 hover:bg-slate-200 text-xs font-medium text-slate-700"
                >
                  + 新增步骤
                </button>
              </div>
              {draft.steps.map((step, sIdx) => {
                const target = { id: step.step_id, kind: 'step', fieldId: `field_step_desc_${step.step_id}`, label: step.step_title || `步骤 ${sIdx + 1}` };
                return <div key={step.step_id} className="rounded-xl border border-slate-200 bg-slate-50/50 p-3.5 space-y-2.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="px-2 py-0.5 rounded bg-blue-600 text-white text-xs font-bold shrink-0">步骤 {sIdx + 1}</span>
                    <input
                      ref={(element) => { fieldRefs.current[`field_step_title_${step.step_id}`] = element; }}
                      value={step.step_title}
                      onChange={(e) =>
                        setDraft((p) => ({
                          ...p,
                          steps: p.steps.map((s) => (s.step_id === step.step_id ? { ...s, step_title: e.target.value } : s)),
                        }))
                      }
                      className="flex-1 bg-white px-2.5 py-1 rounded-lg border border-slate-200 text-xs font-semibold"
                    />
                    {renderRefineUndo(target)}
                  </div>
                  {renderParagraphEditor(target, step.description, (description) => setDraft((p) => ({
                    ...p, steps: p.steps.map((item) => item.step_id === step.step_id ? { ...item, description } : item),
                  })), 3, 'block w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm')}
                  {renderFigureBoard(`step:${step.step_id}`, target.fieldId)}
                  {renderCodeBlocks(target, step, (transform) => setDraft((current) => ({
                    ...current, steps: current.steps.map((item) => item.step_id === step.step_id ? transform(item) : item),
                  })))}
                </div>;
              })}
            </section>

            {renderSectionCard('data_analysis', '四、数据分析', 'field_data_analysis', 'sec_data')}
            {renderSectionCard('conclusion_and_error', '五、结论与误差讨论', 'field_conclusion', 'sec_conclusion')}
            </>}
          </div>
        </div>

        {/* 右侧素材池与大纲 */}
        {activeRefineSession ? <RefineChatDrawer
          key={activeRefineSession.id}
          session={activeRefineSession}
          paragraphSessions={paragraphRefineSessions}
          onSelectSession={selectParagraphRefineSession}
          composerRef={refineComposer}
          computeDiff={computeWordDiff}
          onSend={sendRefineMessage}
          onClose={closeRefineConversation}
          onKeepOriginal={closeRefineConversation}
          onAcceptLatest={() => applyRefineConversation(false)}
          onApplyEdited={() => applyRefineConversation(true)}
          onSelectVersion={(index) => editActiveRefineSession((session) => selectRefineVersion(session, index))}
          onEditCandidate={(text) => editActiveRefineSession((session) => editRefineCandidate(session, text))}
        /> : <aside className="lg:col-span-4 border-l border-slate-200 bg-slate-50/80 flex flex-col lg:overflow-hidden">
          <div className="p-3 bg-white border-b border-slate-200 flex gap-1.5 shrink-0">
            <button
              type="button"
              onClick={() => setRightPanelTab('images')}
              className={`flex-1 py-1.5 rounded-lg text-xs font-semibold ${rightPanelTab === 'images' ? 'bg-blue-50 text-blue-700 border border-blue-200' : 'text-slate-600'}`}
            >
              图片素材池 ({poolFigures.length})
            </button>
            <button
              type="button"
              onClick={() => setRightPanelTab('outline')}
              className={`flex-1 py-1.5 rounded-lg text-xs font-semibold ${rightPanelTab === 'outline' ? 'bg-blue-50 text-blue-700 border border-blue-200' : 'text-slate-600'}`}
            >
              {isSlotDraft ? '模版槽位' : '章节大纲'}
            </button>
          </div>
          <div className="flex-1 overflow-y-auto p-4 space-y-4">
            {rightPanelTab === 'images' ? (
              <FigureBoard
                containerId="pool"
                label="图片素材池"
                figures={poolFigures}
                imagesById={imagesById}
                numbers={figureNumbers}
                drag={figureDrag}
                onCaptionChange={editPoolCaption}
                onOpenImage={showFigurePreview}
                poolTargets={figureContainers.filter(acceptsImageDrop).map(({ id, label }) => ({ id, label }))}
              />
            ) : (
              <div className="space-y-1.5">
                {(isPlannedDraft ? draft.planned_sections.map((section) => [plannedFieldId(section.section_id), section.title])
                  : isSlotDraft ? draft.slots.flatMap((slot) => [[slotFieldId(slot.slot_id), slot.label],
                    ...(slot.sub_items || []).map((item) => [slotItemFieldId(slot.slot_id, item.section_id), `↳ ${item.title}`]),
                  ]) : [
                  ['sec_objective', '一、实验目的'],
                  ['sec_principle', '二、实验原理'],
                  ['sec_steps', '三、实验步骤与现象'],
                  ['sec_data', '四、数据分析'],
                  ['sec_conclusion', '五、结论与误差讨论'],
                ]).map(([id, label]) => (
                  <button
                    key={id}
                    type="button"
                    onClick={() => document.getElementById(id)?.scrollIntoView({ behavior: 'smooth' })}
                    className="w-full px-3 py-2.5 rounded-lg bg-white border border-slate-200 hover:border-blue-400 text-left text-xs font-semibold"
                  >
                    {label}
                  </button>
                ))}
              </div>
            )}
          </div>
        </aside>}
      </div>

      {pendingFigureReferences.length > 0 && (
        <div className="flex shrink-0 flex-wrap items-center gap-2 border-t border-blue-200 bg-blue-50 px-5 py-2 text-xs text-blue-950">
          <div className="min-w-0 flex-1" role="status">
            <p>图片顺序已调整{syncableFigureReferences.length > 0 &&
              `（原图 ${syncableFigureReferences[0].oldNumber} → 图 ${syncableFigureReferences[0].newNumber}${syncableFigureReferences.length > 1 ? ` 等 ${syncableFigureReferences.length} 处编号` : ''}）`}。
              {syncableFigureReferences.length > 0 && '是否同步更新正文中的图片编号引用？'}</p>
            {detachedFigureReferences.length > 0 && <p className="mt-0.5 text-amber-800">
              {detachedFigureReferences.map(({ oldNumber }) => `原图 ${oldNumber}`).join('、')}已退回素材池，相关正文引用请手动核对。
            </p>}
          </div>
          {syncableFigureReferences.length > 0 && <button type="button" onClick={() => resolveFigureReferences(true)}
            className="shrink-0 rounded-lg bg-blue-600 px-3 py-1.5 font-semibold text-white hover:bg-blue-700">一键同步正文编号</button>}
          <button type="button" onClick={() => resolveFigureReferences(false)}
            className="shrink-0 rounded-lg border border-blue-200 bg-white px-3 py-1.5 font-medium">忽略</button>
        </div>
      )}

      <footer className="flex min-h-14 shrink-0 flex-wrap items-center justify-between gap-2 border-t border-slate-200 bg-white px-4 py-2 sm:px-5">
        <div className="flex flex-wrap items-center gap-2.5">
          <button type="button" onClick={() => setCurrentStep(1)} className="px-3 py-1.5 rounded-lg border border-slate-200 text-xs font-medium text-slate-700">
            ← 返回改素材
          </button>
          <button type="button" onClick={handleSaveDraftSnapshot} className="px-3 py-1.5 rounded-lg border border-slate-200 text-xs font-medium text-slate-700 flex items-center gap-1">
            <Save className="w-3.5 h-3.5" /> 保存草稿{lastSavedTime && ` (${lastSavedTime})`}
          </button>
          {draftDirty && <span role="status" className="text-xs font-medium text-amber-700">有未保存修改</span>}
        </div>
        <button
          type="button"
          onClick={() => (placeholders.length > 0 ? setShowExportWarnModal(true) : proceedToExport())}
          className="px-5 py-2 rounded-lg bg-blue-600 hover:bg-blue-700 text-white text-sm font-semibold"
        >
          确认并导出成稿 →
        </button>
      </footer>
    </div>
  );

  const renderStep3 = () => {
    const exportTemplate = slotDraftTemplate || currentTemplate;
    const filesToShow = exportedFilesState.length || !useMockBackend
      ? exportedFilesState
      : Object.entries(outputFormats).filter(([format, enabled]) => enabled && (format !== 'tex' || exportTemplate?.engine === 'latex'))
        .map(([format]) => ({ format, filename: `${draft.title}.${format}`, path: `data/outputs/${draft.title}.${format}` }));
    return (
      <div className="p-6 max-w-5xl mx-auto space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <h1 className="text-xl font-bold text-slate-900">成稿导出与编译监控</h1>
            <p className="text-sm text-slate-500 mt-0.5">当前模版：{exportTemplate?.name || '未选择'}</p>
          </div>
          {useMockBackend && (
            <button
              type="button"
              onClick={() => {
                setDemoLatexError((v) => !v);
                setLatexRepairSuccessMsg('');
              }}
              className={`px-3.5 py-2 rounded-xl border text-xs font-semibold ${
                demoLatexError ? 'bg-red-50 border-red-300 text-red-700' : 'bg-white border-slate-200 text-slate-700'
              }`}
            >
              {demoLatexError ? '切回导出成功态' : '演示 XeLaTeX 编译报错自愈'}
            </button>
          )}
        </div>

        <div className="flex flex-wrap items-end justify-between gap-4 rounded-xl border border-slate-200 bg-white p-4">
          <fieldset className="min-w-48">
            <legend className="mb-2 text-xs font-semibold text-slate-700">导出格式</legend>
            {renderFormatChoices(exportTemplate)}
          </fieldset>
          <button type="button" onClick={() => proceedToExport()} className="rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-xs font-semibold text-blue-700">
            按所选格式重新导出
          </button>
        </div>

        {!demoLatexError && latexRepairSuccessMsg && (
          <div className="p-4 rounded-xl bg-emerald-50 border border-emerald-200 text-xs text-emerald-900">
            <div className="font-bold text-sm mb-0.5">XeLaTeX 异常已自动修复</div>
            {latexRepairSuccessMsg}
          </div>
        )}

        {demoLatexError ? (
          <div className="bg-white rounded-xl border border-red-200 overflow-hidden">
            <div className="bg-red-50 border-b border-red-200 p-4 text-sm font-bold text-red-900">
              ✖ {latexErrorDetail?.error_summary || "XeLaTeX 编译失败：第 48 行出现未闭合的数学符号 '$'（Missing $ inserted）"}
            </div>
            <div className="p-5 space-y-4">
              <div className="rounded-lg bg-slate-900 text-slate-200 font-mono text-xs overflow-x-auto">
                {(
                  latexErrorDetail?.code_snippet || [
                    { line: 46, text: '\\section{数据分析}', highlight: false },
                    { line: 47, text: '测得电容电压衰减特性符合一阶低通模型。', highlight: false },
                    { line: 48, text: '实测截止频率 f_c = 1.54 kHz，相对误差为 3.1%。', highlight: true },
                    { line: 49, text: '\\subsection{误差来源与讨论}', highlight: false },
                  ]
                ).map((row) => (
                  <div key={row.line} className={`px-4 py-1.5 flex gap-4 ${row.highlight ? 'bg-red-500/25 text-red-200 border-l-4 border-red-500 font-semibold' : ''}`}>
                    <span className="w-6 text-right text-slate-500">{row.line}</span>
                    <span>{row.text}</span>
                  </div>
                ))}
              </div>
              {showFullLatexLog && (
                <pre className="p-3 rounded-lg bg-slate-50 border border-slate-200 font-mono text-[11px] text-slate-700 overflow-x-auto">
                  {latexErrorDetail?.log_tail || '! Missing $ inserted.\nl.48 实测截止频率 f_c = 1.54 kHz，相对误差为 3.1%。'}
                </pre>
              )}
              <div className="flex flex-wrap gap-2.5">
                <button
                  type="button"
                  disabled={repairingLatex || latexRepairAttempt >= 3}
                  onClick={handleAiRepairLatex}
                  className="px-4 py-2 rounded-lg bg-blue-600 hover:bg-blue-700 text-white text-xs font-semibold inline-flex items-center gap-1.5"
                >
                  <Sparkles className="w-4 h-4" />
                  {repairingLatex ? 'AI 正在修复重编译...' : `一键让 AI 修复并重新编译 (${latexRepairAttempt}/3)`}
                </button>
                <button type="button" onClick={() => setShowFullLatexLog((v) => !v)} className="px-3.5 py-2 rounded-lg border border-slate-200 text-xs font-medium text-slate-700">
                  {showFullLatexLog ? '收起完整日志' : '查看完整日志'}
                </button>
              </div>
            </div>
          </div>
        ) : (
          <div className="bg-white rounded-xl border border-slate-200 p-5 space-y-3">
            {!filesToShow.length && <p className="text-sm text-slate-500">暂无导出的成稿。</p>}
            {filesToShow.map((file) => (
              <div key={file.format} className="p-4 rounded-xl border border-slate-200 bg-slate-50/60 flex flex-wrap items-center justify-between gap-3">
                <div>
                  <div className="text-sm font-semibold text-slate-900">
                    <span className="uppercase px-2 py-0.5 rounded bg-blue-100 text-blue-700 text-[11px] mr-2">{file.format}</span>
                    {file.filename}
                  </div>
                  <div className="text-xs text-slate-500 font-mono mt-1">{file.path}</div>
                </div>
                <div className="flex gap-2">
                  <button type="button" onClick={() => {
                    setExportPreview(null);
                    setPreviewExportFile(file);
                  }} className="px-3 py-1.5 rounded-lg bg-white border border-slate-200 text-xs font-medium">
                    预览
                  </button>
                  {!useMockBackend && (
                    <button
                      type="button"
                      onClick={() => handleDownloadExport(file)}
                      className="px-3 py-1.5 rounded-lg bg-white border border-slate-200 text-xs font-medium inline-flex items-center gap-1"
                    >
                      <Download className="w-3.5 h-3.5" /> 下载
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => handleOpenExport(file, 'open_file')}
                    className="px-3 py-1.5 rounded-lg bg-blue-600 text-white text-xs font-medium"
                  >
                    打开文件
                  </button>
                  <button
                    type="button"
                    onClick={() => handleOpenExport(file, 'reveal_in_folder')}
                    className="px-3 py-1.5 rounded-lg bg-white border border-slate-200 text-xs font-medium"
                  >
                    打开目录
                  </button>
                </div>
              </div>
            ))}
            <div className="flex justify-between pt-2">
              <button type="button" onClick={() => setCurrentStep(2)} className="px-4 py-2 rounded-lg border border-slate-200 text-xs font-medium">
                ← 返回校对台
              </button>
              {!lockedTemplate && <button
                type="button"
                onClick={() => {
                  const alt = selectedTemplateId === 'builtin_docx_table' ? 'builtin_latex_paper' : 'builtin_docx_table';
                  handleTemplateChange(alt);
                  proceedToExport(alt);
                }}
                className="px-4 py-2 rounded-lg bg-blue-50 border border-blue-200 text-blue-700 text-xs font-semibold"
              >
                更换模版重新导出（零等待）
              </button>}
            </div>
          </div>
        )}
      </div>
    );
  };

  // ============================================================================
  // 6. 模版库 / Skills / 历史 / 设置页面
  // ============================================================================

  const renderSkillsPage = () => {
    const active = skills.find((s) => s.id === activeSkillInspectId) || skills[0];
    if (!active) {
      return (
        <div className="p-6 text-sm text-slate-500">
          {backendStatus === 'connecting' ? '正在加载写作 Skills…' : '暂无可用的写作 Skills'}
        </div>
      );
    }
    const body = active.raw_markdown || `## 核心原则\n${(active.principles || []).map((p) => `- ${p}`).join('\n')}\n\n## 禁忌清单\n${(active.prohibitions || []).map((p) => `- ${p}`).join('\n')}`;
    const md = `---\nid: ${active.id}\nname: ${active.name}\ncategory: ${active.category}\npriority: ${active.priority}\n---\n\n${body}`;
    const editing = skillEdit?.id === active.id;
    const saveEditingSkill = async () => {
      const { id, category, stage, priority, description, default_enabled } = active;
      const payload = { id, category, stage, priority, description, default_enabled, name: skillEdit.name.trim(), raw_markdown: skillEdit.body };
      try {
        const updated = useMockBackend ? { ...active, ...payload } : await apiClient.updateSkill(id, payload);
        setSkills((items) => items.map((item) => item.id === id ? updated : item));
        setSkillEdit(null);
        showToast('自定义 Skill 已更新', 'success');
      } catch (error) {
        showToast(`更新 Skill 失败：${error.message}`, 'info');
      }
    };
    const deleteActiveSkill = async () => {
      if (!window.confirm(`删除 Skill「${active.name}」？`)) return;
      try {
        if (!useMockBackend) await apiClient.deleteSkill(active.id);
        setSkills((items) => items.filter((item) => item.id !== active.id));
        setSelectedRuleIds((items) => items.filter((id) => id !== active.id));
        if (selectedToneId === active.id) setSelectedToneId('academic-plain-deai');
        setSkillEdit(null);
      } catch (error) {
        showToast(`删除 Skill 失败：${error.message}`, 'info');
      }
    };
    return (
      <div className="p-6 max-w-6xl mx-auto grid grid-cols-1 lg:grid-cols-12 gap-5">
        <div className="lg:col-span-4 bg-white rounded-xl border border-slate-200 p-3 space-y-1.5">
          {skills.map((sk) => (
            <button
              key={sk.id}
              type="button"
              onClick={() => setActiveSkillInspectId(sk.id)}
              className={`w-full text-left p-3 rounded-lg border text-xs ${sk.id === active.id ? 'bg-blue-50 border-blue-300 font-semibold text-blue-900' : 'border-transparent hover:bg-slate-50'}`}
            >
              {sk.name}
            </button>
          ))}
        </div>
        <div className="lg:col-span-8 bg-white rounded-xl border border-slate-200 p-5 space-y-4">
          <div className="flex items-center justify-between border-b border-slate-200 pb-3">
            <div>
              <h2 className="font-bold text-slate-900">{active.name}</h2>
              <p className="text-xs text-slate-500">{active.description}</p>
            </div>
            <div className="flex gap-2">
              <button type="button" onClick={() => setSkillViewMode(skillViewMode === 'form' ? 'markdown' : 'form')} className="px-3 py-1.5 rounded-lg border border-slate-200 text-xs">
                切换为 {skillViewMode === 'form' ? 'Markdown' : '表单'}
              </button>
              <button
                type="button"
                onClick={async () => {
                  const cloned = { ...active, id: `custom_${Date.now()}`, name: `${active.name}（自定义）`, readonly: false };
                  try {
                    const created = useMockBackend ? cloned : await apiClient.createSkill(cloned);
                    setSkills((items) => [...items, created]);
                    setActiveSkillInspectId(created.id);
                    showToast('已复制为自定义 Skill', 'success');
                  } catch (error) {
                    showToast(`复制 Skill 失败：${error.message}`, 'info');
                  }
                }}
                className="px-3 py-1.5 rounded-lg bg-blue-600 text-white text-xs font-medium"
              >
                复制为自定义
              </button>
              {!active.readonly && !editing && (
                <>
                  <button type="button" onClick={() => setSkillEdit({ id: active.id, name: active.name, body })} className="px-3 py-1.5 rounded-lg border border-slate-200 text-xs">编辑</button>
                  <button type="button" onClick={deleteActiveSkill} className="px-3 py-1.5 rounded-lg border border-red-200 text-red-700 text-xs">删除</button>
                </>
              )}
            </div>
          </div>
          {editing ? (
            <div className="space-y-3">
              <input aria-label="Skill 名称" value={skillEdit.name} onChange={(e) => setSkillEdit((current) => ({ ...current, name: e.target.value }))} className="w-full rounded border border-slate-200 px-3 py-2 text-xs" />
              <textarea aria-label="Skill Markdown 正文" rows={12} value={skillEdit.body} onChange={(e) => setSkillEdit((current) => ({ ...current, body: e.target.value }))} className="w-full rounded border border-slate-200 px-3 py-2 text-xs font-mono" />
              <div className="flex gap-2">
                <button type="button" disabled={!skillEdit.name.trim()} onClick={saveEditingSkill} className="px-3 py-1.5 rounded-lg bg-blue-600 text-white text-xs disabled:opacity-60">保存修改</button>
                <button type="button" onClick={() => setSkillEdit(null)} className="px-3 py-1.5 rounded-lg border border-slate-200 text-xs">取消</button>
              </div>
            </div>
          ) : skillViewMode === 'form' ? (
            <div className="space-y-3 text-xs">
              <div className="p-3 rounded-lg bg-slate-50 border border-slate-200 space-y-1">
                <div className="font-bold text-slate-800">核心原则</div>
                {(active.principles || []).map((x, i) => <div key={i}>• {x}</div>)}
              </div>
              <div className="p-3 rounded-lg bg-red-50 border border-red-200 space-y-1 text-red-900">
                <div className="font-bold">禁忌清单</div>
                {(active.prohibitions || []).map((x, i) => <div key={i}>• {x}</div>)}
              </div>
            </div>
          ) : (
            <pre className="p-4 rounded-lg bg-slate-900 text-slate-100 font-mono text-xs whitespace-pre-wrap">{md}</pre>
          )}
        </div>
      </div>
    );
  };

  const testBackendConnection = async () => {
    setProbingBackend(true);
    setBackendError('');
    try {
      const input = backendInput.trim();
      let address = '';
      if (input) {
        const parsed = new URL(input);
        if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password ||
            parsed.pathname !== '/' || parsed.search || parsed.hash) {
          throw new Error('请输入后端服务地址，例如 http://127.0.0.1:8000。');
        }
        address = parsed.origin;
      }
      const client = address === backendBaseUrl ? apiClient : createApiClient(address);
      const env = await client.checkEnv();
      if (address !== backendBaseUrl) {
        setBackendBaseUrl(address);
        return;
      }
      if (!useMockBackend) {
        setEnvStatus(env);
        setEnvError('');
        if (backendStatus === 'offline' || !settingsReady) setReloadBackend((count) => count + 1);
        else setStorageRefresh((count) => count + 1);
      }
      showToast('已连接 FastAPI 后端', 'success');
    } catch (error) {
      setBackendError(`连接后端失败：${error.message}`);
    } finally {
      setProbingBackend(false);
    }
  };

  const refreshStoragePaths = () => {
    setStorageLoading(true);
    setStorageRefresh((count) => count + 1);
  };

  const refreshEnvironment = async () => {
    if (useMockBackend) {
      showToast('演示环境检查已刷新', 'success');
      return;
    }
    setEnvRefreshing(true);
    setEnvError('');
    refreshStoragePaths();
    try {
      setEnvStatus(await apiClient.checkEnv());
    } catch (error) {
      setEnvError(`环境检测失败：${error.message}`);
    } finally {
      setEnvRefreshing(false);
    }
  };

  const openStoragePath = async (key) => {
    if (useMockBackend) {
      showToast('演示模式中仅预览目录操作。');
      return;
    }
    setStorageAction(key);
    try {
      await apiClient.openStoragePath(key);
      showToast('位置已打开', 'success');
      if (storagePaths?.items.find((item) => item.key === key)?.exists === false) refreshStoragePaths();
    } catch (error) {
      showToast(`打开位置失败：${error.message}`, 'error');
    } finally {
      setStorageAction('');
    }
  };

  const clearStorageCache = async (key) => {
    setStorageAction(key);
    try {
      const snapshot = useMockBackend ? clearMockStorage(storagePaths, [key]) : await apiClient.clearStorageCache([key]);
      setStoragePaths(snapshot);
      setStorageError('');
      showToast(`${useMockBackend ? '演示清理' : '缓存清理'}完成，释放 ${formatStorageBytes(snapshot.freed_bytes)}`, 'success');
      return true;
    } catch (error) {
      showToast(`清理缓存失败：${error.message}`, 'error');
      return false;
    } finally {
      setStorageAction('');
    }
  };

  const submitSettings = async () => {
    setSettingsBusy(true);
    setSettingsFeedback(null);
    try {
      const saved = useMockBackend ? apiSettings : await apiClient.saveSettings(apiSettings);
      const previousCover = defaultCover.current;
      defaultCover.current = saved.default_cover_meta;
      setCoverMeta((cover) => cover === previousCover ? saved.default_cover_meta : cover);
      const updated = { ...DEFAULT_SETTINGS, ...saved };
      savedApiSettings.current = updated;
      setApiSettings(updated);
      if (useMockBackend) setStoragePaths((snapshot) => setMockOutputDir(snapshot, (saved.custom_output_dir || '').trim()));
      else refreshStoragePaths();
      setSettingsFeedback({ detail: useMockBackend ? 'Mock 配置已更新' : '设置已保存' });
    } catch (error) {
      setSettingsFeedback({ error: true, detail: `保存配置失败：${error.message}` });
    } finally {
      setSettingsBusy(false);
    }
  };

  const toolPaths = new Map((storagePaths?.external_tools || []).map((tool) => [tool.key, tool]));
  const environmentChecks = [
    ['Word / WPS / LibreOffice', envStatus?.word],
    ['DOC 原生 COM', envStatus?.doc_native_com, toolPaths.get('doc_native_com')],
    ['LibreOffice 降级转换', envStatus?.libreoffice_fallback, toolPaths.get('soffice')],
    ['DOC 转换引擎', envStatus?.doc_native_com || envStatus?.libreoffice_fallback ? null : envStatus?.doc_converter],
    ['XeLaTeX', envStatus?.xelatex, toolPaths.get('xelatex')],
    ['Pandoc', envStatus?.pandoc, toolPaths.get('pandoc')],
  ].filter(([, status, tool]) => status || tool);

  const repositoryUrl = import.meta.env.VITE_REPOSITORY_URL?.trim();

  const renderSettingsPage = () => (
    <div className="p-6 max-w-4xl mx-auto space-y-5">
      <h1 className="text-xl font-bold text-slate-900">系统设置与环境</h1>

      <div className="bg-white rounded-xl border border-blue-200 p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2 font-bold text-sm text-slate-900">
            <Server className="w-4 h-4 text-blue-600" />
            {useMockBackend ? '本地 Mock 演示' : 'FastAPI 后端'}
          </div>
          <div className="flex items-center gap-2">
            <span id="mock-mode-label" className="text-xs font-medium text-slate-600">本地 Mock 演示模式</span>
            <button
              type="button"
              role="switch"
              aria-labelledby="mock-mode-label"
              aria-checked={useMockBackend}
              disabled={probingBackend || settingsBusy}
              onClick={() => setUseMockBackend((value) => !value)}
              className={`w-11 h-6 rounded-full p-0.5 transition-colors ${useMockBackend ? 'bg-blue-600' : 'bg-slate-300'}`}
            >
              <div className={`w-5 h-5 rounded-full bg-white transition-transform ${useMockBackend ? 'translate-x-5' : ''}`} />
            </button>
          </div>
        </div>
        <label htmlFor="backend-url" className="block text-xs font-medium text-slate-600">后端地址</label>
        <div className="flex gap-2">
          <input
            id="backend-url"
            value={backendInput}
            onChange={(e) => setBackendInput(e.target.value)}
            disabled={probingBackend}
            className="flex-1 px-3 py-2 rounded-lg border border-slate-200 font-mono text-xs"
            placeholder="默认使用当前站点"
          />
          <button
            type="button"
            onClick={testBackendConnection}
            disabled={probingBackend || settingsBusy}
            className="px-4 py-2 rounded-lg border border-slate-200 hover:bg-slate-50 disabled:opacity-50 text-xs font-semibold"
          >
            {probingBackend ? '正在检查…' : '测试后端连通'}
          </button>
        </div>
        {backendError && <p role="alert" className="text-xs text-red-700">{backendError}</p>}
      </div>

      <form className="space-y-5" onSubmit={(event) => {
        event.preventDefault();
        if (settingsReady && !settingsBusy && !storageAction) submitSettings();
      }}>
        <ProviderSettings settings={apiSettings} onChange={setApiSettings} disabled={!settingsReady || settingsBusy}
          onTest={useMockBackend ? (request) => {
            const ok = Boolean(request.base_url && request.model && (!request.requires_api_key || request.api_key.trim()));
            return { ok, latency_ms: ok ? 12 : 0, message: '请填写地址、模型和所需的密钥。' };
          } : apiClient.testProvider}
          onPullModels={useMockBackend ? ({ provider_id }) => ({
            models: apiSettings.providers.find(({ id }) => id === provider_id)?.models || [],
          }) : apiClient.pullProviderModels} />
        <fieldset disabled={!settingsReady || settingsBusy} className="grid grid-cols-1 md:grid-cols-2 gap-3 rounded-xl border border-slate-200 bg-white p-5 text-xs disabled:opacity-60">
          <details className="md:col-span-2 rounded-lg border border-slate-200 p-3">
            <summary className="cursor-pointer font-medium text-slate-700">默认封面元数据</summary>
            <div className="mt-3 grid grid-cols-1 sm:grid-cols-3 gap-3">
              {COVER_FIELDS.map(([key, label]) => (
                <div key={key}>
                  <label htmlFor={`default-cover-${key}`} className="block text-slate-600 mb-1">{label}</label>
                  <input
                    id={`default-cover-${key}`}
                    value={apiSettings.default_cover_meta[key] || ''}
                    onChange={(event) => setApiSettings((current) => ({
                      ...current,
                      default_cover_meta: { ...current.default_cover_meta, [key]: event.target.value },
                    }))}
                    className="w-full px-2.5 py-1.5 rounded-md border border-slate-200"
                  />
                </div>
              ))}
            </div>
            <button
              type="button"
              onClick={() => setApiSettings((current) => ({ ...current, default_cover_meta: coverMeta }))}
              className="mt-3 px-3 py-1.5 rounded-lg border border-slate-200 text-slate-700"
            >
              使用当前报告封面
            </button>
          </details>
        </fieldset>
        <LocalStorageSettings snapshot={storagePaths} loading={storageLoading} error={storageError} action={storageAction}
          mock={useMockBackend} settingsBusy={settingsBusy} settingsReady={settingsReady} outputDir={apiSettings.custom_output_dir || ''}
          onOutputDirChange={(path) => setApiSettings((current) => ({ ...current, custom_output_dir: path }))}
          onRefresh={refreshStoragePaths} onOpen={openStoragePath} onClear={clearStorageCache} showToast={showToast} />
        <div className="bg-white rounded-xl border border-slate-200 p-5 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-bold text-slate-900">环境自检</h2>
            <button type="button" onClick={refreshEnvironment}
              disabled={envRefreshing || storageLoading || Boolean(storageAction)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50">
              <RefreshCw className={`h-3.5 w-3.5 ${envRefreshing ? 'animate-spin' : ''}`} aria-hidden="true" />
              刷新检测
            </button>
          </div>
          {envError && <p role="alert" className="text-xs text-red-700">{envError}</p>}
          {environmentChecks.length ? (
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
              {environmentChecks.map(([name, status, tool]) => (
                <div key={name} className={`min-w-0 p-3.5 rounded-lg border ${(tool?.ok ?? status?.ok) ? 'bg-emerald-50/70 border-emerald-200' : 'bg-amber-50/70 border-amber-200'}`}>
                  <div className="text-xs font-bold text-slate-800">{name} · {(tool?.ok ?? status?.ok) ? '就绪' : '未检测到'}</div>
                  <div className="text-[11px] text-slate-600 mt-1">{tool?.detail || status?.detail}</div>
                  {tool?.path && <p title={tool.path} className="mt-1 select-all truncate font-mono text-[11px] text-slate-700">{tool.path}</p>}
                  {status?.install_hint && <div className="text-[11px] text-slate-600 mt-1">{status.install_hint}</div>}
                </div>
              ))}
            </div>
          ) : !envError && <p role="status" className="text-xs text-slate-500">正在检测本机环境…</p>}
        </div>
        <div className="sticky bottom-0 z-10 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-white/95 p-3 shadow-sm backdrop-blur">
          {settingsFeedback && (
            <p role={settingsFeedback.error ? 'alert' : 'status'} className={`text-xs ${settingsFeedback.error ? 'text-red-700' : 'text-emerald-700'}`}>
              {settingsFeedback.detail}
            </p>
          )}
          <div className="ml-auto flex gap-2">
            <button
              type="submit"
              disabled={!settingsReady || settingsBusy || Boolean(storageAction)}
              className="px-4 py-2 rounded-lg bg-blue-600 disabled:bg-slate-300 text-white text-xs font-semibold"
            >
              保存设置
            </button>
          </div>
        </div>
      </form>
      <footer className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 py-2 text-[11px] text-slate-500" aria-label="关于 LabReport Studio">
        <span>v{appVersion}</span>
        <a href="https://spdx.org/licenses/AGPL-3.0-only.html" target="_blank" rel="noreferrer" className="underline-offset-2 hover:underline">
          AGPL-3.0 Open Source License
        </a>
        {/^(https?:)\/\//i.test(repositoryUrl || '') ? (
          <a href={repositoryUrl} target="_blank" rel="noreferrer" className="underline-offset-2 hover:underline">源码仓库</a>
        ) : <span>仓库链接待配置</span>}
      </footer>
    </div>
  );

  // ============================================================================
  // 7. 全局外壳与浮层装配
  // ============================================================================

  return (
    <div className="min-h-screen bg-[#F8FAFC] text-[#0F172A] flex font-sans antialiased">
      <aside className={`${sidebarCollapsed ? 'w-[68px]' : 'w-[220px]'} bg-white border-r border-slate-200 flex flex-col justify-between shrink-0 h-screen sticky top-0 transition-all`}>
        <div>
          <div className="h-14 px-3.5 border-b border-slate-200 flex items-center justify-between">
            <div className="flex items-center gap-2 overflow-hidden">
              <div className="w-8 h-8 rounded-lg bg-blue-600 text-white flex items-center justify-center shrink-0">
                <FileText className="w-4 h-4" />
              </div>
              {!sidebarCollapsed && <span className="font-bold text-sm truncate">LabReport Studio</span>}
            </div>
            <button type="button" onClick={() => setSidebarCollapsed((c) => !c)} className="p-1 text-slate-400">
              {sidebarCollapsed ? <ChevronRight className="w-4 h-4" /> : <ChevronLeft className="w-4 h-4" />}
            </button>
          </div>
          <nav className="p-2.5 space-y-1">
            {[
              { id: 'workspace', label: '新建报告', icon: Plus },
              { id: 'templates', label: '模版库', icon: Layers },
              { id: 'skills', label: '写作 Skills', icon: Sliders },
              { id: 'history', label: '历史记录', icon: History },
              { id: 'settings', label: '设置与环境', icon: Settings },
            ].map((item) => {
              const Icon = item.icon;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setActiveNav(item.id)}
                  className={`w-full px-2.5 py-2 rounded-lg flex items-center gap-2.5 text-sm ${
                    activeNav === item.id ? 'bg-blue-50 text-blue-700 font-semibold' : 'text-slate-600 hover:bg-slate-100'
                  }`}
                >
                  <Icon className="w-4 h-4 shrink-0" />
                  {!sidebarCollapsed && <span>{item.label}</span>}
                </button>
              );
            })}
          </nav>
        </div>

        <div className="p-3 border-t border-slate-200">
          <button
            type="button"
            onClick={() => setActiveNav('settings')}
            className="w-full p-2 rounded-lg bg-emerald-50 border border-emerald-200 flex items-center gap-2 text-left"
          >
            <span className={`w-2.5 h-2.5 rounded-full shrink-0 ${useMockBackend ? 'bg-amber-500' : { online: 'bg-emerald-500', connecting: 'bg-slate-400', offline: 'bg-red-500' }[backendStatus]}`} />
            {!sidebarCollapsed && (
              <div className="min-w-0">
                <div className="text-[11px] font-semibold text-slate-800 truncate">
                  {useMockBackend ? 'Mock 预览模式' : { online: 'FastAPI 已连接', connecting: '正在连接 FastAPI', offline: 'FastAPI 连接失败' }[backendStatus]}
                </div>
                <div className="text-[10px] text-slate-500 truncate">设置与环境</div>
              </div>
            )}
          </button>
        </div>
      </aside>

      <div className="flex-1 flex flex-col min-w-0">
        <header className="h-14 bg-white border-b border-slate-200 px-5 flex items-center justify-between gap-3 sticky top-0 z-20">
          <div className="flex items-center gap-2">
            <select
              value={selectedPresetId}
              onChange={(e) => handleSelectPreset(e.target.value)}
              className="px-2.5 py-1.5 rounded-lg border border-slate-200 bg-slate-50 text-xs font-semibold"
            >
              <option value="">课程预设</option>
              {presets.map((p) => (
                <option key={p.preset_id} value={p.preset_id}>{p.name}</option>
              ))}
            </select>
            <button type="button" onClick={() => { setEditingPresetId(''); setNewPresetName(''); setShowSavePresetModal(true); }} className="px-2.5 py-1.5 rounded-lg border border-slate-200 text-xs font-medium text-slate-600">
              存为预设
            </button>
            {presets.some((item) => item.preset_id === selectedPresetId) && (
              <>
                <button type="button" onClick={() => {
                  setEditingPresetId(selectedPresetId);
                  setNewPresetName(presets.find((item) => item.preset_id === selectedPresetId).name);
                  setShowSavePresetModal(true);
                }} className="px-2.5 py-1.5 rounded-lg border border-slate-200 text-xs">更新预设</button>
                <button type="button" onClick={handleDeleteSelectedPreset} className="px-2.5 py-1.5 rounded-lg border border-slate-200 text-xs text-red-700">删除预设</button>
              </>
            )}
          </div>
          {activeNav === 'workspace' && (
            <div className="flex items-center gap-1.5">
              {['素材与配置', '草稿校对', '导出成稿'].map((lbl, idx) => (
                <button
                  key={lbl}
                  type="button"
                  disabled={!useMockBackend && ((idx === 1 && !draft) || (idx === 2 && !exportedFilesState.length && !demoLatexError))}
                  onClick={() => setCurrentStep(idx + 1)}
                  className={`px-2.5 py-1 rounded-lg text-xs font-semibold disabled:opacity-50 ${
                    currentStep === idx + 1 ? 'bg-blue-600 text-white' : 'bg-slate-100 text-slate-600'
                  }`}
                >
                  {idx + 1}. {lbl}
                </button>
              ))}
            </div>
          )}
        </header>

        <main className="flex-1 min-h-0">
          {activeNav === 'workspace' && currentStep === 1 && renderStep1()}
          {activeNav === 'workspace' && currentStep === 2 && renderStep2()}
          {activeNav === 'workspace' && currentStep === 3 && renderStep3()}
          <TemplateWorkbench
            active={activeNav === 'templates'}
            templates={templates}
            selectedId={managedTemplateId || selectedTemplateId}
            onSelect={setManagedTemplateId}
            onImport={() => setTplWizard({ open: true, step: 1, file: null, name: '', tempId: '', engine: 'docx', layoutType: 'table', layoutMode: 'fine_slots', parseStrategy: 'docx_skeleton', slots: [], warnings: [] })}
            onUse={(id) => { handleTemplateChange(id); setActiveNav('workspace'); setCurrentStep(1); }}
            onUpdate={updateManagedTemplate}
            onDelete={(id) => {
              const remaining = templates.filter((template) => template.id !== id);
              setTemplates((current) => current.filter((template) => template.id !== id));
              setSelectedTemplateId((current) => current === id ? (remaining[0]?.id || '') : current);
            }}
            api={apiClient}
            mock={useMockBackend}
            engineLabel={templateEngineLabel}
          />
          {activeNav === 'skills' && renderSkillsPage()}
          {activeNav === 'history' && (
            <div className="p-6 max-w-4xl mx-auto space-y-3">
              <h1 className="text-xl font-bold">本地草稿历史</h1>
              {historyList.length === 0 && <p className="text-sm text-slate-500">暂无保存的草稿</p>}
              {historyList.map((h) => (
                <div key={h.draft_id} className="bg-white rounded-xl border border-slate-200 p-4 flex items-center justify-between">
                  <div>
                    <div className="font-semibold text-sm">{h.title}</div>
                    <div className="text-xs text-slate-500 mt-1">{h.template_name} · {h.updated_at} · {h.img_count} 张图{h.formats.length ? ` · ${h.formats.map((format) => format.toUpperCase()).join(' / ')}` : ''}</div>
                  </div>
                  <button
                    type="button"
                    onClick={() => handleLoadDraft(h.draft_id)}
                    className="px-3 py-1.5 rounded-lg bg-blue-600 text-white text-xs font-medium"
                  >
                    载入校对台
                  </button>
                  <button type="button" aria-label={`删除草稿 ${h.title}`} onClick={() => handleDeleteDraft(h)} className="px-3 py-1.5 text-red-700">
                    <Trash2 className="w-4 h-4" />
                  </button>
                </div>
              ))}
            </div>
          )}
          {activeNav === 'settings' && renderSettingsPage()}
        </main>
      </div>

      {/* Prompt 5 层预览抽屉 */}
      {showPromptDrawer && (
        <div className="fixed inset-0 z-50 flex justify-end bg-slate-900/40">
          <div className="w-full max-w-xl bg-white h-full flex flex-col shadow-2xl">
            <div className="px-5 py-4 border-b border-slate-200 flex items-center justify-between">
              <h3 className="font-bold text-sm">
                最终 Prompt 5 层组装预览{remotePrompt && `（约 ${remotePrompt.estimated_tokens} tokens）`}
              </h3>
              <button type="button" aria-label="关闭 Prompt 预览" onClick={() => setShowPromptDrawer(false)}><X className="w-4 h-4" /></button>
            </div>
            <div className="flex-1 overflow-y-auto p-5 space-y-3">
              {promptError && <p role="alert" className="text-sm text-red-700">{promptError}</p>}
              {!useMockBackend && !remotePrompt && !promptError && <p role="status" className="text-sm text-slate-500">正在组装 Prompt…</p>}
              {(useMockBackend ? localPromptLayers : remotePrompt?.assembled_prompt_layers || []).map((layer) => (
                <div key={layer.title} className="rounded-xl border border-slate-200 overflow-hidden">
                  <div className="px-3 py-2 bg-slate-50 border-b text-xs font-bold flex justify-between">
                    <span>{layer.title}</span>
                    <span className="text-blue-700">{layer.badge}</span>
                  </div>
                  <pre className="p-3 bg-slate-900 text-slate-100 font-mono text-[11px] whitespace-pre-wrap">{layer.content}</pre>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* 分阶段生成遮罩 */}
      {generatingState.open && (
        <div className="fixed inset-0 z-50 bg-slate-900/45 flex items-center justify-center p-4">
          <div className="bg-white rounded-2xl p-6 max-w-sm w-full space-y-3 shadow-xl">
            <div className="font-bold text-sm flex items-center gap-2">
              <RefreshCw className="w-4 h-4 text-blue-600 animate-spin" /> 正在生成结构化实验草稿...
            </div>
            <div className="text-xs text-slate-600">阶段 {generatingState.stage}/3：处理图片、装配 Skills 与结构化提取</div>
          </div>
        </div>
      )}

      {/* 高清灯箱 */}
      {lightboxImg && (
        <div
          className="fixed inset-0 z-50 bg-slate-950/85 flex flex-col"
          onWheel={(e) => {
            e.preventDefault();
            setLightboxZoom((z) => Math.min(3, Math.max(0.5, Number((z + (e.deltaY < 0 ? 0.2 : -0.2)).toFixed(2)))));
          }}
        >
          <div className="h-14 px-5 flex items-center justify-between text-white border-b border-white/10">
            <span className="text-sm font-mono">{lightboxImg.img_id} · {lightboxImg.note}</span>
            <div className="flex items-center gap-2">
              <span className="text-xs font-mono">{Math.round(lightboxZoom * 100)}%</span>
              <button type="button" onClick={() => setLightboxImg(null)} className="p-1.5 rounded bg-white/15"><X className="w-4 h-4" /></button>
            </div>
          </div>
          <div onClick={() => setLightboxImg(null)} className="flex-1 overflow-auto flex items-center justify-center p-8">
            <img
              src={lightboxImg.preview_url}
              alt={lightboxImg.note}
              onClick={(e) => e.stopPropagation()}
              style={{ transform: `scale(${lightboxZoom})` }}
              className="max-w-3xl max-h-[75vh] rounded-xl bg-white"
            />
          </div>
        </div>
      )}

      {activeNav === 'workspace' && currentStep === 1 && pickingGuide && <GuidePagePicker
        key={pickingGuide.guide_id} guide={pickingGuide} assetUrl={apiClient.resolveAssetUrl}
        onClose={() => setPickingGuideId('')}
        onConfirm={(selectedPages) => {
          setGuides((current) => current.map((guide) => guide.guide_id === pickingGuide.guide_id ? { ...guide, selected_pages: selectedPages } : guide));
          setPickingGuideId('');
        }} />}

      {/* 局部 Skill Diff 润色弹窗 */}
      {refineModal.open && (
        <div className="fixed inset-0 z-50 bg-slate-900/50 flex items-center justify-center p-4">
          <div className="bg-white rounded-2xl w-full max-w-4xl max-h-[88vh] flex flex-col overflow-hidden shadow-2xl">
            <div className="px-5 py-3.5 border-b flex items-center justify-between">
              <h3 className="font-bold text-sm">局部 Skill 润色 · {refineModal.sectionTitle}</h3>
              <button type="button" onClick={() => setRefineModal((p) => ({ ...p, open: false }))}><X className="w-4 h-4" /></button>
            </div>
            <div className="p-5 overflow-y-auto space-y-4 flex-1">
              <div className="flex flex-wrap gap-2">
                {skills.filter((item) => !item.stage || item.stage.includes('refine')).map(({ id, name }) => (
                  <button
                    key={id}
                    type="button"
                    onClick={() => setRefineModal((p) => ({ ...p, skillId: id }))}
                    className={`px-3 py-1.5 rounded-lg text-xs border ${refineModal.skillId === id ? 'bg-blue-600 text-white border-blue-600' : 'bg-white text-slate-700 border-slate-200'}`}
                  >
                    {name}
                  </button>
                ))}
              </div>
              <div className="flex gap-2">
                <input
                  value={refineModal.instruction}
                  onChange={(e) => setRefineModal((p) => ({ ...p, instruction: e.target.value }))}
                  placeholder="可选临时指令..."
                  className="flex-1 px-3 py-1.5 rounded-lg border border-slate-200 text-xs"
                />
                <button type="button" disabled={refineModal.loading} onClick={runSkillRefine} className="px-4 py-1.5 rounded-lg bg-blue-600 text-white text-xs font-semibold disabled:opacity-60">
                  {refineModal.loading ? '润色中...' : '生成 Diff 对比'}
                </button>
              </div>
              {refineDiff && (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-sm leading-7">
                  <div className="p-3.5 rounded-xl border border-red-200 bg-white whitespace-pre-wrap">
                    {refineDiff.left.map((seg, i) =>
                      seg.status === 'removed' ? <span key={i} className="bg-red-100 text-red-800 line-through px-0.5">{seg.text}</span> : <React.Fragment key={i}>{seg.text}</React.Fragment>
                    )}
                  </div>
                  <div className="p-3.5 rounded-xl border border-emerald-200 bg-white whitespace-pre-wrap">
                    {refineDiff.right.map((seg, i) =>
                      seg.status === 'added' ? <span key={i} className="bg-emerald-100 text-emerald-900 font-medium px-0.5">{seg.text}</span> : <React.Fragment key={i}>{seg.text}</React.Fragment>
                    )}
                  </div>
                </div>
              )}
              {refineModal.extractedTables.length > 0 && (
                <div className="space-y-1.5 text-xs text-slate-700">
                  {refineModal.extractedTables.map((table) => (
                    <div key={table.table_id} className="rounded border border-slate-200 px-3 py-2">
                      {table.caption} · {table.rows.length} 行
                    </div>
                  ))}
                </div>
              )}
            </div>
            <div className="px-5 py-3 bg-slate-50 border-t flex justify-end gap-2">
              <button type="button" onClick={() => setRefineModal((p) => ({ ...p, open: false }))} className="px-3 py-1.5 rounded-lg border text-xs">取消</button>
              <button
                type="button"
                disabled={!refineModal.revisedText && !refineModal.extractedTables.length}
                onClick={() => {
                  const applyRefinement = (section) => {
                    const existingIds = new Set(section.tables.map((table) => table.table_id));
                    const extra = refineModal.extractedTables.map((table, index) =>
                      existingIds.has(table.table_id) ? { ...table, table_id: `tbl_refine_${Date.now()}_${index}` } : table
                    );
                    return { ...section, content: refineModal.revisedText, tables: [...section.tables, ...extra] };
                  };
                  if (refineModal.sectionKey === 'planned_section') updatePlannedSection(refineModal.sectionId, applyRefinement);
                  else setDraft((current) => ({ ...current, [refineModal.sectionKey]: applyRefinement(current[refineModal.sectionKey]) }));
                  setRefineModal((p) => ({ ...p, open: false }));
                  showToast('已采用新版润色内容', 'success');
                }}
                className="px-4 py-1.5 rounded-lg bg-blue-600 disabled:bg-slate-300 text-white text-xs font-semibold"
              >
                采用新版
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 自定义模版 3 步导入校准弹窗 */}
      {tplWizard.open && (
        <div className="fixed inset-0 z-50 bg-slate-900/50 flex items-center justify-center p-4">
          <div className="bg-white rounded-2xl w-full max-w-2xl max-h-[90vh] overflow-y-auto p-6 space-y-4 shadow-2xl">
            <div className="flex justify-between items-center">
              <h3 className="font-bold text-sm">导入自定义模版（步骤 {tplWizard.step}/3）</h3>
              <button type="button" onClick={() => setTplWizard((p) => ({ ...p, open: false }))}><X className="w-4 h-4" /></button>
            </div>
            {tplWizard.step === 1 && (
              <div className="space-y-3 text-xs">
                <input
                  value={tplWizard.name}
                  onChange={(e) => setTplWizard((p) => ({ ...p, name: e.target.value }))}
                  placeholder="模版名称，例如：大学物理实验报告模版"
                  className="w-full px-3 py-2 rounded-lg border border-slate-300"
                />
                <input
                  type="file"
                  accept=".doc,.docx,.pdf,.tex"
                  onChange={(e) => setTplWizard((p) => ({ ...p, file: e.target.files?.[0] || null }))}
                  className="w-full text-xs"
                />
                <div className="flex justify-end">
                  <button type="button" disabled={!tplWizard.name.trim() || (!useMockBackend && !tplWizard.file)} onClick={startTemplateImportParse} className="px-4 py-2 rounded-lg bg-blue-600 disabled:bg-slate-300 text-white font-semibold">
                    开始解析槽位 →
                  </button>
                </div>
              </div>
            )}
            {tplWizard.step === 2 && (
              <div className="py-8 text-center text-xs text-slate-600 space-y-2">
                <RefreshCw className="w-6 h-6 text-blue-600 animate-spin mx-auto" />
                <div>正在提取文档骨架、识别待填槽位并试渲染校验...</div>
              </div>
            )}
            {tplWizard.step === 3 && (
              <div className="space-y-3 text-xs">
                {tplWizard.originalExt === 'doc' && (
                  <span className="inline-block rounded-full bg-blue-50 px-2 py-0.5 font-semibold text-blue-700">
                    {templateEngineLabel(tplWizard.engine, tplWizard.originalExt)}
                  </span>
                )}
                {broadImport && (
                  <p className="rounded-lg border border-teal-200 bg-teal-50 p-2.5 text-teal-900">
                    已识别为{tplWizard.layoutMode === 'mega_cell' ? '大通栏表格容器' : '宽泛正文容器'}。保存后可按指导书规划大纲并写入正文。
                  </p>
                )}
                {tplWizard.previewImageUrl && (
                  <img src={tplWizard.previewImageUrl} alt="模版首页" className="mx-auto max-h-56 rounded border border-slate-200" />
                )}
                {tplWizard.warnings.map((w, i) => (
                  w === DOC_FALLBACK_WARNING ? (
                    <div key={i} role="alert" className="flex items-start gap-2 rounded-lg border border-amber-400 bg-amber-100 p-3 font-semibold text-amber-950">
                      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
                      <span>{w}</span>
                    </div>
                  ) : (
                    <div key={i} className="p-2 rounded-lg bg-amber-50 border border-amber-200 text-amber-800">{w}</div>
                  )
                ))}
                {tplWizard.mode === 'template_slots' ? (tplWizard.schema.length > 0 && (
                  <fieldset className="space-y-2 rounded-lg border border-slate-200 p-3">
                    <legend className="px-1 font-semibold">保留需要填写的槽位</legend>
                    {tplWizard.schema.map((slot) => (
                      <label key={slot.slot_id} className="flex items-center gap-2">
                        <input
                          type="checkbox"
                          checked={!tplWizard.ignoredSlots.includes(slot.slot_id)}
                          onChange={(event) => {
                            const checked = event.target.checked;
                            setTplWizard((previous) => ({
                              ...previous,
                              ignoredSlots: checked
                                ? previous.ignoredSlots.filter((id) => id !== slot.slot_id)
                                : [...previous.ignoredSlots, slot.slot_id],
                            }));
                          }}
                        />
                        <span>{slot.label}</span>
                        {slot.accepts_images && <span className="text-slate-500">可插图</span>}
                      </label>
                    ))}
                  </fieldset>
                )) : <div className="border rounded-lg overflow-hidden">
                  <table className="w-full text-left">
                    <thead className="bg-slate-50 border-b">
                      <tr><th className="p-2">检测到的原文档位置</th><th className="p-2">映射字段校准</th></tr>
                    </thead>
                    <tbody>
                      {tplWizard.slots.map((s, idx) => (
                        <tr key={s.slot_key} className="border-b last:border-b-0">
                          <td className="p-2">{s.location_desc}</td>
                          <td className="p-2">
                            <select
                              value={s.mapped_field}
                              onChange={(e) =>
                                setTplWizard((p) => ({
                                  ...p,
                                  slots: p.slots.map((x, i) => (i === idx ? { ...x, mapped_field: e.target.value } : x)),
                                }))
                              }
                              className="px-2 py-1 rounded border border-slate-200 bg-white"
                            >
                              <option value="title">实验题目</option>
                              <option value="cover_meta.student_name">姓名</option>
                              <option value="cover_meta.student_id">学号</option>
                              <option value="cover_meta.course_name">课程名称</option>
                              <option value="cover_meta.class_name">班级</option>
                              <option value="cover_meta.major">专业</option>
                              <option value="cover_meta.instructor">指导教师</option>
                              <option value="cover_meta.experiment_date">实验日期</option>
                              <option value="objective">一、实验目的</option>
                              <option value="principle">二、实验原理</option>
                              <option value="equipment">实验器材</option>
                              <option value="steps">三、实验步骤循环</option>
                              <option value="data_analysis">四、数据分析</option>
                              <option value="conclusion_and_error">五、结论与误差</option>
                              <option value="ignore">忽略此槽位</option>
                            </select>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>}
                <div className="flex justify-end">
                  <button
                    type="button"
                    disabled={!broadImport && tplWizard.mode === 'template_slots' && tplWizard.schema.length === tplWizard.ignoredSlots.length}
                    onClick={confirmCustomTemplate}
                    className="px-4 py-2 rounded-lg bg-blue-600 text-white font-semibold disabled:opacity-50"
                  >
                    保存至自定义模版库
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* 导出前占位符提醒 */}
      {showExportWarnModal && (
        <div className="fixed inset-0 z-50 bg-slate-900/45 flex items-center justify-center p-4">
          <div className="bg-white rounded-2xl p-6 max-w-md w-full space-y-4 shadow-xl">
            <h3 className="font-bold text-sm text-amber-800">尚有 {placeholders.length} 处待核对占位符未处理</h3>
            <p className="text-xs text-slate-600">直接导出将会在成稿中保留占位标记，建议返回逐项填补。</p>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => {
                  setShowExportWarnModal(false);
                  handleNextPlaceholder();
                }}
                className="px-4 py-2 rounded-lg bg-blue-600 text-white text-xs font-semibold"
              >
                返回填补
              </button>
              <button type="button" onClick={() => proceedToExport()} className="px-3 py-2 rounded-lg border text-xs">
                忽略并导出
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 存为预设 */}
      {showSavePresetModal && (
        <div className="fixed inset-0 z-50 bg-slate-900/45 flex items-center justify-center p-4">
          <div className="bg-white rounded-2xl p-5 max-w-sm w-full space-y-3 shadow-xl">
            <h3 className="font-bold text-sm">{editingPresetId ? '更新课程预设' : '保存为课程预设'}</h3>
            <input
              value={newPresetName}
              onChange={(e) => setNewPresetName(e.target.value)}
              placeholder="如：高频电子线路实验"
              className="w-full px-3 py-2 rounded-lg border text-sm"
            />
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setShowSavePresetModal(false)} className="px-3 py-1.5 rounded-lg border text-xs">取消</button>
              <button type="button" onClick={handleSaveNewPreset} className="px-4 py-1.5 rounded-lg bg-blue-600 text-white text-xs font-semibold">保存</button>
            </div>
          </div>
        </div>
      )}

      {/* 成稿预览弹窗 */}
      {previewExportFile && (
        <div className="fixed inset-0 z-50 bg-slate-900/60 flex items-center justify-center p-4">
          <div role="dialog" aria-modal="true" aria-labelledby="export-preview-title" className="bg-white rounded-2xl w-full max-w-4xl max-h-[85vh] flex flex-col overflow-hidden">
            <div className="px-5 py-3 border-b flex justify-between items-center">
              <span id="export-preview-title" className="font-bold text-sm">{previewExportFile.filename}</span>
              <button type="button" aria-label="关闭预览" onClick={() => setPreviewExportFile(null)}><X className="w-4 h-4" /></button>
            </div>
            {useMockBackend ? (
              <div className="p-6 overflow-y-auto space-y-4">
                <h2 className="text-center font-bold text-lg">{draft.title}</h2>
                {isPlannedDraft ? draft.planned_sections.map((section) => (
                  <div key={section.section_id} className="space-y-1">
                    <h3 className={section.level === 2 ? 'text-sm font-semibold' : 'font-semibold'}>{section.title}</h3>
                    <p className="whitespace-pre-wrap text-sm">{section.content}</p>
                    {section.figures.map((figure) => {
                      const image = images.find((item) => item.img_id === figure.img_id);
                      return image && <figure key={figure.img_id} className="mx-auto max-w-sm text-center text-xs">
                        <img className="mx-auto max-h-48 object-contain" src={image.preview_url} alt={figure.caption} /><figcaption>{figure.caption}</figcaption>
                      </figure>;
                    })}
                  </div>
                )) : isSlotDraft ? draft.slots.map((slot) => (
                  <div key={slot.slot_id} className="space-y-1">
                    <h3 className="font-semibold">{slot.label}</h3>
                    <p className="whitespace-pre-wrap text-sm">{coverSlotKey(slot) ? coverMeta[coverSlotKey(slot)] : slot.content}</p>
                    {(slot.sub_items || []).map((item) => <div key={item.section_id} className="space-y-1 pl-3">
                      <h4 className="text-sm font-semibold">{item.title}</h4>
                      <p className="whitespace-pre-wrap text-sm">{item.content}</p>
                      {(item.code_blocks || []).map((block) => <pre key={block.code_id} className="overflow-auto rounded bg-slate-100 p-2 text-xs">{block.code}</pre>)}
                      {(item.figures || []).map((figure) => {
                        const image = imagesById.get(figure.img_id);
                        return image && <figure key={figure.img_id} className="mx-auto max-w-sm text-center text-xs">
                          <img className="mx-auto max-h-48 object-contain" src={image.preview_url} alt={figure.caption} /><figcaption>{figure.caption}</figcaption>
                        </figure>;
                      })}
                    </div>)}
                  </div>
                )) : <>
                  <RichAcademicPreview text={draft.objective.content} includeFormulas={genOptions.include_formulas} allowSubheadings={genOptions.allow_subheadings} />
                  <RichAcademicPreview text={draft.principle.content} includeFormulas={genOptions.include_formulas} allowSubheadings={genOptions.allow_subheadings} />
                </>}
              </div>
            ) : ['doc', 'docx'].includes(previewExportFile.format) ? (
              <div className="p-6 space-y-3 text-sm text-slate-600">
                <p>请在本地文字处理软件中查看 {previewExportFile.format.toUpperCase()} 成稿。</p>
                <button type="button" onClick={() => handleOpenExport(previewExportFile, 'open_file')} className="text-blue-700 font-semibold">
                  打开文件
                </button>
                {exportedFilesState.some((file) => file.format === 'pdf') && (
                  <button type="button" onClick={() => setPreviewExportFile(exportedFilesState.find((file) => file.format === 'pdf'))} className="ml-4 text-blue-700 font-semibold">
                    查看同次导出的 PDF
                  </button>
                )}
              </div>
            ) : exportPreview?.file !== previewExportFile ? (
              <p role="status" className="p-6 text-sm text-slate-600">正在加载成稿…</p>
            ) : exportPreview.error ? (
              <p role="alert" className="p-6 text-sm text-red-700">{exportPreview.error}</p>
            ) : exportPreview.url ? (
              <iframe title={previewExportFile.filename} src={exportPreview.url} className="w-full h-[70vh]" />
            ) : (
              <pre className="p-6 overflow-auto text-xs whitespace-pre-wrap">{exportPreview.text}</pre>
            )}
            {!useMockBackend && (
              <div className="px-5 py-3 border-t border-slate-200 text-right">
                <button type="button" onClick={() => handleDownloadExport(previewExportFile)} className="text-xs font-semibold text-blue-700">
                  下载文件
                </button>
              </div>
            )}
          </div>
        </div>
      )}

      {toast && (
        <div role={toast.type === 'error' ? 'alert' : 'status'} className="fixed bottom-5 left-1/2 -translate-x-1/2 z-[60] px-4 py-2 rounded-xl bg-slate-900 text-white text-xs font-medium shadow-lg">
          {toast.message}
        </div>
      )}
    </div>
  );
}
