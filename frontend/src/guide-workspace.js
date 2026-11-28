export function parseGuidePages(input, pageCount) {
  const tokens = input.trim().replace(/\s*[–—-]\s*/g, '-').split(/[\s,，;；、]+/u).filter(Boolean);
  const pages = new Set();
  if (!tokens.length) throw new Error('请输入页码或范围，如 12-16。');
  for (const token of tokens) {
    const match = /^(\d+)(?:-(\d+))?$/.exec(token);
    const start = Number(match?.[1]);
    const end = Number(match?.[2] ?? match?.[1]);
    if (!match || start < 1 || end < start || end > pageCount) {
      throw new Error(`页码须在 1 至 ${pageCount} 之间，范围按升序填写。`);
    }
    for (let page = start; page <= end; page += 1) pages.add(page);
  }
  return [...pages].sort((a, b) => a - b);
}

export function guideSelectionPayload(guides) {
  return guides.flatMap(({ guide_id, selected_pages }) => selected_pages.length
    ? [{ guide_id, selected_pages: [...new Set(selected_pages)].sort((a, b) => a - b) }]
    : []);
}

function assignOutlineAsset(outline, sectionId, assetId, field) {
  return outline.map((section) => {
    const assigned = section[field] || [];
    if (section.section_id === sectionId) {
      return assigned.includes(assetId)
        ? section
        : { ...section, [field]: [...assigned, assetId] };
    }
    return assigned.includes(assetId) ? { ...section, [field]: assigned.filter((id) => id !== assetId) } : section;
  });
}

export const assignOutlineImage = (outline, sectionId, imageId) => assignOutlineAsset(outline, sectionId, imageId, 'assigned_img_ids');
export const assignOutlineCode = (outline, sectionId, codeId) => assignOutlineAsset(outline, sectionId, codeId, 'assigned_code_ids');

export function moveItem(items, index, offset) {
  const target = index + offset;
  if (index < 0 || index >= items.length || target < 0 || target >= items.length) return items;
  const reordered = [...items];
  [reordered[index], reordered[target]] = [reordered[target], reordered[index]];
  return reordered;
}

const isCoverSlot = (slot) => Boolean(slot.slot_role === 'cover_meta' || slot.cover_meta_key || slot.sample_style?.cover_field);
const isInlineSlot = (slot) => Boolean(slot.slot_type === 'inline_blank' || slot.sample_style?.inline);

export function plannableTemplateSlots(template) {
  if (template?.mode !== 'template_slots') return null;
  const slots = template.slots_schema || [];
  const structured = slots.filter((slot) => ['table_cell', 'after_paragraph'].includes(slot.slot_type) && !isCoverSlot(slot)
    && !/^表格\s*\d+\s*第\d+行第\d+列$/.test((slot.detected_label || slot.label || '').split(' > ').at(-1).trim()));
  const staleWordLayout = ['doc_native', 'docx'].includes(template.engine) && structured.length >= 2;
  if ((template.layout_mode || 'fine_slots') !== 'fine_slots' && !staleWordLayout) return null;
  return slots.filter((slot) => slot.enabled !== false && !isCoverSlot(slot) && !isInlineSlot(slot));
}

export function outlineSlotPolicy(slot) {
  const role = slot?.slot_role || 'general';
  const allowTables = Boolean(slot && !isCoverSlot(slot) && !isInlineSlot(slot) && ['result', 'general'].includes(role));
  return {
    images: Boolean(slot?.accepts_images) && allowTables,
    code: Boolean(slot && slot.allow_code !== false && !isCoverSlot(slot)) && ['code', 'general'].includes(role),
    tables: allowTables,
  };
}

export function outlineSlotGroups(outline, slots) {
  const groups = slots.map((slot) => ({ slot, indices: [] }));
  const byId = new Map(groups.map((group) => [group.slot.slot_id, group]));
  const unresolved = { slot: null, indices: [] };
  outline.forEach(({ target_slot_id }, index) => (byId.get(target_slot_id) || unresolved).indices.push(index));
  return unresolved.indices.length ? [...groups, unresolved] : groups;
}

export function assignOutlineSlot(outline, sectionId, slot) {
  const policy = outlineSlotPolicy(slot);
  return outline.map((section) => section.section_id !== sectionId ? section : {
    ...section, target_slot_id: slot?.slot_id || null,
    ...(slot ? {
      assigned_img_ids: policy.images ? section.assigned_img_ids : [],
      assigned_code_ids: policy.code ? section.assigned_code_ids : [],
      needs_table: policy.tables && section.needs_table,
    } : {}),
  });
}

export function createOutlineSection(title = '', slotId = null) {
  return { section_id: `section_${crypto.randomUUID().replaceAll('-', '')}`, title, level: 1,
    requirement_summary: '', assigned_img_ids: [], assigned_code_ids: [], needs_table: false, target_slot_id: slotId };
}

export function previewMockOutline(images, codeAssets = [], slots = null) {
  if (slots) {
    const imageTargets = slots.filter((slot) => outlineSlotPolicy(slot).images);
    const codeTargets = slots.filter((slot) => outlineSlotPolicy(slot).code);
    const titles = { code: '检查核心程序', result: '展示实测结果', summary: '总结实验现象' };
    return slots.map((slot) => ({ ...createOutlineSection(titles[slot.slot_role] || '核对实验要求', slot.slot_id),
      assigned_img_ids: images.filter((_, index) => imageTargets[index % imageTargets.length] === slot).map(({ img_id }) => img_id),
      assigned_code_ids: codeAssets.filter((asset, index) => (codeTargets.find(({ slot_id }) => slot_id === asset.assigned_target_id)
        || codeTargets[index % codeTargets.length]) === slot).map(({ code_id }) => code_id),
    }));
  }
  const titles = ['记录实验操作', '展示实验结果', '核对关键读数'];
  return titles.map((title, index) => ({ ...createOutlineSection(title),
    assigned_img_ids: images.filter((_, i) => i % titles.length === index).map(({ img_id }) => img_id),
    assigned_code_ids: codeAssets.filter((_, i) => i % titles.length === index).map(({ code_id }) => code_id),
  }));
}

export function retainedOutline(outline, images, codeAssets) {
  const eligible = new Set(images.map(({ img_id }) => img_id));
  const eligibleCode = new Set((codeAssets || []).map(({ code_id }) => code_id));
  return outline.map((section) => ({ ...section, title: section.title.trim(),
    assigned_img_ids: section.assigned_img_ids.filter((id) => eligible.has(id)),
    ...(codeAssets ? { assigned_code_ids: (section.assigned_code_ids || []).filter((id) => eligibleCode.has(id)) } : {}),
  }));
}
