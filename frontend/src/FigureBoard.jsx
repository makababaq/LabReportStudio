import React, { useCallback, useRef, useState } from 'react';
import { ArrowLeft, ArrowRight, ImageOff, X } from 'lucide-react';

export function useFigureDrag(onMove) {
  const currentSource = useRef(null);
  const [source, setSource] = useState(null);
  const [hover, setHover] = useState(null);

  const clear = useCallback(() => {
    currentSource.current = null;
    setSource(null);
    setHover(null);
  }, []);

  function start(event, containerId, imgId) {
    if (event.target.closest('input, textarea, select, button, a')) {
      event.preventDefault();
      return;
    }
    const next = { containerId, imgId };
    event.dataTransfer.effectAllowed = 'move';
    event.dataTransfer.setData('application/x-labreport-figure', imgId);
    currentSource.current = next;
    setSource(next);
    setHover(null);
  }

  function over(event, containerId, acceptsImages, placement) {
    if (!currentSource.current) return;
    if (acceptsImages) event.preventDefault();
    event.dataTransfer.dropEffect = acceptsImages ? 'move' : 'none';
    setHover((previous) => (
      previous?.containerId === containerId && previous.placement?.imgId === placement?.imgId
        && previous.placement?.side === placement?.side ? previous : { containerId, placement }
    ));
  }

  function leave(event, containerId) {
    if (!currentSource.current || event.currentTarget.contains(event.relatedTarget)) return;
    const rect = event.currentTarget.getBoundingClientRect();
    if (event.clientX >= rect.left && event.clientX < rect.right
      && event.clientY >= rect.top && event.clientY < rect.bottom) return;
    setHover((previous) => (previous?.containerId === containerId ? null : previous));
  }

  function drop(event, containerId, acceptsImages, placement) {
    const active = currentSource.current;
    if (!active) return;
    event.preventDefault();
    clear();
    if (acceptsImages && placement?.imgId !== active.imgId) {
      onMove(active.containerId, active.imgId, containerId, placement);
    }
  }

  return { source, hover, start, over, leave, drop, clear, move: onMove };
}

function cardPlacement(event) {
  const card = event.target.closest('[data-figure-id]');
  if (!card || !event.currentTarget.contains(card)) return undefined;
  const rect = card.getBoundingClientRect();
  return { imgId: card.dataset.figureId, side: event.clientX < rect.left + rect.width / 2 ? 'before' : 'after' };
}

const iconButton = 'rounded p-1 text-slate-500 hover:bg-blue-50 hover:text-blue-700 focus-visible:outline-blue-500 disabled:opacity-30 disabled:hover:bg-transparent disabled:hover:text-slate-500';

export function FigureBoard({
  containerId, label, figures, imagesById, numbers, acceptsImages = true, drag,
  onCaptionChange, onOpenImage, captionRef, highlightedCaptionId, poolTargets = [],
}) {
  const [editingCaption, setEditingCaption] = useState(null);
  const pool = containerId === 'pool';
  const hover = drag.hover?.containerId === containerId ? drag.hover : null;
  const dropState = hover ? (acceptsImages ? 'target' : 'blocked') : undefined;
  const boardStyle = dropState === 'target'
    ? 'border-blue-400 ring-2 ring-blue-500 bg-blue-50/40'
    : dropState === 'blocked'
      ? 'border-slate-400 bg-slate-100 text-slate-500'
      : 'border-slate-200 text-slate-500';

  return (
    <div
      role="group"
      aria-label={label}
      data-figure-container={containerId}
      data-drop-state={dropState}
      className={`min-h-14 rounded-lg border border-dashed p-2 ${boardStyle}`}
      onDragOver={(event) => drag.over(event, containerId, acceptsImages, cardPlacement(event))}
      onDragLeave={(event) => drag.leave(event, containerId)}
      onDrop={(event) => drag.drop(event, containerId, acceptsImages, cardPlacement(event))}
    >
      {!acceptsImages ? (
        <p className="grid min-h-9 place-items-center text-center text-xs text-slate-500">此槽位不允许插图</p>
      ) : figures.length === 0 && (
        <p className="pointer-events-none grid min-h-9 place-items-center text-center text-xs">将图片卡片拖放到此处</p>
      )}
      {figures.length > 0 && (
        <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,9rem),1fr))] gap-3">
          {figures.map((figure, index) => {
            const imgId = figure.img_id;
            const image = imagesById.get(imgId);
            const name = image?.filename || imgId;
            const active = drag.source?.containerId === containerId && drag.source.imgId === imgId;
            const insertionSide = acceptsImages && !active && hover?.placement?.imgId === imgId ? hover.placement.side : undefined;
            const number = numbers.get(imgId);
            const moveWithin = (offset) => drag.move(containerId, imgId, containerId, {
              imgId: figures[index + offset].img_id, side: offset < 0 ? 'before' : 'after',
            });

            return (
              <article
                key={imgId}
                data-figure-id={imgId}
                data-drop-side={insertionSide}
                draggable={editingCaption !== imgId}
                onDragStart={(event) => drag.start(event, containerId, imgId)}
                onDragEnd={drag.clear}
                className={`relative min-w-0 space-y-1.5 rounded-lg border border-slate-200 bg-white p-2 text-slate-700 transition-[opacity,scale] ${active ? 'opacity-40 scale-95' : ''}`}
              >
                {insertionSide && (
                  <span aria-hidden="true" className={`pointer-events-none absolute inset-y-0 z-10 w-1 rounded-full bg-blue-600 ${insertionSide === 'before' ? '-left-2' : '-right-2'}`} />
                )}
                <div className="flex min-h-6 min-w-0 items-center gap-1 text-xs">
                  <span data-figure-handle title="拖动图片" aria-hidden="true" className="shrink-0 cursor-grab select-none font-bold tracking-tight text-slate-500 active:cursor-grabbing">⋮⋮</span>
                  {pool ? (
                    <span title={name} className="min-w-0 flex-1 truncate font-medium">{name}</span>
                  ) : (
                    <span className="min-w-0 flex-1 truncate font-semibold text-blue-800">图 {number ?? '?'}</span>
                  )}
                  {!pool && (
                    <button type="button" className={`${iconButton} shrink-0 hover:text-red-600`} title="退回素材池" aria-label={`退回素材池 ${name}`}
                      onClick={() => drag.move(containerId, imgId, 'pool')}><X className="size-3.5" /></button>
                  )}
                </div>
                {image?.preview_url ? (
                  <button type="button" className="block h-24 w-full cursor-zoom-in rounded-md bg-slate-50 focus-visible:outline-blue-500"
                    aria-label={`查看原图 ${name}`} onClick={() => onOpenImage(image)}>
                    <img src={image.preview_url} alt={name} draggable={false} className="size-full rounded-md object-contain" />
                  </button>
                ) : (
                  <div className="grid h-24 place-items-center rounded-md bg-slate-50 text-slate-400" title="图片不可预览"><ImageOff aria-label="图片不可预览" className="size-5" /></div>
                )}
                <input
                  aria-label={`图注 ${name}`}
                  value={figure.caption || ''}
                  placeholder="图注"
                  ref={captionRef ? (element) => captionRef(imgId, element) : undefined}
                  onMouseDown={(event) => event.stopPropagation()}
                  onFocus={() => setEditingCaption(imgId)}
                  onBlur={() => setEditingCaption(null)}
                  onChange={(event) => onCaptionChange(imgId, event.target.value)}
                  className={`w-full min-w-0 rounded border px-2 py-1 text-xs focus:outline-blue-400 ${highlightedCaptionId === imgId ? 'border-amber-400 bg-amber-50 ring-2 ring-amber-300' : 'border-slate-200'}`}
                />
                <div className="flex justify-end gap-1">
                  <button type="button" title="向左移动" aria-label={`向左移动图片 ${name}`} className={iconButton} disabled={!acceptsImages || index === 0}
                    onClick={() => moveWithin(-1)}><ArrowLeft className="size-3.5" /></button>
                  <button type="button" title="向右移动" aria-label={`向右移动图片 ${name}`} className={iconButton} disabled={!acceptsImages || index === figures.length - 1}
                    onClick={() => moveWithin(1)}><ArrowRight className="size-3.5" /></button>
                </div>
                {pool && poolTargets.length > 0 && (
                  <select aria-label={`插入图片 ${name}`} value="" className="w-full rounded border border-slate-200 bg-white px-2 py-1 text-xs focus:outline-blue-400"
                    onChange={(event) => event.target.value && drag.move('pool', imgId, event.target.value)}>
                    <option value="">插入到…</option>
                    {poolTargets.map((target) => <option key={target.id} value={target.id}>{target.label}</option>)}
                  </select>
                )}
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
