import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Sparkles, Undo2 } from 'lucide-react';
import { insertCodeTab } from './code-workspace.js';
import { refineSelection } from './refine-chat.js';

const shortcutLabel = typeof navigator !== 'undefined' && /Mac/.test(navigator.platform) ? 'Cmd+K' : 'Ctrl+K';

export function RefinableParagraph({ target, value, rows, inputRef, onChange, onOpen, className }) {
  const editor = useRef(null);
  const [focused, setFocused] = useState(false);
  const [selectedCount, setSelectedCount] = useState(0);
  const [scrollTop, setScrollTop] = useState(0);
  const Editor = target.inline ? 'input' : 'textarea';
  const isCode = target.kind === 'code';
  const title = isCode ? '精修代码' : 'AI 对话润色';
  const showGutter = isCode && target.showLineNumbers;
  const lineNumbers = useMemo(() => showGutter ? Array.from({ length: value.split(/\r\n|\r|\n/).length }, (_, index) => index + 1).join('\n') : '', [value, showGutter]);
  const captureSelection = (element) => refineSelection(element.value, element.selectionStart ?? 0, element.selectionEnd ?? 0);

  const openConversation = () => {
    if (editor.current) onOpen(target, editor.current.value, captureSelection(editor.current));
  };

  return (
    <div className="relative" onBlur={(event) => {
      if (!event.currentTarget.contains(event.relatedTarget)) setFocused(false);
    }}>
      {showGutter && <div aria-hidden="true" className="pointer-events-none absolute bottom-1 left-1 top-1 w-9 overflow-hidden rounded-l-md bg-slate-900 text-right font-mono text-xs leading-5 text-slate-400">
        <pre className="px-2 pt-[5px]" style={{ transform: `translateY(${-scrollTop}px)` }}>{lineNumbers}</pre>
      </div>}
      <Editor
        ref={(element) => { editor.current = element; inputRef(element); }}
        aria-label={isCode ? `代码内容 ${target.label}` : `${target.label}内容`}
        data-refine-target={target.id}
        data-refine-kind={target.kind}
        rows={target.inline ? undefined : rows}
        value={value}
        spellCheck={!isCode}
        wrap={isCode ? 'off' : undefined}
        onScroll={showGutter ? (event) => setScrollTop(event.currentTarget.scrollTop) : undefined}
        onChange={(event) => {
          onChange(event.target.value);
          setSelectedCount(captureSelection(event.target).count);
        }}
        onFocus={(event) => { setFocused(true); setSelectedCount(captureSelection(event.target).count); }}
        onSelect={(event) => setSelectedCount(captureSelection(event.currentTarget).count)}
        onKeyDown={(event) => {
          if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
            event.preventDefault();
            event.stopPropagation();
            openConversation();
          } else if (isCode && event.key === 'Tab' && !event.shiftKey && !event.ctrlKey && !event.metaKey && !event.altKey) {
            event.preventDefault();
            const element = event.currentTarget;
            const { text, caret } = insertCodeTab(value, element.selectionStart, element.selectionEnd);
            onChange(text);
            requestAnimationFrame(() => element.setSelectionRange(caret, caret));
          }
        }}
        className={className}
        style={showGutter ? { paddingLeft: '3rem' } : undefined}
      />
      {focused && (
        <button type="button" aria-keyshortcuts="Control+k Meta+k" title={`${title} (${shortcutLabel})`}
          onMouseDown={(event) => event.preventDefault()} onClick={openConversation}
          className="absolute right-2 top-0 z-10 flex max-w-[calc(100%-1rem)] -translate-y-1/2 items-center gap-1.5 rounded-md border border-blue-200 bg-white px-2 py-1 text-[11px] font-semibold text-blue-800 shadow-sm hover:bg-blue-50 focus-visible:outline-blue-500">
          <Sparkles aria-hidden="true" className="size-3.5 shrink-0" />
          <span className="truncate">{!isCode && selectedCount >= 2 ? `润色选中片段 (${selectedCount}字)` : title}</span>
          <kbd className="shrink-0 font-sans text-blue-600">{shortcutLabel}</kbd>
        </button>
      )}
    </div>
  );
}

export function RefineUndoButton({ snapshot, onUndo }) {
  const [expiredSnapshot, setExpiredSnapshot] = useState(null);
  useEffect(() => {
    if (!snapshot) return;
    const timer = setTimeout(() => setExpiredSnapshot(snapshot), Math.max(0, snapshot.expiresAt - Date.now()));
    return () => clearTimeout(timer);
  }, [snapshot]);

  if (!snapshot || snapshot === expiredSnapshot) return null;
  return (
    <button type="button" onClick={onUndo}
      className="inline-flex shrink-0 items-center gap-1 rounded-md border border-blue-200 bg-blue-50 px-2 py-1 text-xs font-semibold text-blue-800 hover:bg-blue-100">
      <Undo2 aria-hidden="true" className="size-3.5" />撤回上次替换
    </button>
  );
}
