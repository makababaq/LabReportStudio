import assert from 'node:assert/strict';
import test from 'node:test';

import {
  changeFigureCaption, getFigureContainers, getFigureNumbers, getPendingFigureReferences,
  moveDraftFigure, renumberDraftFigures, reorderFigureIds, syncFigureReferences,
} from '../src/figure-board.js';

const figure = (img_id, caption) => ({ img_id, caption });
const step = (step_id, figures, description = '') => ({ step_id, step_title: step_id, figures, description });
const slot = (slot_id, figures, accepts_images = true, content = '') => ({ slot_id, label: slot_id, figures, accepts_images, content });
const planned = (section_id, figures, content = '') => ({ section_id, title: section_id, figures, content });

test('collects image containers in document order in all three draft modes', () => {
  assert.deepEqual(getFigureContainers(null), []);
  const regular = { steps: [step('b', [figure('a', '示例')]), step('a', [])] };
  assert.deepEqual(getFigureContainers(regular).map(({ id, label, acceptsImages }) => ({ id, label, acceptsImages })), [
    { id: 'step:b', label: 'b', acceptsImages: true }, { id: 'step:a', label: 'a', acceptsImages: true },
  ]);
  const fields = { mode: 'template_slots', slots: [slot('b', [], false), slot('a', [])] };
  assert.deepEqual(getFigureContainers(fields).map(({ id, acceptsImages }) => [id, acceptsImages]), [['slot:b', false], ['slot:a', true]]);
  const outline = { mode: 'guide_planned', planned_sections: [planned('b', []), planned('a', [])] };
  assert.deepEqual(getFigureContainers(outline).map(({ id }) => id), ['planned:b', 'planned:a']);
});

test('inserts precisely before or after a sibling and renumbers captions in document order', () => {
  const before = { steps: [step('a', [figure('a', '图 9 电路'), figure('b', '旧说明'), figure('c', '图3 读数')])] };
  const moved = (side) => moveDraftFigure(before, {
    sourceId: 'step:a', imgId: 'a', targetId: 'step:a', placement: { imgId: 'c', side },
  }).draft;
  assert.deepEqual(moved('before').steps[0].figures, [figure('b', '图 1 旧说明'), figure('a', '图 2 电路'), figure('c', '图 3 读数')]);
  assert.deepEqual(moved('after').steps[0].figures, [figure('b', '图 1 旧说明'), figure('c', '图 2 读数'), figure('a', '图 3 电路')]);
  assert.deepEqual([...getFigureNumbers(moved('after'))], [['b', 1], ['c', 2], ['a', 3]]);
  assert.deepEqual(before.steps[0].figures.map((item) => item.img_id), ['a', 'b', 'c']);
});

test('moves into an empty planned section and preserves comments across the pool', () => {
  const initial = { mode: 'guide_planned', planned_sections: [planned('a', [figure('a', '图 1 波形')]), planned('b', [])] };
  const cross = moveDraftFigure(initial, { sourceId: 'planned:a', targetId: 'planned:b', imgId: 'a' });
  assert.deepEqual(cross.draft.planned_sections.map((section) => section.figures), [[], [figure('a', '图 1 波形')]]);
  const out = moveDraftFigure(cross.draft, { sourceId: 'planned:b', targetId: 'pool', imgId: 'a' });
  assert.deepEqual(out.draft.planned_sections.map((section) => section.figures), [[], []]);
  assert.deepEqual(out.movedFigure, figure('a', '图 1 波形'));
  const into = moveDraftFigure(out.draft, { sourceId: 'pool', targetId: 'planned:a', imgId: 'a', figure: out.movedFigure });
  assert.deepEqual(into.draft.planned_sections[0].figures, [figure('a', '图 1 波形')]);
});

test('renumbers the whole draft when landing before a card in a different slot', () => {
  const initial = { mode: 'template_slots', slots: [
    slot('first', [figure('a', '图 1 电路'), figure('b', '图 2 波形')], true, '如图 1 所示'),
    slot('second', [figure('c', '图 3 读数'), figure('d', '图 4 曲线')]),
  ] };
  const { draft } = moveDraftFigure(initial, {
    sourceId: 'slot:second', targetId: 'slot:first', imgId: 'd', placement: { imgId: 'b', side: 'before' },
  });
  assert.deepEqual(draft.slots.map(({ figures }) => figures), [
    [figure('a', '图 1 电路'), figure('d', '图 2 曲线'), figure('b', '图 3 波形')], [figure('c', '图 4 读数')],
  ]);
  assert.equal(draft.slots[0].content, initial.slots[0].content);
});

test('rejects a blocked landing, missing source, stale placement, and no-op moves', () => {
  const initial = { mode: 'template_slots', slots: [slot('one', [figure('a', '图 1 波形')]), slot('blocked', [], false), slot('other', [])] };
  const request = { sourceId: 'slot:one', targetId: 'slot:blocked', imgId: 'a' };
  assert.equal(moveDraftFigure(initial, request), null);
  assert.equal(moveDraftFigure(initial, { ...request, targetId: 'slot:one' }), null);
  assert.equal(moveDraftFigure(initial, { ...request, targetId: 'slot:other', placement: { imgId: 'deleted', side: 'before' } }), null);
  assert.equal(moveDraftFigure(initial, { ...request, targetId: 'slot:other', imgId: 'lost' }), null);
  assert.equal(moveDraftFigure(initial, { ...request, sourceId: 'pool', targetId: 'slot:other', figure: figure('a', '重复图') }), null);
  assert.equal(moveDraftFigure(initial, { ...request, sourceId: 'pool', targetId: 'pool' }), null);
});

test('moves figures among nested results without crossing into program slots', () => {
  const initial = { mode: 'template_slots', slots: [
    { ...slot('result', []), slot_role: 'result', sub_items: [planned('first', [figure('a', '图 1 波形')]), planned('second', [])] },
    { ...slot('program', []), slot_role: 'code', sub_items: [planned('other', [])] },
  ] };
  const sourceId = 'slot-item:result:first';
  assert.equal(moveDraftFigure(initial, { sourceId, targetId: 'slot-item:program:other', imgId: 'a' }), null);
  const next = moveDraftFigure(initial, { sourceId, targetId: 'slot-item:result:second', imgId: 'a' }).draft;
  assert.deepEqual(next.slots[0].sub_items.map((item) => item.figures.map((item) => item.img_id)), [[], ['a']]);
  assert.equal(getFigureNumbers(next).get('a'), 1);
});

test('tracks moved and returned image references without matching other numbers', () => {
  const initial = { steps: [step('a', [figure('a', '图 1 电路'), figure('b', '图 2 波形'), figure('c', '图 3 读数')], '图1、图 2、图 20、图 30')] };
  const next = moveDraftFigure(initial, { sourceId: 'step:a', targetId: 'pool', imgId: 'a' }).draft;
  assert.deepEqual(getPendingFigureReferences(next, getFigureNumbers(initial), getFigureNumbers(next)), [
    { oldNumber: 1, newNumber: null, imgId: 'a' }, { oldNumber: 2, newNumber: 1, imgId: 'b' },
  ]);
});

test('swaps figure references in prose with two phases and keeps original lookalike tokens', () => {
  const drafts = [
    [{ steps: [step('a', [figure('a', '图 1 电路'), figure('b', '图 2 波形')], '图1、图 2')], objective: { content: '图1、图 2、图 10、图 1.2、__FIG_TMP_0__' } }, ['steps', 'description']],
    [{ mode: 'template_slots', slots: [slot('a', [figure('a', '图 1 电路'), figure('b', '图 2 波形')], true, '图1、图 2')] }, ['slots', 'content']],
    [{ mode: 'guide_planned', planned_sections: [planned('a', [figure('a', '图 1 电路'), figure('b', '图 2 波形')], '图1、图 2')] }, ['planned_sections', 'content']],
  ];
  for (const [original, [collection, field]] of drafts) {
    const changes = [{ imgId: 'a', oldNumber: 1, newNumber: 2 }, { imgId: 'b', oldNumber: 2, newNumber: 1 }, { imgId: 'c', oldNumber: 10, newNumber: null }];
    const result = syncFigureReferences(original, changes);
    assert.equal(result[collection][0][field], '图 2、图 1');
    assert.equal(original[collection][0][field], '图1、图 2');
    assert.equal(result[collection][0].figures, original[collection][0].figures);
    if (original.objective) assert.equal(result.objective.content, '图 2、图 1、图 10、图 1.2、__FIG_TMP_0__');
  }
});

test('keeps state identity for edits and pool moves that have no effect', () => {
  const initial = { steps: [step('a', [figure('a', '图 1'), figure('b', '图 2 波形')])] };
  assert.equal(renumberDraftFigures(initial), initial);
  assert.equal(changeFigureCaption(initial, 'step:a', 'b', '图 2 波形'), initial);
  assert.equal(changeFigureCaption(initial, 'step:b', 'b', '图 2 修改'), initial);
  assert.equal(changeFigureCaption(initial, 'step:a', 'b', '图 2 修改').steps[0].figures[1].caption, '图 2 修改');
  assert.equal(syncFigureReferences(initial, [{ oldNumber: 9, newNumber: 1 }]), initial);
  const pool = ['a', 'b', 'c'];
  assert.equal(reorderFigureIds(pool, 'b', { imgId: 'a', side: 'after' }), pool);
  assert.equal(reorderFigureIds(pool, 'a', { imgId: 'z', side: 'before' }), pool);
  assert.deepEqual(reorderFigureIds(pool, 'a', { imgId: 'b', side: 'after' }), ['b', 'a', 'c']);
  assert.deepEqual(reorderFigureIds(pool, 'a'), ['b', 'c', 'a']);
});
