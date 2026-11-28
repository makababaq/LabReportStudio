import assert from 'node:assert/strict';
import { test } from 'node:test';
import { attachMockCodeAssets, authoredCodeLanguage, codeAssetPayload, decodeSource, editorRefineRange,
  getCodeBlockTitle, insertCodeTab, newAuthoredCodeBlock, newManualCodeBlock, sourceLanguage } from '../src/code-workspace.js';
import { assignOutlineCode, retainedOutline } from '../src/guide-workspace.js';
import { codeCollectionPath, createRefineSession, makeRefineChatRequest, mockRefineChat, refineSelection, refineTargetPath } from '../src/refine-chat.js';

const asset = { code_id: 'code_1', filename: 'main.c', language: 'c', raw_code: '\t/* 中文 */\r\n', insert_mode: 'verbatim', assigned_target_id: null, note: '', line_count: 1 };

test('source decoding and upload payload preserve comments and line endings', () => {
  assert.equal(sourceLanguage('MAIN.C'), 'c');
  assert.equal(decodeSource(Uint8Array.from([0xd6, 0xd0, 0xce, 0xc4, 13, 10, 9])), '中文\r\n\t');
  assert.deepEqual(codeAssetPayload([asset]), [{ code_id: 'code_1', filename: 'main.c', language: 'c', raw_code: asset.raw_code, insert_mode: 'verbatim', assigned_target_id: null, note: '' }]);
});

test('new code has no title or line numbers and keeps electrical identifiers and uploaded titles', () => {
  const source = 'const int AI0 = 0; // ADC/AI 输入\r\n';
  const block = newAuthoredCodeBlock(source, 'c', 'test_code');
  assert.equal(block.title, '');
  assert.equal(block.show_line_numbers, false);
  assert.equal(block.code, source);
  assert.equal(block.source_mode, 'ai_generated');
  assert.equal(getCodeBlockTitle({ ...block, title: 'AI 编写代码' }), '');
  assert.equal(getCodeBlockTitle({ ...block, title: 'AI生成程序 · 请实测' }), '');
  assert.equal(getCodeBlockTitle({ ...block, title: 'ADC/AI 电压采样' }), 'ADC/AI 电压采样');
  assert.equal(getCodeBlockTitle({ ...block, source_mode: 'verbatim', title: 'AI 编写代码' }), 'AI 编写代码');
  const manual = newManualCodeBlock();
  assert.equal(manual.title, '');
  assert.equal(manual.show_line_numbers, false);
});

test('planning reassigns only one task and keeps valid source ids', () => {
  const outline = [{ section_id: 'one', title: '任务一', assigned_img_ids: [] }, { section_id: 'two', title: '任务二', assigned_img_ids: [], assigned_code_ids: ['code_1', 'missing'] }];
  const assigned = retainedOutline(assignOutlineCode(outline, 'one', 'code_1'), [], [asset]);
  assert.deepEqual(assigned.map(({ assigned_code_ids }) => assigned_code_ids), [['code_1'], []]);
});

test('mock code insertion preserves source in all draft modes and obeys slot rules', () => {
  const standard = attachMockCodeAssets({ mode: 'standard', steps: [{ step_id: 's' }] }, { code_assets: [asset] });
  assert.equal(standard.steps[0].code_blocks[0].code, asset.raw_code);
  assert.equal(standard.steps[0].code_blocks[0].title, '');
  assert.equal(standard.steps[0].code_blocks[0].filename, asset.filename);
  assert.equal(standard.steps[0].code_blocks[0].show_line_numbers, false);
  const slotted = attachMockCodeAssets({ mode: 'template_slots', slots: [{ slot_id: 'not_allowed', allow_code: false }, { slot_id: 's' }] }, { code_assets: [asset] });
  assert.equal(slotted.slots[0].code_blocks, undefined);
  assert.equal(slotted.slots[1].code_blocks[0].code, asset.raw_code);
  const planned = attachMockCodeAssets({ mode: 'guide_planned', planned_sections: [{ section_id: 's1' }, { section_id: 's2' }] }, { code_assets: [asset], outline: [{ section_id: 's2', assigned_code_ids: ['code_1'] }] });
  assert.deepEqual(planned.planned_sections[0].code_blocks, []);
  assert.equal(planned.planned_sections[1].code_blocks[0].code, asset.raw_code);
});

test('code refinement resolves nested stable ids and maps textarea offsets to verbatim source', () => {
  const draft = { mode: 'guide_planned', planned_sections: [{ section_id: 's', code_blocks: [asset] }] };
  const target = { kind: 'code', id: 'code_1', language: 'c', parent: { kind: 'planned', id: 's' }, label: 'main.c' };
  assert.deepEqual(refineTargetPath(draft, target), ['planned_sections', 0, 'code_blocks', 0, 'code']);
  const source = 'A\r\n    中文\r\n';
  const range = editorRefineRange(source, 'A\n    中文\n', refineSelection('A\n    中文\n', 6, 8));
  assert.equal(source.slice(range.start, range.end), '中文');
  const payload = makeRefineChatRequest(createRefineSession('r', target, source, range), {}, [], 'concise');
  assert.equal(payload.target_type, 'code');
  assert.equal(payload.language, 'c');
  assert.equal(payload.original_text, '中文');
  assert.deepEqual(insertCodeTab(source, 6, 8), { text: 'A\r\n        \r\n', caret: 10 });
});

test('mock writing is opt-in and attached uploaded assets win in required slots and tasks', () => {
  const draft = { mode: 'template_slots', slots: [
    { slot_id: 'code', label: '核心代码' }, { slot_id: 'blocked', label: '核心代码', allow_code: false },
  ] };
  assert.equal(attachMockCodeAssets(draft, {}).slots[0].code_blocks, undefined);
  const options = { generation_options: { allow_ai_write_code: true, preferred_code_language: 'C51' } };
  const authored = attachMockCodeAssets(draft, options);
  assert.equal(authored.slots[0].code_blocks[0].source_mode, 'ai_generated');
  assert.equal(authored.slots[0].code_blocks[0].language, 'c');
  assert.equal(authored.slots[1].code_blocks, undefined);
  const uploaded = attachMockCodeAssets(draft, { ...options, code_assets: [{ ...asset, assigned_target_id: 'code' }] });
  assert.equal(uploaded.slots[0].code_blocks.length, 1);
  assert.equal(uploaded.slots[0].code_blocks[0].source_mode, 'verbatim');
  const planned = attachMockCodeAssets({ mode: 'guide_planned', planned_sections: [
    { section_id: 's', title: '频响分析' }, { section_id: 'p', title: '对照读数' },
  ] }, { ...options, outline: [{ section_id: 's', requirement_summary: '用 Python 编写绘图程序' }, { section_id: 'p' }] });
  assert.equal(planned.planned_sections[0].code_blocks[0].source_mode, 'ai_generated');
  assert.equal(planned.planned_sections[1].code_blocks.length, 0);
});

test('a writing turn keeps a blank original and uses container context without changing options', () => {
  const draft = { mode: 'standard', steps: [{ step_id: 'step_1' }] };
  const parent = { id: 'step_1', kind: 'step' };
  assert.deepEqual(codeCollectionPath(draft, parent), ['steps', 0, 'code_blocks']);
  assert.equal(codeCollectionPath(draft, { id: 'missing', kind: 'step' }), null);
  const target = { id: 'new_code', kind: 'code', language: 'C51', parent, authoring: true };
  const options = { allow_ai_write_code: false };
  const first = createRefineSession('r', target, '', refineSelection(''));
  const sectionContext = '使用实际引脚设置电平。';
  const payload = makeRefineChatRequest({ ...first, chatHistory: [{ role: 'user', content: '生成单片机驱动框架' }] },
    options, [], 'concise', { sectionContext });
  assert.equal(payload.original_text, '');
  assert.equal(payload.generation_options.allow_ai_write_code, true);
  assert.equal(options.allow_ai_write_code, false);
  assert.equal(payload.section_context, sectionContext);
  assert.match(mockRefineChat(payload).revised_text, /待补充: 实际控制引脚/);
  assert.equal(authoredCodeLanguage('', '按任务分析数据', 'function result = import_data(path)\nend'), 'matlab');
});
