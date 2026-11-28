import React, { useEffect, useRef, useState } from 'react';
import { ArrowDown, ArrowUp, BookOpen, Check, ChevronRight, FileText, Pencil, Plus, Trash2, Upload, X } from 'lucide-react';

import { assignOutlineCode, assignOutlineImage, assignOutlineSlot, createOutlineSection, outlineSlotGroups, outlineSlotPolicy, parseGuidePages } from './guide-workspace.js';

const inputStyle = 'rounded border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-800 focus:border-blue-400 focus:outline-none';
const buttonStyle = 'inline-flex items-center justify-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:border-blue-300 disabled:opacity-50';

export function SectionLevelSelect({ value, onChange, label }) {
  return (
    <select aria-label={label} className={inputStyle} value={value} onChange={(event) => onChange(Number(event.target.value))}>
      <option value={1}>一级标题</option>
      <option value={2}>二级标题</option>
    </select>
  );
}

export function GuideMaterials({ guides, onUpload, loading, onPick, onRemove }) {
  const fileInput = useRef(null);
  return (
    <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="flex items-center gap-2 text-sm font-bold text-slate-900"><BookOpen className="size-4 text-teal-700" />参考指导书</h2>
        <input ref={fileInput} aria-label="选择指导书文件" type="file" accept=".ppt,.pptx,.pdf,.jpg,.jpeg,.png" className="hidden" onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = '';
          if (file) onUpload(file);
        }} />
        <button type="button" className={buttonStyle} onClick={() => fileInput.current?.click()} disabled={loading}>
          <Upload className="size-3.5" />{loading ? '正在处理指导书' : '上传指导书'}
        </button>
      </div>
      <p className="rounded-lg bg-teal-50 px-3 py-2 text-xs font-medium text-teal-800">仅用于任务规划，不插入报告正文。支持 PPT、PPTX、PDF、JPG 和 PNG。</p>
      {guides.map((guide) => (
        <article key={guide.guide_id} className="space-y-1.5 rounded-lg border border-slate-200 p-2.5">
          <div className="flex min-w-0 flex-wrap items-center gap-2 text-xs">
            <FileText className="size-3.5 shrink-0 text-teal-700" />
            <span title={guide.filename} className="min-w-24 flex-1 truncate font-medium text-slate-800">{guide.filename}</span>
            <button className={`${buttonStyle} shrink-0`} type="button" aria-label={`重选指导书页面 ${guide.filename}`} onClick={() => onPick(guide)}>
              已选 {guide.selected_pages.length} / {guide.page_count} 页 <Pencil className="size-3" />
            </button>
            <button className="p-1 text-slate-400 hover:text-red-600" type="button" aria-label={`移除指导书 ${guide.filename}`} onClick={() => onRemove(guide.guide_id)}><Trash2 className="size-3.5" /></button>
          </div>
          {(guide.warnings || []).map((warning) => <p key={warning} className="text-[11px] text-amber-800">{warning}</p>)}
        </article>
      ))}
    </section>
  );
}

export function GuidePagePicker({ guide, assetUrl, onClose, onConfirm }) {
  const [selected, setSelected] = useState(() => new Set(guide.selected_pages));
  const [range, setRange] = useState('');
  const [error, setError] = useState('');
  const rangeInput = useRef(null);
  useEffect(() => { rangeInput.current?.focus(); }, []);
  const addRange = () => {
    try {
      const pages = parseGuidePages(range, guide.page_count);
      setSelected((previous) => new Set([...previous, ...pages]));
      setRange('');
      setError('');
    } catch (failure) {
      setError(failure.message);
    }
  };
  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-slate-900/50 p-4">
      <section role="dialog" aria-modal="true" aria-labelledby="guide-page-heading" onKeyDown={(event) => {
        if (event.key === 'Escape') { event.stopPropagation(); onClose(); }
      }} className="flex max-h-[90dvh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl bg-white shadow-2xl">
        <div className="flex items-start justify-between gap-3 border-b border-slate-200 p-4">
          <div className="min-w-0"><h2 id="guide-page-heading" className="text-sm font-bold text-slate-900">选择指导书页面</h2><p className="mt-1 truncate text-xs text-slate-500" title={guide.filename}>{guide.filename} · {guide.page_count} 页</p></div>
          <button aria-label="关闭选择指导书页面" className="p-1 text-slate-500" onClick={onClose} type="button"><X className="size-4" /></button>
        </div>
        <form className="space-y-1.5 border-b border-slate-200 px-4 py-2.5" onSubmit={(event) => { event.preventDefault(); addRange(); }}>
          <div className="flex flex-wrap items-center gap-2">
            <label htmlFor="guide-page-range" className="text-xs font-medium text-slate-700">页码范围</label>
            <input ref={rangeInput} id="guide-page-range" className={`${inputStyle} w-36`} value={range} placeholder="12-16" onChange={(event) => setRange(event.target.value)} />
            <button type="submit" className={buttonStyle}>勾选范围</button>
            <button type="button" className={buttonStyle} onClick={() => setSelected(new Set(guide.pages.map((page) => page.page_num)))}>全选</button>
            <button type="button" className={buttonStyle} onClick={() => setSelected(new Set())}>清空</button>
          </div>
          {error && <p role="alert" className="text-xs text-rose-700">{error}</p>}
        </form>
        <div className="grid min-h-0 grid-cols-2 gap-3 overflow-y-auto bg-slate-50 p-4 sm:grid-cols-3 lg:grid-cols-4">
          {guide.pages.map((page) => (
            <label key={page.page_num} className={`cursor-pointer overflow-hidden rounded-lg border bg-white ${selected.has(page.page_num) ? 'border-teal-600 ring-1 ring-teal-600' : 'border-slate-200'}`}>
              <div className="flex aspect-[4/3] items-center justify-center bg-white p-1">
                {page.thumbnail_url ? <img loading="lazy" src={assetUrl(page.thumbnail_url)} alt={`指导书第 ${page.page_num} 页缩略图`} className="size-full object-contain" /> : <FileText className="size-8 text-slate-300" />}
              </div>
              <div className="flex items-center gap-2 border-t border-slate-200 p-2 text-xs font-medium text-slate-800">
                <input aria-label={`第 ${page.page_num} 页`} type="checkbox" checked={selected.has(page.page_num)} onChange={(event) => {
                  const checked = event.target.checked;
                  setSelected((previous) => {
                    const next = new Set(previous);
                    if (checked) next.add(page.page_num); else next.delete(page.page_num);
                    return next;
                  });
                }} />第 {page.page_num} 页
              </div>
              {page.text_excerpt && <p title={page.text_excerpt} className="line-clamp-2 px-2 pb-2 text-xs leading-4 text-slate-500">{page.text_excerpt}</p>}
            </label>
          ))}
        </div>
        <footer className="flex items-center justify-between gap-2 border-t border-slate-200 p-4">
          <span role="status" className="text-xs font-semibold text-teal-800">已选 {selected.size} 页</span>
          <div className="flex gap-2"><button type="button" className={buttonStyle} onClick={onClose}>取消</button>
            <button type="button" className="inline-flex items-center gap-1 rounded-lg bg-teal-700 px-3 py-1.5 text-xs font-semibold text-white" onClick={() => onConfirm([...selected].sort((a, b) => a - b))}><Check className="size-3.5" />确认选页</button></div>
        </footer>
      </section>
    </div>
  );
}

function OutlineAssets({ assets, assigned, idKey, label, taskNumber, onAssign, onRemove }) {
  if (!assets.length) return null;
  const available = assets.filter((asset) => !assigned.includes(asset[idKey]));
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-xs">
      {assigned.map((id) => {
        const asset = assets.find((entry) => entry[idKey] === id);
        return asset && <span key={id} className="inline-flex max-w-44 items-center gap-1 rounded-lg bg-teal-50 px-2 py-1 text-teal-800">
          <span className="truncate" title={asset.filename || id}>{asset.filename || id}</span>
          <button type="button" aria-label={`从任务 ${taskNumber} 移除${label} ${asset.filename || id}`} onClick={() => onRemove(id)}><X className="size-3" /></button>
        </span>;
      })}
      {available.length > 0 && <select aria-label={`任务 ${taskNumber} 绑定${label}`} className={inputStyle} value="" onChange={(event) => {
        if (event.target.value) onAssign(event.target.value);
      }}>
        <option value="">绑定{label}</option>
        {available.map((asset) => <option key={asset[idKey]} value={asset[idKey]}>{asset.filename || asset[idKey]}</option>)}
      </select>}
    </div>
  );
}

export function OutlineEditor({ outline, onChange, images, codeAssets, loading, selectedCount, slots = null }) {
  const update = (id, patch) => onChange((current) => current.map((section) => section.section_id === id ? { ...section, ...patch } : section));
  const move = (from, to) => onChange((current) => {
    const reordered = current.slice();
    [reordered[from], reordered[to]] = [reordered[to], reordered[from]];
    return reordered;
  });
  const addTask = (slot) => onChange((current) => [...current, createOutlineSection('', slot?.slot_id)]);
  const renderTask = (index, order, position, policy) => {
    const section = outline[index];
    const taskNumber = index + 1;
    return (
      <article key={section.section_id} className="space-y-2 rounded-lg border border-slate-200 bg-slate-50/60 p-2.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <input aria-label={`任务 ${taskNumber} 标题`} maxLength={240} value={section.title} onChange={(event) => update(section.section_id, { title: event.target.value })} placeholder="任务标题" className={`${inputStyle} min-w-24 flex-1`} />
          {!slots && <SectionLevelSelect label={`任务 ${taskNumber} 标题层级`} value={section.level} onChange={(level) => update(section.section_id, { level })} />}
          <button aria-label={`上移任务 ${taskNumber}`} className={buttonStyle} type="button" disabled={position === 0} onClick={() => move(index, order[position - 1])}><ArrowUp className="size-3" /></button>
          <button aria-label={`下移任务 ${taskNumber}`} className={buttonStyle} type="button" disabled={position === order.length - 1} onClick={() => move(index, order[position + 1])}><ArrowDown className="size-3" /></button>
          <button aria-label={`删除任务 ${taskNumber}`} className="p-1 text-slate-400 hover:text-red-600" type="button" onClick={() => onChange((previous) => previous.filter((item) => item.section_id !== section.section_id))}><Trash2 className="size-3.5" /></button>
        </div>
        {slots && <label className="grid gap-1 text-xs font-medium text-slate-700">归属模版槽位
          <select aria-label={`任务 ${taskNumber} 归属模版槽位`} className={inputStyle}
            value={slots.some((slot) => slot.slot_id === section.target_slot_id) ? section.target_slot_id : ''}
            onChange={(event) => {
              const next = slots.find((slot) => slot.slot_id === event.target.value);
              onChange((current) => assignOutlineSlot(current, section.section_id, next));
            }}>
            <option value="">选择槽位</option>
            {slots.map((slot) => <option key={slot.slot_id} value={slot.slot_id}>{slot.label}</option>)}
          </select>
        </label>}
        {section.requirement_summary && <p className="text-xs leading-relaxed text-slate-600">{section.requirement_summary}</p>}
        {policy.images && <OutlineAssets assets={images} assigned={section.assigned_img_ids || []} idKey="img_id" label="结果图" taskNumber={taskNumber}
          onAssign={(id) => onChange((previous) => assignOutlineImage(previous, section.section_id, id))}
          onRemove={(id) => onChange((previous) => assignOutlineImage(previous, null, id))} />}
        {policy.tables && <label className="inline-flex items-center gap-1 text-xs text-slate-700">
          <input type="checkbox" checked={section.needs_table} onChange={(event) => update(section.section_id, { needs_table: event.target.checked })} />需表格
        </label>}
        {policy.code && <OutlineAssets assets={codeAssets} assigned={section.assigned_code_ids || []} idKey="code_id" label="源码" taskNumber={taskNumber}
          onAssign={(id) => onChange((previous) => assignOutlineCode(previous, section.section_id, id))}
          onRemove={(id) => onChange((previous) => assignOutlineCode(previous, null, id))} />}
      </article>
    );
  };
  const groups = slots ? outlineSlotGroups(outline, slots) : null;
  const order = outline.map((_, index) => index);
  return (
    <section className="space-y-3 rounded-xl border border-teal-200 bg-white p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="flex items-center gap-2 text-sm font-bold text-slate-900"><ChevronRight className="size-4 text-teal-700" />大纲规划</h2>
        {!slots && <button className={buttonStyle} type="button" disabled={loading} onClick={() => addTask()}><Plus className="size-3" />新增任务</button>}
      </div>
      {!outline.length && <p className="text-xs text-slate-500">{selectedCount > 0 ? '规划后可核对任务和图片归属，也可手动新增任务。' : '选择指导书页面后可自动规划，也可手动新增任务。'}</p>}
      <fieldset disabled={loading} className="space-y-2.5">
        {groups ? groups.map(({ slot, indices }) => (
          <section key={slot?.slot_id || 'unresolved'} aria-label={slot?.label || '未归属模版槽位'} className="space-y-2 rounded-lg border border-teal-100 p-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-xs font-bold text-slate-800">{slot?.label || '未归属模版槽位'}</h3>
              {slot && <button type="button" className={buttonStyle} aria-label={`${slot.label} 新增子题`} onClick={() => addTask(slot)}><Plus className="size-3" />新增子题</button>}
            </div>
            {indices.map((index, position) => renderTask(index, indices, position, outlineSlotPolicy(slot)))}
          </section>
        )) : order.map((index) => renderTask(index, order, index, { images: true, code: true, tables: true }))}
      </fieldset>
    </section>
  );
}
