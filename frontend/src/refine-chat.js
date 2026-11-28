import { getCodeBlockTitle, mockAuthoredCode, mockCodeRevision } from './code-workspace.js';

const BLOCK_SHAPES = {
  step: ['steps', 'step_id', 'description', 'standard'],
  slot: ['slots', 'slot_id', 'content', 'template_slots'],
  planned: ['planned_sections', 'section_id', 'content', 'guide_planned'],
};

export function refineSelection(text, start = 0, end = start) {
  const selected = text.slice(start, end);
  const count = Array.from(selected).length;
  return count >= 2 && selected.trim()
    ? { scope: 'selection', start, end, count }
    : { scope: 'block', start: 0, end: text.length, count: 0 };
}

export function refineTargetPath(draft, target) {
  if (!draft) return null;
  if (target.kind === 'code') {
    const collection = codeCollectionPath(draft, target.parent);
    const blocks = collection?.reduce((value, key) => value?.[key], draft);
    const index = blocks?.findIndex((block) => block.code_id === target.id) ?? -1;
    return index < 0 ? null : [...collection, index, 'code'];
  }
  const mode = draft.mode || 'standard';
  if (target.kind === 'section') return mode === 'standard' ? [target.id, 'content'] : null;
  if (target.kind === 'slot_item' && mode === 'template_slots') {
    const slotIndex = draft.slots?.findIndex((slot) => slot.slot_id === target.slotId) ?? -1;
    const itemIndex = draft.slots?.[slotIndex]?.sub_items?.findIndex((item) => item.section_id === target.id) ?? -1;
    return itemIndex < 0 ? null : ['slots', slotIndex, 'sub_items', itemIndex, 'content'];
  }
  if (!BLOCK_SHAPES[target.kind]) return null;
  const [key, idField, textField, requiredMode] = BLOCK_SHAPES[target.kind];
  if (mode !== requiredMode) return null;
  const index = draft[key]?.findIndex((entry) => entry[idField] === target.id) ?? -1;
  return index < 0 ? null : [key, index, textField];
}

export function codeCollectionPath(draft, parent) {
  const path = refineTargetPath(draft, parent);
  return path ? [...path.slice(0, -1), 'code_blocks'] : null;
}

const normalized = (text) => (text || '').replace(/\s+/g, ' ').trim();
const excerpt = (text, limit) => normalized(text).slice(0, limit);
const standardSectionLabels = {
  objective: '实验目的', principle: '实验原理', data_analysis: '数据与分析', conclusion_and_error: '实验结论与误差分析',
};

export function buildSectionContext(draft, target, outline = [], slotRules = null) {
  const parent = target.kind === 'code' ? target.parent : target;
  if (!parent) return '';
  const path = refineTargetPath(draft, parent);
  if (!path) return '';
  const block = path.slice(0, -1).reduce((value, key) => value?.[key], draft);
  const lines = [];
  let hasEvidence = false;
  const add = (label, entry, requirement, includeEmpty = false) => {
    const body = excerpt(entry?.content ?? entry?.description, 480);
    const captions = entry?.figures?.map(({ caption }) => excerpt(caption, 100)).filter(Boolean).join('、');
    const codes = entry?.code_blocks?.map((block) => excerpt(getCodeBlockTitle(block) || block.filename, 100)).filter(Boolean).join('、');
    if (body || captions || (target.kind === 'code' && (requirement || codes))) hasEvidence = true;
    if (!includeEmpty && !body && !captions && !codes && !entry?.sub_items?.length) return;
    const summary = [excerpt(label, 200), body, requirement && '任务要求：' + excerpt(requirement, 320),
      captions && '图注：' + captions, codes && '代码标题：' + codes].filter(Boolean);
    if (summary.length) lines.push(summary.join(' | '));
  };
  const taskRequirement = (itemId, slotId) => outline.find((item) =>
    item.section_id === itemId && (!slotId || item.target_slot_id === slotId))?.requirement_summary;
  if (draft.title) add('实验报告：' + draft.title, null, null, true);
  if (['slot', 'slot_item'].includes(parent.kind)) {
    const spec = (slot) => slotRules?.get('slot:' + slot.slot_id) || slot;
    const subheadingFor = (slot) => (spec(slot).detected_label || slot.label || '').split(/\s*>\s*/).at(-1);
    const headingFor = (slot) => normalized(spec(slot).parent_heading || slot.parent_heading
      || /^(.*?)\s*>\s*/.exec(spec(slot).detected_label || slot.label || '')?.[1]);
    const slot = draft.slots[path[1]];
    const heading = headingFor(slot);
    if (heading) add('所属大标题：' + heading, null, null, true);
    if (block !== slot) add(block.title || parent.label, block, taskRequirement(block.section_id, slot.slot_id), true);
    const siblings = draft.slots.filter((entry) => {
      const rule = spec(entry);
      return entry !== slot && rule.enabled !== false && entry.enabled !== false
        && rule.slot_role !== 'cover_meta' && !rule.cover_meta_key && !rule.sample_style?.cover_field
        && (!heading || headingFor(entry) === heading);
    });
    const isSummary = spec(slot).slot_role === 'summary' || /小结|总结|结论/.test(subheadingFor(slot));
    const isResult = (entry) => spec(entry).slot_role === 'result' || /结果|数据|分析|现象/.test(subheadingFor(entry));
    add(slot.label, slot, spec(slot).slot_hint || slot.slot_hint, true);
    const ordered = isSummary ? [...siblings.sort((left, right) => Number(isResult(right)) - Number(isResult(left))), slot] : [slot, ...siblings];
    for (const entry of ordered) {
      if (entry !== slot) add(entry.label, entry, spec(entry).slot_hint || entry.slot_hint, Boolean(heading));
      for (const child of entry.sub_items || []) {
        if (child !== block) add([subheadingFor(entry), child.title].filter(Boolean).join(' > '), child,
          taskRequirement(child.section_id, entry.slot_id), true);
      }
    }
  } else if (parent.kind === 'planned') {
    add(parent.label || block.title, block, taskRequirement(parent.id), true);
    for (const section of draft.planned_sections || []) {
      if (section !== block) add(section.title, section, taskRequirement(section.section_id));
    }
  } else {
    add(parent.label || block?.step_title || standardSectionLabels[parent.id], block, null, true);
    for (const key of ['objective', 'data_analysis']) {
      if (draft[key] !== block) add(standardSectionLabels[key], draft[key]);
    }
    for (const step of draft.steps || []) {
      if (step !== block) add(step.step_title, step);
    }
  }
  return hasEvidence ? lines.join('\n').slice(0, 4800) : '';
}

export function createRefineSession(id, target, sourceBlock, range) {
  const originalText = sourceBlock.slice(range.start, range.end);
  return {
    id, target, targetLabel: target.label, scope: range.scope, sourceBlock, range, originalText,
    versions: [{ id: 'original', label: '原版 v0', text: originalText, source: 'original' }],
    activeVersionIdx: 0, editedDraftText: originalText, isManuallyEdited: false, chatHistory: [],
    loading: false, error: '', errorDetail: null, applyError: '', awaitingClarification: false,
  };
}

export function editRefineCandidate(session, text) {
  const selected = session.versions[session.activeVersionIdx];
  return { ...session, editedDraftText: text, isManuallyEdited: selected.source === 'user_edited' || selected.text !== text, applyError: '' };
}

function activateVersion(session, index) {
  const version = session.versions[index];
  return { ...session, activeVersionIdx: index, editedDraftText: version.text, isManuallyEdited: version.source === 'user_edited', applyError: '' };
}

function commitRefineEdit(session) {
  if (session.versions[session.activeVersionIdx].text === session.editedDraftText) return session;
  const count = session.versions.filter(({ source }) => source === 'user_edited').length + 1;
  const versions = [...session.versions, { id: `edit-${count}`, label: `手改 ${count}`, text: session.editedDraftText, source: 'user_edited' }];
  return activateVersion({ ...session, versions }, versions.length - 1);
}

export function selectRefineVersion(session, index) {
  if (index === session.activeVersionIdx || !session.versions[index]) return session;
  return activateVersion(commitRefineEdit(session), index);
}

export function beginRefineTurn(session, instruction) {
  const current = commitRefineEdit(session);
  const history = current.chatHistory.at(-1)?.role === 'user' ? current.chatHistory.slice(0, -1) : current.chatHistory;
  return { ...current, chatHistory: [...history, { role: 'user', content: instruction }],
    loading: true, error: '', errorDetail: null, applyError: '' };
}

export function finishRefineTurn(session, result) {
  const chatHistory = [...session.chatHistory, { role: 'assistant', content: result.assistant_reply }];
  const awaitingClarification = !result.revised_text.trim();
  const finished = { ...session, chatHistory, loading: false, error: '', errorDetail: null, awaitingClarification };
  if (result.model_used) finished.lastRoute = { provider: result.provider_used || '', model: result.model_used };
  if (awaitingClarification) return finished;
  const count = session.versions.filter(({ source }) => source === 'ai').length + 1;
  const versionLabel = session.target.kind === 'code' ? '候选' : 'AI';
  const versions = [...session.versions, { id: `ai-${count}`, label: `${versionLabel} v${count}`, text: result.revised_text, source: 'ai' }];
  return activateVersion({ ...finished, versions }, versions.length - 1);
}

export function getRefineCandidate(session, useManualEdit = false) {
  const latestAi = session.versions.findLast(({ source }) => source === 'ai');
  if (!latestAi || session.loading) return null;
  if (!useManualEdit) return session.awaitingClarification || !latestAi.text.trim() ? null : latestAi.text;
  const candidate = session.editedDraftText;
  if (!session.isManuallyEdited || session.versions[session.activeVersionIdx].source === 'original'
    || (session.target.authoring && !candidate.trim())) return null;
  return candidate;
}

export function makeRefineChatRequest(session, options, skillIds, verbosity, materials = {}) {
  const authoring = session.target.authoring;
  return {
    target_id: session.target.id, target_label: session.targetLabel,
    scope: session.scope, original_text: session.originalText, current_candidate_text: session.editedDraftText,
    surrounding_context: session.scope === 'selection' ? session.sourceBlock : null,
    messages: session.chatHistory, skill_ids: skillIds,
    generation_options: authoring ? { ...options, allow_ai_write_code: true } : options, verbosity,
    draft_id: materials.draftId ?? null, guides: materials.guides ?? [], context_ids: materials.contextIds ?? [],
    section_context: materials.sectionContext || null,
    ...(session.target.kind === 'code' ? { target_type: 'code', language: session.target.language } : {}),
  };
}

export function prepareRefineReplacement(session, currentText, replacement) {
  if (currentText !== session.sourceBlock) {
    return { error: session.target.kind === 'code' ? '代码已改动，请从当前代码重新打开精修。' : '正文已在编辑区改动。请按当前正文重新打开润色，以保护现有文字。' };
  }
  if (session.target.inline && /[\r\n]/.test(replacement)) {
    return { error: '此槽位只支持单行，请在「编辑新版」中合并换行后应用。' };
  }
  const { start, end } = session.range;
  return {
    text: currentText.slice(0, start) + replacement + currentText.slice(end),
    range: { start, end: start + replacement.length },
  };
}

function mockEvidenceConclusion(context = '') {
  let caption = '';
  for (const line of (context || '').split('\n')) {
    const [label, ...details] = line.split(' | ');
    if (!/结果|数据|分析|现象/.test(label) || /小结|总结|结论/.test(label)) continue;
    const body = details.find((part) => !/^(任务要求|图注|代码标题)：/.test(part) && !/\[待[补确]/.test(part));
    if (body) return '根据现有实验记录，' + body;
    caption ||= details.find((part) => part.startsWith('图注：'))?.slice(3) || '';
  }
  return caption ? '已有结果图注「' + caption + '」。需核对原始读数后再确认实验结论。' : '';
}

export function populateMockSummarySlots(draft, outline) {
  const slots = draft.slots.map((slot) => {
    if (slot.slot_role !== 'summary' || slot.content?.trim()) return slot;
    const context = buildSectionContext(draft, { kind: 'slot', id: slot.slot_id }, outline);
    return { ...slot, content: mockEvidenceConclusion(context) || '现有实验记录不足以确认结论。待补充结果后，再核对实验现象。' };
  });
  return { ...draft, slots };
}

export function mockRefineChat(request) {
  const { generation_options: options, messages } = request;
  const instruction = messages.at(-1)?.content || '';
  if (request.target_type === 'code') {
    const authoring = options.allow_ai_write_code && request.original_text === '';
    const sectionContext = request.section_context || request.surrounding_context || '';
    const { code: authoredCode, language } = authoring
      ? mockAuthoredCode(options.preferred_code_language || request.language, `${instruction}\n${sectionContext}`)
      : { code: '', language: request.language };
    const revised = mockCodeRevision(request.current_candidate_text || authoredCode, language, instruction);
    return {
      assistant_reply: authoring ? '已按要求准备代码候选，待补信息在注释中标明。' : '已按要求整理代码，请核对保留的逻辑。',
      revised_text: revised, model_used: 'Mock', estimated_tokens: null,
    };
  }
  let text = request.current_candidate_text;
  if (!text.trim() && !request.original_text?.trim()) text = mockEvidenceConclusion(request.section_context);
  if (!options.include_formulas) {
    text = text.replace(/\$\$[\s\S]*?\$\$|\$[^\r\n$]+\$|\\\([\s\S]*?\\\)|\\\[[\s\S]*?\\\]/g, ' ');
  }
  if (!options.allow_subheadings) text = text.replace(/^\s*#{1,6}\s+/gm, '');
  text = text.replace(/^\s*\|[^\n]+\|\s*$/gm, '').replace(/进行了/g, '完成了').replace(/我们可以看到[，,]?/g, '观察到');
  if (/精简|套话/.test(instruction)) text = text.replace(/众所周知[，,]?|值得注意的是[，,]?|不难发现[，,]?|实验结果表明[，,]?/g, '');
  if (/学术|专业/.test(instruction)) text = text.replace(/看起来/g, '表现为').replace(/差不多/g, '约为');
  if (/衔接/.test(instruction)) text = text.replace(/所以/g, '因此').replace(/然后/g, '随后');
  const turn = messages.filter(({ role }) => role === 'user').length;
  if (!text.trim()) return {
    assistant_reply: '请先补充可核对的实验结果或原始读数。', revised_text: '', model_used: 'Mock', estimated_tokens: null,
  };
  return {
    assistant_reply: `第 ${turn} 轮：沿用当前候选，核对表述并保留原有实验读数。`,
    revised_text: text.trim(), model_used: 'Mock', estimated_tokens: null,
  };
}
