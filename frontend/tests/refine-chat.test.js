import assert from 'node:assert/strict';
import test from 'node:test';
import {
  beginRefineTurn, buildSectionContext, createRefineSession, editRefineCandidate, finishRefineTurn,
  getRefineCandidate, makeRefineChatRequest, mockRefineChat, populateMockSummarySlots, prepareRefineReplacement, refineSelection,
  refineTargetPath, selectRefineVersion,
} from '../src/refine-chat.js';

const target = { id: 'step_1', fieldId: 'step_body', label: '测量', kind: 'step' };

test('selection uses native offsets and a Unicode character count', () => {
  assert.deepEqual(refineSelection('甲🧪乙丙', 1, 4), { scope: 'selection', start: 1, end: 4, count: 2 });
  assert.equal(refineSelection('甲🧪乙', 1, 3).scope, 'block');
  assert.equal(refineSelection('  ', 0, 2).scope, 'block');
});

test('keeps immutable selected original and sends the hand-edited candidate on round three', () => {
  const source = '前句；先将电压调到 3.3 V；后句。';
  const start = source.indexOf('先');
  const selection = refineSelection(source, start, source.indexOf('；后'));
  let chat = createRefineSession('t1', target, source, selection);
  chat = finishRefineTurn(beginRefineTurn(chat, '第一轮'), { assistant_reply: '略作精简', revised_text: '电压调至 3.3 V' });
  chat = finishRefineTurn(beginRefineTurn(chat, '第二轮'), { assistant_reply: '调整语序', revised_text: '设置电压为 3.3 V' });
  chat = editRefineCandidate(chat, '将输入端稳压至 3.3 V');
  chat = beginRefineTurn(chat, '第三轮');
  const request = makeRefineChatRequest(chat, { include_formulas: false }, ['fidelity'], 'concise');
  assert.equal(request.original_text, '先将电压调到 3.3 V');
  assert.equal(request.current_candidate_text, '将输入端稳压至 3.3 V');
  assert.equal(request.surrounding_context, source);
  assert.deepEqual(request.messages.map(({ role }) => role), ['user', 'assistant', 'user', 'assistant', 'user']);
  chat = finishRefineTurn(chat, { assistant_reply: '保留数值', revised_text: '输入端电压稳定在 3.3 V' });
  assert.equal(chat.versions.at(-1).label, 'AI v3');
  assert.equal(chat.editedDraftText, '输入端电压稳定在 3.3 V');
  assert.equal(selectRefineVersion(chat, 3).editedDraftText, '将输入端稳压至 3.3 V');
});

test('writes only matching ranges and keeps concurrent edits out of danger', () => {
  const source = '甲点亮灯。乙点亮灯。';
  const session = createRefineSession('s1', target, source, refineSelection(source, 6, 9));
  assert.equal(prepareRefineReplacement(session, source, '指示灯熄灭').text, '甲点亮灯。乙指示灯熄灭。');
  assert.ok(prepareRefineReplacement(session, source + '已再次编辑', '新内容').error);
  const inline = createRefineSession('s2', { ...target, inline: true }, source, refineSelection(source));
  assert.ok(prepareRefineReplacement(inline, source, '第一行\n第二行').error);
});

test('finds a block by id even after sorting and supports all three modes', () => {
  assert.deepEqual(refineTargetPath({ objective: { content: '测量' } }, { id: 'objective', kind: 'section' }), ['objective', 'content']);
  assert.deepEqual(refineTargetPath({ steps: [{ step_id: 'step_2' }, { step_id: 'step_1' }] }, target), ['steps', 1, 'description']);
  assert.deepEqual(refineTargetPath({ mode: 'template_slots', slots: [{ slot_id: 'slot_a' }] }, { id: 'slot_a', kind: 'slot' }), ['slots', 0, 'content']);
  assert.deepEqual(refineTargetPath({ mode: 'guide_planned', planned_sections: [{ section_id: 'a' }] }, { id: 'a', kind: 'planned' }), ['planned_sections', 0, 'content']);
  assert.equal(refineTargetPath({ mode: 'guide_planned' }, target), null);
});

test('offline replies obey formula and headings switches and respect edited text', () => {
  const mock = mockRefineChat({
    current_candidate_text: '### 校准\n实验结果表明，电压为 3.3 V。$$ x+1 $$',
    messages: [{ role: 'user', content: '写得专业一点' }],
    generation_options: { include_formulas: false, allow_subheadings: false },
  });
  assert.match(mock.revised_text, /3\.3 V/);
  assert.doesNotMatch(mock.revised_text, /\$|###/);
  assert.doesNotMatch(mock.revised_text, /写得专业一点/);
});

test('nested slot refinements use the parent slot before locating prose and code', () => {
  const draft = { mode: 'template_slots', slots: [
    { slot_id: 'incorrect', sub_items: [{ section_id: 'task', content: 'original' }] },
    { slot_id: 'correct', sub_items: [{ section_id: 'sibling' }, { section_id: 'task', code_blocks: [{ code_id: 'source' }] }] },
  ] };
  const parent = { kind: 'slot_item', id: 'task', slotId: 'correct' };
  assert.deepEqual(refineTargetPath(draft, parent), ['slots', 1, 'sub_items', 1, 'content']);
  assert.deepEqual(refineTargetPath(draft, { kind: 'code', id: 'source', parent }), ['slots', 1, 'sub_items', 1, 'code_blocks', 0, 'code']);
});

test('text and code conversations send selected pages, attachment IDs and same-experiment sibling context', () => {
  const draft = { draft_id: 'draft_one', title: '单片机', mode: 'template_slots', slots: [
    { slot_id: 'program', label: '实验内容（程序）', sub_items: [{ section_id: 'task', title: '闪烁控制', content: '编写定时器程序' }] },
    { slot_id: 'result', label: '实验结果', content: '定时器每 5 ms 溢出', sub_items: [{ section_id: 'result_task', title: '测量',
      content: '实测高电平宽度', figures: [{ caption: '图 2 高电平测量' }], code_blocks: [{ title: '记录脚本', code: 'do_not_send()' }] }],
      figures: [{ caption: '图 1 示波器波形' }], code_blocks: [{ title: '波形导出脚本' }] },
    { slot_id: 'other', label: '实验二 > 实验结果', parent_heading: '实验二', content: '另一实验使用 SPI' },
  ] };
  const slotRules = new Map([
    ['slot:program', { parent_heading: '实验一 定时器', slot_hint: '保持 C51 兼容' }],
    ['slot:result', { parent_heading: '实验一 定时器' }],
  ]);
  const parent = { kind: 'slot_item', id: 'task', slotId: 'program', label: '闪烁控制' };
  const outline = [{ section_id: 'task', target_slot_id: 'program', requirement_summary: '循环翻转输出引脚' }];
  const sectionContext = buildSectionContext(draft, parent, outline, slotRules);
  for (const value of ['实验一 定时器', '实验内容（程序）', '闪烁控制', '编写定时器程序', '保持 C51 兼容',
    '循环翻转输出引脚', '定时器每 5 ms 溢出', '实测高电平宽度', '示波器波形', '高电平测量', '记录脚本', '波形导出脚本']) {
    assert.ok(sectionContext.includes(value), value);
  }
  assert.doesNotMatch(sectionContext, /实验二|使用 SPI|do_not_send/);
  const materials = { draftId: draft.draft_id, guides: [{ guide_id: 'guide_one', selected_pages: [2, 4] }],
    contextIds: ['ctx_one'], sectionContext };
  const codeTarget = { kind: 'code', id: 'new', parent, authoring: true, label: parent.label, language: 'C51' };
  assert.equal(buildSectionContext(draft, codeTarget, outline, slotRules), sectionContext);
  const session = beginRefineTurn(createRefineSession('code', codeTarget, '', refineSelection('')), '按指导书任务写完整脚本');
  const request = makeRefineChatRequest(session, {}, [], 'concise', materials);
  assert.equal(request.target_type, 'code');
  assert.equal(request.original_text, '');
  assert.equal(request.draft_id, 'draft_one');
  assert.deepEqual(request.guides, materials.guides);
  assert.deepEqual(request.context_ids, ['ctx_one']);
  assert.equal(request.section_context, sectionContext);
  assert.equal(request.generation_options.allow_ai_write_code, true);
  const text = createRefineSession('text', parent, '', refineSelection(''));
  const textRequest = makeRefineChatRequest(text, {}, [], 'concise', materials);
  for (const field of ['draft_id', 'guides', 'context_ids', 'section_context']) assert.deepEqual(textRequest[field], request[field]);
  assert.notEqual(textRequest.target_type, 'code');
});

test('code clarification keeps the candidate empty or preserves the previous version across turns', () => {
  const codeTarget = { kind: 'code', id: 'new', authoring: true, label: '实验程序' };
  const opened = createRefineSession('new', codeTarget, '', refineSelection(''));
  const reply = { assistant_reply: '晶振频率是多少？', revised_text: '' };
  let session = finishRefineTurn(beginRefineTurn(opened, '按指导书任务写完整脚本'), reply);
  assert.equal(session.versions.length, 1);
  assert.equal(session.editedDraftText, '');
  assert.equal(session.loading, false);
  assert.equal(getRefineCandidate(session), null);
  assert.equal(session.chatHistory.at(-1).content, reply.assistant_reply);
  const code = '#include <reg51.h>\nconst char* text = "hello";';
  session = finishRefineTurn(beginRefineTurn(session, '12 MHz'), { assistant_reply: '已生成', revised_text: code });
  assert.equal(getRefineCandidate(session), code);
  assert.equal(session.versions.at(-1).label, '候选 v1');
  session = finishRefineTurn(beginRefineTurn(session, '改成外部中断'), reply);
  assert.equal(session.editedDraftText, code);
  assert.equal(session.versions.length, 2);
  assert.equal(session.chatHistory.length, 6);
  assert.equal(getRefineCandidate(session), null);
});

test('unscoped slots, planned drafts, and standard summaries use populated supporting sections', () => {
  const slots = { mode: 'template_slots', slots: [
    { slot_id: 'summary', label: '实验小结', content: '' },
    { slot_id: 'result', label: '实验结果', content: '电压稳定在 3.3 V。' },
    { slot_id: 'empty', label: '不提供空白槽位', content: '   ' },
  ] };
  const slotContext = buildSectionContext(slots, { id: 'summary', kind: 'slot' });
  assert.match(slotContext, /实验结果.*3\.3 V/);
  assert.doesNotMatch(slotContext, /不提供空白槽位/);
  const standard = { title: '稳压电路', objective: { content: '验证芯片的稳压效果' },
    steps: [{ step_id: 'a', step_title: '测量输出', description: '记录三次读数', figures: [{ caption: '图 1 输出电压' }] }],
    data_analysis: { content: '三次读数均为 3.3 V。' }, conclusion_and_error: { content: '' } };
  const standardContext = buildSectionContext(standard, { id: 'conclusion_and_error', kind: 'section' });
  for (const value of ['验证芯片的稳压效果', '测量输出', '记录三次读数', '图 1 输出电压', '三次读数均为 3.3 V']) {
    assert.ok(standardContext.includes(value), value);
  }
  const planned = { mode: 'guide_planned', planned_sections: [
    { section_id: 'summary', title: '实验小结', content: '' },
    { section_id: 'analysis', title: '记录与分析', content: '测得频率为 1 kHz。' },
    { section_id: 'pending', title: '未记录', content: '' },
  ] };
  const plannedContext = buildSectionContext(planned, { id: 'summary', kind: 'planned' });
  assert.match(plannedContext, /记录与分析.*1 kHz/);
  assert.doesNotMatch(plannedContext, /未记录/);
});

test('blank text accepts new content but a later clarification never overwrites its candidate', () => {
  const summary = { id: 'conclusion_and_error', kind: 'section', label: '实验小结' };
  const first = createRefineSession('summary', summary, '', refineSelection(''));
  const clarify = { assistant_reply: '实测电压是多少？', revised_text: '  ' };
  let session = finishRefineTurn(beginRefineTurn(first, '写小结'), clarify);
  assert.equal(session.versions.length, 1);
  assert.equal(session.editedDraftText, '');
  assert.equal(getRefineCandidate(session), null);
  const writing = beginRefineTurn(session, '请结合实验结果');
  const payload = makeRefineChatRequest(writing, {}, [], 'concise', { sectionContext: '实验结果 | 电压稳定在 3.3 V。' });
  const drafted = mockRefineChat(payload);
  assert.match(drafted.revised_text, /3\.3 V/);
  session = finishRefineTurn(writing, drafted);
  assert.equal(getRefineCandidate(session), drafted.revised_text);
  session = editRefineCandidate(session, '输出电压稳定在 3.3 V。');
  session = finishRefineTurn(beginRefineTurn(session, '补充读数范围'), clarify);
  assert.equal(session.editedDraftText, '输出电压稳定在 3.3 V。');
  assert.equal(session.versions.filter(({ source }) => source === 'ai').length, 1);
  assert.equal(getRefineCandidate(session), null);
  assert.equal(getRefineCandidate(session, true), session.editedDraftText);
});

test('initial mock summaries use only their experiment result and disclose absent evidence', () => {
  const draft = { mode: 'template_slots', slots: [
    { slot_id: 'result_a', slot_role: 'result', parent_heading: '实验一', label: '实验一 > 三、实验结果',
      sub_items: [{ section_id: 'a', title: '测量输出', content: '输出电压保持 3.3 V。' }] },
    { slot_id: 'summary_a', slot_role: 'summary', parent_heading: '实验一', label: '实验一 > 四、实验小结' },
    { slot_id: 'result_b', slot_role: 'result', parent_heading: '实验二', label: '实验二 > 三、实验结果',
      figures: [{ caption: '图 2 电源开关波形' }] },
    { slot_id: 'summary_b', slot_role: 'summary', parent_heading: '实验二', label: '实验二 > 四、实验小结' },
    { slot_id: 'summary_c', slot_role: 'summary', parent_heading: '实验三', label: '实验三 > 四、实验小结' },
  ] };
  const scoped = populateMockSummarySlots(draft);
  assert.match(scoped.slots[1].content, /3\.3 V/);
  assert.doesNotMatch(scoped.slots[1].content, /图 2/);
  assert.match(scoped.slots[3].content, /图 2/);
  assert.doesNotMatch(scoped.slots[3].content, /3\.3 V/);
  assert.match(scoped.slots[4].content, /不足|待补充/);
});

test('blank summary context omits headings alone and prioritizes results over verbose program notes', () => {
  const summary = { slot_id: 'summary', slot_role: 'summary', parent_heading: '实验一', label: '四、实验小结' };
  const program = { slot_id: 'program', slot_role: 'code', parent_heading: '实验一', label: '二、程序' };
  const result = { slot_id: 'result', slot_role: 'result', parent_heading: '实验一', label: '三、实验结果' };
  const target = { kind: 'slot', id: summary.slot_id };
  const draft = { title: '稳压实验', mode: 'template_slots', slots: [summary, program, result] };
  assert.equal(buildSectionContext(draft, target), '');
  assert.match(buildSectionContext({ ...draft, slots: [summary, { ...program, slot_hint: '配置中断' }] },
    { kind: 'code', parent: { kind: 'slot', id: 'program' } }), /配置中断/);
  const lengthy = { ...draft, slots: [summary, { ...program,
    sub_items: Array.from({ length: 15 }, (_, i) => ({ section_id: `p${i}`, title: `说明 ${i}`, content: '长'.repeat(480) })),
  }, { ...result, content: '输出稳定在 3.3 V。', figures: [{ caption: '图 3 输出波形' }] }] };
  const context = buildSectionContext(lengthy, target);
  assert.match(context, /3\.3 V/);
  assert.match(context, /图 3 输出波形/);
  assert.ok(context.length <= 4800);
});
