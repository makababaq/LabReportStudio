import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import { LoaderCircle, Send, Sparkles, X } from 'lucide-react';
import { insertCodeTab } from './code-workspace.js';
import { getRefineCandidate } from './refine-chat.js';

const QUICK_INSTRUCTIONS = ['再精简一半', '去除 AI 套话', '客观学术书面语', '强化数据与现象衔接'];
const CODE_INSTRUCTIONS = ['仅保留核心函数', '补充简洁中文注释', '删去多余调试打印', '统一缩进与空行'];
const CODE_AUTHORING_INSTRUCTIONS = ['生成仿真绘图代码', '生成单片机驱动框架', '按指导书任务写完整脚本'];
const secondaryButton = 'rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:border-blue-300 hover:text-blue-700 disabled:opacity-45';
const primaryButton = 'rounded-md border border-transparent bg-blue-600 px-2.5 py-1.5 text-xs font-semibold text-white hover:bg-blue-700 disabled:opacity-45';

function TextDiff({ diff, isCode }) {
  return (
    <div className={`grid min-w-0 gap-2 sm:grid-cols-2 ${isCode ? 'font-mono' : ''}`} aria-label="原版与候选文本对比">
      <div className="min-w-0 rounded-md border border-slate-200 p-2.5">
        <h4 className="mb-1 text-xs font-semibold text-slate-600">原版 v0</h4>
        <div className="whitespace-pre-wrap text-xs leading-relaxed [overflow-wrap:anywhere]">
          {diff.left.map(({ status, text }, index) => status === 'removed'
            ? <del key={index} className="rounded-sm bg-red-100 text-red-800">{text}</del>
            : <React.Fragment key={index}>{text}</React.Fragment>)}
        </div>
      </div>
      <div className="min-w-0 rounded-md border border-slate-200 p-2.5">
        <h4 className="mb-1 text-xs font-semibold text-slate-600">当前候选</h4>
        <div className="whitespace-pre-wrap text-xs leading-relaxed [overflow-wrap:anywhere]">
          {diff.right.map(({ status, text }, index) => status === 'added'
            ? <ins key={index} className="rounded-sm bg-emerald-100 text-emerald-900 no-underline">{text}</ins>
            : <React.Fragment key={index}>{text}</React.Fragment>)}
        </div>
      </div>
    </div>
  );
}

export function RefineChatDrawer({
  session, paragraphSessions, onSelectSession, onClose, onKeepOriginal, onAcceptLatest, onApplyEdited, onSelectVersion,
  onEditCandidate, onSend, computeDiff, composerRef,
}) {
  const headingId = useId();
  const composerId = useId();
  const log = useRef(null);
  const [view, setView] = useState('edit');
  const [instruction, setInstruction] = useState('');
  const isCode = session.target.kind === 'code';
  const authoring = session.target.authoring;
  const title = authoring ? '编写代码' : isCode ? '精修代码' : 'AI 润色对话';
  const shortcuts = authoring ? CODE_AUTHORING_INSTRUCTIONS : isCode ? CODE_INSTRUCTIONS : QUICK_INSTRUCTIONS;
  const { originalText, versions, activeVersionIdx, editedDraftText, isManuallyEdited, chatHistory, loading, error, errorDetail, applyError } = session;
  const latestModel = [session.lastRoute?.provider, session.lastRoute?.model].filter(Boolean).join(' / ');
  const selectedVersion = versions[activeVersionIdx] ?? versions[0];
  const latestAiId = versions.findLast((version) => version.source === 'ai')?.id;
  const lastUserMessage = chatHistory.findLast((message) => message.role === 'user');
  const candidateText = editedDraftText ?? selectedVersion?.text ?? originalText;
  const originalSelected = selectedVersion?.source === 'original';
  const canApplyLatest = getRefineCandidate(session) !== null;
  const canApplyEdited = getRefineCandidate(session, true) !== null;
  const diff = useMemo(() => view === 'diff' ? computeDiff(originalText, candidateText) : null,
    [view, computeDiff, originalText, candidateText]);

  useEffect(() => {
    if (latestAiId != null) setView('edit');
  }, [latestAiId]);

  useEffect(() => {
    const element = log.current;
    if (element) element.scrollTop = element.scrollHeight;
  }, [chatHistory.length]);

  const submit = (event) => {
    event.preventDefault();
    const message = instruction.trim();
    if (!message || loading) return;
    onSend(message);
    setInstruction('');
  };

  return (
    <section role="region" aria-labelledby={headingId}
      className="flex h-full min-h-0 w-full min-w-0 flex-col border-l border-slate-200 bg-white"
      onKeyDown={(event) => {
        if (event.key === 'Escape' && !event.nativeEvent.isComposing) {
          event.stopPropagation();
          onClose();
        }
      }}>
      <header className="flex shrink-0 items-start justify-between gap-2 border-b border-slate-200 px-4 py-3">
        <div className="min-w-0 space-y-1.5">
          <h2 id={headingId} className="flex items-center gap-1.5 text-sm font-bold text-slate-900">
            <Sparkles className="size-4 shrink-0 text-blue-700" aria-hidden="true" />{title}
          </h2>
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs">
            <span className="max-w-full min-w-0 truncate font-medium text-slate-700" title={session.targetLabel}>{session.targetLabel}</span>
            <span className="rounded bg-blue-50 px-1.5 py-0.5 font-medium text-blue-800">
              {authoring ? '新代码块' : session.scope === 'selection' ? '选中片段' : isCode ? '整个代码块' : '整段'}
            </span>
          </div>
          {latestModel && <p className="truncate font-mono text-[11px] text-slate-500" title={latestModel} aria-label="上次响应使用的模型">{latestModel}</p>}
        </div>
        <button type="button" aria-label={`关闭 ${title}`} title={`关闭 ${title}`}
          className="shrink-0 rounded-md p-1 text-slate-500 hover:bg-slate-100 hover:text-slate-800" onClick={onClose}>
          <X className="size-4" aria-hidden="true" />
        </button>
      </header>

      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-3">
        {paragraphSessions.length > 1 && (
          <label className="flex min-w-0 items-center gap-2 text-xs font-medium text-slate-600">
            <span className="shrink-0">段落会话</span>
            <select value={session.id} onChange={(event) => onSelectSession(event.target.value)}
              className="min-w-0 flex-1 truncate rounded-md border border-slate-200 bg-white px-2 py-1.5 text-slate-800">
              {paragraphSessions.map(({ id, scope, originalText }, index) => (
                <option key={id} value={id}>
                  {`${index + 1} · ${scope === 'selection' ? '选中片段' : '整段'} · ${originalText.trim().replace(/\s+/g, ' ').slice(0, 26) || '空白正文'}`}
                </option>
              ))}
            </select>
          </label>
        )}
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="润色版本">
          {versions.map(({ id, label }, index) => {
            const active = index === activeVersionIdx;
            return <button key={id} type="button" aria-pressed={active} onClick={() => onSelectVersion(index)}
              className={`rounded-full border px-2 py-1 text-xs font-medium ${active ? 'border-blue-200 bg-blue-50 text-blue-800' : 'border-slate-200 text-slate-600 hover:border-blue-200'}`}>{label}</button>;
          })}
        </div>

        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <div className="inline-flex rounded-md border border-slate-200 bg-slate-50 p-0.5" role="group" aria-label="候选文本视图">
            {[['edit', '编辑新版'], ['diff', 'Diff 对比']].map(([id, label]) => (
              <button key={id} type="button" aria-pressed={view === id} onClick={() => setView(id)}
                className={`rounded px-2 py-1 text-xs font-medium ${view === id ? 'bg-white text-blue-800 shadow-sm' : 'text-slate-600 hover:text-blue-800'}`}>{label}</button>
            ))}
          </div>
          {isManuallyEdited && <span className="text-xs font-medium text-blue-700">已手动微调</span>}
        </div>

        {diff ? <TextDiff diff={diff} isCode={isCode} /> : (
          <textarea aria-label="候选文本" rows={5} value={candidateText} spellCheck={false}
            readOnly={originalSelected || loading} onChange={(event) => onEditCandidate(event.target.value)}
            wrap={isCode ? 'off' : undefined}
            onKeyDown={(event) => {
              if (!isCode || originalSelected || loading || event.key !== 'Tab' || event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return;
              event.preventDefault();
              const element = event.currentTarget;
              const { text, caret } = insertCodeTab(candidateText, element.selectionStart, element.selectionEnd);
              onEditCandidate(text);
              requestAnimationFrame(() => element.setSelectionRange(caret, caret));
            }}
            className={`block w-full resize-y rounded-lg border border-slate-200 px-3 py-2 text-sm leading-relaxed text-slate-800 focus:border-blue-400 focus:outline-none read-only:bg-slate-50 ${isCode ? 'font-mono' : ''}`}
          />
        )}

        {applyError && <p role="alert" className="rounded-md bg-amber-50 px-2.5 py-2 text-xs text-amber-900">{applyError}</p>}

        <div className="flex flex-wrap gap-1.5" role="group" aria-label="应用润色结果">
          <button type="button" onClick={onAcceptLatest} disabled={!canApplyLatest}
            className={canApplyEdited ? secondaryButton : primaryButton}>{isCode ? '全盘接受新版' : '全盘接受 AI 新版'}</button>
          <button type="button" onClick={onApplyEdited} disabled={!canApplyEdited}
            className={canApplyEdited ? primaryButton : secondaryButton}>应用修改后的新版</button>
          <button type="button" onClick={onKeepOriginal} className={secondaryButton}>{authoring ? '不插入代码' : '保留原版自行修改'}</button>
        </div>

        {chatHistory.length > 0 && (
          <div role="log" aria-label="润色对话记录" ref={log} className="max-h-44 space-y-2 overflow-y-auto border-t border-slate-200 pt-3">
            {chatHistory.map(({ role, content }, index) => (
              <div key={index} className={`flex ${role === 'user' ? 'justify-end' : 'justify-start'}`}>
                <div className={`max-w-[90%] min-w-0 rounded-xl px-3 py-2 text-xs leading-relaxed ${role === 'user' ? 'bg-blue-50 text-blue-950' : 'bg-slate-100 text-slate-800'}`}>
                  <span className="sr-only">{role === 'user' ? '你' : isCode ? '助手' : 'AI'}</span>
                  <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">{content}</p>
                </div>
              </div>
            ))}
          </div>
        )}
        {loading && <p role="status" className="flex items-center gap-1.5 text-xs text-blue-700">
          <LoaderCircle className="size-3.5 motion-safe:animate-spin" aria-hidden="true" />正在润色
        </p>}
        {error && (
          <div role="alert" className="flex flex-wrap items-center gap-1.5 rounded-md bg-red-50 px-2.5 py-2 text-xs text-red-800">
            <p className="min-w-0 flex-1 [overflow-wrap:anywhere]">{error}</p>
            {errorDetail !== null && errorDetail !== undefined && (
              <details className="min-w-0 open:basis-full">
                <summary className="cursor-pointer font-medium underline-offset-2 hover:underline">查看原因</summary>
                <pre className="mt-1.5 max-h-40 overflow-auto rounded bg-white px-2 py-1.5 font-mono whitespace-pre-wrap [overflow-wrap:anywhere]">
                  {typeof errorDetail === 'string' ? errorDetail : JSON.stringify(errorDetail, null, 2)}
                </pre>
              </details>
            )}
            {lastUserMessage && <button type="button" disabled={loading} className={secondaryButton}
              onClick={() => onSend(lastUserMessage.content)}>重试</button>}
          </div>
        )}
      </div>

      <form onSubmit={submit} className="shrink-0 space-y-2 border-t border-slate-200 bg-white px-4 py-3">
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="快捷润色指令">
          {shortcuts.map((prompt) => (
            <button key={prompt} type="button" disabled={loading} onClick={() => onSend(prompt)}
              className="rounded-full border border-blue-100 bg-blue-50 px-2 py-1 text-xs font-medium text-blue-800 hover:border-blue-300 disabled:opacity-45">{prompt}</button>
          ))}
        </div>
        <div className="flex min-w-0 items-end gap-2">
          <label htmlFor={composerId} className="sr-only">{authoring ? '编写要求' : '润色指令'}</label>
          <textarea ref={composerRef} id={composerId} rows={2} value={instruction} placeholder={authoring ? '输入代码要求' : '输入润色指令'}
            onChange={(event) => setInstruction(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) submit(event);
            }}
            className="min-w-0 flex-1 resize-y rounded-md border border-slate-200 px-2.5 py-1.5 text-xs focus:border-blue-400 focus:outline-none"
          />
          <button type="submit" disabled={loading || !instruction.trim()} className={`${primaryButton} inline-flex shrink-0 items-center gap-1`}>
            <Send className="size-3.5" aria-hidden="true" />发送
          </button>
        </div>
      </form>
    </section>
  );
}

export default RefineChatDrawer;
