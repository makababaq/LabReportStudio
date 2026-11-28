import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ChevronLeft, ChevronRight, Copy, ExternalLink, FileCode, FolderOpen, Lock, PenLine, Plus, RefreshCw, Save, Trash2 } from 'lucide-react';

const buttonStyle = 'inline-flex items-center justify-center gap-1.5 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50';
const primaryButtonStyle = 'inline-flex items-center justify-center gap-1.5 rounded-md bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-blue-700 disabled:opacity-50';
const inputStyle = 'w-full min-w-0 rounded-md border border-slate-300 bg-white px-2 py-1.5 text-sm focus:border-blue-500 focus:outline-none';
const SOURCE_SHORTCUTS = [
  { label: '标题', snippet: String.raw`\VAR{title | tex}`, description: '实验报告题目' },
  { label: '步骤循环', snippet: String.raw`\VAR{blocks.report_steps(steps)}`, description: '依次插入实验步骤及对应图表' },
  { label: '三线表', snippet: String.raw`\VAR{blocks.tables(data_analysis.tables)}`, description: '插入数据分析中的表格' },
];
const MOCK_SOURCE = String.raw`\BLOCK{import "report_blocks.tex.j2" as blocks}
\documentclass{ctexart}
\usepackage[margin=25mm]{geometry}
\begin{document}
\section*{\VAR{title | tex}}
\VAR{blocks.report_steps(steps)}
\end{document}`;

function EngineBadge({ item, label }) {
  return <span className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] font-semibold ${item.engine === 'latex' ? 'bg-teal-50 text-teal-700' : 'bg-blue-50 text-blue-700'}`}>
    {label(item.engine)}
  </span>;
}

function TemplatePreview({ template, api, zoom, onRefresh, busy, mock }) {
  const candidate = template.preview_url;
  const isPdf = candidate && /\.pdf(?:[?#]|$)/i.test(candidate);
  const url = isPdf ? api.resolveAssetUrl(candidate) : '';
  const thumbnail = template.thumbnail_url || (!isPdf ? candidate : '');
  return url ? (
    <iframe
      key={`${url}:${zoom}`}
      title={`${template.name} PDF 预览`}
      src={`${url.split('#')[0]}#zoom=${zoom}`}
      className="h-full min-h-72 w-full border-0 bg-slate-100"
    />
  ) : (
    <div className="flex min-h-72 flex-1 items-center justify-center overflow-auto bg-slate-100 p-5">
      <div className="flex max-w-full flex-col items-center gap-3 text-center">
        {thumbnail && <img src={api.resolveAssetUrl(thumbnail)} alt="模板首页缩略图" className="max-h-[30vh] max-w-full rounded border border-slate-200 object-contain" />}
        <p className="text-xs text-slate-600">{mock ? '演示模式使用预览示例' : '暂无 PDF 预览'}</p>
        {mock ? (
          <article className="min-w-56 border border-slate-200 bg-white px-5 py-8 text-center shadow-sm">
            <h3 className="text-sm font-semibold text-slate-900">{template.name}</h3>
            <p className="mt-3 text-xs text-slate-600">实验目的 · 实验步骤 · 数据分析</p>
          </article>
        ) : <button type="button" onClick={onRefresh} disabled={busy} className={buttonStyle}><RefreshCw size={14} />立即生成预览</button>}
      </div>
    </div>
  );
}

function describeLocator(locator) {
  if (!locator || typeof locator !== 'object') return String(locator ?? '');
  if ('table_idx' in locator) return `表 ${locator.table_idx} · 行 ${locator.row} · 列 ${locator.col}`;
  if ('para_idx' in locator) return `段落 ${locator.para_idx}${locator.label_prefix ? ` · ${locator.label_prefix}` : ''}`;
  return JSON.stringify(locator);
}

function SlotRules({ slots, onChange, onSave, busy, dirty }) {
  return (
    <>
      <fieldset disabled={busy} className="min-h-0 min-w-0 flex-1 space-y-3 overflow-y-auto p-3">
        {!slots.length && <p className="px-1 text-xs text-slate-500">未识别到可配置槽位</p>}
        {slots.map((slot) => (
          <div key={slot.slot_id} className="space-y-2 rounded-lg border border-slate-200 bg-white p-3 text-xs">
            <label className="flex items-center justify-between gap-2 font-semibold text-slate-800">
              <span className="truncate">{slot.label || '槽位'}</span>
              <span className="inline-flex shrink-0 items-center gap-1 font-normal"><input type="checkbox" aria-label={`${slot.label}启用`} checked={slot.enabled !== false} onChange={(event) => onChange(slot.slot_id, { enabled: event.target.checked })} />启用</span>
            </label>
            <small title={describeLocator(slot.locator)} className="block break-all font-mono text-[11px] text-slate-500">{describeLocator(slot.locator)}</small>
            <label className="block space-y-1"><span>槽位名称</span><input aria-label={`${slot.label}槽位名称`} value={slot.label} onChange={(event) => onChange(slot.slot_id, { label: event.target.value })} className={inputStyle} maxLength={120} /></label>
            <label className="flex items-center gap-2"><input type="checkbox" aria-label={`${slot.label}允许插图`} checked={Boolean(slot.accepts_images)} disabled={slot.slot_type === 'inline_blank' || slot.sample_style?.inline === true} onChange={(event) => onChange(slot.slot_id, { accepts_images: event.target.checked })} />允许插图</label>
            <label className="flex items-center gap-2"><input type="checkbox" aria-label={`${slot.label}允许代码`} checked={slot.allow_code !== false} onChange={(event) => onChange(slot.slot_id, { allow_code: event.target.checked, ...(event.target.checked ? {} : { code_only_hint: false }) })} />允许代码</label>
            <label className="flex items-center gap-2"><input type="checkbox" aria-label={`${slot.label}纯代码/少字模式`} checked={Boolean(slot.code_only_hint)} disabled={slot.allow_code === false} onChange={(event) => onChange(slot.slot_id, { code_only_hint: event.target.checked })} />纯代码/少字模式</label>
            <label className="block space-y-1"><span>最大图宽（mm）</span><input aria-label={`${slot.label}最大图宽`} type="number" min="0.1" step="0.1" placeholder="按槽位净宽自适应" value={slot.max_image_width_mm ?? ''} onChange={(event) => onChange(slot.slot_id, { max_image_width_mm: event.target.value })} className={inputStyle} /></label>
            <label className="block space-y-1"><span>单格 AI 提示</span><textarea aria-label={`${slot.label}单格 AI 提示`} rows={2} value={slot.slot_hint || ''} onChange={(event) => onChange(slot.slot_id, { slot_hint: event.target.value })} className={inputStyle} maxLength={500} /></label>
          </div>
        ))}
      </fieldset>
      <div className="shrink-0 border-t border-slate-200 bg-white p-3">
        <button type="button" className={`${primaryButtonStyle} w-full`} onClick={onSave} disabled={!dirty || busy || !slots.length}><Save size={14} />保存槽位规则</button>
      </div>
    </>
  );
}

function CompilerDetails({ error }) {
  if (!error) return null;
  const line = error.error_line;
  return (
    <details key={`${line}:${error.error_summary}:${error.log_tail}`} open className="max-h-52 shrink-0 overflow-auto border-t border-rose-200 bg-rose-50 text-xs text-rose-900">
      <summary className="cursor-pointer px-3 py-2 font-semibold">{line > 0 ? `第 ${line} 行 · ` : ''}{error.error_summary || 'LaTeX 编译失败'}</summary>
      <div className="space-y-2 px-3 pb-3">
        {(error.code_snippet || []).length > 0 && <pre className="overflow-auto rounded border border-rose-200 bg-white p-1.5 font-mono">{error.code_snippet.map((row, index) => (
          <span key={`${row.line}:${index}`} className={`block min-w-max ${row.highlight || row.line === line ? 'bg-rose-100 font-semibold' : ''}`}>{row.line}  {row.text}</span>
        ))}</pre>}
        {error.log_tail && <pre className="overflow-auto whitespace-pre-wrap text-[11px]">{error.log_tail}</pre>}
      </div>
    </details>
  );
}

export default function TemplateWorkbench({ active, templates, selectedId, onSelect, onImport, onUse, onUpdate, onDelete, api, mock, engineLabel }) {
  const selected = templates.find((template) => template.id === selectedId) || templates[0];
  const templateId = selected?.id;
  const isLatex = selected?.engine === 'latex';
  const editableWord = Boolean(selected && !selected.readonly && !isLatex);
  const editableLatexSlots = isLatex && !selected.readonly && selected.mode === 'template_slots' && selected.slots_schema?.length > 0;
  const [collapsed, setCollapsed] = useState(false);
  const [zoom, setZoom] = useState(100);
  const [notice, setNotice] = useState({});
  const [busy, setBusy] = useState({});
  const [external, setExternal] = useState({});
  const [openIds, setOpenIds] = useState({});
  const [sourceById, setSourceById] = useState({});
  const [sourceErrors, setSourceErrors] = useState({});
  const [sourceRetry, setSourceRetry] = useState(0);
  const [slotDrafts, setSlotDrafts] = useState({});
  const [layoutDrafts, setLayoutDrafts] = useState({});
  const [clone, setClone] = useState(null);
  const pending = useRef(new Set());
  const mockSources = useRef({});
  const statusRequest = useRef(null);
  const textarea = useRef(null);

  const source = sourceById[templateId];
  const sourceReadonly = Boolean(selected?.readonly || source?.readonly);
  const loading = Boolean(busy[templateId]);
  const slots = slotDrafts[templateId] ?? selected?.slots_schema ?? [];
  const layoutMode = layoutDrafts[templateId] ?? selected?.layout_mode ?? 'fine_slots';
  const pendingSourceEdits = Object.values(sourceById).some((value) => value.text !== value.savedText);
  const dirty = pendingSourceEdits || Object.keys(slotDrafts).length > 0 || Object.keys(layoutDrafts).length > 0;
  const report = useCallback((id, text, error = false) => setNotice((previous) => ({ ...previous, [id]: { text, error } })), []);

  useEffect(() => {
    if (!dirty) return undefined;
    const preventLoss = (event) => { event.preventDefault(); event.returnValue = ''; };
    window.addEventListener('beforeunload', preventLoss);
    return () => window.removeEventListener('beforeunload', preventLoss);
  }, [dirty]);

  useEffect(() => {
    if (!active || !isLatex || !templateId || source) return undefined;
    const controller = new AbortController();
    const request = mock
      ? Promise.resolve({ source: mockSources.current[templateId] ?? MOCK_SOURCE, readonly: selected?.readonly, placeholders: SOURCE_SHORTCUTS })
      : api.readTemplateSource(templateId, controller.signal);
    setSourceErrors((previous) => ({ ...previous, [templateId]: '' }));
    request.then((result) => {
      if (controller.signal.aborted) return;
      setSourceById((previous) => ({ ...previous, [templateId]: {
        text: result.source,
        savedText: result.source,
        readonly: result.readonly,
        placeholders: result.placeholders?.length ? result.placeholders : SOURCE_SHORTCUTS,
        error: null,
      } }));
    }).catch((error) => {
      if (!controller.signal.aborted) setSourceErrors((previous) => ({ ...previous, [templateId]: error.message }));
    });
    return () => controller.abort();
  }, [active, api, isLatex, mock, selected?.readonly, source, sourceRetry, templateId]);

  const externalOpened = Boolean(openIds[templateId]);
  useEffect(() => {
    if (!active || !editableWord || !externalOpened) return undefined;
    const check = () => {
      if (pending.current.has(templateId)) return;
      statusRequest.current?.abort();
      const controller = new AbortController();
      statusRequest.current = controller;
      const request = mock ? Promise.resolve({ has_external_changes: true }) : api.templateStatus(templateId, controller.signal);
      request.then((result) => {
        if (!controller.signal.aborted) setExternal((previous) => ({ ...previous, [templateId]: result.has_external_changes }));
      }).catch((error) => {
        if (!controller.signal.aborted) report(templateId, `检查外部保存失败：${error.message}`, true);
      });
    };
    window.addEventListener('focus', check);
    if (document.hasFocus() && !mock) check();
    return () => {
      window.removeEventListener('focus', check);
      statusRequest.current?.abort();
    };
  }, [active, api, editableWord, externalOpened, mock, report, templateId]);

  const run = useCallback(async (id, action, task) => {
    if (pending.current.has(id)) return;
    pending.current.add(id);
    setBusy((previous) => ({ ...previous, [id]: action }));
    setNotice((previous) => ({ ...previous, [id]: null }));
    try {
      await task();
    } catch (error) {
      report(id, error.message, true);
    } finally {
      pending.current.delete(id);
      setBusy((previous) => ({ ...previous, [id]: '' }));
    }
  }, [report]);

  const refreshPreview = () => {
    if (slotDrafts[templateId] && !window.confirm('槽位规则有未保存的修改。继续同步将使用上次保存的规则。')) return;
    statusRequest.current?.abort();
    run(templateId, 'reload', async () => {
      const result = mock
        ? { template: selected, diff_summary: { added: 0, kept: selected.slots_schema?.length || 0, removed: 0 } }
        : await api.reloadTemplate(templateId);
      onUpdate(result.template);
      setSlotDrafts(({ [templateId]: previous, ...remainder }) => remainder);
      setExternal((previous) => ({ ...previous, [templateId]: false }));
      if (mock) setOpenIds((previous) => ({ ...previous, [templateId]: false }));
      const { added, kept, removed } = result.diff_summary;
      report(templateId, `新增 ${added} · 保留 ${kept} · 移除 ${removed}`);
    });
  };

  const openExternal = (action) => run(templateId, action, async () => {
    if (!mock) await api.openExternalTemplate(templateId, action);
    if (action === 'open_file') {
      setOpenIds((previous) => ({ ...previous, [templateId]: true }));
      report(templateId, mock ? '演示模式 · 返回应用时会检查保存状态' : '返回应用时会检查保存状态');
    }
  });

  const editSlot = (slotId, patch) => setSlotDrafts((previous) => ({
    ...previous,
    [templateId]: (previous[templateId] ?? selected.slots_schema ?? []).map((slot) => slot.slot_id === slotId ? { ...slot, ...patch } : slot),
  }));

  const saveSlots = () => run(templateId, 'slots', async () => {
    const data = slots.map((slot) => {
      const value = slot.max_image_width_mm;
      const width = value === '' || value == null ? null : Number(value);
      if (!slot.label.trim()) throw new Error('请输入槽位名称。');
      if (width !== null && (!Number.isFinite(width) || width <= 0)) throw new Error('最大图宽须大于 0 mm。');
      return { slot_id: slot.slot_id, label: slot.label.trim(), enabled: slot.enabled !== false, accepts_images: Boolean(slot.accepts_images), max_image_width_mm: width, slot_hint: slot.slot_hint?.trim() || '', allow_code: slot.allow_code !== false, code_only_hint: Boolean(slot.code_only_hint) };
    });
    const result = mock ? { ...selected, slots_schema: slots.map((slot, index) => ({ ...slot, ...data[index] })) } : await api.saveTemplateSlots(templateId, data);
    onUpdate(result);
    setSlotDrafts((previous) => {
      if (previous[templateId] !== slots) return previous;
      const { [templateId]: saved, ...remainder } = previous;
      return remainder;
    });
    report(templateId, '已保存槽位规则');
  });

  const saveLayout = () => run(templateId, 'layout', async () => {
    const result = mock ? { ...selected, layout_mode: layoutMode } : await api.saveTemplateLayout(templateId, layoutMode);
    onUpdate(result);
    setLayoutDrafts(({ [templateId]: saved, ...remaining }) => remaining);
    report(templateId, '已保存版式模式');
  });

  const changeSource = (text) => setSourceById((previous) => ({ ...previous, [templateId]: { ...previous[templateId], text } }));
  const saveSource = () => {
    if (sourceReadonly || !source) return;
    const text = source.text;
    run(templateId, 'source', async () => {
      const result = mock ? { status: 'success', compile_time_ms: 0 } : await api.saveTemplateSource(templateId, text);
      setSourceById((previous) => ({ ...previous, [templateId]: {
        ...previous[templateId],
        savedText: text,
        error: result.latex_error ?? null,
      } }));
      if (result.status === 'success') {
        if (mock) mockSources.current[templateId] = text;
        const catalog = mock ? [] : await api.listTemplates().catch(() => []);
        const latest = catalog.find((item) => item.id === templateId) || selected;
        onUpdate({ ...latest, preview_url: result.preview_url || latest.preview_url });
        report(templateId, mock ? '已保存演示源码' : `预览已更新 · 编译 ${result.compile_time_ms} ms`);
      } else if (!result.latex_error) {
        throw new Error('LaTeX 编译失败。');
      }
    });
  };

  const insertSource = (snippet) => {
    const editor = textarea.current;
    if (!editor || sourceReadonly) return;
    const { selectionStart, selectionEnd } = editor;
    changeSource(source.text.slice(0, selectionStart) + snippet + source.text.slice(selectionEnd));
    requestAnimationFrame(() => {
      if (textarea.current !== editor) return;
      editor.focus();
      editor.setSelectionRange(selectionStart + snippet.length, selectionStart + snippet.length);
    });
  };

  const copySnippet = async (snippet) => {
    try {
      await navigator.clipboard.writeText(snippet);
      report(templateId, '占位符已复制');
    } catch {
      report(templateId, '无法访问剪贴板，可手动选中源码复制。', true);
    }
  };

  const duplicate = (event) => {
    event.preventDefault();
    if (!clone?.name.trim()) return;
    const origin = templates.find((item) => item.id === clone.id);
    if (!origin) return;
    run(origin.id, 'clone', async () => {
      const name = clone.name.trim();
      const item = mock ? { ...origin, name, id: `custom_${crypto.randomUUID().replaceAll('-', '')}`, readonly: false } : await api.duplicateTemplate(origin.id, name);
      if (mock && origin.engine === 'latex') mockSources.current[item.id] = sourceById[origin.id]?.savedText ?? MOCK_SOURCE;
      onUpdate(item);
      onSelect(item.id);
      setClone(null);
      report(item.id, '已创建自定义副本');
    });
  };

  const remove = () => {
    if (!window.confirm(`删除「${selected.name}」？`)) return;
    run(templateId, 'delete', async () => {
      if (!mock) await api.deleteTemplate(templateId);
      setSourceById(({ [templateId]: previous, ...remainder }) => remainder);
      setSlotDrafts(({ [templateId]: previous, ...remainder }) => remainder);
      onDelete(templateId);
      setLayoutDrafts(({ [templateId]: previous, ...remainder }) => remainder);
      onSelect(templates.find((template) => template.id !== templateId)?.id || '');
    });
  };

  const showRight = isLatex || editableWord;
  const disallowPdfTools = !selected?.preview_url || !/\.pdf(?:[?#]|$)/i.test(selected.preview_url);
  return (
    <div className={`${active ? 'grid' : 'hidden'} min-h-[calc(100dvh-56px)] border-t border-slate-200 bg-slate-50 lg:h-[calc(100dvh-56px)] ${showRight ? (collapsed ? 'lg:grid-cols-[240px_minmax(0,1fr)_40px]' : 'lg:grid-cols-[240px_minmax(0,1fr)_300px]') : 'lg:grid-cols-[240px_minmax(0,1fr)]'}`}>
      <aside aria-label="模板列表" className="flex min-h-0 flex-col gap-3 border-b border-slate-200 bg-white p-3 lg:border-r lg:border-b-0">
        <h1 className="text-sm font-bold text-slate-900">模版管理中心</h1>
        <button type="button" className={primaryButtonStyle} onClick={onImport}><Plus size={15} />导入新模版</button>
        <div className="max-h-48 min-h-0 space-y-4 overflow-y-auto lg:max-h-none">
          {[true, false].map((readonly) => {
            const group = templates.filter((item) => Boolean(item.readonly) === readonly);
            if (!group.length) return null;
            return (
              <section key={String(readonly)} className="space-y-1">
                <h2 className="px-1 text-[11px] font-semibold text-slate-500">{readonly ? '内置模板' : '自定义模板'}</h2>
                {group.map((item) => (
                  <button type="button" key={item.id} aria-pressed={item.id === templateId} onClick={() => onSelect(item.id)}
                          className={`flex w-full items-center gap-1.5 rounded-md border px-2 py-2 text-left text-xs hover:bg-slate-50 ${item.id === templateId ? 'border-blue-200 bg-blue-50 text-blue-800' : 'border-transparent bg-white text-slate-700'}`}>
                    {readonly && <Lock aria-label="只读" size={12} className="shrink-0 text-slate-500" />}
                    <span title={item.name} className="min-w-0 flex-1 truncate font-medium">{item.name}</span><EngineBadge item={item} label={engineLabel} />
                  </button>
                ))}
              </section>
            );
          })}
        </div>
      </aside>
      <section aria-label="模板预览和编辑" className="flex min-h-0 min-w-0 flex-col">
        {!selected ? <p className="p-5 text-sm text-slate-500">暂无可用模板</p> : <>
          <header className="flex shrink-0 flex-col gap-2 border-b border-slate-200 bg-white p-3">
            <div className="flex flex-wrap items-center gap-2"><h2 className="max-w-full break-words text-base font-bold text-slate-900">{selected.name}</h2><EngineBadge item={selected} label={engineLabel} />{selected.readonly && <span className="text-xs text-slate-500">只读</span>}</div>
            <div className="flex flex-wrap gap-1.5">
              <button type="button" className={primaryButtonStyle} onClick={() => onUse(templateId)}>选用此模版</button>
              {editableWord && <>
                <button type="button" disabled={loading} className={buttonStyle} onClick={() => openExternal('open_file')}><PenLine size={14} />用 Word/WPS 改原件</button>
                <button type="button" disabled={loading} className={buttonStyle} onClick={refreshPreview}><RefreshCw size={14} />刷新预览并同步</button>
                <button type="button" disabled={loading} className={buttonStyle} onClick={() => openExternal('reveal_in_folder')}><FolderOpen size={14} />打开所在目录</button>
              </>}
              {selected.readonly ? <button type="button" disabled={loading} className={buttonStyle} onClick={() => setClone({ id: templateId, name: `${selected.name} 副本` })}><Copy size={14} />复制为自定义</button>
                : <button type="button" disabled={loading} className={`${buttonStyle} text-rose-700`} onClick={remove}><Trash2 size={14} />删除</button>}
              <select aria-label="预览缩放" disabled={disallowPdfTools} value={zoom} onChange={(event) => setZoom(Number(event.target.value))} className={buttonStyle}>
                {[75, 100, 125, 150, 200].map((level) => <option key={level} value={level}>{level}%</option>)}
              </select>
              {!disallowPdfTools && <a className={buttonStyle} href={api.resolveAssetUrl(selected.preview_url)} target="_blank" rel="noopener noreferrer"><ExternalLink size={14} />新标签页打开</a>}
            </div>
          </header>
          {external[templateId] && editableWord && <div role="alert" className="flex shrink-0 flex-wrap items-center gap-2 border-b border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
            <span>检测到模版原件已在外部保存</span><button type="button" disabled={loading} className={buttonStyle} onClick={refreshPreview}>一键刷新预览并同步槽位</button>
          </div>}
          {notice[templateId] && <p role={notice[templateId].error ? 'alert' : 'status'} className={`shrink-0 border-b px-3 py-2 text-xs ${notice[templateId].error ? 'border-rose-200 bg-rose-50 text-rose-800' : 'border-blue-100 bg-blue-50 text-blue-800'}`}>{notice[templateId].text}</p>}
          {loading && <p role="status" className="shrink-0 bg-slate-100 px-3 py-2 text-xs text-slate-700">{busy[templateId] === 'source' ? '正在编译预览…' : '正在处理…'}</p>}
          {isLatex ? (
            <div className="grid min-h-0 flex-1 grid-cols-1 gap-px bg-slate-200 lg:grid-cols-2">
              <div className="flex min-h-72 min-w-0 flex-col bg-white">
                <div className="flex flex-wrap items-center gap-1.5 border-b border-slate-200 p-2">
                  {SOURCE_SHORTCUTS.map(({ label, snippet }) => <button type="button" key={label} className={buttonStyle} disabled={sourceReadonly || !source} onClick={() => insertSource(snippet)}>{label}</button>)}
                  <button type="button" disabled={sourceReadonly || !source || loading} onClick={saveSource} className={primaryButtonStyle} title="Ctrl/Cmd + S"><Save size={14} />保存并编译</button>
                </div>
                {source ? <textarea
                  key={templateId}
                  ref={textarea}
                  aria-label="LaTeX 源码"
                  spellCheck={false}
                  readOnly={sourceReadonly}
                  value={source.text}
                  onChange={(event) => changeSource(event.target.value)}
                  onKeyDown={(event) => {
                    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
                      event.preventDefault();
                      saveSource();
                    }
                  }}
                  className="min-h-56 w-full flex-1 resize-none bg-slate-950 p-3 font-mono text-sm leading-6 text-slate-100 outline-none focus:ring-2 focus:ring-inset focus:ring-blue-500"
                /> : (
                  <div className="space-y-2 p-3 text-xs text-slate-600">
                    <p>{sourceErrors[templateId] || '正在读取 LaTeX 源码…'}</p>
                    {sourceErrors[templateId] && <button type="button" onClick={() => setSourceRetry((value) => value + 1)} className={buttonStyle}>重试</button>}
                  </div>
                )}
                <CompilerDetails error={source?.error} />
              </div>
              <div className="flex min-h-72 min-w-0 flex-col"><TemplatePreview template={selected} api={api} zoom={zoom} busy={loading} onRefresh={refreshPreview} mock={mock} /></div>
            </div>
          ) : (
            <div className="flex min-h-72 flex-1 flex-col"><TemplatePreview template={selected} api={api} zoom={zoom} busy={loading} onRefresh={refreshPreview} mock={mock} /></div>
          )}
        </>}
      </section>
      {showRight && <aside aria-label={isLatex ? '占位符速查' : '槽位策略'} className="flex min-h-0 flex-col border-t border-slate-200 bg-slate-50 lg:border-t-0 lg:border-l">
        <div className="flex shrink-0 items-center justify-between gap-2 border-b border-slate-200 bg-white px-2 py-2">
          {!collapsed && <h2 className="text-xs font-semibold text-slate-800">{isLatex ? '占位符速查' : '槽位策略'}</h2>}
          <button type="button" aria-expanded={!collapsed} aria-label={collapsed ? '展开右栏' : '收起右栏'} className={buttonStyle} onClick={() => setCollapsed((current) => !current)}>{collapsed ? <ChevronLeft size={14} /> : <ChevronRight size={14} />}</button>
        </div>
        {!collapsed && (isLatex ? <>
          <div className={`min-h-0 space-y-2 overflow-y-auto p-3 ${editableLatexSlots ? 'max-h-44 shrink-0 border-b border-slate-200' : 'flex-1'}`}>
            {(source?.placeholders || SOURCE_SHORTCUTS).map(({ label, snippet, description }, index) => (
              <button type="button" key={`${snippet}:${index}`} onClick={() => copySnippet(snippet)} className="block w-full space-y-1 rounded-lg border border-slate-200 bg-white p-2.5 text-left hover:border-blue-300" title="点击复制占位符">
                <span className="flex items-center gap-1.5 text-xs font-semibold text-slate-800"><FileCode size={13} />{label}<Copy size={12} className="ml-auto text-slate-400" /></span>
                <code className="block whitespace-pre-wrap break-all text-[11px] leading-relaxed text-blue-700">{snippet}</code>
                {description && <span className="block text-[11px] text-slate-500">{description}</span>}
              </button>
            ))}
          </div>
          {editableLatexSlots && <SlotRules slots={slots} dirty={Boolean(slotDrafts[templateId])} busy={loading} onChange={editSlot} onSave={saveSlots} />}
        </> : <>
          <div className="shrink-0 space-y-2 border-b border-slate-200 bg-white p-3">
            <label className="block space-y-1 text-xs font-semibold text-slate-800"><span>版式模式</span>
              <select value={layoutMode} disabled={loading} onChange={(event) => {
                const value = event.target.value;
                setLayoutDrafts((previous) => {
                  const { [templateId]: existing, ...remaining } = previous;
                  return value === (selected?.layout_mode || 'fine_slots') ? remaining : { ...remaining, [templateId]: value };
                });
              }} className={inputStyle}>
                <option value="fine_slots">精细分格填空</option>
                <option value="open_body">宽泛正文容器</option>
                <option value="mega_cell">大通栏表格容器</option>
              </select>
            </label>
            <button type="button" className={buttonStyle} onClick={saveLayout} disabled={!layoutDrafts[templateId] || loading}><Save size={14} />保存版式模式</button>
          </div>
          <SlotRules slots={slots} dirty={Boolean(slotDrafts[templateId])} busy={loading} onChange={editSlot} onSave={saveSlots} />
        </>)}
      </aside>}
      {clone && <div className="fixed inset-0 z-50 grid place-items-center bg-slate-900/50 px-4">
        <form role="dialog" aria-modal="true" aria-labelledby="clone-template-heading" onSubmit={duplicate} className="w-full max-w-sm space-y-3 rounded-xl bg-white p-5 shadow-xl">
          <h2 id="clone-template-heading" className="text-base font-bold text-slate-900">复制为自定义</h2>
          <label className="block space-y-1 text-xs text-slate-700"><span>新模版名称</span><input autoFocus className={inputStyle} value={clone.name} maxLength={120} onChange={(event) => setClone((previous) => ({ ...previous, name: event.target.value }))} /></label>
          <div className="flex justify-end gap-2"><button type="button" onClick={() => setClone(null)} disabled={Boolean(busy[clone.id])} className={buttonStyle}>取消</button><button type="submit" disabled={!clone.name.trim() || Boolean(busy[clone.id])} className={primaryButtonStyle}>创建副本</button></div>
        </form>
      </div>}
    </div>
  );
}
