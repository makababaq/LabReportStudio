import { useState } from 'react';
import { Copy, FolderOpen, Lock, RefreshCw, Trash2 } from 'lucide-react';
import { formatStorageBytes, groupStorageItems, writeClipboardText } from './storage-settings.js';

const ACTION_STYLE = 'inline-flex items-center justify-center gap-1.5 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50';

export default function LocalStorageSettings({
  snapshot, loading, error, action, mock, settingsBusy, settingsReady, outputDir, onOutputDirChange,
  onRefresh, onOpen, onClear, showToast,
}) {
  const [pendingClear, setPendingClear] = useState(null);
  const busy = loading || settingsBusy || Boolean(action);
  const groups = groupStorageItems(snapshot?.items || []);

  const copyPath = async (path) => {
    try {
      await writeClipboardText(path);
      showToast('路径已复制', 'success');
    } catch {
      showToast('复制失败，请选中路径后手动复制。', 'error');
    }
  };

  const confirmClear = async () => {
    if (await onClear(pendingClear.key)) setPendingClear(null);
  };

  return (
    <section aria-labelledby="storage-settings-heading" className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="storage-settings-heading" className="text-sm font-bold text-slate-900">本地存储与文件位置</h2>
        <button type="button" className={ACTION_STYLE} onClick={onRefresh} disabled={busy || mock}>
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
          刷新占用
        </button>
      </div>
      {mock && <p className="text-xs text-slate-600">示例路径与占用</p>}
      <div className="space-y-1.5">
        <label htmlFor="settings-output-dir" className="block text-xs font-medium text-slate-700">导出目录</label>
        <div className="flex flex-wrap items-stretch gap-2">
          <input id="settings-output-dir" type="text" value={outputDir} onChange={(event) => onOutputDirChange(event.target.value)}
            disabled={settingsBusy || !settingsReady} autoComplete="off" spellCheck={false}
            placeholder={snapshot?.default_output_dir || '默认成稿目录'} aria-describedby="settings-output-dir-hint"
            className="min-w-0 flex-1 rounded-lg border border-slate-200 px-3 py-2 font-mono text-xs disabled:opacity-60" />
          <button type="button" disabled={settingsBusy || !settingsReady || !outputDir} className={ACTION_STYLE}
            onClick={() => onOutputDirChange('')}>恢复默认</button>
        </div>
        <p id="settings-output-dir-hint" className="text-xs text-slate-500">留空使用默认目录，随设置一并保存。</p>
      </div>
      {error && <p role="alert" className="text-xs text-red-700">{error}</p>}
      {loading && <p role="status" className="text-xs text-slate-500">正在统计本地文件…</p>}
      {groups.filter(({ items }) => items.length).map(({ key, label, items }) => (
        <div key={key} className="overflow-hidden rounded-lg border border-slate-200">
          <h3 className="border-b border-slate-200 bg-slate-50 px-3 py-2 text-xs font-semibold text-slate-700">{label}</h3>
          <ul className="divide-y divide-slate-100">
            {items.map((item) => (
              <li key={item.key} className="flex flex-col gap-2 px-3 py-3 sm:flex-row sm:items-start sm:justify-between">
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <div className="text-xs font-semibold text-slate-900">{item.label}</div>
                    {item.readonly && <span className="inline-flex items-center gap-1 rounded bg-slate-100 px-1.5 py-0.5 text-[11px] text-slate-600">
                      <Lock className="h-3 w-3" aria-hidden="true" />只读
                    </span>}
                    {!item.exists && <span className="text-[11px] text-slate-500">尚未创建</span>}
                  </div>
                  <p className="text-xs leading-relaxed text-slate-600">{item.description}</p>
                  <p title={item.abs_path} className="select-all truncate font-mono text-xs text-slate-700">{item.abs_path}</p>
                  <p className="text-[11px] tabular-nums text-slate-500">
                    {formatStorageBytes(item.size_bytes)} · {item.file_count} 个文件
                  </p>
                  {pendingClear?.key === item.key && (
                    <div role="alertdialog" aria-labelledby={`confirm-clear-${item.key}`}
                      onKeyDown={(event) => { if (event.key === 'Escape' && !action) setPendingClear(null); }}
                      className="mt-2 space-y-2 rounded-lg border border-amber-200 bg-amber-50 p-2.5 text-xs">
                      <p id={`confirm-clear-${item.key}`} className="font-medium text-amber-900">清理「{item.label}」？</p>
                      <p className="text-amber-800">{item.description}</p>
                      <div className="flex gap-2">
                        <button type="button" className="rounded-lg bg-red-700 px-2.5 py-1.5 font-semibold text-white hover:bg-red-800 disabled:opacity-50"
                          disabled={busy} onClick={confirmClear}>{action ? '正在清理…' : '确认清理'}</button>
                        <button type="button" disabled={Boolean(action)} className={ACTION_STYLE} autoFocus
                          onClick={() => setPendingClear(null)}>取消</button>
                      </div>
                    </div>
                  )}
                </div>
                <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                  <button type="button" className={ACTION_STYLE} aria-label={`复制路径 · ${item.label}`}
                    onClick={() => copyPath(item.abs_path)}>
                    <Copy className="h-3.5 w-3.5" aria-hidden="true" />复制路径
                  </button>
                  <button type="button" className={ACTION_STYLE} aria-label={`打开位置 · ${item.label}`}
                    disabled={busy || (!item.exists && (item.is_file || item.readonly))}
                    onClick={() => onOpen(item.key)}>
                    <FolderOpen className="h-3.5 w-3.5" aria-hidden="true" />打开位置
                  </button>
                  {item.can_clear && <button type="button" className={`${ACTION_STYLE} text-red-700`}
                    aria-label={`清理缓存 · ${item.label}`} disabled={busy || item.size_bytes === 0 && item.file_count === 0}
                    onClick={() => setPendingClear(item)}>
                    <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />清理缓存
                  </button>}
                </div>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </section>
  );
}
