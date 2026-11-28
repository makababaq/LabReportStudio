import React, { useRef, useState } from 'react';
import { Code2, Copy, Download, Plus, Sparkles, Trash2, Upload, X } from 'lucide-react';
import { codeFieldId, codeLanguages, getCodeBlockTitle, newManualCodeBlock, sourceAccept, sourceLanguage, sourceLineCount } from './code-workspace.js';

const inputStyle = 'min-w-0 rounded border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-800';
const buttonStyle = 'inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-semibold text-slate-700 hover:border-blue-300 disabled:opacity-50';

function LanguageOptions({ language }) {
  return <>
    {language && !codeLanguages.some(([value]) => value === language) && <option value={language}>{language}</option>}
    {codeLanguages.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
  </>;
}

function CodePasteDialog({ onSave, onClose }) {
  const [filename, setFilename] = useState('');
  const [language, setLanguage] = useState('');
  const [rawCode, setRawCode] = useState('');
  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-slate-900/40 p-4" onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <form role="dialog" aria-modal="true" aria-label="粘贴代码片段" className="w-full max-w-xl space-y-3 rounded-xl bg-white p-4 shadow-xl"
        onKeyDown={(event) => { if (event.key === 'Escape') onClose(); }} onSubmit={(event) => {
          event.preventDefault();
          if (!rawCode.length) return;
          const name = filename.trim() || 'snippet.txt';
          onSave({ filename: name, language: language || sourceLanguage(name), raw_code: rawCode });
        }}>
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-bold text-slate-900">粘贴代码片段</h3>
          <button type="button" aria-label="关闭粘贴代码片段" onClick={onClose} className="rounded p-1 text-slate-500 hover:bg-slate-100"><X className="size-4" /></button>
        </div>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <label className="grid gap-1 text-xs font-medium">源码文件名
            <input value={filename} autoFocus maxLength={255} onChange={(event) => setFilename(event.target.value)} className={inputStyle} placeholder="main.c" />
          </label>
          <label className="grid gap-1 text-xs font-medium">源码语言
            <select value={language} onChange={(event) => setLanguage(event.target.value)} className={inputStyle}>
              <option value="">按文件名识别</option><LanguageOptions language={language} />
            </select>
          </label>
        </div>
        <label className="grid gap-1 text-xs font-medium">源码正文
          <textarea rows={9} value={rawCode} spellCheck={false} wrap="off" onChange={(event) => setRawCode(event.target.value)}
            className="min-w-0 resize-y rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-xs" />
        </label>
        <div className="flex justify-end gap-2">
          <button type="button" onClick={onClose} className={buttonStyle}>取消</button>
          <button type="submit" disabled={!rawCode.length} className="rounded-lg bg-blue-700 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-45">添加源码</button>
        </div>
      </form>
    </div>
  );
}

export function CodeMaterials({ assets, uploading, onUpload, onPaste, onUpdate, onRemove, slots, originalUrl }) {
  const input = useRef(null);
  const [pasteOpen, setPasteOpen] = useState(false);
  const [dragging, setDragging] = useState(false);
  return (
    <section aria-label="源码素材" className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="flex items-center gap-2 text-sm font-bold text-slate-900"><Code2 className="size-4 text-blue-700" />源码素材</h2>
        <button className={buttonStyle} type="button" onClick={() => setPasteOpen(true)}><Plus className="size-3.5" />粘贴代码片段</button>
      </div>
      <input ref={input} type="file" multiple accept={sourceAccept} aria-label="选择源码文件" className="hidden" onChange={(event) => {
        onUpload(Array.from(event.target.files || []));
        event.target.value = '';
      }} />
      <button type="button" disabled={uploading} onClick={() => input.current?.click()}
        onDragOver={(event) => { event.preventDefault(); setDragging(true); }} onDragLeave={() => setDragging(false)}
        onDrop={(event) => { event.preventDefault(); setDragging(false); if (!uploading) onUpload(Array.from(event.dataTransfer.files)); }}
        className={`flex w-full items-center justify-center gap-2 rounded-lg border border-dashed px-3 py-3 text-xs font-semibold ${dragging ? 'border-blue-500 bg-blue-50 text-blue-800' : 'border-slate-300 bg-slate-50 text-slate-700 hover:border-blue-400'}`}>
        <Upload className="size-3.5" />{uploading ? '正在读取源码' : '拖拽或选择源码文件'}
      </button>
      {assets.map((asset) => {
        const { code_id: id, filename, language } = asset;
        const url = originalUrl?.(asset);
        return <article key={id} data-code-asset={id} className="space-y-2 rounded-lg border border-slate-200 bg-slate-50/60 p-2.5 text-xs">
          <div className="flex min-w-0 items-center gap-1.5">
            <span className="min-w-0 flex-1 truncate font-mono font-semibold" title={filename}>{filename}</span>
            <span className="rounded bg-blue-50 px-1.5 py-0.5 font-mono text-blue-700">{language}</span>
            <span className="shrink-0 text-slate-500">{asset.line_count ?? sourceLineCount(asset.raw_code)} 行</span>
            {url && <a href={url} download={filename} title="下载原始源码" aria-label={`下载原始源码 ${filename}`} className="rounded p-1 text-slate-500 hover:text-blue-800"><Download className="size-3.5" /></a>}
            <button type="button" aria-label={`移除源码 ${filename}`} onClick={() => onRemove(id)} className="rounded p-1 text-slate-500 hover:text-red-700"><Trash2 className="size-3.5" /></button>
          </div>
          <div className={`grid gap-2 ${slots ? 'sm:grid-cols-2' : ''}`}>
            <label className="grid min-w-0 gap-1 text-slate-600">插入策略
              <select aria-label={`${filename} 插入策略`} value={asset.insert_mode} className={inputStyle} onChange={(event) => onUpdate(id, { insert_mode: event.target.value })}>
                <option value="verbatim">原样直插</option><option value="excerpt">提炼核心段</option>
              </select>
            </label>
            {slots && <label className="grid min-w-0 gap-1 text-slate-600">归属槽位
              <select aria-label={`${filename} 归属槽位`} value={slots.some(({ slot_id }) => slot_id === asset.assigned_target_id) ? asset.assigned_target_id : ''}
                className={inputStyle} onChange={(event) => onUpdate(id, { assigned_target_id: event.target.value || null })}>
                <option value="">自动分配</option>
                {slots.map(({ slot_id: slotId, label }) => <option key={slotId} value={slotId}>{label}</option>)}
              </select>
            </label>}
          </div>
          <input aria-label={`${filename} 源码备注`} value={asset.note} placeholder="备注，例如重点关注中断服务程序" className={`w-full ${inputStyle}`}
            onChange={(event) => onUpdate(id, { note: event.target.value })} />
        </article>;
      })}
      {pasteOpen && <CodePasteDialog onClose={() => setPasteOpen(false)} onSave={(asset) => { onPaste(asset); setPasteOpen(false); }} />}
    </section>
  );
}

export function CodeBlocks({ parent, blocks, onChange, onAuthor, onCopy, renderEditor, renderUndo, allowCode = true }) {
  if (!allowCode && !blocks.length) return null;
  const update = (id, patch) => onChange((current) => current.map((block) => block.code_id === id ? { ...block, ...patch } : block));
  return (
    <div className="space-y-2.5" aria-label={`${parent.label}代码块`}>
      {blocks.map((block, index) => {
        const title = getCodeBlockTitle(block);
        const label = title || block.filename || `代码块 ${index + 1}`;
        const showLineNumbers = block.show_line_numbers === true;
        const target = { kind: 'code', id: block.code_id, fieldId: codeFieldId(parent.fieldId, block.code_id),
          language: block.language, showLineNumbers, label, parent };
        return <article key={block.code_id} data-code-block={block.code_id} className="space-y-2 rounded-lg border border-slate-200 bg-slate-50/70 p-2.5">
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            <Code2 aria-hidden="true" className="size-4 shrink-0 text-slate-500" />
            <input aria-label={`代码块 ${index + 1} 标题`} value={title} placeholder={block.filename || '代码标题（可选）'} maxLength={255}
              className={`min-w-32 flex-1 ${inputStyle}`} onChange={(event) => update(block.code_id, { title: event.target.value })} />
            <select aria-label={`代码块 ${index + 1} 语言`} value={block.language} className={inputStyle} onChange={(event) => update(block.code_id, { language: event.target.value })}>
              <LanguageOptions language={block.language} />
            </select>
            <label className="flex shrink-0 items-center gap-1 text-xs text-slate-700">
              <input type="checkbox" checked={showLineNumbers} onChange={(event) => update(block.code_id, { show_line_numbers: event.target.checked })} />显示行号
            </label>
            {renderUndo(target)}
            <button type="button" onClick={() => onCopy(block.code)} className={buttonStyle}>
              <Copy aria-hidden="true" className="size-3.5" />复制代码
            </button>
            <button type="button" aria-label={`删除代码块 ${index + 1}`} onClick={() => onChange((current) => current.filter((item) => item.code_id !== block.code_id))}
              className="shrink-0 rounded p-1 text-slate-500 hover:text-red-700"><Trash2 className="size-3.5" /></button>
          </div>
          {renderEditor(target, block.code, (code) => update(block.code_id, { code, source_mode: block.source_mode === 'ai_generated' ? 'ai_generated' : 'manual' }), 6,
            'block w-full min-w-0 resize-y overflow-auto rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 font-mono text-xs leading-5 text-slate-100 focus:border-blue-500 focus:outline-none')}
        </article>;
      })}
      {allowCode ? <div className="flex flex-wrap items-center gap-2">
        <button type="button" className={buttonStyle} onClick={() => {
          const block = newManualCodeBlock();
          onChange((current) => [...current, block]);
        }}><Plus className="size-3.5" />添加代码块</button>
        <button type="button" className={`${buttonStyle} border-indigo-200 text-indigo-800`} onClick={() => onAuthor(parent)}>
          <Sparkles aria-hidden="true" className="size-3.5" />编写代码
        </button>
      </div>
        : <p className="text-xs text-amber-800">此槽位当前不允许代码，请移除代码块或调整模版规则。</p>}
    </div>
  );
}
