import test from 'node:test';
import assert from 'node:assert/strict';

import { assignOutlineImage, assignOutlineSlot, guideSelectionPayload, outlineSlotGroups, parseGuidePages, plannableTemplateSlots } from '../src/guide-workspace.js';

test('range selection expands, deduplicates and sorts valid page numbers', () => {
  assert.deepEqual(parseGuidePages('12 - 16，2, 14；4', 20), [2, 4, 12, 13, 14, 15, 16]);
  assert.throws(() => parseGuidePages('1-12, 21', 20), /页码/);
  assert.throws(() => parseGuidePages('8-4', 20), /页码/);
});

test('guide payload excludes thumbnails and unselected files', () => {
  assert.deepEqual(guideSelectionPayload([
    { guide_id: 'guide_a', selected_pages: [4, 1, 4], pages: [{ thumbnail_url: '/guides/x.jpg' }] },
    { guide_id: 'guide_b', selected_pages: [] },
  ]), [{ guide_id: 'guide_a', selected_pages: [1, 4] }]);
});

test('image assignment moves an existing result ID instead of copying it', () => {
  const original = [{ section_id: 'a', assigned_img_ids: ['img_1', 'img_2'] }, { section_id: 'b', assigned_img_ids: [] }];
  assert.deepEqual(assignOutlineImage(original, 'b', 'img_1').map(({ assigned_img_ids }) => assigned_img_ids), [['img_2'], ['img_1']]);
  assert.deepEqual(original[0].assigned_img_ids, ['img_1', 'img_2']);
});

test('scoped outlines preserve template order and keep unresolved children visible', () => {
  const slots = [
    { slot_id: 'cover', slot_role: 'cover_meta' }, { slot_id: 'disabled', enabled: false },
    { slot_id: 'first', slot_role: 'code' }, { slot_id: 'second', slot_role: 'result' },
  ];
  const physical = plannableTemplateSlots({ mode: 'template_slots', layout_mode: 'fine_slots', slots_schema: slots });
  const items = [{ section_id: 'c', target_slot_id: 'second' }, { section_id: 'a', target_slot_id: 'first' }, { section_id: 'b' }];
  assert.deepEqual(outlineSlotGroups(items, physical).map(({ indices }) => indices), [[1], [0], [2]]);
  assert.equal(plannableTemplateSlots({ mode: 'template_slots', layout_mode: 'open_body', slots_schema: slots }), null);
});

test('stale Word metadata cannot send structured slots to broad planning', () => {
  const template = { mode: 'template_slots', engine: 'doc_native', layout_mode: 'open_body' };
  const cover = { slot_id: 'major', cover_meta_key: 'major', slot_type: 'table_cell' };
  const broad = { slot_id: 'wide', label: '表格 1 第1行第1列', slot_type: 'table_cell' };
  const first = { slot_id: 'program', label: '实验一 > 二、程序', slot_type: 'after_paragraph' };
  const second = { slot_id: 'summary', label: '实验一 > 四、小结', slot_type: 'after_paragraph' };
  assert.equal(plannableTemplateSlots({ ...template, slots_schema: [cover, broad, first] }), null);
  assert.deepEqual(plannableTemplateSlots({ ...template, slots_schema: [cover, first, second] }), [first, second]);
});

test('moving a scoped child to a different role returns incompatible assets', () => {
  const original = [{ section_id: 'a', target_slot_id: 'other', assigned_img_ids: ['image'], assigned_code_ids: ['source'], needs_table: true }];
  assert.deepEqual(assignOutlineSlot(original, 'a', { slot_id: 'program', slot_role: 'code', accepts_images: true })[0], {
    section_id: 'a', target_slot_id: 'program', assigned_img_ids: [], assigned_code_ids: ['source'], needs_table: false,
  });
  assert.deepEqual(assignOutlineSlot(original, 'a', { slot_id: 'result', slot_role: 'result', accepts_images: true })[0], {
    section_id: 'a', target_slot_id: 'result', assigned_img_ids: ['image'], assigned_code_ids: [], needs_table: true,
  });
});
