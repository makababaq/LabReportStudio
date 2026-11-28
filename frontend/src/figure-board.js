import { outlineSlotPolicy } from './guide-workspace.js';

const POOL = 'pool';
const CAPTION_PREFIX = /^图\s*\d+\s*/;
const FIGURE_REFERENCE = /图\s*(\d+)(?!\d|\.\d)/g;
const STANDARD_PROSE = ['objective', 'principle', 'data_analysis', 'conclusion_and_error'];
const STEP_SHAPE = { collection: 'steps', prefix: 'step', id: 'step_id', label: 'step_title', prose: 'description' };
const SLOT_SHAPE = { collection: 'slots', prefix: 'slot', id: 'slot_id', label: 'label', prose: 'content' };
const PLANNED_SHAPE = { collection: 'planned_sections', prefix: 'planned', id: 'section_id', label: 'title', prose: 'content' };
const SLOT_ITEM_SHAPE = { prefix: 'slot-item', id: 'section_id', label: 'title', prose: 'content' };

export const slotItemContainerId = (slotId, sectionId) => `slot-item:${slotId}:${sectionId}`;

function shapeFor(draft) {
  if (draft?.mode === 'template_slots') return SLOT_SHAPE;
  if (draft?.mode === 'guide_planned') return PLANNED_SHAPE;
  return STEP_SHAPE;
}

function containerId(block, shape, parent) {
  return parent ? slotItemContainerId(parent.slot_id, block.section_id) : `${shape.prefix}:${block[shape.id]}`;
}

export function getFigureContainers(draft) {
  const shape = shapeFor(draft);
  return (draft?.[shape.collection] ?? []).flatMap((block) => {
    const container = { id: containerId(block, shape), label: block[shape.label], figures: block.figures ?? [], acceptsImages: true };
    if (shape !== SLOT_SHAPE) return [container];
    const acceptsImages = outlineSlotPolicy(block).images;
    return [{ ...container, acceptsImages, slotId: block.slot_id }, ...(block.sub_items || []).map((item) => ({
      id: slotItemContainerId(block.slot_id, item.section_id), label: `${block.label} > ${item.title}`,
      figures: item.figures || [], slotId: block.slot_id, acceptsImages,
    }))];
  });
}

export function getFigureNumbers(draft) {
  const numbers = new Map();
  for (const { figures } of getFigureContainers(draft)) {
    for (const { img_id } of figures) {
      if (!numbers.has(img_id)) numbers.set(img_id, numbers.size + 1);
    }
  }
  return numbers;
}

function mapReportBlocks(draft, transform) {
  const shape = shapeFor(draft);
  const blocks = draft?.[shape.collection];
  if (!blocks?.length) return draft;
  const updated = blocks.map((block) => {
    const next = transform(block, shape);
    if (shape !== SLOT_SHAPE || !block.sub_items?.length) return next;
    const items = block.sub_items.map((item) => transform(item, SLOT_ITEM_SHAPE, block));
    return items.some((item, index) => item !== block.sub_items[index]) ? { ...next, sub_items: items } : next;
  });
  return updated.some((block, index) => block !== blocks[index]) ? { ...draft, [shape.collection]: updated } : draft;
}

function mapFigures(block, transform) {
  if (!block.figures?.length) return block;
  const figures = block.figures.map(transform);
  return figures.some((figure, index) => figure !== block.figures[index]) ? { ...block, figures } : block;
}

export function renumberDraftFigures(draft) {
  const numbers = getFigureNumbers(draft);
  return mapReportBlocks(draft, (block) => mapFigures(block, (figure) => {
    const description = (figure.caption ?? '').replace(CAPTION_PREFIX, '');
    const prefix = `图 ${numbers.get(figure.img_id)}`;
    const caption = description ? `${prefix} ${description}` : prefix;
    return figure.caption === caption ? figure : { ...figure, caption };
  }));
}

export function changeFigureCaption(draft, id, imgId, caption) {
  return mapReportBlocks(draft, (block, shape, parent) => {
    if (containerId(block, shape, parent) !== id) return block;
    return mapFigures(block, (figure) => figure.img_id === imgId && figure.caption !== caption ? { ...figure, caption } : figure);
  });
}

function insertionIndex(items, placement, key) {
  if (!placement) return items.length;
  if (placement.side !== 'before' && placement.side !== 'after') return -1;
  const index = items.findIndex((item) => key(item) === placement.imgId);
  return index === -1 || placement.side === 'before' ? index : index + 1;
}

export function reorderFigureIds(ids, imgId, placement) {
  if (!ids.includes(imgId)) return ids;
  const reordered = ids.filter((id) => id !== imgId);
  const index = insertionIndex(reordered, placement, (id) => id);
  if (index === -1) return ids;
  reordered.splice(index, 0, imgId);
  return reordered.length !== ids.length || reordered.some((id, position) => id !== ids[position]) ? reordered : ids;
}

export function moveDraftFigure(draft, { sourceId, imgId, targetId, placement, figure }) {
  if (sourceId === POOL && targetId === POOL) return null;
  const containers = getFigureContainers(draft);
  const target = containers.find(({ id }) => id === targetId);
  if (targetId !== POOL && !target?.acceptsImages) return null;

  const source = containers.find(({ id }) => id === sourceId);
  const moving = sourceId === POOL ? figure : source?.figures.find((item) => item.img_id === imgId);
  if (!moving || moving.img_id !== imgId) return null;
  if (sourceId === POOL && containers.some((block) => block.figures.some((item) => item.img_id === imgId))) return null;

  const keepOtherImages = (item) => item.img_id !== imgId;
  let targetFigures;
  if (target) {
    targetFigures = target.figures.filter(keepOtherImages);
    const index = insertionIndex(targetFigures, placement, (item) => item.img_id);
    if (index === -1) return null;
    targetFigures.splice(index, 0, moving);
    if (targetFigures.length === target.figures.length && targetFigures.every((item, i) => item === target.figures[i])) return null;
  }

  const updated = mapReportBlocks(draft, (block, shape, parent) => {
    if (containerId(block, shape, parent) === targetId) return { ...block, figures: targetFigures };
    const figures = block.figures?.filter(keepOtherImages);
    return figures && figures.length !== block.figures.length ? { ...block, figures } : block;
  });
  return updated === draft ? null : { draft: renumberDraftFigures(updated), movedFigure: moving };
}

function mapBodyProse(draft, transform) {
  let result = mapReportBlocks(draft, (block, { prose }) => {
    if (typeof block[prose] !== 'string') return block;
    const updated = transform(block[prose]);
    return updated === block[prose] ? block : { ...block, [prose]: updated };
  });
  if (shapeFor(draft) === STEP_SHAPE) {
    for (const key of STANDARD_PROSE) {
      const section = result?.[key];
      if (typeof section?.content !== 'string') continue;
      const content = transform(section.content);
      if (content !== section.content) result = { ...result, [key]: { ...section, content } };
    }
  }
  return result;
}

export function getPendingFigureReferences(draft, baselineNumbers, currentNumbers) {
  const changed = [...baselineNumbers].flatMap(([imgId, oldNumber]) => {
    const newNumber = currentNumbers.get(imgId) ?? null;
    return oldNumber === newNumber ? [] : [{ imgId, oldNumber, newNumber }];
  });
  if (!changed.length) return [];
  const references = new Set();
  mapBodyProse(draft, (text) => {
    for (const match of text.matchAll(FIGURE_REFERENCE)) references.add(Number(match[1]));
    return text;
  });
  return changed.filter(({ oldNumber }) => references.has(oldNumber));
}

export function syncFigureReferences(draft, changes) {
  const numbers = new Map(changes.filter(({ newNumber }) => newNumber != null).map(({ oldNumber, newNumber }) => [oldNumber, newNumber]));
  if (!numbers.size) return draft;
  return mapBodyProse(draft, (text) => {
    const tokens = new Map();
    const tokenForNumber = new Map();
    let nextToken = 0;
    const marked = text.replace(FIGURE_REFERENCE, (reference, digits) => {
      const oldNumber = Number(digits);
      const newNumber = numbers.get(oldNumber);
      if (newNumber == null) return reference;
      if (tokenForNumber.has(oldNumber)) return tokenForNumber.get(oldNumber);
      let token = `__FIG_TMP_${nextToken++}__`;
      while (text.includes(token)) token = `__FIG_TMP_${nextToken++}__`;
      tokenForNumber.set(oldNumber, token);
      tokens.set(token, `图 ${newNumber}`);
      return token;
    });
    return tokens.size ? marked.replace(/__FIG_TMP_\d+__/g, (token) => tokens.get(token) ?? token) : text;
  });
}
